"""Keeps download paths built from user path templates inside the download folder.

The path templates (``track_path_formatter`` and the rest) are user settings.
An absolute template makes ``os.path.join`` drop the download root, and ``..``
parts climb out of it. The existing-file check could then point a queue item at
any file on disk, and ``GET /queue/downloads/download`` would serve it.
"""

import os

from .library import AUDIO_EXTENSIONS

# Extensions the app can write: the library's audio list plus video and
# audiobook containers. Only these count as an "existing download", so a
# download root pointed at a system folder cannot match e.g. win.ini.
MEDIA_EXTENSIONS = frozenset(AUDIO_EXTENSIONS) | {
    ".m4b", ".mka", ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts", ".flv", ".3gp",
}  # fmt: skip


class UnsafePathError(ValueError):
    """A formatted download path would land outside the download root."""


def is_within(path: str, roots) -> bool:
    """Return True if *path* is one of *roots* or sits under one.

    The check is lexical: symlinks and junctions are not followed, so a folder
    the user linked inside a download root (for example ``Tracks`` on another
    disk) still counts as inside. The compare ignores case where the file
    system does (``os.path.normcase``). Empty roots are skipped.
    """
    target = os.path.normcase(os.path.abspath(path))
    for root in roots:
        if not root:
            continue
        base = os.path.normcase(os.path.abspath(root))
        try:
            if os.path.commonpath([target, base]) == base:
                return True
        except ValueError:  # different drives
            continue
    return False


def join_under_root(root: str, relative: str) -> str:
    """Join template output *relative* onto *root*; raise UnsafePathError if it leaves *root*."""
    if os.path.splitdrive(relative)[0] or relative[:1] in ("/", "\\"):
        raise UnsafePathError(f"Path template must be relative to the download folder, got {relative!r}.")
    if ".." in relative.replace(os.altsep or os.sep, os.sep).split(os.sep):
        raise UnsafePathError(f"Path template must not contain '..', got {relative!r}.")
    path = os.path.join(root, relative)
    if not is_within(path, [root or os.curdir]):
        raise UnsafePathError(f"Path {relative!r} resolves outside the download folder.")
    return path
