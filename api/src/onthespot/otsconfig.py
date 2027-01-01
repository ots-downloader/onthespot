import copy
import errno
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import uuid

from pydantic import TypeAdapter, ValidationError
from pydantic_core import PydanticUndefined

from .basemodels import AppSettings
from .credentials import CREDENTIAL_KEYS, CredentialStore
from .setting_checks import SETTING_CHECKS


_write_lock = threading.Lock()


def _write_json_file(path, data):
    """Write data to path as JSON, leaving the old file whole if the write fails.

    The text is built and encoded before any file is opened, so a value that
    cannot be stored raises ValueError or TypeError with the old file untouched.
    The bytes go to a temporary file beside the real file, which then takes its
    place, on POSIX with the same permissions.  A link is followed, so the file it points
    to is the one replaced.  A failed write to the temporary file raises OSError
    and leaves the old file as it was.  Only when the temporary file cannot be
    made or cannot take the file's place, as with a file that Docker mounts on
    its own, are the bytes written over the file.  A file marked read-only is
    never written: that raises PermissionError.  One write runs at a time, and
    each builds its text only when its turn comes, so the last write is the newest.
    """
    path = os.path.realpath(path)
    temp_path = f"{path}.tmp"
    with _write_lock:
        payload = json.dumps(data, indent=4, ensure_ascii=False).encode("utf-8")
        if os.path.exists(path) and not os.access(path, os.W_OK):
            raise PermissionError(errno.EACCES, "The settings file is read-only", path)
        try:
            temp_file = open(temp_path, "wb")
        except OSError:
            _write_in_place(path, payload)
            return
        try:
            with temp_file:
                temp_file.write(payload)
                temp_file.flush()
                _sync_if_supported(temp_file)
        except OSError:
            _remove_quietly(temp_path)
            raise
        try:
            if os.name == "posix" and os.path.exists(path):
                shutil.copymode(path, temp_path)
            os.replace(temp_path, path)
        except OSError:
            _remove_quietly(temp_path)
            _write_in_place(path, payload)


def _sync_if_supported(file):
    """Flush file to the disk, passing over a file system that has no such call."""
    try:
        os.fsync(file.fileno())
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP, errno.ENOSYS):
            raise


def _write_in_place(path, payload):
    with open(path, "wb") as cf:
        cf.write(payload)


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


logger = logging.getLogger(__name__)

# PATCH /config/set refuses these keys; they stay settable in otsconfig.json.
API_REFUSED_KEYS = {
    # yt-dlp writes its cookie jar to this path, so only the validated
    # /accounts/youtube-auth routes may set it.
    "youtube_cookies_file": "Use the YouTube sign-in under Accounts to set the cookies file.",
}


def _expanded_path(value: str) -> str:
    """Return an absolute path after expanding user and environment markers."""
    return os.path.abspath(os.path.expandvars(os.path.expanduser(value)))


def config_dir():
    """
    Returns the configuration directory path based on environment variables and operating system.

    :return: The configuration directory path as a string.
    """
    override = os.environ.get("ONTHESPOTDIR", "").strip()
    if override:
        return _expanded_path(override)
    if os.name == "nt" and os.environ.get("APPDATA"):
        base_dir = os.environ["APPDATA"]
    elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base_dir = os.environ["LOCALAPPDATA"]
    elif os.environ.get("XDG_CONFIG_HOME"):
        base_dir = os.environ["XDG_CONFIG_HOME"]
    else:
        base_dir = os.path.join(os.path.expanduser("~"), ".config")
    return _expanded_path(os.path.join(base_dir, "onthespot"))


def cache_dir():
    """
    Returns the cache directory path based on environment variables and operating system.

    :return: The cache directory path as a string.
    """
    override = os.environ.get("ONTHESPOTCACHEDIR", "").strip()
    if override:
        return _expanded_path(override)
    # Cache-backed state includes Spotify sessions, statistics, playlist
    # automation state, and uploaded YouTube cookies. Keep it beside the main
    # configuration so Docker/Unraid's config volume persists it.
    return os.path.join(config_dir(), "cache")


# The checkout root: api/src/onthespot/ is three folders below it.
_REPOSITORY_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

_BUILD_VERSION_FILE = os.path.join(os.path.dirname(__file__), "_build_version")


def _build_version() -> str | None:
    """Return the version a Docker build wrote beside this module, or None."""
    try:
        with open(_BUILD_VERSION_FILE, "r", encoding="utf-8") as f:
            return f.read().strip() or None
    except (OSError, UnicodeDecodeError):
        return None


def _source_version() -> str | None:
    """Name a source checkout's version the way CI names an :edge image.

    Returns git describe output such as v2.0.5-4-g14eda2c, or dev-<sha> for a
    clone with no version tags. Returns None with no git or no checkout.
    """
    # Look only at this checkout's own .git, so git never describes a parent
    # repository, and a zip download never starts git.
    if not os.path.exists(os.path.join(_REPOSITORY_ROOT, ".git")):
        return None

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", _REPOSITORY_ROOT, *args], capture_output=True, text=True, timeout=5, check=True
        ).stdout.strip()

    try:
        try:
            return git("describe", "--tags", "--match", "v[0-9]*", "--abbrev=7")
        except subprocess.CalledProcessError:
            return f"dev-{git('rev-parse', '--short=7', 'HEAD')}"
    except (OSError, subprocess.SubprocessError):
        return None


class Config:
    def __init__(self):
        """
        Initializes a new Config instance, setting up configuration paths,
        loading default and user configurations, and initializing session UUID.
        Also sets up download directories and determines the FFMPEG binary path.

        This method will:
        - Load template data from the external default configuration file.
        - Initialize session UUID.
        - Define file extension for cross-platform compatibility.
        - Load or create a user configuration file.
        - Create necessary download directories.
        - Determine the FFMPEG binary path.

        If any step fails, appropriate fallback mechanisms are used to ensure that the application can still run.
        """
        config_root = config_dir()

        self.__cfg_path = os.path.join(config_root, "otsconfig.json")
        self.__default_cfg_path = os.path.join(os.path.dirname(__file__), "otsconfig_default.json")
        self.__model_fields = AppSettings.model_fields
        self.session_uuid = str(uuid.uuid4())
        # Warnings from loading the saved config. Config loads before runtimedata adds the log handlers,
        # so these are printed now and runtimedata logs them once its handlers exist.
        self.load_warnings: list[str] = []
        self.__loading = True

        # Load default config
        try:
            with open(self.__default_cfg_path, "r", encoding="utf-8") as df:
                self.__template_data = json.load(df)
        except (json.JSONDecodeError, FileNotFoundError):
            print(f"Failed to load default config file: {self.__default_cfg_path}, using empty template")
            self.__template_data = {}

        # CI sets ONTHESPOT_VERSION to the release tag, or git describe output
        # for edge images. A local Docker build writes git describe output to
        # _build_version, and a source run asks git. With none, the template's
        # "dev" stays. Setting it on the template covers start-up, a fresh
        # config and a settings reset.
        version = os.environ.get("ONTHESPOT_VERSION", "").strip() or _build_version() or _source_version()
        if version:
            self.__template_data["version"] = version

        # Load or create user config
        if os.path.isfile(self.__cfg_path):
            try:
                with open(self.__cfg_path, "r", encoding="utf-8") as cf:
                    self.__config = json.load(cf)
            except (json.JSONDecodeError, FileNotFoundError):
                print(f"Failed to load user config file: {self.__cfg_path}, using default template")
                self.__config = self.__template_data.copy()
        else:
            try:
                os.makedirs(os.path.dirname(self.__cfg_path), exist_ok=True)
                with open(self.__cfg_path, "w", encoding="utf-8") as cf:
                    json.dump(self.__template_data, cf, indent=4, ensure_ascii=False)
                self.__config = self.__template_data.copy()
            except (FileNotFoundError, PermissionError) as e:
                print(f"Failed to create config dir: {e}, attempting fallback path.")
                fallback_path = os.path.abspath(os.path.join(os.path.expanduser("~"), ".config", "otsconfig.json"))
                self.__cfg_path = fallback_path
                os.makedirs(os.path.dirname(self.__cfg_path), exist_ok=True)
                with open(self.__cfg_path, "w", encoding="utf-8") as cf:
                    json.dump(self.__template_data, cf, indent=4, ensure_ascii=False)
                self.__config = self.__template_data

        # Credentials live in their own encrypted file beside whichever config
        # path was actually used, including the fallback one. See #368.
        self.__credentials = CredentialStore(os.path.dirname(self.__cfg_path))
        self.__credential_values = self.__credentials.load()
        self.__adopt_plaintext_credentials()

        # Config validation
        validated_config = {}

        for key, value in list(self.__config.items()):
            validated_value = self.validate_value(value, key)
            if validated_value is not None:
                validated_config[key] = validated_value
            else:
                continue

        self.__config = validated_config
        self.__loading = False

        # Keep existing configuration from pinning the UI to an older
        # release after the Docker image has been upgraded.
        if self.__template_data.get("version"):
            self.__config["version"] = self.__template_data["version"]

        # Download Folders Setup
        try:
            os.makedirs(self.get("audio_download_path"), exist_ok=True)
            os.makedirs(self.get("video_download_path"), exist_ok=True)
        except (FileNotFoundError, PermissionError) as e:
            print(f"Failed to create download dir: {e}, attempting fallback path.")
            self.set("audio_download_path", self.__template_data.get("audio_download_path"))
            self.set("video_download_path", self.__template_data.get("video_download_path"))
            os.makedirs(self.get("audio_download_path"), exist_ok=True)
            os.makedirs(self.get("video_download_path"), exist_ok=True)

        # FFMPEG Path Setup
        ffmpeg_env_path = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
        ffmpeg_path = "/usr/bin/ffmpeg" if not ffmpeg_env_path and os.name != "nt" else ffmpeg_env_path

        if ffmpeg_path and os.path.isfile(ffmpeg_path):
            self._ffmpeg_bin_path = ffmpeg_path
            self.set("_ffmpeg_bin_path", self._ffmpeg_bin_path)
            print(f"FFMPEG Binary: {self._ffmpeg_bin_path}")
        else:
            print("Failed to find ffmpeg binary, please consider installing ffmpeg or defining its path.")
            self._ffmpeg_bin_path = ""

        # Cache Folder Setup
        try:
            os.makedirs(cache_dir(), exist_ok=True)
            self.set("_cache_dir", cache_dir())
        except (FileNotFoundError, PermissionError):
            fallback_cachedir = os.path.abspath(".cache")
            os.makedirs(fallback_cachedir, exist_ok=True)
            self.set("_cache_dir", fallback_cachedir)
            print(f'Cache dir cannot be set up at "{self.get("_cache_dir")}"; Falling back to: {fallback_cachedir}')

        # Logs Folder Setup
        try:
            logs_dir = os.path.join(
                config_root,
                "logs",
                self.session_uuid,
                "onthespot.log",
            )
            os.makedirs(os.path.dirname(logs_dir), exist_ok=True)
            self.set("_log_file", logs_dir)
        except (FileNotFoundError, PermissionError):
            fallback_logdir = os.path.abspath(os.path.join(".logs", self.session_uuid, "onthespot.log"))
            self.set("_log_file", fallback_logdir)
            os.makedirs(os.path.dirname(self.get("_log_file")), exist_ok=True)
            print(f'Log dir cannot be set up at "{self.get("_log_file")}"; Falling back to: {fallback_logdir}')

    def validate_value(self, value, key):
        if key.startswith("_"):
            return None
        if key not in self.__model_fields:
            print(f"key: {key} not present in model config, skipping...")
            return None

        field_info = self.__model_fields[key]
        adapter = TypeAdapter(field_info.annotation)
        try:
            validated_value = adapter.validate_python(value)
            if isinstance(validated_value, list):
                validated_value = [
                    item.model_dump() if hasattr(item, "model_dump") else item for item in validated_value
                ]
            elif hasattr(validated_value, "model_dump"):
                validated_value = validated_value.model_dump()
        except ValidationError:
            if field_info.default is not PydanticUndefined:
                print(f"can't validate key: {key}, loading default value...")
                validated_value = field_info.default
            elif field_info.default_factory is not None:
                print(f"can't validate key: {key}, loading default value...")
                validated_value = field_info.default_factory()
            else:
                print(f"can't validate key or no default provided for: {key}, skipping...")
                return None

        if key in SETTING_CHECKS:
            try:
                SETTING_CHECKS[key](validated_value)
            except ValueError as exc:
                default = field_info.get_default(call_default_factory=True)
                validated_value = copy.deepcopy(self.__template_data.get(key, default))
                message = f"saved {key} refused: {exc}. Using the default {key} {validated_value!r}."
                print(f"WARNING: {message}")
                if self.__loading:
                    self.load_warnings.append(message)

        return validated_value

    def __adopt_plaintext_credentials(self):
        """Move any plaintext credentials out of the config file.

        Leaving them in place would defeat the encrypted store, and simply
        dropping them would sign the user out without saying so, which is why
        they are carried across once rather than discarded. Only the credential
        keys move; nothing else from an old config is imported.
        """
        found = {key: self.__config.get(key) for key in list(self.__config) if key in CREDENTIAL_KEYS}
        if not found:
            return

        carried = {key: value for key, value in found.items() if value}
        if carried and not self.__credential_values:
            self.__credential_values.update(carried)
            if self.__credentials.save(self.__credential_values):
                for key in found:
                    self.__config.pop(key, None)
                self.save()
                print(
                    "Moved "
                    + ", ".join(sorted(carried))
                    + " out of otsconfig.json into the encrypted credential store."
                )
            else:
                print("Credentials Write failed, credentials are kept in config file.")
                return

    def get(self, key, default=None):
        """
        Retrieves the value of a configuration key.

        :param key: The configuration key to retrieve.
        :param default: The default value to return if the key is not found in either the user or template configurations.
        :return: The value associated with the key, or the default value if the key is not found.
        """
        if key in CREDENTIAL_KEYS:
            if key in self.__credential_values:
                return self.__credential_values[key]
            return self.__template_data.get(key, default)
        if key in self.__config:
            return self.__config[key]
        if key in self.__template_data:
            return self.__template_data[key]
        else:
            return default

    def as_dict(self, *, include_runtime=False, include_secrets=False):
        """Return a detached configuration snapshot for API responses.

        Historically FastAPI serialised the ``Config`` instance directly.
        That exposed Python implementation details, runtime filesystem paths,
        account login payloads, and the Spotify client secret.  Keep the
        public response flat and useful to the UI while never returning
        authentication material by default.
        """
        snapshot = copy.deepcopy(self.__template_data)
        snapshot.update(copy.deepcopy(self.__config))
        # Credentials no longer live in __config, so merge them back in or the
        # UI's account list would silently come back empty. They are reduced to
        # uuid/service/active below unless secrets were explicitly requested.
        snapshot.update(copy.deepcopy(self.__credential_values))

        if not include_runtime:
            snapshot = {key: value for key, value in snapshot.items() if not str(key).startswith("_")}

        if include_secrets:
            return snapshot

        accounts = []
        for account in snapshot.get("accounts", []) or []:
            if not isinstance(account, dict):
                continue
            accounts.append(
                {
                    "uuid": str(account.get("uuid") or ""),
                    "service": str(account.get("service") or ""),
                    "active": bool(account.get("active", True)),
                }
            )
        snapshot["accounts"] = accounts

        # Blank every other credential so a key added to CREDENTIAL_KEYS later
        # is covered too. The UI shows the _configured flag instead.
        for key in CREDENTIAL_KEYS - {"accounts"}:
            snapshot[f"{key}_configured"] = bool(snapshot.get(key))
            snapshot[key] = ""

        return snapshot

    def set(self, key, value):
        """
        Sets a configuration key to a given value.
        Performs validation against base model

        :param key: The configuration key to set.
        :param value: The value to associate with the key.
        :return: The value that was set.
        """
        return self.set_many({key: value})

    def set_many(self, values):
        """Set each key in *values*, writing the credential store at most once.

        The store is written first, so a value it cannot hold raises before any
        key has changed.

        :return: What set() returns for the last key, or None for no keys.
        """
        credentials = {
            key: value.copy() if isinstance(value, (list, dict)) else value
            for key, value in values.items()
            if key in CREDENTIAL_KEYS
        }
        if credentials:
            self.__credentials.save({**self.__credential_values, **credentials})
            self.__credential_values.update(credentials)
        result = None
        for key, value in values.items():
            result = value if key in credentials else self.__set(key, value)
        return result

    def __set(self, key, value):
        if key.startswith("_"):
            self.__config[key] = value
        elif self.validate_value(value, key) is not None:
            self.__config[key] = self.validate_value(value, key)
        else:
            print(f"Can't set {key}:{value}, validation against model failed.")

    def save(self):
        """
        Saves the current configuration to the user configuration file.

        This method will ensure that all necessary directories are created and then write the current configuration to the JSON file.
        If any step fails, appropriate fallback mechanisms are used to ensure that the application can still run.
        """
        os.makedirs(os.path.dirname(self.__cfg_path), exist_ok=True)
        # Never let a credential reach the plaintext config file.
        for key in CREDENTIAL_KEYS:
            self.__config.pop(key, None)
        try:
            _write_json_file(self.__cfg_path, self.__config)
        except OSError as e:
            print(f"Failed to save config file: {e}")

    def reset(self):
        """
        Resets the configuration to its default values.

        This method will overwrite the user configuration file with the default template data.
        If any step fails, appropriate fallback mechanisms are used to ensure that the application can still run.
        """
        try:
            _write_json_file(self.__cfg_path, self.__template_data)
        except OSError as e:
            print(f"Failed to reset config file: {e}")
        self.__config = self.__template_data.copy()


config = Config()
