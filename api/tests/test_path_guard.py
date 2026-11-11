import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401

# librespot ships protobuf files built for the pure-Python runtime.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from onthespot import downloader, utils
from onthespot.basemodels import DownloadProfile, ItemStatus, QueueItem
from onthespot.otsconfig import config
from onthespot.path_guard import UnsafePathError, is_within, join_under_root

WINDOWS = os.name == "nt"


def _tempdir(test, prefix):
    path = Path(tempfile.mkdtemp(prefix=prefix))
    test.addCleanup(shutil.rmtree, path, ignore_errors=True)
    return path


class JoinUnderRootTests(unittest.TestCase):
    def setUp(self):
        self.root = str(_tempdir(self, "ots-guard-root-"))

    def assertRefused(self, relative):
        with self.assertRaises(UnsafePathError, msg=relative):
            join_under_root(self.root, relative)

    def test_normal_templates_pass(self):
        for relative in (
            "Tracks/Pendulum/2008 In Silico/01. Showdown",
            "Tracks/a..b/.hidden/v1.2. Name",
        ):
            self.assertEqual(
                join_under_root(self.root, relative), os.path.join(self.root, relative)
            )

    def test_posix_absolute_template_refused(self):
        for relative in ("/etc/passwd", "/", "//server/share/x"):
            self.assertRefused(relative)

    def test_leading_backslash_and_unc_refused(self):
        for relative in (r"\Windows\win.ini", r"\\server\share\x", r"\\?\C:\x"):
            self.assertRefused(relative)

    @unittest.skipUnless(WINDOWS, "drive letters only mean something on Windows")
    def test_windows_drive_templates_refused(self):
        for relative in (
            r"C:\Windows\win.ini",
            "C:/Windows/win.ini",
            r"c:relative\x",
            "D:",
        ):
            self.assertRefused(relative)

    def test_dotdot_parts_refused(self):
        # Even a ".." that would land back inside is refused.
        for relative in (
            "../outside",
            "Tracks/../../outside",
            "Tracks/..",
            "..",
            "Tracks/../Tracks/x",
        ):
            self.assertRefused(relative)

    @unittest.skipUnless(WINDOWS, "backslash is a separator only on Windows")
    def test_dotdot_with_backslash_or_mixed_separators_refused(self):
        for relative in (r"Tracks\..\..\outside", r"Tracks/..\..\outside"):
            self.assertRefused(relative)

    def test_linked_subfolder_is_allowed(self):
        # Only the user can put a link inside their download folder; linking
        # e.g. Tracks to another disk must keep working.
        outside = _tempdir(self, "ots-guard-outside-")
        link = Path(self.root) / "link"
        try:
            os.symlink(outside, link, target_is_directory=True)
            self.addCleanup(os.unlink, link)
        except (OSError, NotImplementedError) as exc:
            if not WINDOWS:
                self.skipTest(f"symlinks not allowed here: {exc}")
            import _winapi  # a junction needs no extra privilege

            _winapi.CreateJunction(str(outside), str(link))
            self.addCleanup(os.rmdir, link)
        path = join_under_root(self.root, "link/song")
        self.assertEqual(path, os.path.join(self.root, "link/song"))


class IsWithinTests(unittest.TestCase):
    def setUp(self):
        # is_within is lexical, so the file need not exist.
        self.root = _tempdir(self, "ots-guard-within-")
        self.file = self.root / "a" / "song.mp3"

    def test_file_under_root(self):
        self.assertTrue(is_within(str(self.file), [str(self.root)]))

    def test_root_itself_counts(self):
        self.assertTrue(is_within(str(self.root), [str(self.root)]))

    def test_sibling_with_shared_prefix_is_outside(self):
        sibling = Path(str(self.root) + "2") / "song.mp3"
        self.assertFalse(is_within(str(sibling), [str(self.root)]))

    def test_any_of_several_roots(self):
        other = _tempdir(self, "ots-guard-other-")
        self.assertTrue(is_within(str(self.file), [str(other), str(self.root)]))
        self.assertFalse(is_within(str(self.file), [str(other)]))

    def test_empty_roots_are_skipped(self):
        self.assertFalse(is_within(str(self.file), ["", None]))

    @unittest.skipUnless(
        WINDOWS, "case-insensitive paths and drives are Windows behaviour"
    )
    def test_windows_case_drive_and_separators(self):
        self.assertTrue(
            is_within(
                str(self.file).upper().replace(os.sep, "/"), [str(self.root).lower()]
            )
        )
        other_drive = "Y:/x" if str(self.root).upper().startswith("Z:") else "Z:/x"
        self.assertFalse(is_within(other_drive, [str(self.root)]))
        self.assertFalse(is_within(r"\\server\share\x", [str(self.root)]))


class DownloaderPathTests(unittest.TestCase):
    """The worker and the M3U writer both go through join_under_root."""

    def setUp(self):
        self.root = _tempdir(self, "ots-guard-dl-")
        self.outside = _tempdir(self, "ots-guard-dl-out-")
        self.values = {
            "audio_download_path": str(self.root),
            "create_m3u_file": False,
            "overwrite_existing_metadata": False,
        }
        sleep = patch.object(downloader.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        real_get = config.get
        patcher = patch.object(
            config,
            "get",
            side_effect=lambda key, default=None: (
                self.values[key] if key in self.values else real_get(key, default)
            ),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.item = QueueItem(
            local_id=1,
            item_service="spotify",
            item_type="track",
            item_id="69d0sDgbueWWHuFjcZd996",
            item_url="https://open.spotify.com/track/69d0sDgbueWWHuFjcZd996",
            parent_category="playlist",
            playlist_name="Road Trip",
            playlist_by="alice",
            item_status=ItemStatus.DOWNLOADING,
            download_profile=DownloadProfile(
                id="p1", name="test", format="mp3", bitrate=320
            ),
        )

    def resolve(self, item_path):
        return downloader.DownloadWorker()._resolve_paths(self.item, "track", item_path)

    def test_resolve_paths_keeps_normal_template(self):
        temp_path, final_path = self.resolve("Tracks/Pendulum/01. Showdown")
        # Same string the old os.path.join produced.
        self.assertEqual(
            final_path, os.path.join(str(self.root), "Tracks/Pendulum/01. Showdown")
        )
        self.assertEqual(os.path.basename(temp_path), "~01. Showdown")
        self.assertTrue((self.root / "Tracks" / "Pendulum").is_dir())

    def test_resolve_paths_refuses_absolute_template_and_creates_nothing(self):
        with self.assertRaises(UnsafePathError):
            self.resolve(str(self.outside / "made" / "passwd"))
        self.assertFalse((self.outside / "made").exists())

    def test_m3u_with_escaping_template_writes_nothing(self):
        self.values["m3u_path_formatter"] = str(self.outside / "{playlist_name}")
        self.item.file_path = str(self.root / "song.mp3")
        with patch.object(utils.logger, "error") as log_error:
            utils.add_to_m3u_file(self.item.model_dump(), {"length": 1000})
        log_error.assert_called_once()
        self.assertEqual(list(self.outside.iterdir()), [])

    def existing(self, folder):
        return downloader.DownloadWorker()._handle_existing_file(
            self.item, "spotify", "track", self.item.item_id, {}, object(), str(folder / "song")
        )

    def test_existing_file_ignores_non_media_neighbours(self):
        for ext in (".ini", ".txt", ".key", ".lrc"):
            (self.root / f"song{ext}").write_bytes(b"secret")
        self.assertFalse(self.existing(self.root))
        self.assertEqual(self.item.file_path, "")

    def test_existing_file_matches_media_case_insensitively(self):
        for name in ("song.mp3", "song.FLAC", "song.mkv"):
            folder = _tempdir(self, "ots-guard-media-")
            (folder / name).write_bytes(b"audio")
            self.item.file_path = ""
            self.assertTrue(self.existing(folder), name)
            self.assertEqual(self.item.file_path, str(folder / name))


if __name__ == "__main__":
    unittest.main()
