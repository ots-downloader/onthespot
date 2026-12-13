import os
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401

# main.py sets this before it imports librespot; set it here for a direct import.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from fastapi.testclient import TestClient

from onthespot import parse_item
from onthespot.constants import ROUTABLE_ITEM_TYPES
from onthespot.main import app
from onthespot.parse_item import parse_url
from onthespot.parsingworker import ParsingWorker
from onthespot.resources.exceptions import UnsupportedItemError
from onthespot.resources.regexes import APPLE_MUSIC_URL_REGEX
from onthespot.runtimedata import parsing

SOUNDCLOUD_URL = "https://soundcloud.com/discover/sets/x"
# The real SoundCloud matcher needs an API token, so tests patch its result.
UNROUTABLE = ("soundcloud", "system-playlist", "1")
LINK_NOT_RECOGNISED = (
    "Link not recognised. Paste a full link, starting with https://, "
    "from a service you have an account for."
)


class AppleMusicUrlTests(unittest.TestCase):
    def setUp(self):
        parsing.replace_items([])
        self.addCleanup(parsing.replace_items, [])

    def assert_queued(self, url, item_type, item_id):
        self.assertTrue(parse_url(url))
        self.assertEqual(
            parsing.get_items(),
            [
                {
                    "item_url": url,
                    "item_service": "apple_music",
                    "item_type": item_type,
                    "item_id": item_id,
                }
            ],
        )

    def test_song_link_is_queued_as_a_track(self):
        self.assert_queued(
            "https://music.apple.com/us/song/some-name/1234567890",
            "track",
            "1234567890",
        )

    def test_album_link_with_track_id_is_queued_as_a_track(self):
        self.assert_queued(
            "https://music.apple.com/us/album/some-album/111?i=222", "track", "222"
        )

    def test_album_link_is_queued_as_an_album(self):
        self.assert_queued(
            "https://music.apple.com/us/album/some-album/111", "album", "111"
        )

    def test_language_parameter_is_ignored(self):
        self.assert_queued(
            "https://music.apple.com/us/album/some-album/1234567890?l=en-US",
            "album",
            "1234567890",
        )

    def test_link_without_storefront(self):
        self.assert_queued(
            "https://music.apple.com/album/some-album/1234567890", "album", "1234567890"
        )

    def test_geo_host(self):
        self.assert_queued(
            "https://geo.music.apple.com/us/album/some-album/1234567890",
            "album",
            "1234567890",
        )

    def test_track_id_in_any_parameter_position(self):
        for url in (
            "https://music.apple.com/us/album/some-album/111?l=en-US&i=222",
            "https://music.apple.com/us/album/some-album/111?i=222&uo=4#top",
        ):
            with self.subTest(url=url):
                parsing.replace_items([])
                self.assert_queued(url, "track", "222")

    def test_link_without_slug(self):
        self.assert_queued("https://music.apple.com/us/album/111", "album", "111")

    def test_percent_encoded_playlist_link(self):
        self.assert_queued(
            "https://music.apple.com/us/playlist/%E2%80%9Cmix%E2%80%9D/"
            "pl.a3f7a612412545759582b0c9ac082a0d",
            "playlist",
            "pl.a3f7a612412545759582b0c9ac082a0d",
        )

    def test_other_parameter_ending_in_i_is_not_a_track_id(self):
        self.assert_queued(
            "https://music.apple.com/us/album/some-album/111?ui=5", "album", "111"
        )

    def test_first_track_id_wins(self):
        self.assert_queued(
            "https://music.apple.com/us/album/some-album/111?i=1&i=2", "track", "1"
        )

    def test_album_link_with_other_parameter_only(self):
        self.assert_queued(
            "https://music.apple.com/us/album/some-album/111?uo=4", "album", "111"
        )

    def test_korean_slug(self):
        for url in (
            "https://music.apple.com/kr/album/%EB%B0%A4%ED%8E%B8%EC%A7%80/1234567890",
            "https://music.apple.com/kr/album/밤편지/1234567890",
        ):
            with self.subTest(url=url):
                parsing.replace_items([])
                self.assert_queued(url, "album", "1234567890")

    def test_unsupported_pages_are_not_queued(self):
        for url in (
            "https://music.apple.com/us/artist/name/123/see-all?section=top-songs",
            "https://music.apple.com/library/playlist/p.AbC123",
            "https://music.apple.com/us/music-video/name/123",
        ):
            with self.subTest(url=url):
                self.assertIsNone(APPLE_MUSIC_URL_REGEX.search(url))
                self.assertFalse(parse_url(url))
                self.assertEqual(parsing.get_items(), [])


class TidalUrlTests(unittest.TestCase):
    def setUp(self):
        parsing.replace_items([])
        self.addCleanup(parsing.replace_items, [])

    def assert_queued(self, url, item_type, item_id):
        parsing.replace_items([])
        self.assertTrue(parse_url(url))
        self.assertEqual(
            parsing.get_items(),
            [
                {
                    "item_url": url,
                    "item_service": "tidal",
                    "item_type": item_type,
                    "item_id": item_id,
                }
            ],
        )

    def test_link_with_title_gives_the_number_id(self):
        for url, item_type in (
            ("https://tidal.com/album/voodoo-epopeye/126775022", "album"),
            ("https://tidal.com/track/voodoo-epopeye/126775022", "track"),
            ("https://tidal.com/browse/album/voodoo-epopeye/126775022", "album"),
            ("https://tidal.com/album/1989/126775022", "album"),
        ):
            with self.subTest(url=url):
                self.assert_queued(url, item_type, "126775022")

    def test_link_without_title(self):
        for url in (
            "https://tidal.com/album/126775022",
            "https://tidal.com/browse/album/126775022",
            "https://listen.tidal.com/album/126775022",
            "https://www.tidal.com/album/126775022",
        ):
            with self.subTest(url=url):
                self.assert_queued(url, "album", "126775022")

    def test_share_link_gives_the_number_id(self):
        for url, item_type in (
            ("https://tidal.com/track/12345/u", "track"),
            ("https://tidal.com/browse/track/12345/u", "track"),
            ("https://tidal.com/album/12345?u", "album"),
            ("https://tidal.com/album/some-title/12345?u", "album"),
            ("https://tidal.com/album/some-title/12345/u", "album"),
        ):
            with self.subTest(url=url):
                self.assert_queued(url, item_type, "12345")

    def test_playlist_link_gives_the_uuid(self):
        for url in (
            "https://tidal.com/playlist/4261748a-4287-4758-aaab-6d5be3e99e52",
            "https://tidal.com/browse/playlist/4261748a-4287-4758-aaab-6d5be3e99e52",
            "https://listen.tidal.com/playlist/4261748a-4287-4758-aaab-6d5be3e99e52/u",
        ):
            with self.subTest(url=url):
                self.assert_queued(url, "playlist", "4261748a-4287-4758-aaab-6d5be3e99e52")

    def test_mix_link_gives_the_mix_id(self):
        for url in (
            "https://tidal.com/mix/001603cb31f2ae2ec39c3b8a2df7a4",
            "https://tidal.com/browse/mix/001603cb31f2ae2ec39c3b8a2df7a4",
            "https://listen.tidal.com/mix/001603cb31f2ae2ec39c3b8a2df7a4?u",
        ):
            with self.subTest(url=url):
                self.assert_queued(url, "mix", "001603cb31f2ae2ec39c3b8a2df7a4")

    def test_artist_link(self):
        self.assert_queued("https://tidal.com/browse/artist/3528326", "artist", "3528326")
        self.assert_queued("https://tidal.com/artist/some-name/3528326", "artist", "3528326")


class UnroutableItemTests(unittest.TestCase):
    def setUp(self):
        parsing.replace_items([])
        self.addCleanup(parsing.replace_items, [])

    def test_parse_url_refuses_a_type_the_worker_cannot_route(self):
        with (
            patch.object(parse_item._url_matcher, "match", return_value=UNROUTABLE),
            self.assertRaises(UnsupportedItemError),
        ):
            parse_url(SOUNDCLOUD_URL)
        self.assertEqual(parsing.get_items(), [])

    def test_dispatch_raises_for_an_unknown_type(self):
        worker = ParsingWorker()  # builds the thread but does not start it
        with self.assertRaises(UnsupportedItemError):
            worker._dispatch("soundcloud", "bogus", "1", SOUNDCLOUD_URL, None)

    def test_query_url_returns_400_with_reason(self):
        # No context manager: these route tests need no background workers.
        client = TestClient(app)
        with (
            patch("onthespot.parse_item.account_pool", [{"service": "soundcloud"}]),
            patch.object(parse_item._url_matcher, "match", return_value=UNROUTABLE),
        ):
            response = client.post("/query/url", params={"q": SOUNDCLOUD_URL})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["detail"],
            "Soundcloud system-playlist links are not supported.",
        )
        self.assertEqual(parsing.get_items(), [])

    def test_query_url_returns_400_when_no_service_handles_the_link(self):
        client = TestClient(app)
        accounts = [{"service": "soundcloud"}]
        with (
            patch("onthespot.parse_item.account_pool", accounts),
            patch("onthespot.main.account_pool", accounts),
        ):
            response = client.post("/query/url", params={"q": "https://example.com/not-music"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["detail"],
            LINK_NOT_RECOGNISED,
        )
        self.assertEqual(parsing.get_items(), [])

    def test_query_url_returns_400_for_text_that_is_not_a_link(self):
        client = TestClient(app)
        accounts = [{"service": "soundcloud"}]
        with (
            patch("onthespot.parse_item.account_pool", accounts),
            patch("onthespot.main.account_pool", accounts),
        ):
            response = client.post("/query/url", params={"q": "not a link"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], LINK_NOT_RECOGNISED)
        self.assertEqual(parsing.get_items(), [])

    def test_query_url_returns_400_when_no_account_is_logged_in(self):
        client = TestClient(app)
        with (
            patch("onthespot.parse_item.account_pool", []),
            patch("onthespot.main.account_pool", []),
        ):
            response = client.post("/query/url", params={"q": SOUNDCLOUD_URL})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "No accounts are logged in. Add or enable an account first.")
        self.assertEqual(parsing.get_items(), [])

    def test_query_url_queues_a_handled_link(self):
        client = TestClient(app)
        with (
            patch("onthespot.parse_item.account_pool", [{"service": "apple_music"}]),
            patch.object(parse_item._url_matcher, "match", return_value=("apple_music", "album", "111")),
        ):
            response = client.post("/query/url", params={"q": "https://music.apple.com/us/album/x/111"})

        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json(), True)
        self.assertEqual(len(parsing.get_items()), 1)

    def test_dispatch_routes_every_routable_type(self):
        handlers = [name for name in vars(ParsingWorker) if name.startswith("_expand_")]
        worker = ParsingWorker()
        with ExitStack() as stack:
            for name in [*handlers, "_enqueue_single_item"]:
                stack.enter_context(patch.object(worker, name))
            for item_type in ROUTABLE_ITEM_TYPES:
                with self.subTest(item_type=item_type):
                    worker._dispatch("soundcloud", item_type, "1", SOUNDCLOUD_URL, None)


if __name__ == "__main__":
    unittest.main()
