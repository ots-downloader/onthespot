import errno
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401

from onthespot.otsconfig import _write_json_file


class WriteJsonFileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "otsconfig.json"
        self.path.write_text('{"old": true}', encoding="utf-8")

    def folder_names(self):
        return sorted(os.listdir(self.path.parent))

    def test_new_content_replaces_the_old_and_leaves_no_temporary_file(self):
        _write_json_file(str(self.path), {"name": "日本 ♫", "n": 2})

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"name": "日本 ♫", "n": 2})
        self.assertEqual(self.folder_names(), ["otsconfig.json"])

    def test_text_that_cannot_be_encoded_leaves_the_old_file_whole(self):
        with self.assertRaises(ValueError):
            _write_json_file(str(self.path), {"a": 1, "path": "music\ud800", "z": 2})

        self.assertEqual(self.path.read_text(encoding="utf-8"), '{"old": true}')
        self.assertEqual(self.folder_names(), ["otsconfig.json"])

    def test_value_that_is_not_json_leaves_the_old_file_whole(self):
        with self.assertRaises(TypeError):
            _write_json_file(str(self.path), {"a": object()})

        self.assertEqual(self.path.read_text(encoding="utf-8"), '{"old": true}')

    def test_file_that_cannot_be_replaced_is_written_in_place(self):
        with patch("onthespot.otsconfig.os.replace", side_effect=OSError("busy")):
            _write_json_file(str(self.path), {"new": 1})

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"new": 1})
        self.assertEqual(self.folder_names(), ["otsconfig.json"])

    def test_failed_write_to_the_temporary_file_leaves_the_old_file_whole(self):
        with patch("onthespot.otsconfig.os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                _write_json_file(str(self.path), {"new": 1})

        self.assertEqual(self.path.read_text(encoding="utf-8"), '{"old": true}')
        self.assertEqual(self.folder_names(), ["otsconfig.json"])

    def test_file_system_without_fsync_still_gets_the_new_content(self):
        with patch("onthespot.otsconfig.os.fsync", side_effect=OSError(errno.EINVAL, "no fsync here")):
            _write_json_file(str(self.path), {"new": 1})

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"new": 1})
        self.assertEqual(self.folder_names(), ["otsconfig.json"])

    @unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0, "root may write any file")
    def test_read_only_file_is_left_alone(self):
        self.path.chmod(0o444)
        self.addCleanup(self.path.chmod, 0o644)

        with self.assertRaises(PermissionError):
            _write_json_file(str(self.path), {"new": 1})

        self.assertEqual(self.path.read_text(encoding="utf-8"), '{"old": true}')
        self.assertEqual(self.folder_names(), ["otsconfig.json"])

    def test_link_stays_a_link_and_its_target_gets_the_new_content(self):
        link = self.path.parent / "link.json"
        try:
            link.symlink_to(self.path)
        except OSError:
            self.skipTest("this system does not let the test make a link")

        _write_json_file(str(link), {"new": 1})

        self.assertTrue(link.is_symlink())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"new": 1})

    @unittest.skipUnless(os.name == "posix", "file modes are a POSIX feature")
    def test_file_keeps_its_permissions(self):
        self.path.chmod(0o600)

        _write_json_file(str(self.path), {"new": 1})

        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_two_writers_at_once_leave_one_whole_file(self):
        payloads = [{"n": n, "pad": "x" * (n * 500)} for n in range(1, 9)]
        threads = [threading.Thread(target=_write_json_file, args=(str(self.path), p)) for p in payloads]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertIn(json.loads(self.path.read_text(encoding="utf-8")), payloads)
        self.assertEqual(self.folder_names(), ["otsconfig.json"])

    def test_missing_file_is_created(self):
        self.path.unlink()

        _write_json_file(str(self.path), {"new": 1})

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"new": 1})


class UnsavableTextTests(unittest.TestCase):
    def test_text_that_cannot_be_saved_is_refused_and_the_setting_stays(self):
        from fastapi.testclient import TestClient

        from onthespot.main import app
        from onthespot.otsconfig import config

        before = config.get("track_path_formatter")
        client = TestClient(app, base_url="http://127.0.0.1:6767")

        response = client.patch(
            "/config/set",
            content=b'{"theme": "dark", "track_path_formatter": "music\\ud800"}',
            headers={"Content-Type": "application/json"},
        )

        self.assertEqual(response.status_code, 422)
        self.assertIn("track_path_formatter", response.json()["detail"])
        self.assertEqual(config.get("track_path_formatter"), before)

    def test_valid_download_profiles_are_still_accepted(self):
        from fastapi.testclient import TestClient

        from onthespot.main import app
        from onthespot.otsconfig import config

        before = config.get("download_profiles")
        client = TestClient(app, base_url="http://127.0.0.1:6767")
        try:
            response = client.patch(
                "/config/set",
                json={"download_profiles": [{"id": "x", "name": "X", "format": "mp3", "bitrate": 320}]},
            )
        finally:
            config.set("download_profiles", before)

        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
