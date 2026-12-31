import json
import os
import unittest
from unittest.mock import patch

from _support import TEST_ROOT
from fastapi.testclient import TestClient

from onthespot import main
from onthespot.basemodels import AppSettings
from onthespot.credentials import CREDENTIAL_KEYS, CredentialStore
from onthespot.otsconfig import API_REFUSED_KEYS, Config

SECRET_KEYS = (
    "spotify_webapi_override_client_secret",
    "playlist_automation_client_secret",
)


class PublicSnapshotSecretTests(unittest.TestCase):
    """as_dict() feeds GET /config/get, so no credential may come back in it."""

    def setUp(self):
        self.root = TEST_ROOT / f"secrets-{self.id().rsplit('.', 1)[-1]}"
        self.root.mkdir(parents=True, exist_ok=True)
        self._env = os.environ.get("ONTHESPOTDIR")
        os.environ["ONTHESPOTDIR"] = str(self.root)

    def tearDown(self):
        if self._env is None:
            os.environ.pop("ONTHESPOTDIR", None)
        else:
            os.environ["ONTHESPOTDIR"] = self._env

    def test_snapshot_blanks_both_secrets_but_get_still_reads_them(self):
        config = Config()
        for key in SECRET_KEYS:
            config.set(key, f"dummy-{key}")
        snapshot = config.as_dict()
        dumped = json.dumps(snapshot)
        for key in SECRET_KEYS:
            self.assertTrue(snapshot[f"{key}_configured"])
            self.assertNotIn(f"dummy-{key}", dumped)
            self.assertEqual(config.get(key), f"dummy-{key}")

    def test_every_credential_key_is_blanked(self):
        config = Config()
        for key in CREDENTIAL_KEYS - {"accounts"}:
            config.set(key, "dummy-value")
        snapshot = config.as_dict()
        for key in CREDENTIAL_KEYS - {"accounts"}:
            self.assertEqual(snapshot[key], "", key)

    def test_unset_secret_reports_not_configured(self):
        snapshot = Config().as_dict()
        for key in SECRET_KEYS:
            self.assertFalse(snapshot[f"{key}_configured"])

    def test_secret_can_be_replaced_and_survives_a_reload(self):
        config = Config()
        config.set("spotify_webapi_override_client_secret", "dummy-old")
        config.set("spotify_webapi_override_client_secret", "dummy-new")
        config.save()
        self.assertEqual(
            Config().get("spotify_webapi_override_client_secret"), "dummy-new"
        )

    def test_include_secrets_still_returns_real_values(self):
        config = Config()
        config.set("spotify_webapi_override_client_secret", "dummy-secret")
        self.assertEqual(
            config.as_dict(include_secrets=True)[
                "spotify_webapi_override_client_secret"
            ],
            "dummy-secret",
        )


class RefusedApiKeyTests(unittest.TestCase):
    """PATCH /config/set refuses these."""

    def test_refused_keys(self):
        self.assertEqual(
            set(API_REFUSED_KEYS), {"youtube_cookies_file"}
        )

    def test_refused_keys_are_real_settings_with_a_reason(self):
        for key, reason in API_REFUSED_KEYS.items():
            self.assertIn(key, AppSettings.model_fields)
            self.assertTrue(reason.strip())


class PatchIsAllOrNothingTests(unittest.TestCase):
    """PATCH /config/set changes nothing when it refuses any key in the body."""

    SECRET = "spotify_webapi_override_client_secret"

    def setUp(self):
        self.root = TEST_ROOT / f"patch-{self.id().rsplit('.', 1)[-1]}"
        self.root.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {"ONTHESPOTDIR": str(self.root)}):
            self.config = Config()
        patcher = patch.object(main, "config", self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(main.app, base_url="http://127.0.0.1:6767")
        self.config.set("theme", "light")

    def read(self):
        return self.client.get("/config/get").json()

    def test_a_refused_key_leaves_the_others_unchanged(self):
        before = self.read()
        for bad, status in (
            ({"ffmpeg_args": ["-y"]}, 400),
            ({"youtube_cookies_file": "x"}, 400),
            ({"file_hertz": "fast"}, 422),
            ({"no_such_setting": 1}, 422),
        ):
            with self.subTest(bad=bad):
                response = self.client.patch(
                    "/config/set", json={"theme": "dark", **bad}
                )
                self.assertEqual(response.status_code, status)
                self.assertEqual(self.read(), before)

    def test_a_secret_is_not_stored_when_a_later_secret_is_refused(self):
        body = {key: "dummy-new" for key in SECRET_KEYS}
        with patch.object(CredentialStore, "save") as save:
            response = self.client.patch("/config/set", json=body)
        self.assertEqual(response.status_code, 422)
        save.assert_not_called()
        snapshot = self.read()
        for key in SECRET_KEYS:
            self.assertFalse(snapshot[f"{key}_configured"], key)
            self.assertFalse(self.config.get(key), key)

    def test_a_good_body_sets_every_key(self):
        body = {self.SECRET: "dummy-new", "theme": "dark"}
        response = self.client.patch("/config/set", json=body)
        self.assertEqual((response.status_code, response.json()), (200, None))
        self.assertEqual(self.read()["theme"], "dark")
        self.assertEqual(self.config.get(self.SECRET), "dummy-new")

    def test_a_secret_the_store_cannot_hold_leaves_every_key_unchanged(self):
        with self.assertRaises(UnicodeEncodeError):
            self.config.set_many({"theme": "dark", self.SECRET: "\ud800"})
        self.assertEqual(self.config.get("theme"), "light")
        self.assertFalse(self.config.get(self.SECRET))

    def test_set_many_writes_the_credential_store_once(self):
        with patch.object(CredentialStore, "save") as save:
            self.config.set_many({key: "dummy-new" for key in SECRET_KEYS})
            save.assert_called_once()
            self.config.set("theme", "dark")
            save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
