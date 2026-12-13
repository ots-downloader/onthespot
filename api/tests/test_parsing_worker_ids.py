"""Regression tests: service APIs that return number ids must still stage every track."""

import os
import unittest
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401

# librespot ships protobuf files built for the pure-Python runtime.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from onthespot import parsingworker
from onthespot.api import deezer
from onthespot.runtimedata import pending

# Deezer, Tidal, Qobuz and SoundCloud return track ids as JSON numbers.
TRACK_IDS = [75899459, 75899460, 75899461]


class NumberIdTests(unittest.TestCase):
    def setUp(self):
        pending.replace_items([])
        self.addCleanup(pending.replace_items, [])
        self.worker = parsingworker.ParsingWorker()  # builds the thread but does not start it

    def assert_staged_as_strings(self):
        staged = [item.item_id for item in pending.get_items()]
        self.assertEqual(staged, [str(track_id) for track_id in TRACK_IDS])

    def test_playlist_with_number_ids_stages_every_track(self):
        playlist = ("Name", "Owner", TRACK_IDS)
        with patch.dict(parsingworker.SERVICE_PLAYLIST_DATA_FUNCTIONS, {"tidal": lambda _token, _id: playlist}):
            self.worker._expand_collection("tidal", "playlist", "p", None, "https://tidal.com/playlist/p")

        self.assert_staged_as_strings()

    def test_mix_with_number_ids_stages_every_track(self):
        mix = ("Mix", "Tidal", TRACK_IDS)
        with patch.dict(parsingworker.SERVICE_MIX_DATA_FUNCTIONS, {"tidal": lambda _token, _id: mix}):
            self.worker._expand_collection("tidal", "mix", "m", None, "https://tidal.com/mix/m")

        self.assert_staged_as_strings()

    def test_deezer_album_payload_stages_every_track(self):
        payload = {"tracks": {"data": [{"id": track_id} for track_id in TRACK_IDS]}}
        with patch.object(deezer, "make_call", return_value=payload):
            self.worker._expand_collection("deezer", "album", "1", None, "https://www.deezer.com/album/1")

        self.assert_staged_as_strings()


if __name__ == "__main__":
    unittest.main()
