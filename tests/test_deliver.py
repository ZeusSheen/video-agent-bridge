"""deliver.finish and measure_loudness (ppro_bridge.deliver): the ffmpeg command lines, the refusals and the
checks, with a fake ffmpeg and a fake probe; plus one real run of ffmpeg on a 2 s test clip (skipped without
ffmpeg and ffprobe). Nothing here touches Premiere."""

import helpers  # noqa: F401  (first: points PPRO_BRIDGE_URL at a dead port)

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import BridgeError

from ppro_bridge import deliver, media

SRC_INFO = {"width": 1920, "height": 1080, "duration": 2.0, "frames": 50, "fps": 25.0, "hasAudio": True}
SRC_LOUD = {"input_i": "-23.00", "input_tp": "-3.00", "input_lra": "4.00", "input_thresh": "-33.00",
            "target_offset": "0.50"}
OUT_LOUD = {"input_i": "-14.10", "input_tp": "-1.50", "input_lra": "4.00", "input_thresh": "-24.10",
            "target_offset": "0.00"}


class Proc:
    def __init__(self, returncode=0, stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, "", stderr


class FakeFFmpeg:
    """Stands in for subprocess.run: answers the loudnorm first pass from `loudness` (by file name), writes the output
    file of every other command (`write_sizes` in order, then `write_size` bytes) and records each command line."""

    def __init__(self, loudness=None, write_sizes=(), write_size=1000, fail=None):
        self.calls = []
        self.loudness = loudness if loudness is not None else {"src.mp4": SRC_LOUD, "out.mp4": OUT_LOUD}
        self.write_sizes, self.write_size, self.fail = list(write_sizes), write_size, fail

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if self.fail and self.fail(cmd):
            return Proc(1, "Conversion failed!")
        if "loudnorm=print_format=json" in cmd:
            doc = self.loudness.get(Path(cmd[cmd.index("-i") + 1]).name)
            if doc is None:
                return Proc(1, "Stream map '' matches no streams.")
            return Proc(0, "Input #0\n[Parsed_loudnorm_0 @ 0x1]\n" + json.dumps(doc, indent="\t"))
        if "-pass" in cmd:
            if cmd[cmd.index("-pass") + 1] == "2":
                self._write(cmd[-1])
            return Proc(0)
        self._write(cmd[-1])
        return Proc(0)

    def _write(self, path):
        size = self.write_sizes.pop(0) if self.write_sizes else self.write_size
        Path(path).write_bytes(b"x" * size)


class FakeProbe:
    """ffprobe stand-in: the same answer for every path, unless `other` gives one for a file name."""

    def __init__(self, info=SRC_INFO, other=None):
        self.info, self.other = info, other or {}

    def __call__(self, path):
        return dict(self.other.get(Path(path).name, self.info))


def encoder_passes(calls):
    return [c for c in calls if "libx264" in c]


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="deliver-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.src = os.path.join(self.dir, "src.mp4")
        Path(self.src).write_bytes(b"src")
        self.out = os.path.join(self.dir, "out.mp4")
        self.phone = os.path.join(self.dir, "phone.mp4")


class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(deliver.review, "_require_ffmpeg", return_value="ffmpeg"))

    def test_reads_the_first_pass_and_its_command(self):
        ff = FakeFFmpeg({"a.mp4": SRC_LOUD})
        got = deliver.measure_loudness("a.mp4", run=ff)
        self.assertEqual(got, {"integrated": -23.0, "truePeak": -3.0, "range": 4.0, "threshold": -33.0, "offset": 0.5})
        cmd = ff.calls[0]
        self.assertIn("-vn", cmd)
        self.assertIn("loudnorm=print_format=json", cmd)
        self.assertEqual(cmd[-3:], ["-f", "null", "-"])

    def test_digital_silence_gives_none_for_the_minus_inf_numbers(self):
        silent = {"input_i": "-inf", "input_tp": "-inf", "input_lra": "0.00", "input_thresh": "-70.00",
                  "target_offset": "0.00"}
        got = deliver.measure_loudness("a.mp4", run=FakeFFmpeg({"a.mp4": silent}))
        self.assertIsNone(got["integrated"])
        self.assertIsNone(got["truePeak"])
        self.assertEqual(got["range"], 0.0)

    def test_file_without_audio_is_no_media(self):
        with self.assertRaises(BridgeError) as ctx:
            deliver.measure_loudness("silent.mp4", run=FakeFFmpeg({}))
        self.assertEqual(ctx.exception.code, "NO_MEDIA")

    def test_missing_report_is_io_error(self):
        with self.assertRaises(BridgeError) as ctx:
            deliver.measure_loudness("a.mp4", run=lambda cmd, **kw: Proc(0, "nothing here"))
        self.assertEqual(ctx.exception.code, "IO_ERROR")


class RefusalTests(Folder):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(deliver.review, "_require_ffmpeg", return_value="ffmpeg"))
        self.ff, self.probe = FakeFFmpeg(), FakeProbe()

    def finish(self, out=None, **kw):
        return deliver.finish(self.src, out or self.out, run=self.ff, probe=self.probe, **kw)

    def assertRefused(self, code, **kw):
        with self.assertRaises(BridgeError) as ctx:
            self.finish(**kw)
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception

    def test_out_may_not_be_the_source(self):
        self.assertRefused("BAD_PARAMS", out=self.src)
        self.assertEqual(Path(self.src).read_bytes(), b"src")

    def test_out_keeps_the_extension(self):
        self.assertRefused("BAD_PARAMS", out=os.path.join(self.dir, "out.mov"))

    def test_existing_out_needs_overwrite(self):
        Path(self.out).write_bytes(b"old")
        self.assertRefused("CONFIRM_REQUIRED")
        self.assertEqual(Path(self.out).read_bytes(), b"old")
        self.finish(overwrite=True)
        self.assertEqual(os.path.getsize(self.out), 1000)

    def test_lufs_outside_minus_30_to_minus_8_is_refused(self):
        for bad in (-31, -7.9, True, "-14"):
            with self.subTest(lufs=bad):
                self.assertRefused("BAD_PARAMS", lufs=bad)
        self.assertEqual(self.ff.calls, [])

    def test_phone_must_end_in_mp4_and_be_a_file_of_its_own(self):
        self.assertRefused("BAD_PARAMS", phone=os.path.join(self.dir, "phone.mov"))
        self.assertRefused("BAD_PARAMS", phone=self.out, overwrite=True)

    def test_silent_source_is_never_normalised(self):
        ff = FakeFFmpeg({"src.mp4": {**SRC_LOUD, "input_i": "-inf", "input_tp": "-inf"}})
        self.ff = ff
        self.assertRefused("PRECONDITION_FAILED", lufs=-14)
        self.assertEqual(len(ff.calls), 1)  # the measurement only
        self.assertFalse(os.path.exists(self.out))

    def test_phone_too_long_is_refused_before_anything_is_written(self):
        self.probe = FakeProbe({**SRC_INFO, "duration": 700.0})
        err = self.assertRefused("PRECONDITION_FAILED", phone=self.phone)
        self.assertIn("472 s", str(err))
        self.assertEqual(self.ff.calls, [])
        self.assertFalse(os.path.exists(self.out))

    def test_source_without_picture_is_refused(self):
        self.probe = FakeProbe({"width": None, "height": None, "duration": 2.0})
        self.assertRefused("BAD_PARAMS")

    def test_unreadable_source_is_io_error(self):
        self.probe = FakeProbe({})
        self.assertRefused("IO_ERROR")

    def test_missing_source_is_file_not_found(self):
        os.remove(self.src)
        self.assertRefused("FILE_NOT_FOUND")


class FinishTests(Folder):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(deliver.review, "_require_ffmpeg", return_value="ffmpeg"))
        self.ff, self.probe = FakeFFmpeg(), FakeProbe()

    def finish(self, **kw):
        return deliver.finish(self.src, self.out, run=self.ff, probe=self.probe, **kw)

    def write_cmd(self):
        return [c for c in self.ff.calls if "loudnorm=print_format=json" not in c and "-pass" not in c][0]

    def test_copy_without_lufs_is_stream_copy_with_metadata_stripped(self):
        got = self.finish()
        cmd = self.write_cmd()
        self.assertEqual(len(self.ff.calls), 1)
        self.assertEqual(cmd[cmd.index("-c") + 1], "copy")
        self.assertNotIn("-af", cmd)
        self.assertEqual(cmd[cmd.index("-map") + 1], "0:v:0")
        self.assertIn("0:a:0?", cmd)
        for flag in deliver.STRIP:
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("-movflags") + 1], "+faststart")
        self.assertEqual(Path(cmd[-1]).parent, Path(self.out).parent)
        self.assertNotEqual(Path(cmd[-1]).name, "out.mp4")  # written under a temporary name first
        self.assertIsNone(got["loudness"])
        self.assertTrue(got["metadataStripped"])
        self.assertEqual(got["bytes"], 1000)
        self.assertEqual(got["checks"]["ok"], True)
        self.assertEqual(got["warnings"], [])
        self.assertTrue(os.path.exists(self.out))

    def test_strip_metadata_off_keeps_the_tags(self):
        got = self.finish(strip_metadata=False)
        self.assertNotIn("-map_metadata", self.write_cmd())
        self.assertFalse(got["metadataStripped"])

    def test_no_faststart_for_mkv(self):
        mkv_src = os.path.join(self.dir, "src.mkv")
        Path(mkv_src).write_bytes(b"src")
        deliver.finish(mkv_src, os.path.join(self.dir, "out.mkv"), run=self.ff, probe=self.probe)
        self.assertNotIn("-movflags", self.write_cmd())

    def test_lufs_on_mp4_copies_picture_and_encodes_aac_320k_48k(self):
        got = self.finish(lufs=-14)
        measure, write = self.ff.calls[0], self.ff.calls[1]
        self.assertIn("-vn", measure)
        self.assertEqual(write[write.index("-c:v") + 1], "copy")
        self.assertNotIn("libx264", write)
        af = write[write.index("-af") + 1]
        self.assertEqual(af, "loudnorm=I=-14.00:TP=-1.00:LRA=7.00:measured_I=-23.00:measured_TP=-3.00:"
                             "measured_LRA=4.00:measured_thresh=-33.00:offset=0.50:linear=true:print_format=summary"
                             ",aresample=48000,atrim=end=2.000000")
        self.assertEqual([write[i + 1] for i, a in enumerate(write) if a in ("-c:a", "-b:a", "-ar")],
                         ["aac", "320k", "48000"])
        self.assertEqual(got["loudness"]["before"]["integrated"], -23.0)
        self.assertEqual(got["loudness"]["after"]["integrated"], -14.1)
        self.assertEqual(got["loudness"]["target"], {"lufs": -14, "truePeak": -1.0, "range": 7.0})
        self.assertEqual(got["warnings"], [])

    def test_lufs_on_mov_uses_24_bit_pcm(self):
        src, out = os.path.join(self.dir, "src.mov"), os.path.join(self.dir, "out.mov")
        Path(src).write_bytes(b"src")
        ff = FakeFFmpeg({"src.mov": SRC_LOUD, "out.mov": OUT_LOUD})
        deliver.finish(src, out, lufs=-14, run=ff, probe=self.probe)
        write = ff.calls[1]
        self.assertEqual(write[write.index("-c:a") + 1], "pcm_s24le")
        self.assertEqual(write[write.index("-c:v") + 1], "copy")
        self.assertNotIn("320k", write)

    def test_target_range_is_the_measured_range_between_7_and_50(self):
        for measured, expected in (("3.00", "7.00"), ("12.00", "12.00"), ("60.00", "50.00")):
            with self.subTest(range=measured):
                self.ff = FakeFFmpeg({"src.mp4": {**SRC_LOUD, "input_lra": measured}, "out.mp4": OUT_LOUD})
                if os.path.exists(self.out):
                    os.remove(self.out)
                self.finish(lufs=-14)
                af = self.ff.calls[1][self.ff.calls[1].index("-af") + 1]
                self.assertIn(f"LRA={expected}", af)

    def test_source_is_only_read(self):
        self.finish(lufs=-14)
        written = [c[-1] for c in self.ff.calls]
        self.assertNotIn(self.src, written)
        self.assertEqual(Path(self.src).read_bytes(), b"src")

    def test_picture_or_length_change_is_verify_failed_and_the_file_is_kept(self):
        self.probe = FakeProbe(SRC_INFO, other={"out.mp4": {**SRC_INFO, "width": 1280}})
        with self.assertRaises(BridgeError) as ctx:
            self.finish()
        self.assertEqual(ctx.exception.code, "VERIFY_FAILED")
        self.assertEqual(ctx.exception.outcome, "committed")
        self.assertTrue(os.path.exists(self.out))
        self.assertTrue(os.path.samefile(ctx.exception.data["output"], self.out))
        self.assertIn("1280", " ".join(ctx.exception.data["reasons"]))

    def test_frame_count_and_length_are_checked(self):
        cases = (({"frames": 49}, "frame count"), ({"duration": 2.1}, "length differs"))
        for change, text in cases:
            with self.subTest(change=change):
                self.probe = FakeProbe(SRC_INFO, other={"out.mp4": {**SRC_INFO, **change}})
                with self.assertRaises(BridgeError) as ctx:
                    self.finish()
                self.assertEqual(ctx.exception.code, "VERIFY_FAILED")
                self.assertIn(text, str(ctx.exception))
                os.remove(self.out)

    def test_length_within_one_frame_and_0_05_s_passes(self):
        self.probe = FakeProbe(SRC_INFO, other={"out.mp4": {**SRC_INFO, "duration": 2.0 + 0.04 + 0.04}})
        got = self.finish()
        self.assertTrue(got["checks"]["ok"])

    def test_failed_write_leaves_nothing_behind(self):
        self.ff = FakeFFmpeg(fail=lambda cmd: "-map_metadata" in cmd)
        with self.assertRaises(BridgeError) as ctx:
            self.finish()
        self.assertEqual(ctx.exception.code, "IO_ERROR")
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual([p for p in os.listdir(self.dir) if p.startswith(".deliver-")], [])

    def test_loudness_off_target_is_a_warning_not_an_error(self):
        self.ff = FakeFFmpeg({"src.mp4": SRC_LOUD, "out.mp4": {**OUT_LOUD, "input_i": "-18.00"}})
        got = self.finish(lufs=-14)
        self.assertEqual(len(got["warnings"]), 1)
        self.assertIn("4.0 LU", got["warnings"][0])
        self.assertTrue(os.path.exists(self.out))

    def test_true_peak_over_the_limit_is_a_warning(self):
        self.ff = FakeFFmpeg({"src.mp4": SRC_LOUD, "out.mp4": {**OUT_LOUD, "input_tp": "-0.50"}})
        got = self.finish(lufs=-14)
        self.assertTrue(any("True peak" in w for w in got["warnings"]))


class PhonePlanTests(unittest.TestCase):
    def test_bitrate_is_capped_at_12_mbps_for_a_short_clip(self):
        plan = deliver._phone_plan(2.0, 1920, 1080, 30)
        self.assertEqual(plan, {"rate": 12000000, "size": (1920, 1080), "scaled": False})

    def test_long_clip_is_scaled_so_the_shorter_side_is_720(self):
        plan = deliver._phone_plan(300.0, 1920, 1080, 30)
        self.assertEqual(plan["rate"], 624000)
        self.assertEqual(plan["size"], (1280, 720))
        self.assertTrue(plan["scaled"])
        portrait = deliver._phone_plan(300.0, 1080, 1920, 30)
        self.assertEqual(portrait["size"], (720, 1280))

    def test_small_picture_is_never_upscaled(self):
        plan = deliver._phone_plan(300.0, 640, 360, 30)
        self.assertEqual(plan["size"], (640, 360))
        self.assertFalse(plan["scaled"])

    def test_too_long_names_the_longest_clip_that_fits(self):
        with self.assertRaises(BridgeError) as ctx:
            deliver._phone_plan(700.0, 1920, 1080, 30)
        self.assertEqual(ctx.exception.code, "PRECONDITION_FAILED")
        self.assertIn("472 s", str(ctx.exception))


class PhoneCopyTests(Folder):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(deliver.review, "_require_ffmpeg", return_value="ffmpeg"))
        self.probe = FakeProbe()

    def test_two_passes_then_logs_removed(self):
        ff = FakeFFmpeg()
        got = deliver.finish(self.src, self.out, phone=self.phone, run=ff, probe=self.probe)
        passes = encoder_passes(ff.calls)
        self.assertEqual(len(passes), 2)
        first, second = passes
        self.assertEqual(first[first.index("-pass") + 1], "1")
        self.assertEqual(second[second.index("-pass") + 1], "2")
        for flag, value in (("-preset", "medium"), ("-pix_fmt", "yuv420p"), ("-b:v", "12000000")):
            self.assertEqual(first[first.index(flag) + 1], value)
            self.assertEqual(second[second.index(flag) + 1], value)
        self.assertEqual(second[second.index("-c:a") + 1], "aac")
        self.assertEqual(second[second.index("-b:a") + 1], "128k")
        self.assertEqual(second[-1].endswith(".mp4"), True)
        logdir = os.path.dirname(first[first.index("-passlogfile") + 1])
        self.assertFalse(os.path.exists(logdir))
        phone = got["phone"]
        self.assertEqual(phone["videoBitrate"], 12000000)
        self.assertEqual(phone["size"], [1920, 1080])
        self.assertFalse(phone["retried"])
        self.assertEqual(phone["bytes"], 1000)
        self.assertTrue(os.path.exists(self.phone))
        self.assertEqual([p for p in os.listdir(self.dir) if p.startswith(".deliver-")], [])

    def test_over_the_limit_retries_once_with_a_lower_bitrate(self):
        ff = FakeFFmpeg(write_sizes=[1000, 600000, 400000])
        got = deliver.finish(self.src, self.out, phone=self.phone, phone_mb=0.5, run=ff, probe=self.probe)
        passes = encoder_passes(ff.calls)
        self.assertEqual(len(passes), 4)
        self.assertEqual(passes[0][passes[0].index("-b:v") + 1], "1752000")
        self.assertEqual(passes[2][passes[2].index("-b:v") + 1], "1417475")  # 1752000 * 500000 / (600000 * 1.03)
        self.assertEqual(passes[0][passes[0].index("-vf") + 1], "scale=1280:720")
        phone = got["phone"]
        self.assertTrue(phone["retried"])
        self.assertFalse(phone["overLimit"])
        self.assertEqual(phone["videoBitrate"], 1417475)
        self.assertEqual(phone["size"], [1280, 720])
        self.assertEqual(got["warnings"], [])

    def test_still_over_after_the_retry_is_a_warning_and_the_file_is_kept(self):
        ff = FakeFFmpeg(write_sizes=[1000, 600000, 600000])
        got = deliver.finish(self.src, self.out, phone=self.phone, phone_mb=0.5, run=ff, probe=self.probe)
        self.assertTrue(got["phone"]["overLimit"])
        self.assertTrue(os.path.exists(self.phone))
        self.assertTrue(any("over the 0.5 MB limit" in w for w in got["warnings"]))

    def test_metadata_is_stripped_from_the_phone_copy_too(self):
        ff = FakeFFmpeg()
        deliver.finish(self.src, self.out, phone=self.phone, run=ff, probe=self.probe)
        self.assertIn("-map_metadata", encoder_passes(ff.calls)[1])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe on PATH")
class RealFinishTests(unittest.TestCase):
    """One real run: a 2 s test pattern with a sine tone, a title tag set on the source, finished at -14 LUFS with a
    phone copy. The source keeps its tag; the output must not have it."""

    def test_real_ffmpeg_loudness_frames_metadata_and_phone_copy(self):
        folder = tempfile.mkdtemp(prefix="deliver-real-")
        self.addCleanup(shutil.rmtree, folder, True)
        src, out, phone = (os.path.join(folder, n) for n in ("render.mp4", "delivered.mp4", "phone.mp4"))
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=size=320x240:rate=25:duration=2", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-metadata", "title=secret", src],
                       check=True)
        got = deliver.finish(src, out, lufs=-14, phone=phone)
        self.assertIsNotNone(got["loudness"]["after"]["integrated"])
        self.assertLessEqual(abs(got["loudness"]["after"]["integrated"] + 14), 0.6, got["warnings"])
        info = media.probe_media(out)
        self.assertEqual((info["width"], info["height"], info["frames"]), (320, 240, 50))
        self.assertTrue(got["checks"]["ok"])
        dumped = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", out],
                                capture_output=True, text=True, check=True).stdout
        self.assertNotIn("secret", dumped)
        self.assertIn("secret", subprocess.run(["ffprobe", "-v", "error", "-show_format", "-of", "json", src],
                                               capture_output=True, text=True, check=True).stdout)
        self.assertLessEqual(os.path.getsize(phone), 30_000_000)
        self.assertAlmostEqual(media.probe_media(phone)["duration"], 2.0, delta=0.2)
        self.assertEqual(got["phone"]["size"], [320, 240])


if __name__ == "__main__":
    unittest.main()
