import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from _support import TEST_ROOT

from onthespot import otsconfig, utils
from onthespot.ffmpeg_args import validate_ffmpeg_args
from onthespot.otsconfig import Config

DEFAULT_ARGS = json.loads(
    Path(otsconfig.__file__)
    .with_name("otsconfig_default.json")
    .read_text(encoding="utf-8")
)["ffmpeg_args"]


class ValidateFfmpegArgsTests(unittest.TestCase):
    def test_shipped_default_passes(self):
        self.assertEqual(validate_ffmpeg_args(DEFAULT_ARGS), DEFAULT_ARGS)

    def test_codec_and_quality_options_pass(self):
        for args in (
            ["-b:a", "320k"],
            ["-q:a", "0"],
            ["-ar", "44100", "-ac", "2"],
            ["-c:a", "libmp3lame"],
            ["-compression_level", "8"],
            ["-hide_banner"],
            ["-vn", "-sample_fmt", "s16"],
            ["-map_metadata", "-1"],
            ["-metadata", "comment=ripped"],
            ["-id3v2_version", "3", "-movflags", "+faststart"],
            ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"],
            ["-filter:a", "volume=-3dB,aresample=48000"],
        ):
            with self.subTest(args=args):
                self.assertEqual(validate_ffmpeg_args(args), args)

    def test_encoder_and_trim_options_take_only_plain_values(self):
        for option, values in {
            "-strict": ("-2", "experimental"),
            "-preset": ("slow", "p4", "8"),
            "-tune": ("film",),
            "-crf": ("18", "22.5"),
            "-ss": ("5", "0.2", "1:30", "00:01:30.5", "200ms"),
            "-t": ("30", "2s"),
            "-to": ("12:03:45", "200000us"),
            "-profile:a": ("aac_low",),
            "-profile:v": ("high",),
        }.items():
            for value in values:
                with self.subTest(option=option, value=value):
                    self.assertEqual(validate_ffmpeg_args([option, value]), [option, value])
            for value in (
                "/etc/passwd",
                "../x",
                "a\\b",
                "C:x",
                "http://host",
                "file:x",
                "pipe:1",
                "-y",
                "",
                "1\n",
            ):
                with self.subTest(option=option, value=value):
                    self.assertRejected([option, value])
            with self.subTest(option=option, value=None):
                self.assertRejected([option])

    def test_strict_refuses_an_unknown_level(self):
        self.assertRejected(["-strict", "foo"])

    def test_trim_options_refuse_anything_but_a_time(self):
        for option in ("-ss", "-t", "-to"):
            for value in ("x", "-5", "1:2:3:4", "1:", ":30", "5m", "1:30ms", "5,6", "90:00", "0:90", "1:003", "٣"):
                with self.subTest(option=option, value=value):
                    self.assertRejected([option, value])

    def assertRejected(self, args):
        with self.assertRaises(ValueError, msg=repr(args)):
            validate_ffmpeg_args(args)

    def test_input_output_and_overwrite_options_are_rejected(self):
        for args in (
            ["-i", "x"],
            ["-f", "mp3"],
            ["-y"],
            ["-n"],
            ["-map", "0"],
            ["-map:a", "0"],
        ):
            with self.subTest(args=args):
                self.assertRejected(args)

    def test_options_that_read_or_write_files_are_rejected(self):
        for option in (
            "-filter_script",
            "-filter_complex",
            "-filter_complex_script",
            "-lavfi",
            "-attach",
            "-dump_attachment",
            "-passlogfile",
            "-progress",
            "-report",
            "-vstats_file",
            "-sdp_file",
            "-init_hw_device",
            "-stats_enc_pre",
            "-filter_hw_device",
            "-pre",
            "-fpre",
            "-apre",
            "-vpre",
            "-spre",
            "-stats",
            "-x264-params",
        ):
            with self.subTest(option=option):
                self.assertRejected([option, "x"])

    def test_urls_and_paths_are_rejected(self):
        for args in (
            ["-metadata", "comment=http://evil"],
            ["-metadata", "title=a/b"],
            ["-metadata", "title=a\\b"],
            ["C:out.mp3"],
            ["-/af", "graph.txt"],
            ["-c:a", "D:"],
        ):
            with self.subTest(args=args):
                self.assertRejected(args)

    def test_control_characters_are_rejected_in_any_argument(self):
        for char in ("\0", "\n", "\r", "\t", "\x1b", "\x7f", "\x85", "\ud800"):
            for args in (
                ["-metadata", f"x=y{char}-y"],
                ["-c:a", f"aac{char}"],
                ["-af", f"volume=2{char}"],
                [f"-vn{char}"],
            ):
                with self.subTest(args=args):
                    self.assertRejected(args)

    def test_non_ascii_metadata_passes(self):
        args = ["-metadata", "title=Café 東京 🎵"]
        self.assertEqual(validate_ffmpeg_args(args), args)

    def test_bare_tokens_are_rejected(self):
        for args in (["out.mp3"], ["-"], [""], ["-b:a", "320k", "extra"]):
            with self.subTest(args=args):
                self.assertRejected(args)

    def test_missing_or_bad_values_are_rejected(self):
        for args in (
            ["-b:a"],
            ["-b:a", "-i"],
            ["-ar", "fast"],
            ["-c:a", "-i"],
            ["-metadata", "nokey"],
        ):
            with self.subTest(args=args):
                self.assertRejected(args)

    def test_filters_that_read_files_are_rejected(self):
        for graph in (
            "movie=x.mp4",
            "amovie=x.wav",
            "subtitles=x.srt",
            "lut3d=file=x.cube",
            "volume=2,amovie=x",
            "[0:a]volume=2",
            "volume='2'",
            "volume@v=2",
            "",
        ):
            with self.subTest(graph=graph):
                self.assertRejected(["-af", graph])

    def test_non_lists_are_rejected(self):
        for value in ("-b:a 320k", None, ["-b:a", 320]):
            with self.subTest(value=value):
                self.assertRejected(value)


class ConfigLoadTests(unittest.TestCase):
    def _load(self, name, ffmpeg_args):
        config_root = TEST_ROOT / name
        config_root.mkdir(parents=True, exist_ok=True)
        payload = {
            "audio_download_path": str(TEST_ROOT / f"{name}-audio"),
            "video_download_path": str(TEST_ROOT / f"{name}-video"),
            "ffmpeg_args": ffmpeg_args,
        }
        (config_root / "otsconfig.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        env = {
            "ONTHESPOTDIR": str(config_root),
            "ONTHESPOTCACHEDIR": str(TEST_ROOT / f"{name}-cache"),
        }
        with patch.dict(os.environ, env):
            return Config()

    def test_unsafe_saved_value_is_replaced_by_default(self):
        instance = self._load("ffmpeg-unsafe", ["-i", "secret.txt", "-y"])
        self.assertEqual(instance.get("ffmpeg_args"), DEFAULT_ARGS)

    def test_unsafe_saved_value_warning_names_argument_and_default(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self._load("ffmpeg-unsafe-warn", ["-q:a", "0", "-y"])
        lines = [line for line in out.getvalue().splitlines() if "ffmpeg_args" in line]
        self.assertEqual(len(lines), 1, out.getvalue())
        self.assertTrue(lines[0].startswith("WARNING:"))
        self.assertIn("'-y'", lines[0])
        self.assertIn(f"default ffmpeg_args {DEFAULT_ARGS!r}", lines[0])

    def test_safe_saved_value_is_kept(self):
        instance = self._load("ffmpeg-safe", ["-q:a", "0"])
        self.assertEqual(instance.get("ffmpeg_args"), ["-q:a", "0"])
        self.assertEqual(instance.load_warnings, [])

    def test_unsafe_saved_value_is_kept_as_a_load_warning(self):
        with redirect_stdout(io.StringIO()):
            instance = self._load("ffmpeg-unsafe-list", ["-q:a", "0", "-y"])
            instance.set("ffmpeg_args", ["-y"])  # after load: printed, not listed
        self.assertEqual(len(instance.load_warnings), 1)
        self.assertIn("'-y'", instance.load_warnings[0])
        self.assertIn("default ffmpeg_args", instance.load_warnings[0])

    def test_runtimedata_logs_load_warnings(self):
        from onthespot import runtimedata

        source = type("Stub", (), {"load_warnings": ["first", "second"]})()
        with self.assertLogs(runtimedata._logger, level="WARNING") as logs:
            runtimedata._log_config_warnings(source)
        self.assertEqual([r.getMessage() for r in logs.records], ["first", "second"])
        self.assertTrue(all(r.levelname == "WARNING" for r in logs.records))


class _StubConfig:
    def __init__(self, ffmpeg_args):
        self.values = {
            "_ffmpeg_bin_path": "ffmpeg",
            "debug_mode": True,
            "file_hertz": 44100,
            "ffmpeg_args": ffmpeg_args,
        }

    def get(self, key, default=None):
        return self.values.get(key, default)


class CommandLineTests(unittest.TestCase):
    def _command(self, ffmpeg_args):
        handle, source = tempfile.mkstemp(suffix=".ogg", dir=TEST_ROOT)
        os.close(handle)
        with (
            patch.object(utils, "config", _StubConfig(ffmpeg_args)),
            patch.object(utils.subprocess, "check_call") as check_call,
        ):
            utils.convert_audio_format(source, str(TEST_ROOT / "out.mp3"), 320, ".ogg")
        return check_call.call_args.args[0]

    def test_safe_args_reach_the_command_line(self):
        command = self._command(["-q:a", "0"])
        self.assertEqual(command[-3:], ["-q:a", "0", str(TEST_ROOT / "out.mp3")])

    def test_trim_args_land_between_the_input_and_the_output(self):
        command = self._command(["-ss", "5", "-t", "30"])
        self.assertEqual(command[-5:], ["-ss", "5", "-t", "30", str(TEST_ROOT / "out.mp3")])
        self.assertLess(command.index("-i"), command.index("-ss"))

    def test_unsafe_args_are_dropped(self):
        with self.assertLogs(utils.logger, level="WARNING"):
            command = self._command(["-i", "secret.txt"])
        self.assertNotIn("secret.txt", command)
        self.assertEqual(command.count("-i"), 1)


if __name__ == "__main__":
    unittest.main()
