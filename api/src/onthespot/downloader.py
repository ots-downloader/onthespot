"""
downloader.py
~~~~~~~~~~~~~

Download workers that pull items from the download queue and fetch, decrypt,
convert, and tag each file.

Classes
-------
RetryWorker
    Periodically resets "Failed" items back to "Waiting" so they are
    retried by a :class:`DownloadWorker`.

DownloadWorker
    Main download loop.  One thread per worker instance.  Picks the next
    available item from the shared download queue, delegates to a
    service-specific download helper, then handles post-processing
    (format conversion, metadata, lyrics, thumbnail, M3U).
"""

import os
import threading
import time

from .accounts import get_account_token
from .api.registry import (
    SERVICE_LYRICS_FUNCTIONS,
    get_metadata_function,
)
from .basemodels import QueueItem
from .constants import ItemStatus
from .otsconfig import config
from .path_guard import MEDIA_EXTENSIONS, UnsafePathError, join_under_root, safe_extension
from .resources.exceptions import (
    DownloadCancelled,
    SpotifyAudioKeyRefusedError,
    TrackUnavailableError,
)
from .runtimedata import (
    download_queue,
    download_queue_lock,
    get_logger,
    pending,
    progress_hook,
)
from .services_middleware import (
    download_apple_music,
    download_crunchyroll,
    download_deezer,
    download_generic,
    download_generic_v2a,
    download_http_stream,
    download_spotify,
    download_via_ytdlp_audio,
)
from .utils import (
    add_to_m3u_file,
    convert_audio_format,
    convert_video_format,
    embed_metadata,
    fix_mp3_metadata,
    format_item_path,
    jittered_delay,
    requeue_item,
    set_music_thumbnail,
    strip_metadata,
)

logger = get_logger("downloader")

# Maximum total file path length (Windows limit; used on all platforms for safety).
_MAX_PATH_LENGTH = 260


class RetryWorker:
    """Periodically resets failed download-queue items back to *Waiting*.

    The worker sleeps for ``retry_worker_delay`` minutes between scans so
    it does not busy-poll the queue.
    """

    def __init__(self) -> None:
        super().__init__()
        self.is_running = True
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self) -> None:
        logger.info("Starting Retry Worker")
        self.thread.start()

    def stop(self) -> None:
        logger.info("Stopping Retry Worker")
        self.is_running = False
        self.thread.join()

    def run(self) -> None:
        """Scan the queue and reset any *Failed* items to *Waiting*."""
        while self.is_running:
            if download_queue:
                with download_queue_lock:
                    found_items = []
                    for item in download_queue.values():
                        # Only retry items that actually need a retry. Waiting,
                        # downloading, and completed playlist entries must stay
                        # in the visible batch queue.
                        retryable_statuses = {
                            ItemStatus.FAILED,
                        }
                        if item.item_status not in retryable_statuses:
                            continue

                        item.item_status = ItemStatus.WAITING
                        item.error = ""
                        item.retry_count = item.retry_count + 1
                        found_items.append(item)

                    for item in found_items:
                        del download_queue[item.local_id]
                        pending.put_nowait(item)

            delay_minutes = config.get("retry_worker_delay")
            if delay_minutes > 0:
                time.sleep(delay_minutes * 60)


class DownloadWorker:
    """Worker that downloads, converts, and tags one queue item at a time.

    Each instance runs in its own daemon thread.  Multiple instances may
    run concurrently (controlled by ``maximum_download_workers`` in config).
    """

    def __init__(self) -> None:
        super().__init__()
        self.is_running = True
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self) -> None:
        logger.info("Starting Download Worker")
        self.thread.start()

    def stop(self) -> None:
        logger.info("Stopping Download Worker")
        self.is_running = False
        self.thread.join()

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    @staticmethod
    def _raise_if_cancelled(item: QueueItem) -> None:
        """Stop processing as soon as a user cancellation is observed."""
        if item.item_status == ItemStatus.CANCELLED:
            raise DownloadCancelled("Download cancelled by user.")

    def run(self) -> None:
        """Process download queue items until stopped."""
        while self.is_running:
            item = None
            final_file = ""
            # Generic links never resolve the paths, and the handlers below
            # must not see an earlier item's values.
            temp_file_path = ""
            final_bitrate = 0
            item_metadata = {}
            try:
                # ---- Fetch next item from download queue ----------------------
                try:
                    if not pending.empty():
                        item: QueueItem = pending.get_nowait()
                        if item.item_status in [
                            ItemStatus.CANCELLED,
                            ItemStatus.DELETED,
                            ItemStatus.FAILED,
                            ItemStatus.UNAVAILABLE,
                        ]:
                            continue
                        with download_queue_lock:
                            download_queue[item.local_id] = item
                    else:
                        time.sleep(1)
                        continue
                except (RuntimeError, OSError, StopIteration):
                    logger.exception("error fetching item from download queue")
                    delay = jittered_delay()
                    time.sleep(delay)
                    continue

                service = item.item_service
                item_type = item.item_type
                item_id = item.item_id
                item.item_status = ItemStatus.DOWNLOADING
                # A retried item still holds the path from its last pass, and
                # the error cleanup below removes item.file_path.
                item.file_path = ""

                self._get_download_format(item)
                self._get_target_format(item)
                self._raise_if_cancelled(item)

                progress_hook(item, 1, item.item_status)

                token = get_account_token(
                    service,
                    rotate=config.get("rotate_active_account_number"),
                )
                # If no token is available, mark the item as failed and continue to the next item.
                if token is False:
                    logger.error("No token available for service '%s'", service)
                    item.error = f"No active account is available for {service}."
                    item.item_status = ItemStatus.FAILED
                    progress_hook(item, 0, item.item_status)
                    requeue_item(item)
                    continue

                self._raise_if_cancelled(item)

                # ---- Fetch metadata -------------------------------------------
                try:
                    metadata_fn = get_metadata_function(service, item_type)
                    item_metadata = metadata_fn(token, item_id, item.model_dump())
                except (Exception, KeyError) as exc:
                    error_msg = f"Failed to fetch metadata for '{item_id}', Error: {exc}"
                    if "Max retries" in str(exc) or "exhausted" in str(exc):
                        error_msg += " (Rate limit exceeded - please try again later or reduce concurrent downloads)"
                    logger.error(error_msg, exc_info=exc)
                    item.error = error_msg
                    item.item_status = ItemStatus.FAILED
                    progress_hook(item, 0, item.item_status)
                    requeue_item(item)
                    continue

                # ---- Playability check ----------------------------------------
                if not item_metadata.get("is_playable", True):
                    logger.error("Track is unavailable", extra={"track_id": item_id})
                    item.error = "The service marked this item as unavailable."
                    item.item_status = ItemStatus.UNAVAILABLE
                    progress_hook(item, 0, item.item_status)
                    requeue_item(item)
                    continue

                # ---- Emit progress metadata ------------------------------------
                try:
                    progress_item = item
                    progress_item.name = item_metadata.get("title")
                    progress_item.artist = item_metadata.get("artists")
                    progress_item.thumbnail = item_metadata.get("image_url")
                    progress_item.album = item_metadata.get("album_name")

                    progress_hook(progress_item, 25)
                except Exception:
                    logger.exception("error emitting progress metadata")

                # --- build item path from template  --------------------------
                file_template_path = format_item_path(item, item_metadata)

                # ---- Resolve download paths and check if file already exists ----------
                if service != "generic":
                    try:
                        temp_file_path, final_file_path = self._resolve_paths(item, item_type, file_template_path)
                    except UnsafePathError as exc:
                        logger.error("Refused download path for '%s': %s", item_id, exc)
                        item.error = str(exc)
                        item.item_status = ItemStatus.FAILED
                        progress_hook(item, 0, item.item_status)
                        requeue_item(item)
                        continue

                    if self._handle_existing_file(
                        item,
                        service,
                        item_type,
                        item_id,
                        item_metadata,
                        token,
                        final_file_path,
                    ):
                        continue

                self._raise_if_cancelled(item)

                # ---- Download -------------------------------------------------
                try:
                    temp_file_format, temp_file_bitrate, video_files = self._download(
                        item,
                        item_metadata,
                        service,
                        item_type,
                        item_id,
                        token,
                        temp_file_path,
                    )
                except TrackUnavailableError:
                    logger.error("Track is unavailable", extra={"track_id": item_id})
                    item.error = "The service marked this item as unavailable."
                    item.item_status = ItemStatus.UNAVAILABLE
                    progress_hook(item, 0, item.item_status)
                    requeue_item(item)
                    continue
                except SpotifyAudioKeyRefusedError as exc:
                    logger.error("Spotify refused the audio key for '%s': %s", item_id, exc)
                    item.error = (
                        "Spotify refused the audio key. This is a limit on Spotify's side, "
                        "not a sign-in or network fault. OnTheSpot will not retry it on its own."
                    )
                    item.item_status = ItemStatus.UNAVAILABLE
                    progress_hook(item, 0, item.item_status)
                    continue
                except Exception:
                    logger.exception("Download failed for: %s", item_id)
                    item.error = f"RuntimeError during download of: {item_id}, see logs."
                    item.item_status = ItemStatus.FAILED
                    progress_hook(item, 0, item.item_status)
                    requeue_item(item)
                    continue

                # The temp file is downloaded extensionless as they depend on availability
                # so we add the extension after the download function returns the effectively downloaded format
                # Generic items have no temp file: yt-dlp writes the final file itself.
                if temp_file_format != "" and temp_file_path:
                    new_path_with_ext = temp_file_path + temp_file_format
                    if os.path.isfile(new_path_with_ext):
                        logger.info("File Found")
                    else:
                        logger.info("Renaming temp file to original extension")
                        os.rename(temp_file_path, new_path_with_ext)
                    temp_file_path = new_path_with_ext

                # ---- Post-processing (convert, tag, thumbnail, lyrics, ecc) ------------------------------------------
                if service != "generic":
                    progress_hook(item, 50)
                    item.progress = 50
                    if item_type in ("track", "podcast_episode"):
                        final_bitrate, final_file = self._finalize_audio(
                            item,
                            item_metadata,
                            service,
                            item_type,
                            item_id,
                            token,
                            final_file_path,
                            temp_file_path,
                            temp_file_format,
                            temp_file_bitrate,
                        )
                    elif item_type in ("movie", "episode"):
                        self._finalize_video(
                            item,
                            item_metadata,
                            item_type,
                            final_file_path,
                            video_files,
                        )

                self._raise_if_cancelled(item)

                # ---- Mark downloaded ------------------------------------------
                item.item_status = ItemStatus.DOWNLOADED
                item.error = ""
                logger.info("Item Successfully Downloaded")
                item.progress = 100
                # --- Emit final progress metadata --------------------------------
                try:
                    item_progress = item
                    item_progress.bitrate = final_bitrate
                    item_progress.target_format = item.target_format
                    item_progress.length = int(item_metadata.get("length", 0))
                    if os.path.isfile(item.file_path):
                        item_progress.file_size = str(os.path.getsize(item.file_path))
                    progress_hook(item_progress, 100, item.item_status)
                except Exception as e:
                    logger.error("error emitting progress metadata", exc_info=e)

                delay = jittered_delay()
                logger.info("Waiting %s seconds", delay)
                time.sleep(delay)

            except DownloadCancelled:
                if item is not None:
                    if item.item_status != ItemStatus.CANCELLED:
                        item.item_status = ItemStatus.CANCELLED
                    logger.info("Download cancelled: %s", item_metadata.get("title", item.local_id))
                    progress_hook(item, 0, item.item_status)
                continue
            except Exception as exc:
                logger.error(
                    "Unknown Exception: %s",
                    str(exc),
                )
                if item is not None:
                    if item.item_status != ItemStatus.CANCELLED:
                        item.error = f"Unexpected error: {type(exc).__name__}: {exc}. See logs."
                        item.item_status = ItemStatus.FAILED
                    progress_hook(item, 0, item.item_status)
                    # Returns at once for a cancelled item.
                    requeue_item(item)
                    delay = jittered_delay()
                    time.sleep(delay)
                    # Remove possible trash files. Not final_file_path: this pass
                    # writes there only through item.file_path, and it can name a
                    # file that was on disk before (one with no extension).
                    for path in (temp_file_path, item.file_path, final_file):
                        if isinstance(path, str) and path and os.path.exists(path):
                            os.remove(path)

    # ------------------------------------------------------------------
    # Path helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _get_target_format(item: QueueItem):
        """
        Retrieves and Embeds the target format to the item information so it doesn't change mid download.
        This is an independent module taking into account all the settings for the user preferred format.
        """
        if item.item_type == "track":
            if config.get("use_source_format") or config.get("raw_media_download"):
                item.target_format = ""
            else:
                item.target_format = item.download_profile.format

    @staticmethod
    def _get_download_format(item: QueueItem):
        if item.item_type == "track":
            if config.get("prefer_best_source_format") or config.get("use_source_format"):
                item.download_format = ""
            else:
                item.download_format = item.download_profile.format

    @staticmethod
    def _apply_download_profile(item: QueueItem):
        profiles = config.get("download_profiles", []) or []
        active_id = item.download_profile.id or config.get("active_download_profile")
        profile = next((entry for entry in profiles if entry.get("id") == active_id), None)
        if profile is None and profiles:
            profile = profiles[0]
        if not profile:
            return
        item.download_profile.id = profile.get("id")
        item.download_profile.name = profile.get("name", profile.get("id", "Default"))
        item.download_profile.format = str(profile.get("format", "mp3")).lstrip(".")
        item.download_profile.bitrate = int(profile.get("bitrate", 320))

        ##item["profile_download_path"] = profile.get("download_path", "")

    @staticmethod
    def _check_output_format(item: QueueItem, item_type):
        """Raise UnsafePathError if the extension the final file will get is not a plain one."""
        if item_type == "track" and item.target_format:
            safe_extension(item.target_format)
        elif item_type == "podcast_episode":
            safe_extension(config.get("podcast_file_format"))
        elif item_type in ("movie", "episode") and not config.get("raw_media_download"):
            safe_extension(config.get("show_file_format" if item_type == "episode" else "movie_file_format"))

    def _resolve_paths(self, item: QueueItem, item_type, item_path):
        """Return ``(temp_file_path, file_path)`` for *item*.
        Creates the directory. Raises UnsafePathError if *item_path* leaves the download root
        or the output format setting is not a plain extension.
        """
        self._check_output_format(item, item_type)
        if item_type in ("track", "podcast_episode"):
            dl_root = config.get("audio_download_path")
        else:
            dl_root = config.get("video_download_path")

        if item_type in ("track", "podcast_episode") and item.download_profile.download_path:
            dl_root = item.download_profile.download_path

        file_path = join_under_root(dl_root, item_path)
        directory, file_name = os.path.split(file_path)

        # Trim excessively long filenames
        name, ext = os.path.splitext(file_name)
        available_length = _MAX_PATH_LENGTH - len(os.path.join(directory, ""))
        if len(file_name) > available_length:
            name = name[: available_length - len(ext)]
            file_name = name + ext
            file_path = os.path.join(directory, file_name)

        temp_file_path = os.path.join(directory, "~" + file_name)
        os.makedirs(directory, exist_ok=True)
        logger.debug("resolved paths, temp: %s | final: %s ", temp_file_path, file_path)
        return temp_file_path, file_path

    # ------------------------------------------------------------------
    # Existing-file check
    # ------------------------------------------------------------------

    def _handle_existing_file(self, item: QueueItem, service, item_type, item_id, item_metadata, token, file_path):
        """Check if the output file already exists and act accordingly.

        Returns ``True`` if the caller should ``continue`` to the next item.
        """
        try:
            file_directory = os.path.dirname(file_path)
            base_stem = os.path.basename(file_path)

            for entry in os.listdir(file_directory):
                entry_stem, entry_ext = os.path.splitext(entry)
                if not os.path.isfile(os.path.join(file_directory, entry)):
                    continue
                # Subtitles and non-media files (.ini, .txt, ...) never count.
                if entry_stem != base_stem or entry_ext.lower() not in MEDIA_EXTENSIONS:
                    continue

                # Existing file found. Work on a copy: run()'s error cleanup
                # removes item.file_path, so the item must not point at the
                # user's file until this step has succeeded.
                existing_path = os.path.join(file_directory, entry)
                found = item.model_copy(update={"file_path": existing_path})

                if item_type in ("track", "podcast_episode") and config.get("overwrite_existing_metadata"):
                    self._overwrite_metadata(found, item_metadata, service, item_id, item_type, token, file_path)

                if config.get("create_m3u_file") and item.parent_category == "playlist":
                    progress_hook(item, 99, ItemStatus.ADDING_TO_M3U)
                    add_to_m3u_file(found.model_dump(), item_metadata)

                item.file_path = existing_path
                item.item_status = ItemStatus.ALREADY_EXISTS

                progress_item = item
                try:
                    try:
                        progress_item.file_size = str(os.path.getsize(item.file_path))
                    except Exception:
                        logger.info("cant detect size of file %s", item.file_path)
                    progress_item.length = item_metadata.get("length")
                    progress_item.name = item_metadata.get("title")
                    progress_item.artist = item_metadata.get("artists")
                    progress_item.thumbnail = item_metadata.get("image_url")
                    progress_item.album = item_metadata.get("album_name")
                    progress_hook(progress_item, 100, ItemStatus.ALREADY_EXISTS)
                except Exception as e:
                    logger.error("error emitting progress metadata", exc_info=e)

                logger.info("File already exists", extra={"track_id": item_id})
                item.progress = 100
                time.sleep(0.2)
                return True  # caller should continue

            return False  # file not found; proceed with download
        except Exception as e:
            logger.error("Error checking for existing file %s, exception: %s", item_id, str(e))
            raise

    def _overwrite_metadata(self, item: QueueItem, item_metadata, service, item_id, item_type, token, file_path):
        """Re-embed lyrics, metadata, and thumbnail on an existing file."""
        # Lyrics
        lyrics_fn = SERVICE_LYRICS_FUNCTIONS.get(service)
        if lyrics_fn and config.get("download_lyrics"):
            progress_hook(item, 60, ItemStatus.GETTING_LYRICS)
            extra = lyrics_fn(token, item_id, item_type, item_metadata, file_path)
            if isinstance(extra, dict):
                item_metadata.update(extra)

        if not config.get("raw_media_download"):
            strip_metadata(item.model_dump())
            embed_metadata(item.model_dump(), item_metadata)
            if config.get("save_album_cover") or config.get("embed_cover"):
                progress_hook(item, 70, ItemStatus.SETTING_THUMBNAIL)
                set_music_thumbnail(item.file_path, item_metadata)
            if os.path.splitext(item.file_path)[1] == ".mp3":
                fix_mp3_metadata(item.file_path)
        elif config.get("save_album_cover"):
            progress_hook(item, 70, ItemStatus.SETTING_THUMBNAIL)
            set_music_thumbnail(file_path, item_metadata)

    # ------------------------------------------------------------------
    # Service-specific download helpers
    # ------------------------------------------------------------------

    def _download(
        self,
        item: QueueItem,
        item_metadata,
        service,
        item_type,
        item_id,
        token,
        temp_path,
    ):
        """Dispatch to the appropriate service download method.

        Returns ``(default_format, bitrate, video_files)``.
        """
        if service == "spotify":
            default_format, bitrate = download_spotify(
                item,
                item_id,
                item_type,
                token,
                temp_path,
            )
            return default_format, bitrate, []

        if service == "deezer":
            default_format, bitrate = download_deezer(
                item,
                item_id,
                token,
                temp_path,
            )
            return default_format, bitrate, []

        if service in ("soundcloud", "tidal", "youtube_music"):
            default_format, bitrate = download_via_ytdlp_audio(
                item, item_metadata, service, item_id, token, temp_path, item_type
            )
            return default_format, bitrate, []

        if service in ("bandcamp", "qobuz"):
            default_format, bitrate = download_http_stream(
                item,
                item_metadata,
                service,
                item_id,
                token,
                temp_path,
            )
            return default_format, bitrate, []

        if service == "apple_music":
            default_format, bitrate = download_apple_music(
                item,
                item_id,
                token,
                temp_path,
            )
            return default_format, bitrate, []

        if service == "crunchyroll":
            video_files = download_crunchyroll(
                item,
                item_metadata,
                item_id,
                token,
                temp_path,
            )
            return "", "", video_files

        if service == "generic":
            if config.get("v2a_enable", False) is True:
                item_codec, item_bitrate = download_generic_v2a(item, item_id, temp_path)
                return item_codec, str(item_bitrate), []
            download_generic(item, item_id, temp_path)
            return "", "", []

        raise ValueError(f"No download handler for service '{service}'")

    # ------------------------------------------------------------------
    # Post-processing helpers
    # ------------------------------------------------------------------

    def _finalize_audio(
        self,
        item: QueueItem,
        item_metadata,
        service,
        item_type,
        item_id,
        token,
        final_file_path,
        temp_file_path,
        temp_file_format,
        temp_file_bitrate,
    ):
        """Convert, fetch lyrics, tag, thumbnail, and optionally add to M3U."""
        # Verify temp file is valid before post-processing
        if not os.path.exists(temp_file_path) or os.path.getsize(temp_file_path) < 4096:
            size = os.path.getsize(temp_file_path) if os.path.exists(temp_file_path) else 0
            logger.error(
                "Downloaded temp file is missing or too small (%s bytes): %s",
                size,
                temp_file_path,
            )
            if size > 0:
                os.remove(temp_file_path)
            raise RuntimeError(f"Corrupt or incomplete download detected ({size} bytes)")

        # Lyrics
        lyrics_fn = SERVICE_LYRICS_FUNCTIONS.get(service)
        if lyrics_fn and config.get("download_lyrics"):
            progress_hook(item, 60, ItemStatus.GETTING_LYRICS)
            extra = lyrics_fn(token, item_id, item_type, item_metadata, final_file_path)
            if isinstance(extra, dict):
                item_metadata.update(extra)

        # Rename temp file to final path with correct extension
        target_format = item.target_format
        target_bitrate = item.download_profile.bitrate

        if item_type == "track":
            if target_format == temp_file_format.strip("."):
                if target_bitrate == temp_file_bitrate.strip("k"):
                    force_bitrate = False
                else:
                    force_bitrate = True
                final_path = final_file_path + temp_file_format

            else:
                final_path = final_file_path + "." + target_format
                force_bitrate = True
        else:
            final_path = final_file_path + "." + safe_extension(config.get("podcast_file_format"))

        if config.get("raw_media_download"):
            os.rename(temp_file_path, final_path)

        item.file_path = final_path

        if not config.get("raw_media_download"):
            progress_hook(item, 70, ItemStatus.CONVERTING)

            convert_audio_format(
                temp_file_path,
                final_path,
                target_bitrate,
                temp_file_format,
                force_bitrate,
            )

            embed_metadata(item.model_dump(), item_metadata)

            if config.get("save_album_cover") or config.get("embed_cover"):
                progress_hook(item, 80, ItemStatus.SETTING_THUMBNAIL)
                set_music_thumbnail(final_path, item_metadata)

            if os.path.splitext(final_path)[1] == ".mp3":
                fix_mp3_metadata(final_path)

        elif config.get("save_album_cover"):
            progress_hook(item, 80, ItemStatus.SETTING_THUMBNAIL)
            set_music_thumbnail(final_path, item_metadata)

        # M3U
        if config.get("create_m3u_file") and item.parent_category == "playlist":
            progress_hook(item, 90, ItemStatus.ADDING_TO_M3U)
            add_to_m3u_file(item.model_dump(), item_metadata)

        return target_bitrate, final_path

    def _finalize_video(self, item: QueueItem, item_metadata, item_type, file_path, video_files):
        """Rename temp video files and mux them together."""
        for vf in video_files:
            final_path = vf["path"].replace("~", "")
            os.rename(vf["path"], final_path)
            vf["path"] = final_path

        if not config.get("raw_media_download"):
            progress_hook(item, 70, ItemStatus.CONVERTING)
            output_format = safe_extension(
                config.get("show_file_format" if item_type == "episode" else "movie_file_format")
            )
            convert_video_format(item.model_dump(), file_path, output_format, video_files, item_metadata)
            item.file_path = file_path + "." + output_format
        else:
            item.file_path = file_path + ".mp4"
