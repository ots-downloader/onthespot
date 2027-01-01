import json
import os
import tempfile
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

    def test_missing_file_is_created(self):
        self.path.unlink()

        _write_json_file(str(self.path), {"new": 1})

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"new": 1})


if __name__ == "__main__":
    unittest.main()
