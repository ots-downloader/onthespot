import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from _support import TEST_ROOT
from fastapi.testclient import TestClient

from onthespot import library, utils
from onthespot.main import app
from onthespot.otsconfig import Config, config

DEFAULT_LABEL = "{playlist_number}. {artist} - {name}"
BAD_FORMATS = ("bat", "", "M3U8", ".m3u", "m3u8\n", "m3u/../x", "m3u8.bat")
LINE_BREAKS = ("\n", "\r", "\r\n", "\x00", "\x0b", "\x1b", "\x7f", "\x85", "\u2028", "\u2029")


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, base_url="http://127.0.0.1:6767")
        for key in ("m3u_format", "extinf_label"):
            self.addCleanup(config.set, key, config.get(key))

    def save(self, key, value):
        return self.client.patch("/config/set", json={key: value})

    def test_both_formats_are_saved(self):
        for value in ("m3u", "m3u8"):
            self.assertEqual(self.save("m3u_format", value).status_code, 200)
            self.assertEqual(config.get("m3u_format"), value)

    def test_other_formats_are_refused_and_the_setting_stays(self):
        config.set("m3u_format", "m3u")
        for value in BAD_FORMATS:
            with self.subTest(value=value):
                response = self.save("m3u_format", value)
                self.assertEqual(response.status_code, 400)
                self.assertIn("m3u or m3u8", response.json()["detail"])
                self.assertEqual(config.get("m3u_format"), "m3u")

    def test_label_with_a_control_character_is_refused(self):
        config.set("extinf_label", "{name}")
        for char in LINE_BREAKS:
            with self.subTest(char=char):
                response = self.save("extinf_label", f"{{name}}{char}echo")
                self.assertEqual(response.status_code, 400)
                self.assertIn("extinf_label", response.json()["detail"])
                self.assertEqual(config.get("extinf_label"), "{name}")

    def test_plain_label_is_saved(self):
        label = "{artist} – {name} ♫ 日本"
        self.assertEqual(self.save("extinf_label", label).status_code, 200)
        self.assertEqual(config.get("extinf_label"), label)


class LoadTests(unittest.TestCase):
    def load(self, **stored):
        config_root = Path(tempfile.mkdtemp(prefix="m3u-config-", dir=TEST_ROOT))
        stored["audio_download_path"] = str(config_root / "audio")
        stored["video_download_path"] = str(config_root / "video")
        (config_root / "otsconfig.json").write_text(json.dumps(stored), encoding="utf-8")
        env = {
            "ONTHESPOTDIR": str(config_root),
            "ONTHESPOTCACHEDIR": str(config_root / "cache"),
        }
        with patch.dict(os.environ, env), redirect_stdout(io.StringIO()):
            return Config()

    def test_bad_saved_values_become_the_default_with_a_warning(self):
        instance = self.load(m3u_format="bat", extinf_label="{name}\necho")
        self.assertEqual(instance.get("m3u_format"), "m3u8")
        self.assertEqual(instance.get("extinf_label"), DEFAULT_LABEL)
        self.assertEqual(len(instance.load_warnings), 2)
        self.assertIn("saved m3u_format refused", instance.load_warnings[0])
        self.assertIn("saved extinf_label refused", instance.load_warnings[1])

    def test_good_saved_values_are_kept(self):
        instance = self.load(m3u_format="m3u", extinf_label="{name}")
        self.assertEqual(instance.get("m3u_format"), "m3u")
        self.assertEqual(instance.get("extinf_label"), "{name}")
        self.assertEqual(instance.load_warnings, [])


class WriteTests(unittest.TestCase):
    """What add_to_m3u_file writes when a bad value is already in the config."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="m3u-write-", dir=TEST_ROOT))
        self.values = {
            "audio_download_path": str(self.root),
            "m3u_path_formatter": "{playlist_name}",
            "m3u_format": "m3u8",
            "extinf_label": "{name}",
        }
        real_get = config.get
        patcher = patch.object(
            config,
            "get",
            side_effect=lambda key, default=None: self.values.get(key, real_get(key, default)),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def add(self, title="Showdown", file_name="song.mp3"):
        item = {
            "file_path": str(self.root / file_name),
            "playlist_name": "Mix",
            "playlist_by": "alice",
            "playlist_number": "1",
            "item_service": "spotify",
            "item_id": "x",
        }
        utils.add_to_m3u_file(item, {"title": title, "artists": "A", "length": 1000})

    def lines(self, name="Mix.m3u8"):
        return (self.root / name).read_bytes().decode("utf-8").replace("\r\n", "\n").split("\n")

    def test_bad_format_in_use_writes_the_default_extension(self):
        for value in (*BAD_FORMATS, None):
            with self.subTest(value=value):
                self.values["m3u_format"] = value
                with patch.object(utils.logger, "warning") as warning:
                    self.add()
                warning.assert_called_once()
                self.assertEqual([p.name for p in self.root.iterdir()], ["Mix.m3u8"])

    def test_m3u_format_is_used(self):
        self.values["m3u_format"] = "m3u"
        self.add()
        self.assertEqual([p.name for p in self.root.iterdir()], ["Mix.m3u"])

    def test_control_characters_in_the_label_add_no_line(self):
        for char in LINE_BREAKS:
            with self.subTest(char=char):
                self.values["extinf_label"] = f"{char}{{name}}{char}echo{char}"
                self.add()
                self.assertEqual(self.lines()[0], "#EXTM3U")
                self.assertRegex(self.lines()[1], r"^#EXTINF:1, {1,3}Showdown {1,2}echo$")
                self.assertEqual(self.lines()[2:], ["./song.mp3", ""])
                (self.root / "Mix.m3u8").unlink()

    def test_control_characters_in_track_metadata_add_no_line(self):
        self.add(title="Show\r\ndown\u2028x")
        self.assertEqual(
            self.lines(), ["#EXTM3U", "#EXTINF:1, Show  down x", "./song.mp3", ""]
        )

    def test_control_characters_in_the_file_name_add_no_line(self):
        self.add(file_name="so\nng.mp3")
        self.assertEqual(self.lines()[2:], ["./so ng.mp3", ""])

    def test_the_same_track_is_added_once(self):
        for label in ("{name}\n", "{genre} "):
            with self.subTest(label=label):
                self.values["extinf_label"] = label
                self.add()
                self.add()
                self.assertEqual(len(self.lines()), 4)
                (self.root / "Mix.m3u8").unlink()

    def test_library_playlist_keeps_one_line_per_path(self):
        path = str(self.root / "a\nb.mp3")
        with (
            patch.object(library, "library_roots", return_value=[str(self.root)]),
            patch.object(library, "is_allowed_path", return_value=True),
        ):
            library.write_m3u("Mix", [path])
        self.assertEqual(self.lines(), ["#EXTM3U", path.replace("\n", " "), ""])


if __name__ == "__main__":
    unittest.main()
