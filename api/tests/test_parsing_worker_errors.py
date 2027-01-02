"""Regression tests: parsing worker failures notify the UI through SSE events."""

import os
import threading
import time
import unittest
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401

# librespot ships protobuf files built for the pure-Python runtime.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from onthespot import parsingworker
from onthespot.runtimedata import (
    notification_hook,
    parsing,
    pending,
    subscribe_websocket,
    unsubscribe_websocket,
)


class ParsingWorkerErrorNotificationTests(unittest.TestCase):
    def setUp(self):
        parsing.replace_items([])
        pending.replace_items([])
        self.addCleanup(parsing.replace_items, [])
        self.addCleanup(pending.replace_items, [])
        self.worker = parsingworker.ParsingWorker()
        self.sub_id, self.event_queue = subscribe_websocket("test-parsing-errors")
        self.addCleanup(unsubscribe_websocket, self.sub_id)

    def _drain_notifications(self):
        events = []
        while True:
            try:
                events.append(self.event_queue.get_nowait())
            except IndexError:
                return events

    def test_notification_hook_includes_status_only_when_given(self):
        notification_hook("Plain", "Body", "#settings")
        notification_hook(
            "Failed", "Broken", "https://example.com/item", status="error"
        )

        plain, errored = self._drain_notifications()
        self.assertEqual(plain["type"], "Notification")
        self.assertNotIn("status", plain["event"])
        self.assertEqual(errored["type"], "Notification")
        self.assertEqual(errored["event"]["status"], "error")
        self.assertEqual(errored["event"]["url"], "https://example.com/item")

    def test_collection_lookup_failure_emits_error_notification(self):
        tidal_url = "https://tidal.com/browse/album/123456"

        def fail_album(_token, _album_id):
            raise TypeError("'bool' object is not subscriptable")

        with patch.dict(
            parsingworker.SERVICE_ALBUM_TRACK_ID_FUNCTIONS, {"tidal": fail_album}
        ):
            self.worker._expand_collection("tidal", "album", "123456", False, tidal_url)

        events = self._drain_notifications()
        self.assertEqual(len(events), 1)
        payload = events[0]
        self.assertEqual(payload["type"], "Notification")
        self.assertEqual(payload["event"]["title"], "Could not load Tidal album")
        self.assertEqual(payload["event"]["status"], "error")
        self.assertEqual(payload["event"]["url"], tidal_url)
        self.assertIn("Failed to load Tidal album", payload["event"]["message"])
        self.assertEqual(pending.get_items(), [])

    def test_collection_none_or_empty_tracks_notifies_user(self):
        album_url = "https://tidal.com/browse/album/999"

        with patch.dict(
            parsingworker.SERVICE_ALBUM_TRACK_ID_FUNCTIONS,
            {"tidal": lambda _t, _id: None},
        ):
            self.worker._expand_collection("tidal", "album", "999", "tok", album_url)
        with patch.dict(
            parsingworker.SERVICE_ALBUM_TRACK_ID_FUNCTIONS,
            {"tidal": lambda _t, _id: []},
        ):
            self.worker._expand_collection("tidal", "album", "999", "tok", album_url)

        events = self._drain_notifications()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["event"]["status"], "error")
        self.assertEqual(events[1]["event"]["status"], "warning")
        self.assertIn("no tracks", events[1]["event"]["message"].lower())

    def test_empty_spotify_playlist_emits_warning_notification(self):
        playlist_url = "https://open.spotify.com/playlist/empty"
        with patch(
            "onthespot.parsingworker.spotify_get_playlist",
            return_value=("Empty", "User", []),
        ):
            self.worker._expand_spotify_playlist("token", "empty", playlist_url)

        events = self._drain_notifications()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"]["title"], "Could not load Spotify playlist")
        self.assertEqual(events[0]["event"]["status"], "warning")
        self.assertEqual(events[0]["event"]["url"], playlist_url)

    def test_worker_run_emits_error_notification_and_keeps_processing(self):
        bad_item = {
            "item_url": "https://open.spotify.com/show/missing",
            "item_service": "spotify",
            "item_type": "show",
            "item_id": "missing",
        }
        parsing.put_nowait(bad_item)
        parsing.put_nowait(
            {
                "item_url": "https://open.spotify.com/track/good1",
                "item_service": "spotify",
                "item_type": "track",
                "item_id": "good1",
            }
        )

        def fail_show(_token, _show_id):
            raise RuntimeError("HTTP 404 not found")

        with (
            patch("onthespot.parsingworker.get_account_token", return_value="tok"),
            patch.dict(
                parsingworker.SERVICE_EPISODE_ID_FUNCTIONS, {"spotify": fail_show}
            ),
            patch.object(parsingworker.time, "sleep"),
        ):
            thread = threading.Thread(target=self.worker.run, daemon=True)
            thread.start()
            deadline = time.monotonic() + 5
            while len(pending.get_items()) < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.worker.is_running = False
            thread.join(timeout=5)

        self.assertEqual([item.item_id for item in pending.get_items()], ["good1"])
        events = self._drain_notifications()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"]["title"], "Could not load Spotify show")
        self.assertEqual(events[0]["event"]["status"], "error")
        self.assertIn("not found", events[0]["event"]["message"].lower())

    def test_non_http_url_is_not_forwarded_in_notification_link(self):
        self.worker._handle_parsing_error(
            RuntimeError("boom"),
            "track",
            "id1",
            "javascript:alert(1)",
            "spotify",
        )
        events = self._drain_notifications()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"]["url"], "")
        self.assertEqual(events[0]["event"]["status"], "error")

    def test_rate_limit_and_retry_errors_use_shared_messages(self):
        url = "https://tidal.com/browse/album/42"
        self.worker._emit_collection_error(
            RuntimeError("HTTP 429 rate limit"), "tidal", "album", "42", url
        )
        self.worker._handle_parsing_error(
            RuntimeError("Max retries exceeded"), "artist", "42", url, "tidal"
        )

        rate_limit, retries = self._drain_notifications()
        self.assertEqual(rate_limit["event"]["status"], "error")
        self.assertIn("Rate limit exceeded for Tidal", rate_limit["event"]["message"])
        self.assertEqual(retries["event"]["status"], "error")
        self.assertIn("after multiple retries", retries["event"]["message"])

    def test_empty_queue_race_emits_no_error_notification(self):
        real_get_nowait = parsing.get_nowait

        def stop_after_empty_pop():
            self.worker.is_running = False
            return real_get_nowait()

        with (
            patch.object(parsing, "empty", return_value=False),
            patch.object(parsing, "get_nowait", side_effect=stop_after_empty_pop),
            patch.object(self.worker, "_handle_parsing_error") as handle_err,
        ):
            self.worker.run()

        handle_err.assert_not_called()
        self.assertEqual(self._drain_notifications(), [])


if __name__ == "__main__":
    unittest.main()
