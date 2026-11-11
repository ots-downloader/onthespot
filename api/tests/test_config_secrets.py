import json
import os
import unittest

from _support import TEST_ROOT

from onthespot.basemodels import AppSettings
from onthespot.credentials import CREDENTIAL_KEYS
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
    """PATCH /config/set refuses these; the route itself is not tested here."""

    def test_refused_keys(self):
        self.assertEqual(
            set(API_REFUSED_KEYS), {"youtube_cookies_file"}
        )

    def test_refused_keys_are_real_settings_with_a_reason(self):
        for key, reason in API_REFUSED_KEYS.items():
            self.assertIn(key, AppSettings.model_fields)
            self.assertTrue(reason.strip())


if __name__ == "__main__":
    unittest.main()
