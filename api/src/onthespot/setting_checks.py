"""Checks for settings whose value ends up in a command line or in a written file."""

from .ffmpeg_args import is_control_character, validate_ffmpeg_args

M3U_FORMATS = ("m3u8", "m3u")
DEFAULT_M3U_FORMAT = M3U_FORMATS[0]


def validate_m3u_format(value: str) -> str:
    """Return *value* if it is a playlist file extension, else raise ValueError."""
    if value not in M3U_FORMATS:
        raise ValueError(f"m3u_format must be m3u or m3u8, got {value!r}")
    return value


def validate_extinf_label(value: str) -> str:
    """Return *value* if it stays on one line, else raise ValueError."""
    if any(map(is_control_character, value)):
        raise ValueError(f"extinf_label {value!r} has a line break or another control character")
    return value


def on_one_line(text: str) -> str:
    """Return *text* with each line break and control character replaced by a space."""
    return "".join(" " if is_control_character(char) else char for char in text)


# Setting -> check that raises ValueError. PATCH /config/set answers 400 with the
# message; Config puts the default in place of a saved value that fails.
SETTING_CHECKS = {
    "ffmpeg_args": validate_ffmpeg_args,
    "m3u_format": validate_m3u_format,
    "extinf_label": validate_extinf_label,
}
