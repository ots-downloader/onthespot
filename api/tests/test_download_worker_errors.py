import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401

# librespot ships protobuf files built for the pure-Python runtime.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from onthespot import downloader
from onthespot.basemodels import DownloadProfile, ItemStatus, QueueItem
from onthespot.otsconfig import config
from onthespot.runtimedata import download_queue, download_queue_lock, pending

TRACK_METADATA = {
    "title": "Showdown",
    "artists": "Pendulum",
    "album_name": "Showdown",
}


def queue_item(local_id, service):
    return QueueItem(
        local_id=local_id,
        item_service=service,
        item_type="track",
        item_id=f"id{local_id}",
        item_url=f"https://example.com/{local_id}",
        parent_category="track",
        item_status=ItemStatus.WAITING,
        download_profile=DownloadProfile(id="p1", name="test", format="mp3", bitrate=320),
    )


def video_item(local_id):
    return QueueItem(
        local_id=local_id,
        item_service="crunchyroll",
        item_type="episode",
        item_id="G123/episode",
        item_url="https://www.crunchyroll.com/watch/G123/episode",
        parent_category="episode",
        item_status=ItemStatus.WAITING,
        download_profile=DownloadProfile(id="p1", name="test", format="mp4", bitrate=128),
    )


def run_worker_until_settled(worker, items):
    for item in items:
        pending.put_nowait(item)
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    settled = (
        ItemStatus.FAILED,
        ItemStatus.DOWNLOADED,
        ItemStatus.ALREADY_EXISTS,
        ItemStatus.UNAVAILABLE,
    )
    deadline = time.monotonic() + 5
    while thread.is_alive() and items[-1].item_status not in settled and time.monotonic() < deadline:
        thread.join(timeout=0.05)
    worker.is_running = False
    thread.join(timeout=5)


class FirstItemTests(unittest.TestCase):
    """The first item a worker takes runs before any earlier item has set its values."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ots-worker-errors-"))
        self.values = values = {"audio_download_path": str(self.root)}
        real_get = config.get
        self.worker = downloader.DownloadWorker()
        while not pending.empty():
            pending.get_nowait()
        with download_queue_lock:
            download_queue.clear()
        for patcher in (
            patch.object(config, "get", side_effect=lambda key, default=None: values[key] if key in values else real_get(key, default)),
            patch.object(downloader.time, "sleep"),
            patch.object(downloader, "get_account_token", return_value=object()),
            patch.object(downloader, "get_metadata_function", return_value=lambda *_: TRACK_METADATA),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run_until_settled(self, items):
        for item in items:
            pending.put_nowait(item)
        thread = threading.Thread(target=self.worker.run, daemon=True)
        thread.start()
        settled = (
            ItemStatus.FAILED,
            ItemStatus.DOWNLOADED,
            ItemStatus.ALREADY_EXISTS,
            ItemStatus.UNAVAILABLE,
        )
        deadline = time.monotonic() + 5
        while thread.is_alive() and items[-1].item_status not in settled and time.monotonic() < deadline:
            thread.join(timeout=0.05)
        self.worker.is_running = False
        thread.join(timeout=5)

    def test_worker_survives_a_path_formatter_error_on_its_first_item(self):
        broken = queue_item(1, "spotify")
        with patch.object(downloader, "format_item_path", side_effect=[KeyError("title"), "Pendulum - Showdown"]):
            (self.root / "Pendulum - Showdown.mp3").write_bytes(b"already downloaded")
            nxt = queue_item(2, "spotify")
            self._run_until_settled([broken, nxt])

        self.assertEqual(nxt.item_status, ItemStatus.ALREADY_EXISTS)

    def test_unexpected_error_marks_the_item_failed_with_a_reason(self):
        self.values["enable_retry_worker"] = False
        item = queue_item(1, "spotify")
        with (
            patch.object(downloader, "format_item_path", side_effect=KeyError("title")),
            patch.object(downloader, "progress_hook", wraps=downloader.progress_hook) as hook,
        ):
            self._run_until_settled([item])

        self.assertEqual(item.item_status, ItemStatus.FAILED)
        self.assertIn("title", item.error)
        hook.assert_any_call(item, 0, ItemStatus.FAILED)

    def test_worker_survives_a_cancel_before_metadata_on_its_first_item(self):
        cancelled = queue_item(1, "spotify")
        nxt = queue_item(2, "spotify")
        (self.root / "Pendulum - Showdown.mp3").write_bytes(b"already downloaded")

        def cancel_while_fetching_token(*_, **__):
            cancelled.item_status = ItemStatus.CANCELLED
            return object()

        with (
            patch.object(downloader, "get_account_token", side_effect=cancel_while_fetching_token),
            patch.object(downloader, "format_item_path", return_value="Pendulum - Showdown"),
        ):
            self._run_until_settled([cancelled, nxt])

        self.assertEqual(nxt.item_status, ItemStatus.ALREADY_EXISTS)

    def test_generic_link_downloads_on_a_fresh_worker(self):
        item = queue_item(1, "generic")
        with patch.object(downloader, "download_generic"):
            self._run_until_settled([item])

        self.assertEqual(item.item_status, ItemStatus.DOWNLOADED)

    def test_generic_audio_extraction_keeps_a_file_already_at_the_target(self):
        self.values["v2a_enable"] = True
        existing = self.root / "Some Video.webm"
        existing.write_bytes(b"already downloaded")
        item = queue_item(1, "generic")

        def ytdlp_names_the_existing_file(queued, *_):
            queued.file_path = str(existing)
            return "mp3", "192"

        with patch.object(downloader, "download_generic_v2a", side_effect=ytdlp_names_the_existing_file):
            self._run_until_settled([item])

        self.assertTrue(existing.exists())
        self.assertEqual(item.item_status, ItemStatus.DOWNLOADED)

    def test_spotify_refused_audio_key_marks_item_unavailable_without_retry(self):
        item = queue_item(1, "spotify")
        item.item_id = "0IVkP59yJ9GFF6B7IrvrxA"
        with download_queue_lock:
            download_queue[1] = item

        class _RefusedFeeder:
            def load(self, *args, **kwargs):
                raise RuntimeError("Failed fetching audio key! gid: 00, fileId: 00")

        class _RefusedSession:
            def get_user_attribute(self, _key):
                return "premium"

            def content_feeder(self):
                return _RefusedFeeder()

        with (
            patch.object(downloader, "get_account_token", return_value=_RefusedSession()),
            patch.object(downloader, "format_item_path", return_value="Pendulum - Showdown"),
            patch.object(downloader, "progress_hook", wraps=downloader.progress_hook) as hook,
        ):
            self._run_until_settled([item])

        self.assertEqual(item.item_status, ItemStatus.UNAVAILABLE)
        self.assertTrue(item.error.startswith("Spotify refused the audio key."), item.error)
        self.assertIn("will not retry it on its own", item.error)
        hook.assert_any_call(item, 0, ItemStatus.UNAVAILABLE)

        retry_worker = downloader.RetryWorker()

        def stop(_seconds):
            retry_worker.is_running = False

        with patch.object(downloader.time, "sleep", side_effect=stop):
            retry_worker.run()

        self.assertEqual(pending.get_items(), [])
        self.assertEqual(download_queue[1].item_status, ItemStatus.UNAVAILABLE)
        self.assertEqual(download_queue[1].retry_count, 0)


class VideoFinalizeTests(unittest.TestCase):
    """Video downloads finish on the real queue item, so its path is kept."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ots-worker-video-"))
        self.values = values = {
            "video_download_path": str(self.root),
            "show_file_format": "mp4",
            "movie_file_format": "mp4",
            "raw_media_download": False,
        }
        real_get = config.get
        self.worker = downloader.DownloadWorker()
        while not pending.empty():
            pending.get_nowait()
        with download_queue_lock:
            download_queue.clear()
        for patcher in (
            patch.object(config, "get", side_effect=lambda key, default=None: values[key] if key in values else real_get(key, default)),
            patch.object(downloader.time, "sleep"),
            patch.object(downloader, "get_account_token", return_value=object()),
            patch.object(downloader, "get_metadata_function", return_value=lambda *_: {"title": "Episode 1"}),
            patch.object(downloader, "format_item_path", return_value=os.path.join("Show", "Episode 1")),
            patch.object(downloader, "download_crunchyroll", return_value=[]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_episode_records_the_muxed_file_on_the_queue_item(self):
        expected = os.path.join(str(self.root), "Show", "Episode 1.mp4")

        def fake_convert(item, file_path, output_format, video_files, item_metadata):
            Path(file_path + "." + output_format).write_bytes(b"video")

        item = video_item(1)
        with patch.object(downloader, "convert_video_format", side_effect=fake_convert):
            run_worker_until_settled(self.worker, [item])

        self.assertEqual(item.item_status, ItemStatus.DOWNLOADED)
        self.assertEqual(item.file_path, expected)
        self.assertTrue(os.path.isfile(expected))

    def test_raw_video_records_the_file_on_the_queue_item(self):
        self.values["raw_media_download"] = True
        expected = os.path.join(str(self.root), "Show", "Episode 1.mp4")

        item = video_item(2)
        run_worker_until_settled(self.worker, [item])

        self.assertEqual(item.item_status, ItemStatus.DOWNLOADED)
        self.assertEqual(item.file_path, expected)


if __name__ == "__main__":
    unittest.main()
