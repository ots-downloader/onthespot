"""Checks the user's extra ffmpeg arguments before they reach a command line.

``ffmpeg_args`` can be set by any API caller, and the list goes straight into
the ffmpeg argv. Options such as ``-i``, ``-y`` or ``-filter_script`` and any
bare token (read as an output file) would let a caller make ffmpeg read or
write any file, so only known codec and quality options are let through.
Control characters and lone surrogates are refused in every argument: a NUL or
a lone surrogate can make subprocess raise before ffmpeg starts.
"""

import re
import unicodedata

_WORD = re.compile(r"[A-Za-z0-9_.+][A-Za-z0-9_.+-]*")
_NUMBER = re.compile(r"-?\d+(\.\d+)?")
_RATE = re.compile(r"\d+(\.\d+)?[kKmM]?")
_TIME = re.compile(r"([0-9]+:)?[0-5]?[0-9]:[0-5]?[0-9](\.[0-9]+)?|[0-9]+(\.[0-9]+)?(s|ms|us)?")
_STRICT = re.compile(r"-?[0-9]+|very|strict|normal|unofficial|experimental")
_METADATA = re.compile(r"[A-Za-z0-9_-]+=.*")
_STREAM_SPEC = re.compile(r"(:[A-Za-z0-9]+)*")
_DRIVE = re.compile(r"[A-Za-z]:")

# Audio filters that take only numbers and words, never a file or a library.
_SAFE_FILTERS = frozenset(
    {
        "acompressor", "afade", "aformat", "alimiter", "apad", "aresample", "atempo", "atrim", "bass",
        "dynaudnorm", "equalizer", "highpass", "loudnorm", "lowpass", "pan", "silenceremove", "treble", "volume",
    }
)  # fmt: skip


def is_control_character(char: str) -> bool:
    """True for control characters, Unicode line breaks and lone surrogates."""
    return unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp")


def _filter_graph(value: str) -> bool:
    # Quotes, escapes and link labels could hide a second filter, so a graph
    # that needs them is refused rather than parsed.
    if any(char in value for char in "[]'\"\\"):
        return False
    return all(part.strip().split("=", 1)[0] in _SAFE_FILTERS for part in re.split(r"[,;]", value))


# Option name (without the dash or stream specifier) -> check for its value.
# None marks a flag that takes no value.
_OPTIONS = {
    **dict.fromkeys(("c", "codec", "acodec"), _WORD.fullmatch),
    **dict.fromkeys(("b", "ab", "maxrate", "minrate", "bufsize"), _RATE.fullmatch),
    **dict.fromkeys(
        ("q", "qscale", "aq", "ar", "ac", "compression_level", "cutoff", "id3v2_version", "write_id3v1",
         "write_xing", "threads", "map_metadata", "crf"),
        _NUMBER.fullmatch,
    ),
    **dict.fromkeys(
        ("vbr", "sample_fmt", "channel_layout", "ch_layout", "profile", "application", "frame_duration",
         "movflags", "loglevel", "v", "preset", "tune"),
        _WORD.fullmatch,
    ),
    "strict": _STRICT.fullmatch,
    **dict.fromkeys(("ss", "t", "to"), _TIME.fullmatch),
    "metadata": _METADATA.fullmatch,
    **dict.fromkeys(("af", "filter"), _filter_graph),
    **dict.fromkeys(("vn", "an", "sn", "dn", "hide_banner", "nostats"), None),
}  # fmt: skip


def validate_ffmpeg_args(args) -> list[str]:
    """Return *args* unchanged if every token is safe, else raise ValueError."""
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("ffmpeg_args must be a list of strings")

    for token in args:
        if any(map(is_control_character, token)):
            raise ValueError(f"ffmpeg argument {token!r} has a control character")
        # "-/opt file" reads an option's value from a file, so slashes are
        # refused everywhere, not only where a path is expected.
        if "://" in token or "/" in token or "\\" in token or _DRIVE.match(token):
            raise ValueError(f"ffmpeg argument {token!r} looks like a path or URL")

    index = 0
    while index < len(args):
        token = args[index]
        name, sep, spec = token[1:].partition(":")
        if not token.startswith("-") or name not in _OPTIONS:
            raise ValueError(
                f"ffmpeg argument {token!r} is not an allowed option (a bare word would be read as an output file)"
            )
        if not _STREAM_SPEC.fullmatch(sep + spec):
            raise ValueError(f"ffmpeg argument {token!r} has a bad stream specifier")
        check = _OPTIONS[name]
        if check is None:
            index += 1
            continue
        if index + 1 >= len(args):
            raise ValueError(f"ffmpeg option {token!r} needs a value")
        value = args[index + 1]
        if not check(value):
            raise ValueError(f"ffmpeg option {token!r} does not accept the value {value!r}")
        index += 2

    return args
