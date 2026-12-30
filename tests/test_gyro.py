"""gyro_stabilize: the Sony rtmd reader (ppro_bridge.gyro) on made-up packets, and the command against the fake panel
with Gyroflow and the program picture stood in for. Nothing here touches Premiere, Gyroflow or a camera file."""

import helpers  # noqa: F401  (first: points PPRO_BRIDGE_URL at a dead port)

import contextlib
import io
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import BridgeError

from ppro_bridge import assist, cli, gyro, ops, spec

try:
    import numpy as np
except ImportError:
    np = None


def item(tag: int, value: bytes) -> bytes:
    return struct.pack(">HH", tag, len(value)) + value


def kl_set(*items_: bytes) -> bytes:
    body = b"".join(items_)
    return gyro.UL + b"\x02\x53\x01\x01\x0c\x02\x01\x01\x7f\x01\x00\x00" + b"\x83" + len(body).to_bytes(3, "big") + body


def packet(samples, *, scale=70.0, rate=2000, focal=0xbdac, exposure=15625, readout=12992, ibis=True) -> bytes:
    data = struct.pack(">II", len(samples), 6) + b"".join(struct.pack(">hhh", *s) for s in samples)
    lens = kl_set(item(0x8000, b"\xbf\xff"), item(gyro.FOCAL, struct.pack(">H", focal)))
    imu = kl_set(item(gyro.GYRO_RATE, struct.pack(">I", rate)), item(gyro.GYRO_SCALE, struct.pack(">f", scale)),
                 item(0xe437, struct.pack(">i", -3000)), item(gyro.GYRO, data))
    cam = kl_set(item(gyro.STABILISER, b"\x01" if ibis else b"\x00"), item(gyro.EXPOSURE, struct.pack(">I", exposure)),
                 item(gyro.READOUT, struct.pack(">I", readout)))
    body = b"\x00\x1c\x01\x00" + bytes(24) + lens + imu + cam
    return body + bytes(19456 - len(body))


@unittest.skipIf(np is None, "numpy is not installed")
class ReaderTest(unittest.TestCase):
    def test_tags_units_and_the_lens(self):
        packets = [packet([(70, -140, 7)] * 33), packet([(0, 0, 0)] * 34)]
        m = gyro.read_motion("no such file.MP4", packets=packets)
        self.assertEqual((m["rate"], m["frames"], m["gyro"].shape), (2000, 2, (67, 3)))
        self.assertEqual(list(m["gyro"][0]), [1.0, -2.0, 0.1])  # raw / 70 = degrees per second
        self.assertEqual(gyro.summary(m), {"camera": None, "lens": None, "focalMm": 35.0, "gyroHz": 2000,
                                           "shutter": "1/64 s", "readoutMs": 12.99, "inBodyStabiliser": True})

    def test_damaged_packets_never_raise(self):
        good = packet([(1, 2, 3)] * 33)
        end = good.rstrip(b"\0")
        for cut in range(0, len(end), 7):
            gyro.read_motion("no such file.MP4", packets=[good[:cut]])
            gyro.read_motion("no such file.MP4", packets=[good, good[:cut]])
        for tag in (gyro.GYRO_RATE, gyro.GYRO_SCALE):
            whole, short = struct.pack(">HH", tag, 4), struct.pack(">HH", tag, 1)
            self.assertIsNone(gyro.read_motion("no such file.MP4", packets=[good.replace(whole, short, 1)]))

    def test_no_gyro_is_none(self):
        bare = b"\x00\x1c\x01\x00" + bytes(24) + kl_set(item(0x8000, b"\xbf\xff"))
        self.assertIsNone(gyro.read_motion("x.MP4", packets=[bare]))
        self.assertIsNone(gyro.read_motion("x.MP4", packets=[]))

    def test_focal_length_codes_measured_on_the_a7cr(self):
        for code, mm in ((0xc1f4, 50.0), (0xbdac, 35.0), (0xc5dc, 150.0), (0xc28a, 65.0)):
            self.assertEqual(gyro.focal_mm(struct.pack(">H", code)), mm)
        self.assertIsNone(gyro.focal_mm(b""))

    def test_shake_is_the_hand_not_the_framing(self):
        rate, t = 2000, np.arange(20 * 2000) / 2000
        amp = math.radians(0.1)  # 0.1 degree of 5 Hz shake
        shaky = np.zeros((len(t), 3))
        shaky[:, 0] = np.degrees(amp * 2 * math.pi * 5 * np.cos(2 * math.pi * 5 * t))  # degrees per second
        px_per_rad = 36.0 / 36.0 * 1920
        s = gyro.shake(shaky, rate, 36.0, 1920)
        self.assertAlmostEqual(s["px"], amp / math.sqrt(2) * px_per_rad, delta=0.5)
        self.assertEqual(len(s["perSecondPx"]), 20)
        turn = np.zeros((len(t), 3))
        turn[:, 1] = 10.0  # a steady 10 degree/s pan: framing, not shake
        self.assertLess(gyro.shake(turn, rate, 36.0, 1920)["px"], 0.5)
        self.assertIsNone(gyro.shake(shaky, rate, 36.0, 1920, 5.0, 5.5)["px"])
        part = gyro.shake(shaky, rate, 36.0, 1920, 4.0, 8.0)
        self.assertAlmostEqual(part["px"], s["px"], delta=0.5)
        self.assertEqual(part["worstAt"], 4.0)


class GyroflowTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="pab_gyroflow_"))
        self.exe = self.dir / "app" / "Gyroflow.exe"
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"")

    def test_where_it_is_looked_for(self):
        other = self.dir / "other" / "Gyroflow.exe"
        other.parent.mkdir()
        other.write_bytes(b"")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(gyro.find_gyroflow(str(self.exe.parent), environ={}), str(self.exe))
            self.assertEqual(gyro.find_gyroflow(None, {gyro.SETTING: str(other)}, {gyro.ENV: str(self.exe)}), str(self.exe))
            self.assertEqual(gyro.find_gyroflow(None, {gyro.SETTING: str(other)}, {}), str(other))
            self.assertEqual(gyro.find_gyroflow(None, {}, {"ProgramFiles": str(self.dir / "pf")}), None)
            (self.dir / "pf" / "Gyroflow").mkdir(parents=True)
            (self.dir / "pf" / "Gyroflow" / "Gyroflow.exe").write_bytes(b"")
            self.assertTrue(gyro.find_gyroflow(None, {}, {"ProgramFiles": str(self.dir / "pf")}).endswith("Gyroflow.exe"))
            self.assertIsNone(gyro.find_gyroflow(str(self.dir / "missing" / "Gyroflow.exe"), {}, {}))

    def test_the_current_folder_is_not_searched(self):
        with mock.patch.object(gyro.shutil, "which", return_value="gyroflow.EXE"), \
                mock.patch.object(gyro.Path, "is_file", return_value=True):
            self.assertIsNone(gyro.find_gyroflow(None, {}, {}))

    def test_no_other_program_is_ever_run(self):
        other = self.dir / "tool.exe"
        other.write_bytes(b"")
        with mock.patch.object(gyro.shutil, "which", return_value=None):
            with self.assertRaises(BridgeError) as cm:
                gyro.find_gyroflow(str(other), {}, {})
            self.assertEqual(cm.exception.code, "BAD_PARAMS")
            self.assertIsNone(gyro.find_gyroflow(None, {gyro.SETTING: str(other)}, {gyro.ENV: str(other)}))

    def test_names_never_overwrite_another_setting(self):
        self.assertEqual(gyro.output_path("D:" "/shots/C1601.MP4"), Path("D:" "/shots/stabilised/C1601_gyro.mov"))
        self.assertEqual(gyro.output_path("D:" "/shots/C1601.MP4", "E:" "/out", 0.3, 110), Path("E:" "/out/C1601_gyro_s30_z110.mov"))
        for name, yes in (("C1601_gyro.mov", True), ("C1601_gyro_s30_z110.mov", True), ("C1601.MP4", False),
                          ("gyro_shot.mp4", False)):
            self.assertEqual(gyro.is_stabilised("D:" "/shots/" + name), yes, name)

    def test_the_command_line(self):
        args = gyro.render_args(str(self.exe), "D:" "/shots/C1601.MP4", Path("D:" "/shots/stabilised/C1601_gyro.mov"), 0.3, 110)
        params, preset = json.loads(args[args.index("-p") + 1]), json.loads(args[args.index("--preset") + 1])
        self.assertEqual((params["codec"], params["codec_options"], params["pixel_format"], params["audio"]),
                         ("ProRes", "ProRes 422 HQ", "YUV422P10LE", False))
        self.assertTrue(params["preserve_other_tracks"])
        self.assertEqual(preset["stabilization"], {"max_zoom": 110.0, "smoothing_params": [{"name": "smoothness", "value": 0.3}]})
        self.assertIn("-f", args)
        self.assertEqual(args[args.index("--export-project") + 1], "4")

    def test_a_failed_render_says_why(self):
        def run(args, **kw):
            return mock.Mock(returncode=1, stdout="", stderr="\x1b[31m[ERROR] Pixel format P210LE is not supported\n")
        with self.assertRaises(BridgeError) as cm:
            gyro.render(str(self.exe), "D:" "/shots/C1601.MP4", self.dir / "out" / "x.mov", 0.5, 130, run=run)
        self.assertEqual(cm.exception.code, "RENDER_FAILED")
        self.assertIn("P210LE", str(cm.exception))

    def test_same_frames(self):
        src = {"frames": 3420, "width": 1080, "height": 1920, "fps": 59.94}
        self.assertIsNone(gyro.same_frames(src, dict(src)))
        self.assertIn("frames", gyro.same_frames(src, dict(src, frames=3419)))
        self.assertIn("width", gyro.same_frames(src, dict(src, width=1920, height=1080)))
        self.assertIsNotNone(gyro.same_frames(src, {}))


@unittest.skipIf(np is None, "numpy is not installed")
class GyroStabilizeTest(unittest.TestCase):
    def setUp(self):
        self.rpc, self.fake, self.calls = helpers.fake_rpc()
        self.addCleanup(self.fake.reset)
        self.dir = Path(tempfile.mkdtemp(prefix="pab_gyro_job_"))
        self.camera = self.dir / "C1601.MP4"
        self.camera.write_bytes(b"camera")
        self.fps = 60000 / 1001
        clip = {"name": "C1601.MP4", "start": self.at(2), "end": self.at(8), "inPoint": 2.0, "outPoint": 8.0,
                "mediaPath": str(self.camera)}
        self.fake.STATE["items"].append({"name": "C1601.MP4", "bin": "", "mediaPath": str(self.camera),
                                         "hasTranscript": False, "duration": 57.0})
        self.fake.STATE["video"] = [[clip], [], []]
        self.info = {"frames": 3420, "width": 1080, "height": 1920, "fps": 59.94, "duration": 57.057,
                     "hasVideo": True, "hasAudio": True}
        self.rendered, self.remembered = [], []
        t = np.arange(57 * 2000) / 2000
        g = np.zeros((len(t), 3))
        g[:, 0] = 3.0 * np.sin(2 * np.pi * 5 * t)
        self.motion = {"gyro": g, "rate": 2000, "frames": 3420, "focalMm": 35.0, "exposureUs": 15625,
                       "readoutUs": 12992, "inBodyStabiliser": True, "camera": "ILCE-7CR", "lens": "FE 35mm F1.4 GM"}
        self.exe = self.dir / "Gyroflow.exe"
        self.exe.write_bytes(b"")

    def at(self, t):
        return round(t * self.fps) / self.fps

    def probe(self, path):
        if path and Path(path).name.endswith(".mov"):
            return dict(self.info, hasAudio=False) if Path(path).is_file() else {}
        return dict(self.info)

    def render(self, exe, media, out, smoothness, max_zoom, duration=None):
        self.rendered.append((exe, media, out.name, smoothness, max_zoom))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"render")
        return {"seconds": 1.0, "project": None}

    def test_only_the_used_part_is_kept_and_steady_clips_are_left_alone(self):
        def finish(whole, out, frames, fps, to_video):
            self.assertTrue(whole.is_file())
            self.cut = frames
            out.write_bytes(b"part")

        def probe(path):
            info = self.probe(path)
            return dict(info, frames=self.cut[1] - self.cut[0], duration=(self.cut[1] - self.cut[0]) / 59.94) \
                if info and "_f" in Path(path).stem else info
        out = self.run_it(track="V1", at=4, gyroflow=str(self.exe), handles=1.0, patch={"finisher": finish, "is_full": lambda m: False}, probe_media=probe)
        self.assertEqual(self.cut, (59, 540))  # 2-8 s of the camera file and a second on each side
        self.assertEqual(out["files"][0]["keptFrames"], [59, 540])
        folder = self.dir / "stabilised"
        self.assertEqual([p.name for p in folder.glob("*.mov")], ["C1601_gyro_f59-540.mov"])  # the whole render is gone
        clip = self.fake.STATE["video"][0][0]
        self.assertAlmostEqual(clip["inPoint"], 2.0 - 59 / 59.94, delta=0.02)
        self.assertAlmostEqual(clip["end"] - clip["start"], 6.0, delta=0.02)

    def test_a_whole_render_from_before_is_used_and_kept(self):
        whole = self.dir / "stabilised" / "C1601_gyro.mov"
        whole.parent.mkdir()
        whole.write_bytes(b"render from before")
        out = self.run_it(track="V1", at=4, gyroflow=str(self.exe),
                          patch={"is_full": lambda m: True, "finisher": lambda w, o, f, fps, tv: o.write_bytes(b"tv")})
        self.assertEqual(self.rendered, [])
        self.assertEqual(sorted(p.name for p in whole.parent.glob("*.mov")), ["C1601_gyro.mov", "C1601_gyro_tv.mov"])
        self.assertEqual(out["swapped"][0]["with"], "Stabilised/C1601_gyro_tv.mov")

    def test_another_camera_with_motion_data_is_stabilised_without_a_shake_figure(self):
        patch = {"motion": lambda path: None, "ask": lambda exe, m: {"camera": "GoPro HERO11", "hasMotion": True}}
        plan = self.run_it(track="V1", at=4, gyroflow=str(self.exe), dry_run=True, skip_under=3.0, patch=patch)
        self.assertEqual((plan["files"][0]["camera"], plan["files"][0]["clips"][0]["shakePx"]), ("GoPro HERO11", None))
        self.assertEqual(plan["skippedSteady"], [])  # not measured is not steady
        out = self.run_it(track="V1", at=4, gyroflow=str(self.exe), patch=patch)
        self.assertEqual(len(out["swapped"]), 1)

    def test_steady_clips_are_skipped_when_asked(self):
        out = self.run_it(track="V1", at=4, gyroflow=str(self.exe), skip_under=1000.0)
        self.assertEqual((out["swapped"], len(out["skippedSteady"]), self.rendered), ([], 1, []))

    def run_it(self, **kw):
        patches = {"motion": lambda path: None if "nogyro" in str(path) else self.motion, "renderer": self.render,
                   "picture": lambda name, at: None, "settings": {},
                   "remember": lambda k, v: self.remembered.append((k, v)), "is_full": lambda m: False,
                   "ask": lambda exe, m: {"camera": None, "hasMotion": False}}
        patches.update(kw.pop("patch", {}))
        real = assist.gyro_stabilize

        def wrapped(rpc, **a):
            return real(rpc, **dict(a, **patches))
        with mock.patch.object(assist, "gyro_stabilize", wrapped):
            return ops.gyro_stabilize(self.rpc, **dict({"probe_media": self.probe}, **kw))

    def writes(self):
        return [a for a, p in self.calls if (spec.action(a) or {}).get("kind") == "write" and not p.get("dryRun")]

    def test_renders_once_imports_and_swaps_in_keeping_the_range(self):
        out = self.run_it(track="V1", at=4, gyroflow=str(self.exe))
        self.assertEqual(self.rendered, [(str(self.exe), str(self.camera), "C1601_gyro.mov", 0.5, 130.0)])
        self.assertTrue((self.dir / "stabilised" / "C1601_gyro.mov").is_file())
        clips = self.fake.STATE["video"][0]
        self.assertEqual([c["name"] for c in clips], ["C1601_gyro.mov"])
        self.assertAlmostEqual(clips[0]["inPoint"], 2.0, places=3)
        self.assertAlmostEqual(clips[0]["start"], self.at(2), places=4)
        self.assertEqual(out["swapped"][0]["with"], "Stabilised/C1601_gyro.mov")
        self.assertEqual(out["files"][0]["lens"], "FE 35mm F1.4 GM")
        self.assertGreater(out["files"][0]["clips"][0]["shakePx"], 1)
        self.assertEqual(self.remembered, [(gyro.SETTING, str(self.exe))])
        self.assertEqual(out["unchecked"], ["C1601.MP4"])  # no program picture in the fake
        self.assertTrue(out["baked"])
        self.assertLessEqual({a for a, _ in self.calls}, set(spec.command("gyro_stabilize")["calls"]) | {"ping"})

    def test_a_second_run_reuses_the_render_and_the_item(self):
        self.run_it(track="V1", at=4, gyroflow=str(self.exe))
        self.fake.STATE["video"][0][0].update(name="C1601.MP4", mediaPath=str(self.camera))
        self.rendered.clear()
        out = self.run_it(track="V1", at=4, gyroflow=str(self.exe))
        self.assertEqual(self.rendered, [])
        self.assertTrue(out["files"][0]["reuse"])
        self.assertEqual(sum(1 for i in self.fake.STATE["items"] if i["name"] == "C1601_gyro.mov"), 1)

    def test_a_render_with_sound_is_made_again_picture_only(self):
        out = self.dir / "stabilised" / "C1601_gyro.mov"
        out.parent.mkdir()
        out.write_bytes(b"made by hand, with sound")
        sound = lambda path: dict(self.info)  # noqa: E731  (hasAudio True for the old render too)
        with mock.patch.object(self, "probe", sound):
            self.assertFalse(self.run_it(track="V1", at=4, dry_run=True, gyroflow=str(self.exe))["files"][0]["reuse"])
        self.assertTrue(self.run_it(track="V1", at=4, dry_run=True, gyroflow=str(self.exe))["files"][0]["reuse"])

    def test_a_sequence_switched_from_elsewhere_stops_it_before_writing_there(self):
        clip = dict(self.fake.STATE["video"][0][0])
        self.fake.STATE["video"][0] = [dict(clip, end=self.at(5), outPoint=5.0),
                                       dict(clip, start=self.at(5), end=self.at(8), inPoint=20.0, outPoint=23.0)]
        real, writes = self.rpc, []

        def rpc(action, params=None):  # after the first swap another client switches Premiere to another sequence
            data = real(action, params)
            if action == "insert_clip":
                writes.append(action)
            if action == "get_sequence" and writes:
                data = dict(data, name="Another cut", guid="other")
            return data
        with mock.patch.object(self, "rpc", rpc), self.assertRaises(BridgeError) as cm:
            self.run_it(track="V1", from_s=1, to_s=9, gyroflow=str(self.exe))
        self.assertEqual((cm.exception.code, cm.exception.outcome), ("SEQUENCE_MISMATCH", "partial"))
        self.assertEqual(len(cm.exception.data["completed"]), 2)  # the import and the first swap
        self.assertEqual([c["name"] for c in self.fake.STATE["video"][0]], ["C1601_gyro.mov", "C1601.MP4"])

    def test_dry_run_reads_and_changes_nothing(self):
        out = self.run_it(track="V1", at=4, dry_run=True, gyroflow=str(self.exe))
        self.assertTrue(out["dryRun"])
        self.assertEqual(out["files"][0]["estimateSeconds"], 143)
        self.assertEqual(out["files"][0]["estimateGB"], 3.3)  # measured: 3.31 GB for this clip
        self.assertEqual((self.rendered, self.writes()), ([], []))

    def refused(self, code, **kw):
        with self.assertRaises(BridgeError) as cm:
            self.run_it(**kw)
        self.assertEqual((cm.exception.code, cm.exception.outcome), (code, "not_committed"), str(cm.exception))
        self.assertEqual((self.rendered, self.writes()), ([], []))
        return cm.exception

    def test_refusals(self):
        self.refused("BAD_PARAMS", track="A1", at=4)
        self.refused("BAD_PARAMS", track="V1")
        self.refused("NOT_FOUND", track="V1", at=30)
        self.refused("BAD_PARAMS", track="V1", at=4, smoothness=2)
        self.refused("BAD_PARAMS", track="V1", at=4, max_zoom=90)
        with mock.patch.object(gyro, "find_gyroflow", return_value=None):
            self.refused("MISSING_DEPENDENCY", track="V1", at=4)
        self.fake.STATE["video"][0][0]["mediaPath"] = str(self.dir / "nogyro.MP4")
        self.assertEqual(self.refused("NO_MOTION_DATA", track="V1", at=4, gyroflow=str(self.exe)).data["files"], ["nogyro.MP4"])
        self.fake.STATE["video"][0][0]["mediaPath"] = str(self.dir / "stabilised" / "C1601_gyro.mov")
        self.refused("PRECONDITION_FAILED", track="V1", at=4, gyroflow=str(self.exe))

    def test_a_render_that_does_not_match_swaps_nothing(self):
        def probe(path):
            return dict(self.info, frames=3000, hasAudio=False) if str(path).endswith(".mov") else dict(self.info)
        with mock.patch.object(self, "probe", probe), self.assertRaises(BridgeError) as cm:
            self.run_it(track="V1", at=4, gyroflow=str(self.exe))
        self.assertEqual((cm.exception.code, cm.exception.outcome), ("VERIFY_FAILED", "not_committed"))
        self.assertIn("frames is 3000", str(cm.exception))
        self.assertEqual(self.fake.STATE["video"][0][0]["name"], "C1601.MP4")
        self.assertEqual(self.writes(), [])

    def test_levels_apart_sees_a_darker_picture_through_the_zoom(self):
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest("OpenCV is not installed")
        rng = np.random.default_rng(1)
        before = (rng.random((480, 270)) * 200).astype(np.uint8)
        before = np.kron(before[::4, ::4], np.ones((4, 4), np.uint8))[:480, :270]
        import cv2
        M = cv2.getRotationMatrix2D((135, 240), 1.0, 1.2)
        after = cv2.warpAffine(before, M, (270, 480))
        same = assist.levels_apart(before, after)
        self.assertLess(abs(same["shift"]), 2)
        self.assertAlmostEqual(same["zoom"], 1.2, delta=0.02)
        captioned = [x.copy() for x in (before, after)]
        for x in captioned:  # the same caption on a track above, in both pictures
            x[300:340, 20:250] = 255
            x[305:335:6, 30:240] = 0
        covered = assist.levels_apart(*captioned)
        self.assertAlmostEqual(covered["zoom"], 1.2, delta=0.02)
        self.assertLess(abs(covered["shift"]), 2)
        darker = assist.levels_apart(before, np.clip(after.astype(int) - 30, 0, 255).astype(np.uint8))
        self.assertLess(darker["shift"], -LEVEL_GAP)
        self.assertIsNone(assist.levels_apart(None, after))
        still = assist.levels_apart(before, before.copy())  # a shot that was steady already
        self.assertEqual((still["shift"], still["apart"]), (0.0, 0.0))


class FinishTest(unittest.TestCase):
    """The part of a render that is kept, its levels, and other cameras' files."""

    INFO = {"fps": 50.0, "frames": 1000}

    def test_the_used_frames_with_handles(self):
        clips = [{"inPoint": 4.0, "outPoint": 5.0}, {"inPoint": 7.0, "outPoint": 8.0}]
        self.assertEqual(gyro.used_frames(clips, 1.0, self.INFO), (150, 450))
        self.assertEqual(gyro.used_frames(clips, 5.0, self.INFO), (0, 650))
        self.assertIsNone(gyro.used_frames(clips, 60.0, self.INFO))  # nearly all of it: the render stays whole
        self.assertIsNone(gyro.used_frames(clips, 1.0, {"fps": 50.0}))
        self.assertIsNone(gyro.used_frames([{"inPoint": 0.0, "outPoint": None}], 1.0, self.INFO))

    def test_names_say_what_the_file_is_and_are_never_input_again(self):
        whole = Path("D:" "/x/C1_gyro_s30_z115.mov")
        for frames, tv, name in ((None, False, "C1_gyro_s30_z115.mov"), ((5, 90), False, "C1_gyro_s30_z115_f5-90.mov"),
                                 (None, True, "C1_gyro_s30_z115_tv.mov"), ((5, 90), True, "C1_gyro_s30_z115_f5-90_tv.mov")):
            out = gyro.final_path(whole, frames, tv)
            self.assertEqual(out.name, name)
            self.assertTrue(gyro.is_stabilised(str(out)))
        self.assertFalse(gyro.is_stabilised("D:" "/x/C1_f5-90.mov"))

    @unittest.skipUnless(shutil.which("ffmpeg") and np is not None, "needs ffmpeg and numpy")
    def test_the_cut_is_frame_exact_and_full_range_becomes_video_range(self):
        def frames(path, extra=()):
            return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), *extra, "-f", "framemd5", "-"],
                                  capture_output=True, text=True).stdout.split("\n")
        hashes = lambda lines: [x.split(",")[-1].strip() for x in lines if x and not x.startswith("#")]  # noqa: E731
        with tempfile.TemporaryDirectory() as tmp:
            whole, part, tv = (Path(tmp) / n for n in ("w.mov", "p.mov", "t.mov"))
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=60000/1001:d=1", "-c:v",
                            "prores_ks", "-pix_fmt", "yuv422p10le", str(whole)], check=True)
            fps = 60000 / 1001
            gyro.finish_render(whole, part, (20, 41), fps, False)
            self.assertEqual(hashes(frames(part)), hashes(frames(whole))[20:41])
            gyro.finish_render(whole, tv, (20, 41), fps, True)
            luma = lambda p, n: np.frombuffer(subprocess.run(  # noqa: E731
                ["ffmpeg", "-v", "error", "-i", str(p), "-vf", f"select=eq(n\\,{n}),extractplanes=y", "-frames:v", "1", "-f",
                 "rawvideo", "-"], capture_output=True).stdout, "<u2").astype(float)
            self.assertEqual(len(hashes(frames(tv))), 21)
            for n in (0, 20):
                want = 64 + luma(whole, 20 + n) * 876 / 1023
                self.assertLess(abs(luma(tv, n) - want).mean(), 4)  # 10-bit codes

    def test_gyroflow_is_asked_about_other_cameras(self):
        def ran(size, camera="GoPro HERO11"):
            def run(args, **kw):
                out = Path(json.loads(args[args.index("-p") + 1])["output_path"]).with_suffix(".gyroflow")
                out.write_text(json.dumps({"gyro_source": {"detected_source": camera, "file_metadata": "x" * size}}))
            return run
        self.assertEqual(gyro.ask_gyroflow("g.exe", "a.mp4", run=ran(90000)), {"camera": "GoPro HERO11", "hasMotion": True})
        self.assertEqual(gyro.ask_gyroflow("g.exe", "a.mp4", run=ran(713, "DJI OsmoPocket3")),
                         {"camera": "DJI OsmoPocket3", "hasMotion": False})
        self.assertEqual(gyro.ask_gyroflow("no such.exe", "a.mp4"), {"camera": None, "hasMotion": False})


LEVEL_GAP = assist.LEVELS_SHIFT


class RegistrationTest(unittest.TestCase):
    def test_cli_and_spec(self):
        rpc, fake, _ = helpers.fake_rpc()
        self.addCleanup(fake.reset)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["gyro_stabilize", "--track", "A1", "--at", "3"], rpc=rpc), 1)
        self.assertEqual(json.loads(out.getvalue())["code"], "BAD_PARAMS")
        command = spec.command("gyro_stabilize")
        self.assertEqual((command["kind"], command["dryRun"], command["requirePanel"]), ("write", True, True))


if __name__ == "__main__":
    unittest.main()
