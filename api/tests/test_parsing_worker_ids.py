"""Regression tests: service APIs that return number ids must still stage every track."""

import os
import unittest
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401

# librespot ships protobuf files built for the pure-Python runtime.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from onthespot import parsingworker, runtimedata
from onthespot.api import deezer
from onthespot.basemodels import DownloadProfile
from onthespot.runtimedata import parsing, pending

# Deezer, Tidal, Qobuz and SoundCloud return track ids as JSON numbers.
TRACK_IDS = [75899459, 75899460, 75899461]


class NumberIdTests(unittest.TestCase):
    def setUp(self):
        for queue in (parsing, pending):
            queue.replace_items([])
            self.addCleanup(queue.replace_items, [])
        notify = patch.object(runtimedata, "notification_hook")
        notify.start()
        self.addCleanup(notify.stop)
        profile = DownloadProfile(id="p1", name="test", format="mp3", bitrate=128)
        get_profile = patch.object(parsingworker.ParsingWorker, "_get_active_profile", return_value=profile)
        get_profile.start()
        self.addCleanup(get_profile.stop)
        self.worker = parsingworker.ParsingWorker()  # builds the thread but does not start it

    def assert_staged_as_strings(self, track_ids):
        staged = [item.item_id for item in pending.get_items()]
        self.assertEqual(staged, [str(track_id) for track_id in track_ids])
        for item_id in staged:
            self.assertIsInstance(item_id, str)

    def test_album_with_number_ids_stages_every_track(self):
        with patch.dict(parsingworker.SERVICE_ALBUM_TRACK_ID_FUNCTIONS, {"deezer": lambda _token, _id: TRACK_IDS}):
            self.worker._expand_collection("deezer", "album", "1", None, "https://www.deezer.com/album/1")

        self.assert_staged_as_strings(TRACK_IDS)

    def test_playlist_with_number_ids_stages_every_track(self):
        playlist = ("Name", "Owner", TRACK_IDS)
        with patch.dict(parsingworker.SERVICE_PLAYLIST_DATA_FUNCTIONS, {"tidal": lambda _token, _id: playlist}):
            self.worker._expand_collection("tidal", "playlist", "p", None, "https://tidal.com/playlist/p")

        self.assert_staged_as_strings(TRACK_IDS)

    def test_mix_with_number_ids_stages_every_track(self):
        mix = ("Mix", "Tidal", TRACK_IDS)
        with patch.dict(parsingworker.SERVICE_MIX_DATA_FUNCTIONS, {"tidal": lambda _token, _id: mix}):
            self.worker._expand_collection("tidal", "mix", "m", None, "https://tidal.com/mix/m")

        self.assert_staged_as_strings(TRACK_IDS)

    def test_deezer_album_payload_stages_every_track(self):
        payload = {"tracks": {"data": [{"id": track_id} for track_id in TRACK_IDS]}}
        with (
            patch.object(deezer, "make_call", return_value=payload),
            patch.dict(parsingworker.SERVICE_ALBUM_TRACK_ID_FUNCTIONS, {"deezer": deezer.deezer_get_album_track_ids}),
        ):
            self.worker._expand_collection("deezer", "album", "1", None, "https://www.deezer.com/album/1")

        self.assert_staged_as_strings(TRACK_IDS)


if __name__ == "__main__":
    unittest.main()
