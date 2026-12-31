import unittest
from unittest.mock import MagicMock, patch

from _support import TEST_ROOT  # noqa: F401

from fastapi.testclient import TestClient  # noqa: E402
from onthespot import updater  # noqa: E402
from onthespot.basemodels import DownloadProfile, ItemStatus, QueueItem  # noqa: E402
from onthespot.main import app, search_service_catalogs  # noqa: E402
from onthespot.otsconfig import config
from onthespot.playlist_automation import (  # noqa: E402
    PlaylistAutomationError,
    normalize_playlist_redirect_uri,
)
from onthespot.runtimedata import download_queue, get_logger, pending


class ApiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Deliberately avoid the context-manager form: these route tests do not
        # need background download, scheduler, or Spotify discovery workers.
        cls.client = TestClient(app)

    def test_openapi_identifies_onthespot(self):
        response = self.client.get("/openapi.json")
        self.assertEqual(response.status_code, 200)
        document = response.json()
        self.assertEqual(document["info"]["title"], "OnTheSpot API")
        self.assertEqual(document["info"]["version"], config.get("version"))
        for path in (
            "/config/get",
            "/updates/check",
            "/accounts/get",
            "/profiles",
            "/queue/downloads",
            "/search",
            "/api/sse/{user_id}",
        ):
            with self.subTest(path=path):
                self.assertIn(path, document["paths"])

    def test_core_read_endpoints_respond(self):
        for route in (
            "/updates/check",
            "/profiles",
            "/queue/downloads",
            "/queue/downloads/state",
            "/accounts/health",
            "/system/diagnostics",
        ):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(route).status_code, 200)

    def test_update_check_asks_github_only_when_forced(self):
        release = MagicMock(status_code=200)
        release.json.return_value = {"tag_name": "v2.0.5", "name": "v2.0.5"}
        with (
            patch.object(updater, "_status", None),
            patch.object(updater, "_last_attempt", None),
            patch.object(updater, "_notified_versions", set()),
            patch("onthespot.updater._current_version", return_value="v2.0.4"),
            patch("onthespot.updater.notification_hook"),
            patch("onthespot.updater.requests.get", return_value=release) as get,
        ):
            plain = self.client.get("/updates/check")
            self.assertEqual(plain.status_code, 200)
            self.assertIsNone(plain.json()["checked_at"])
            get.assert_not_called()

            forced = self.client.get("/updates/check?force=true")
            self.assertEqual(forced.status_code, 200)
            self.assertTrue(forced.json()["update_available"])
            get.assert_called_once()

            self.assertEqual(self.client.get("/updates/check").json(), forced.json())
            get.assert_called_once()

    def test_config_response_is_flat_and_does_not_expose_secrets(self):
        with patch("onthespot.main.config.get") as config_get:
            config_get.return_value = None
            response = self.client.get("/config/get")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("version", payload)
        self.assertNotIn("_Config__config", payload)
        self.assertNotIn("_Config__template_data", payload)
        self.assertEqual(payload["spotify_webapi_override_client_secret"], "")

    def test_pending_and_parsing_endpoints_do_not_leak_queue_internals(self):
        for route in ("/queue/pending", "/queue/parsing"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                self.assertEqual(set(payload), {"items", "count"})
                self.assertIsInstance(payload["items"], list)
                self.assertEqual(payload["count"], len(payload["items"]))
                self.assertNotIn("_queue", payload)

    def test_clear_pending_empties_the_staged_list(self):
        self.addCleanup(pending.replace_items, [])
        pending.replace_items(["a", "b"])

        response = self.client.post("/queue/pending/clear")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/queue/pending").json()["count"], 0)

    def _write_log(self, text):
        log_path = config.get("_log_file")
        self.addCleanup(lambda: open(log_path, "w", encoding="utf-8").close())
        with open(log_path, "w", encoding="utf-8") as log_file:
            log_file.write(text)

    def test_logs_keep_a_multi_line_record_as_one_entry(self):
        self._write_log(
            "[2026-12-14 10:00:00,000 :: test :: test.py -> 1:test() :: INFO] -> first\n"
            "[2026-12-14 10:00:01,000 :: test :: test.py -> 2:test() :: DEBUG] -> boom\n"
            "Traceback (most recent call last):\n"
            '  File "test.py", line 2, in test\n'
            "ValueError: boom\n"
            "[2026-12-14 10:00:02,000 :: test :: test.py -> 3:test() :: INFO] -> last\n"
        )

        entries = self.client.get("/logs").json()

        self.assertEqual([entry["level"] for entry in entries], ["INFO", "DEBUG", "INFO"])
        self.assertEqual(entries[1]["timestamp"], "2026-12-14 10:00:01")
        self.assertIn("boom", entries[1]["message"])
        self.assertIn("Traceback (most recent call last):", entries[1]["message"])
        self.assertIn("ValueError: boom", entries[1]["message"])

    def test_logs_limit_counts_entries_not_lines(self):
        record = (
            "[2026-12-14 10:00:00,000 :: test :: test.py -> 1:test() :: WARNING] -> failed\n"
            + "Traceback line\n" * 5
        )
        self._write_log(record * 120)

        entries = self.client.get("/logs").json()

        self.assertEqual(len(entries), 100)
        self.assertTrue(all(entry["level"] == "WARNING" for entry in entries))
    
    def _staged_item(self, local_id):
        return QueueItem(
            local_id=local_id,
            item_service="deezer",
            item_type="track",
            item_id=f"track-{local_id}",
            item_url=f"https://www.deezer.com/track/{local_id}",
            parent_category="album",
            item_status=ItemStatus.WAITING,
            download_profile=DownloadProfile(id="p1", name="test", format="mp3", bitrate=128),
        )

    def _queue_download(self, local_id, status):
        self.addCleanup(download_queue.clear)
        self.addCleanup(pending.replace_items, [])
        item = self._staged_item(local_id)
        item.item_status = status
        download_queue[local_id] = item

    def test_clear_downloads_is_a_post_with_a_status_filter(self):
        self._queue_download(1, ItemStatus.DOWNLOADED)
        self._queue_download(2, ItemStatus.FAILED)

        response = self.client.post("/queue/downloads/clear?status=Failed")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), 1)
        self.assertEqual(list(download_queue), [1])

    def test_retry_failed_is_a_post(self):
        self._queue_download(1, ItemStatus.FAILED)

        response = self.client.post("/queue/downloads/retryfailed")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"success": True, "count": 1})
        self.assertEqual([item.local_id for item in pending.get_items()], [1])

    def test_get_does_not_clear_or_retry_downloads(self):
        """GET answers 405, or 404 when a built UI is mounted at "/" and takes the path."""
        self._queue_download(1, ItemStatus.FAILED)
        api_only = [route for route in app.router.routes if getattr(route, "name", "") != "web-ui"]
        for path in ("/queue/downloads/clear?status=all", "/queue/downloads/retryfailed"):
            with self.subTest(path=path):
                self.assertIn(self.client.get(path).status_code, (404, 405))
                with patch.object(app.router, "routes", api_only):
                    self.assertEqual(self.client.get(path).status_code, 405)
                self.assertEqual(list(download_queue), [1])
                self.assertEqual(pending.get_items(), [])

    def test_cancel_removes_a_staged_item(self):
        self.addCleanup(pending.replace_items, [])
        pending.replace_items([self._staged_item(4), self._staged_item(5)])

        response = self.client.post("/queue/pending/action", params={"lid": "4", "action": "cancel"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item.local_id for item in pending.get_items()], [5])

    def test_cancel_of_an_unknown_staged_id_is_not_found(self):
        self.addCleanup(pending.replace_items, [])
        pending.replace_items([self._staged_item(4)])

        response = self.client.post("/queue/pending/action", params={"lid": "99999", "action": "cancel"})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(pending.get_items()), 1)

    def test_cancel_with_a_non_numeric_id_is_a_validation_error(self):
        response = self.client.post("/queue/pending/action", params={"lid": "abc", "action": "cancel"})

        self.assertEqual(response.status_code, 422)

    def test_cancel_of_an_item_the_worker_already_took_is_not_found(self):
        # The download worker can pop the item between the scan and the remove.
        self.addCleanup(pending.replace_items, [])
        item = self._staged_item(4)
        pending.replace_items([item])

        def worker_takes_it(target):
            pending.replace_items([])
            raise ValueError("deque.remove(x): x not in deque")

        with patch.object(pending, "remove", side_effect=worker_takes_it):
            response = self.client.post("/queue/pending/action", params={"lid": "4", "action": "cancel"})

        self.assertEqual(response.status_code, 404)

    def test_clear_logs_empties_the_log_file(self):
        log_path = config.get("_log_file")
        with open(log_path, "a", encoding="utf-8") as log_file:
            log_file.write("[2026-12-14 10:00:00,000 :: test :: test.py -> 1:test() :: INFO] -> clear me\n")

        response = self.client.post("/logs/clear")
        get_logger("test").error("written after clear")

        self.assertEqual(response.status_code, 200)
        with open(log_path, encoding="utf-8") as log_file:
            contents = log_file.read()
        self.assertNotIn("clear me", contents)
        self.assertTrue(contents.startswith("["), contents[:80])
        self.assertIn("written after clear", contents)

    def _staged_item(self, local_id):
        return QueueItem(
            local_id=local_id,
            item_service="deezer",
            item_type="track",
            item_id=f"track-{local_id}",
            item_url=f"https://www.deezer.com/track/{local_id}",
            parent_category="album",
            item_status=ItemStatus.WAITING,
            download_profile=DownloadProfile(id="p1", name="test", format="mp3", bitrate=128),
        )

    def test_remove_pending_takes_several_staged_items_in_one_request(self):
        self.addCleanup(pending.replace_items, [])
        pending.replace_items([self._staged_item(i) for i in (4, 5, 6, 7)])

        response = self.client.post("/queue/pending/remove", json={"local_ids": [4, 6, 99]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"removed": 2})
        self.assertEqual([item.local_id for item in pending.get_items()], [5, 7])

    def test_remove_pending_with_no_matching_ids_removes_nothing(self):
        self.addCleanup(pending.replace_items, [])
        pending.replace_items([self._staged_item(4)])

        response = self.client.post("/queue/pending/remove", json={"local_ids": [99]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"removed": 0})
        self.assertEqual(len(pending.get_items()), 1)

    def test_cross_service_search_returns_results_without_enqueueing(self):
        provider_result = {
            "item_id": "track-1",
            "item_name": "Example Track",
            "item_by": "Example Artist",
            "item_type": "track",
            "item_service": "bandcamp",
            "item_url": "https://example.test/track-1",
            "item_thumbnail_url": "https://example.test/cover.jpg",
        }
        with (
            patch("onthespot.main.account_pool", [{"service": "bandcamp"}]),
            patch.dict(
                "onthespot.main.SERVICE_SEARCH_FUNCTIONS",
                {"bandcamp": lambda _token, _query, _types: [provider_result]},
                clear=True,
            ),
        ):
            results = search_service_catalogs("Example", {"tracks": True})

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], "bandcamp:track:track-1")
        self.assertEqual(results[0]["name"], "Example Track")
        self.assertEqual(results[0]["item_url"], "https://example.test/track-1")

    def test_cross_service_search_honours_selected_services(self):
        def provider(service):
            return lambda _token, _query, _types: [
                {
                    "item_id": f"{service}-track",
                    "item_name": f"{service} Track",
                    "item_by": "Artist",
                    "item_type": "track",
                    "item_service": service,
                    "item_url": f"https://example.test/{service}-track",
                }
            ]

        with (
            patch(
                "onthespot.main.account_pool",
                [{"service": "bandcamp"}, {"service": "youtube_music"}],
            ),
            patch.dict(
                "onthespot.main.SERVICE_SEARCH_FUNCTIONS",
                {
                    "bandcamp": provider("bandcamp"),
                    "youtube_music": provider("youtube_music"),
                },
                clear=True,
            ),
        ):
            results = search_service_catalogs(
                "Example",
                {"tracks": True, "services": ["youtube_music"]},
            )

        self.assertEqual([item["item_service"] for item in results], ["youtube_music"])

    def test_cross_service_search_interleaves_provider_results(self):
        def provider(service, count):
            return lambda _token, _query, _types: [
                {
                    "item_id": f"{service}-track-{index}",
                    "item_name": f"{service} Track {index}",
                    "item_by": "Artist",
                    "item_type": "track",
                    "item_service": service,
                    "item_url": f"https://example.test/{service}-track-{index}",
                }
                for index in range(count)
            ]

        with (
            patch(
                "onthespot.main.account_pool",
                [{"service": "soundcloud"}, {"service": "spotify"}],
            ),
            patch(
                "onthespot.main.get_account_token",
                side_effect=lambda service: f"{service}-token",
            ),
            patch.dict(
                "onthespot.main.SERVICE_SEARCH_FUNCTIONS",
                {
                    "soundcloud": provider("soundcloud", 3),
                    "spotify": provider("spotify", 2),
                },
                clear=True,
            ),
        ):
            results = search_service_catalogs(
                "Example",
                {"tracks": True, "services": ["soundcloud", "spotify"]},
            )

        self.assertEqual(
            [item["item_service"] for item in results],
            ["soundcloud", "spotify", "soundcloud", "spotify", "soundcloud"],
        )

    def test_cross_service_search_with_no_selected_services_returns_nothing(self):
        with patch("onthespot.main.account_pool", [{"service": "bandcamp"}]):
            results = search_service_catalogs(
                "Example",
                {"tracks": True, "services": []},
            )

        self.assertEqual(results, [])

    def test_cross_service_search_only_sends_supported_types_to_each_provider(self):
        received_types = {}

        def provider(service):
            def search_provider(_token, _query, content_types):
                received_types[service] = content_types
                return []

            return search_provider

        with (
            patch(
                "onthespot.main.account_pool",
                [{"service": "spotify"}, {"service": "crunchyroll"}],
            ),
            patch(
                "onthespot.main.get_account_token",
                side_effect=lambda service: f"{service}-token",
            ),
            patch.dict(
                "onthespot.main.SERVICE_SEARCH_FUNCTIONS",
                {
                    "spotify": provider("spotify"),
                    "crunchyroll": provider("crunchyroll"),
                },
                clear=True,
            ),
        ):
            search_service_catalogs(
                "Example",
                {
                    "tracks": True,
                    "albums": True,
                    "playlists": True,
                    "artists": True,
                    "podcasts": True,
                    "movies": True,
                },
            )

        self.assertEqual(
            set(received_types["spotify"]),
            {"track", "album", "playlist", "artist", "show", "episode"},
        )
        self.assertNotIn("movie", received_types["spotify"])
        self.assertEqual(
            set(received_types["crunchyroll"]),
            {"movie", "show", "episode"},
        )

    def test_playlist_redirect_normalizes_localhost_to_loopback(self):
        self.assertEqual(
            normalize_playlist_redirect_uri(
                "http://localhost:4321/playlist-automation/callback"
            ),
            "http://127.0.0.1:4321/playlist-automation/callback",
        )

    def test_playlist_redirect_rejects_insecure_lan_address(self):
        with self.assertRaises(PlaylistAutomationError):
            normalize_playlist_redirect_uri(
                "http://192.168.1.3:6767/playlist-automation/callback"
            )

    def test_cors_allows_local_vite_but_not_arbitrary_origins(self):
        headers = {
            "Access-Control-Request-Method": "GET",
            "Origin": "http://localhost:3000",
        }
        allowed = self.client.options("/profiles", headers=headers)
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(
            allowed.headers.get("access-control-allow-origin"),
            "http://localhost:3000",
        )

        headers["Origin"] = "https://untrusted.example"
        blocked = self.client.options("/profiles", headers=headers)
        self.assertNotIn("access-control-allow-origin", blocked.headers)


if __name__ == "__main__":
    unittest.main()
