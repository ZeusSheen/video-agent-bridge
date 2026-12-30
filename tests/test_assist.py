"""auto_reframe, track_blur and sync_clips (ppro_bridge.assist): the geometry and the following on made-up pictures and
sounds, and the commands against the fake panel. Nothing here touches Premiere or a media file."""

import helpers  # noqa: F401  (first: points PPRO_BRIDGE_URL at a dead port)

import contextlib
import io
import json
import unittest
from unittest import mock

from helpers import BridgeError

from ppro_bridge import assist, cli, ops, spec

try:
    import numpy as np
except ImportError:
    np = None
try:
    import cv2
except ImportError:
    cv2 = None

SIZE = (1080, 1920)
MEDIA = {"width": 1080, "height": 1920, "duration": 60.0, "hasVideo": True, "hasAudio": True}


def motion(position=(.5, .5), scale=100, rotation=0, keys=None, anchor=(.5, .5)):
    p = [{"index": 0, "value": list(position)}, {"index": 1, "value": scale}, {"index": 2, "value": 100},
         {"index": 3, "value": True}, {"index": 4, "value": rotation}, {"index": 5, "value": list(anchor)}]
    if keys:
        p[1]["keyframes"] = [{"t": t, "value": v} for t, v in keys]
    return {"matchName": assist.MOTION, "params": p}


class GeometryTest(unittest.TestCase):
    def test_value_at_is_linear_between_keys_and_flat_outside(self):
        param = {"value": 1, "keyframes": [{"t": 1, "value": [0, 10]}, {"t": 3, "value": [4, 20]}]}
        self.assertEqual(assist.value_at(param, 0, None), [0, 10])
        self.assertEqual(assist.value_at(param, 2, None), [2, 15])
        self.assertEqual(assist.value_at(param, 9, None), [4, 20])
        self.assertEqual(assist.value_at({"value": 7}, 5, 1), 7)
        self.assertEqual(assist.value_at({}, 5, 1), 1)

    def test_placement_matches_what_premiere_rendered(self):
        """Measured on 27.2 (17 Dec 2026): a 1920x1080 picture in a 1080x1920 sequence, crop Position (0.1, 0.1)."""
        for m, flip, want in ((motion(), False, (.678, .556)), (motion(), True, (.322, .556)),
                              (motion(scale=200), False, (.856, .6125)),
                              (motion((.35, .5), 200), False, (.706, .6125)),
                              (motion((.35, .5), 200), True, (-.006, .6125))):
            chain = [m] + ([{"matchName": "AE.ADBE Horizontal Flip", "params": []}] if flip else [])
            place = assist.Placement(chain, (1920, 1080), SIZE)
            got = place.to_frame((.6, .6), 0)
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, delta=.002)
            for g, w in zip(place.to_footage(got, 0), (.6, .6)):
                self.assertAlmostEqual(g, w)

    def test_a_push_in_uses_the_scale_at_that_time(self):
        place = assist.Placement([motion(keys=[(0, 100), (10, 200)])], SIZE, SIZE)
        self.assertEqual(place.to_frame((.6, .5), 0), [.6, .5])
        self.assertAlmostEqual(place.to_frame((.6, .5), 10)[0], .7)

    def test_what_moves_the_picture_is_refused(self):
        for chain, word in (([motion(rotation=3)], "rotated"),
                            ([motion(), {"matchName": assist.REFRAME, "displayName": "Auto Reframe"}], "Auto Reframe"),
                            ([motion(), {"matchName": "AE.ADBE Geometry2"}], "AE.ADBE Geometry2")):
            with self.assertRaises(BridgeError) as cm:
                assist.Placement(chain, SIZE, SIZE)
            self.assertEqual((cm.exception.code, cm.exception.outcome), ("UNSUPPORTED", "not_committed"))
            self.assertIn(word, str(cm.exception))

    def test_the_circle_goes_round_the_corners_of_the_box(self):
        self.assertEqual(assist.circle_size(300, 400, 1920, 1), round(100 * 500 / 1920, 2))
        self.assertEqual(assist.circle_size(3000, 4000, 1920, 1), 100)

    def test_thin_keys_keeps_the_corners_only(self):
        pts = [(i, float(min(i, 10)), 0.0) for i in range(21)]
        self.assertEqual([p[0] for p in assist.thin_keys(pts, .01)], [0, 10, 20])
        self.assertEqual(assist.thin_keys(pts[:2], 1), pts[:2])


@unittest.skipUnless(np is not None and cv2 is not None, "needs OpenCV and numpy")
class TrackBoxTest(unittest.TestCase):
    """A patch of its own texture moving over another texture."""

    def pictures(self, path, size=(180, 320), patch=36, hide=(), seed=1):
        rng = np.random.default_rng(seed)
        w, h = size
        back = cv2.GaussianBlur(rng.integers(0, 255, (h, w), np.uint8), (0, 0), 2)
        tex = cv2.GaussianBlur(rng.integers(0, 255, (patch, patch), np.uint8), (0, 0), 1.2)
        out = []
        for i, (x, y, s) in enumerate(path):
            im = np.pad(back, 200, mode="reflect")
            n = round(patch * s)
            if i not in hide:
                x0, y0 = round(x - n / 2) + 200, round(y - n / 2) + 200
                im[max(0, y0):y0 + n, max(0, x0):x0 + n] = cv2.resize(tex, (n, n))[max(0, -y0):, max(0, -x0):]
            out.append(im[200:200 + h, 200:200 + w])
        return np.stack(out)

    def test_follows_both_ways_and_in_size(self):
        path = [(40 + 2 * i, 80 + 3 * i, 1 + .01 * i) for i in range(40)]
        points, lost, left = assist.track_box(self.pictures(path), 15, (*path[15][:2], 41, 41))
        self.assertEqual((lost, left), ({"before": None, "after": None},) * 2)
        self.assertEqual([p[0] for p in points], list(range(40)))
        for i, x, y, _, _ in points:
            self.assertLess(abs(x - path[i][0]) + abs(y - path[i][1]), 5, i)
        self.assertGreater(points[-1][3], points[0][3] * 1.2)

    def test_picks_it_up_again_after_a_short_gap_and_gives_up_after_a_long_one(self):
        path = [(60 + i, 100, 1) for i in range(50)]
        points, lost, _ = assist.track_box(self.pictures(path, hide=range(20, 26)), 5, (65, 100, 36, 36), gap=8)
        self.assertEqual(lost, {"before": None, "after": None})
        self.assertFalse({p[0] for p in points} & set(range(20, 26)))
        points, lost, left = assist.track_box(self.pictures(path, hide=range(20, 50)), 5, (65, 100, 36, 36), gap=8)
        self.assertEqual((lost["after"], left["after"]), (19, None))

    def test_leaving_the_picture_is_not_losing_it(self):
        path = [(100, 200 + 6 * i, 1) for i in range(40)]
        points, lost, left = assist.track_box(self.pictures(path), 2, (100, 212, 36, 36))
        self.assertEqual(lost, {"before": None, "after": None})
        self.assertIsNotNone(left["after"])
        self.assertGreater(points[-1][2], 320 + 18, "the points carry it out of the picture")

    def test_hidden_at_the_edge_and_seen_again_is_lost(self):
        """Near the edge and moving to it, covered, then back: a blur sliding out would show what it should hide."""
        path = [(100, 200 + 4 * i, 1) for i in range(20)] + [(100, 280, 1)] * 40
        points, lost, left = assist.track_box(self.pictures(path, hide=range(20, 40)), 2, (100, 208, 36, 36))
        self.assertEqual((lost["after"], left["after"]), (19, None))
        self.assertEqual(points[-1][0], 19)

    def test_a_flat_or_empty_box_is_refused(self):
        flat = np.full((5, 320, 180), 120, np.uint8)
        for box, code in (((90, 100, 40, 40), "PRECONDITION_FAILED"), ((90, 100, 3, 3), "BAD_PARAMS"),
                          ((900, 100, 40, 40), "BAD_PARAMS")):
            with self.assertRaises(BridgeError) as cm:
                assist.track_box(flat, 2, box)
            self.assertEqual(cm.exception.code, code)

    def test_still_sharp_sees_a_blur_that_covers_only_a_part(self):
        rng = np.random.default_rng(3)
        old = rng.integers(0, 255, (300, 300), np.uint8)
        soft = cv2.GaussianBlur(old, (0, 0), 8)
        half = soft.copy()
        half[:, 200:] = old[:, 200:]
        box = (.1, .1, .9, .9)
        self.assertIs(assist.still_sharp(old, soft, box)[0], False)
        self.assertIs(assist.still_sharp(old, half, box)[0], True)
        self.assertIsNone(assist.still_sharp(np.full_like(old, 9), np.full_like(old, 9), box)[0])


class FakePanelCase(unittest.TestCase):
    def setUp(self):
        self.rpc, self.fake, self.calls = helpers.fake_rpc()
        self.addCleanup(self.fake.reset)
        patch = mock.patch.dict(self.fake.FILTERS, {
            assist.REFRAME: ("Auto Reframe", [(f"p{i}", [0.5, 0.5] if i in (2, 10) else 0.0) for i in range(14)]),
            assist.BLUR: ("Blur", [(f"p{i}", 0.0) for i in range(8)]),
            assist.CROP: ("Crop", [(f"p{i}", [0.0, 0.0] if i == 22 else 0.0) for i in range(25)])})
        patch.start()
        self.addCleanup(patch.stop)
        self.fps = 60000 / 1001

    def at(self, t):
        return round(t * self.fps) / self.fps

    def clip(self, name, start, end, in_point=0.0):
        s, e = self.at(start), self.at(end)
        return {"name": name, "start": s, "end": e, "inPoint": in_point, "outPoint": in_point + e - s}

    def video(self, *tracks):
        self.fake.STATE["video"] = [list(t) for t in tracks]

    def writes(self):
        return [a for a, p in self.calls if (spec.action(a) or {}).get("kind") == "write" and not p.get("dryRun")]

    def refused(self, fn, *args, code, **kw):
        with self.assertRaises(BridgeError) as cm:
            fn(self.rpc, *args, **kw)
        self.assertEqual((cm.exception.code, cm.exception.outcome), (code, "not_committed"), str(cm.exception))
        self.assertEqual(self.writes(), [])
        return cm.exception


class TrackBlurTest(FakePanelCase):
    def setUp(self):
        super().setUp()
        self.video([self.clip("interview.mp4", 0, 20, 5.0)], [self.clip("broll_city.mp4", 15, 18)], [], [])
        self.box = (.4, .4, .2, .1)
        self.kw = dict(idx=0, at=4.0, box=self.box, probe_media=lambda path: MEDIA, read=self.read, picture=self.picture)
        self.asked = []
        self.result = None
        patches = [mock.patch.object(assist, "_opencv", return_value=(None, None)),
                   mock.patch.object(assist, "track_box", side_effect=self.follow),
                   mock.patch.object(assist, "still_sharp", side_effect=lambda *a: (self.sharp, 100.0, 1.0))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.sharp = False

    def read(self, path, start, seconds, size):
        self.asked.append((path, start, seconds, size))
        return list(range(round(seconds * assist.TRACK_FPS) + 1))  # one more than asked for, as ffmpeg may

    def picture(self, name, t):
        return object()

    def follow(self, pictures, first, box):
        w, h = self.asked[-1][3]
        none = {"before": None, "after": None}
        if self.result:
            return self.result(pictures, first, box)
        return [(i, w * (.5 + .001 * i), h * .45, 1.0, .9) for i in range(len(pictures))], none, dict(none)

    def test_a_copy_on_the_free_track_above_with_keys_in_media_time(self):
        out = assist.track_blur(self.rpc, from_s=2, to_s=6, **self.kw)
        self.assertEqual((out["blurOn"], out["verified"], len(out["undoLabels"])), ("V2", True, 5))
        copy = next(c for c in self.fake.STATE["video"][1] if c["name"] == "interview.mp4")
        self.assertAlmostEqual(copy["start"], self.at(2), places=3)
        self.assertAlmostEqual(copy["end"], self.at(6), places=3)
        self.assertAlmostEqual(copy["inPoint"], 5 + self.at(2), places=3)
        self.assertEqual(len(self.fake.STATE["video"][1]), 2, "the parked copy is gone, the B-roll is untouched")
        self.assertAlmostEqual(self.asked[0][1], 5 + self.at(2), places=3)
        sent = [p for a, p in self.calls if a == "set_params"][-1]
        self.assertEqual([c["matchName"] for c in sent["components"]], [assist.BLUR, assist.CROP])
        crop = {p["index"]: p for p in sent["components"][1]["params"]}
        keys = crop[assist.CROP_POSITION]["keyframes"]
        self.assertEqual(crop[assist.CROP_POSITION]["timeBase"], "media")
        self.assertEqual(keys[0]["value"], [0.0, -0.05])
        self.assertLess(keys[-1]["t"], 5 + self.at(6), "no key past the clip's end")
        self.assertEqual(crop[assist.CROP_SHAPE]["value"], assist.CIRCLE)

    def test_a_free_lane_needs_no_parking(self):
        out = assist.track_blur(self.rpc, on=2, **self.kw)
        self.assertEqual((out["blurOn"], len(out["undoLabels"])), ("V3", 2))

    def test_lost_on_the_way_places_nothing(self):
        def lost(pictures, first, box):
            none = {"before": None, "after": None}
            return [(i, 100.0, 100.0, 1.0, .9) for i in range(90)], dict(none, after=89), none
        self.result = lost
        e = self.refused(assist.track_blur, code="PRECONDITION_FAILED", from_s=2, to_s=12, **self.kw)
        self.assertIn("--to 4.97", str(e))
        self.assertEqual(e.data["blurOn"], "V2")

    def test_dry_run_changes_nothing(self):
        out = assist.track_blur(self.rpc, from_s=2, to_s=6, dry_run=True, **self.kw)
        self.assertTrue(out["dryRun"] and out["keys"] >= 2)
        self.assertEqual(self.writes(), [])

    def test_gone_over_the_edge_is_never_called_verified(self):
        def gone(pictures, first, box):
            none = {"before": None, "after": None}
            return [(i, 100.0, 100.0, 1.0, .9) for i in range(len(pictures))], none, dict(none, after=60)
        self.result = gone
        out = assist.track_blur(self.rpc, from_s=2, to_s=6, **self.kw)
        self.assertEqual((out["verified"], out["leftPictureAt"]), (False, 4.0))
        self.assertIn("turning away", out["warning"])

    def test_a_blur_in_the_wrong_place_fails(self):
        self.sharp = True
        with self.assertRaises(BridgeError) as cm:
            assist.track_blur(self.rpc, from_s=2, to_s=6, **self.kw)
        self.assertEqual((cm.exception.code, cm.exception.outcome), ("VERIFY_FAILED", "committed"))

    def test_nothing_to_judge_by_is_said(self):
        self.sharp = None
        out = assist.track_blur(self.rpc, from_s=2, to_s=6, **self.kw)
        self.assertFalse(out["verified"])
        self.assertIn("look at the frames yourself", out["warning"])

    def test_refusals(self):
        kw = dict(self.kw)
        self.refused(assist.track_blur, code="BAD_PARAMS", **dict(kw, box=(.9, .4, .2, .1)))
        self.refused(assist.track_blur, code="BAD_PARAMS", **dict(kw, on=0))
        self.refused(assist.track_blur, code="BAD_PARAMS", from_s=6, to_s=9, **kw)
        self.refused(assist.track_blur, code="NOT_FOUND", **dict(kw, at=40.0))
        self.refused(assist.track_blur, code="NOT_FOUND", **dict(kw, on=9))
        self.refused(assist.track_blur, code="PRECONDITION_FAILED", from_s=2, to_s=16, **dict(kw, on=1))
        full = [self.clip("broll_city.mp4", 0, 19)]
        self.video(self.fake.STATE["video"][0], full, full, full)
        self.assertIn("add a video track", str(self.refused(assist.track_blur, code="PRECONDITION_FAILED", **kw)))

    def test_a_failure_after_the_copy_is_partial(self):
        real = self.rpc

        def rpc(action, params=None):
            if action == "set_params":
                raise BridgeError("no", code="TRANSACTION_FAILED", outcome="not_committed")
            return real(action, params)
        with self.assertRaises(BridgeError) as cm:
            assist.track_blur(rpc, from_s=2, to_s=6, **self.kw)
        self.assertEqual(cm.exception.outcome, "partial")
        self.assertIn("V2", cm.exception.hint)

    def test_missing_opencv_says_what_to_install(self):
        mock.patch.stopall()
        with mock.patch.dict("sys.modules", {"cv2": None}):
            with self.assertRaises(BridgeError) as cm:
                assist._opencv()
        self.assertEqual(cm.exception.code, "MISSING_DEPENDENCY")
        self.assertIn("opencv-python-headless", str(cm.exception))


class AutoReframeTest(FakePanelCase):
    def setUp(self):
        super().setUp()
        self.video([self.clip("interview.mp4", 0, 10), self.clip("interview.mp4", 10, 20), self.clip("interview.mp4", 20, 30)])

    def run_it(self, keys=(0, 7, 22, 22), **kw):
        """The command with Premiere's keys arriving over several reads."""
        real, seen = self.rpc, iter(keys)

        def rpc(action, params=None):
            data = real(action, params)
            if action == "inspect_items":
                for t in data["tracks"]:
                    for c in t["clips"]:
                        for comp in c["components"]:
                            if comp["matchName"] == assist.REFRAME:
                                n = next(seen, keys[-1] if keys else 0)
                                assist._param(comp, assist.REFRAME_KEYS)["keyframes"] = [{"t": i, "value": [0, 0]} for i in range(n)]
            return data
        with mock.patch.dict(assist.auto_reframe.__kwdefaults__, sleep=lambda s: None):
            return ops.auto_reframe(rpc, track="V1", **kw)

    def test_waits_until_the_keys_stop_changing(self):
        out = self.run_it(at=5)
        self.assertEqual((out["count"], out["undoSteps"], out["clips"][0]["keys"], out["clips"][0]["settled"]), (1, 1, 22, True))
        sent = next(p for a, p in self.calls if a == "set_params")
        self.assertEqual(sent["components"], [{"matchName": assist.REFRAME, "params": []}])

    def test_a_range_takes_the_clips_inside_it_and_names_the_rest(self):
        out = self.run_it(from_s=0, to_s=21, offset="0.1,0", scale=110)
        self.assertEqual((out["count"], len(out["notInRange"])), (2, 1))
        sent = next(p for a, p in self.calls if a == "set_params")
        self.assertEqual(sent["components"][0]["params"], [{"index": 10, "value": [.1, 0.0]}, {"index": 11, "value": 110}])

    def test_never_twice_and_slow_analysis_is_a_warning(self):
        out = self.run_it(keys=(0,), at=5, wait=2)
        self.assertFalse(out["clips"][0]["settled"])
        self.assertIn("No finished analysis", out["warning"])
        out = self.run_it(at=5)
        self.assertEqual(out["count"], 0)
        self.assertIn("already", out["clips"][0]["skipped"])

    def test_dry_run_and_refusals(self):
        self.assertEqual(self.run_it(from_s=0, to_s=30, dry_run=True)["count"], 3)
        for kw, code in (({}, "BAD_PARAMS"), ({"at": 5, "from_s": 1, "to_s": 2}, "BAD_PARAMS"), ({"from_s": 1}, "BAD_PARAMS"),
                         ({"at": 5, "offset": "1"}, "BAD_PARAMS"), ({"at": 99}, "NOT_FOUND"),
                         ({"at": 5, "expect_seq": "Other"}, "SEQUENCE_MISMATCH"), ({"from_s": 2, "to_s": 8}, "NOT_FOUND")):
            with self.subTest(kw=kw), self.assertRaises(BridgeError) as cm:
                ops.auto_reframe(self.rpc, track="V1", **kw)
            self.assertEqual(cm.exception.code, code)
        self.assertEqual(self.writes(), [])


@unittest.skipUnless(np is not None, "needs numpy")
class MeasureOffsetTest(unittest.TestCase):
    RATE = 16000

    def sound(self, seconds, seed=1):
        """Bursts of noise, like speech."""
        rng = np.random.default_rng(seed)
        n = int(seconds * self.RATE)
        loud = np.repeat(rng.random(int(seconds * 5) + 1) > .4, self.RATE // 5)[:n]
        return (rng.normal(0, 3000, n) * (.05 + loud)).astype(np.float32)

    def test_both_directions_to_a_millisecond(self):
        world = self.sound(80)
        a, b = world[:60 * self.RATE], .3 * world[int(12.3456 * self.RATE):]
        rng = np.random.default_rng(9)
        b = b + rng.normal(0, 200, len(b)).astype(np.float32)  # another microphone
        self.assertAlmostEqual(assist.measure_offset(a, b)["offset"], 12.3456, delta=.001)
        m = assist.measure_offset(b, a)
        self.assertAlmostEqual(m["offset"], -12.3456, delta=.001)
        self.assertGreater(m["clear"], assist.SYNC_CLEAR)
        self.assertLess(abs(m["drift"]), .002)

    def test_a_running_clock_shows_as_drift(self):
        a = np.convolve(self.sound(900), np.ones(8, np.float32) / 8, "same")  # 15 minutes, no hiss
        n = len(a)
        b = np.interp(np.arange(n - 5 * self.RATE) * 1.00005 + 5 * self.RATE, np.arange(n), a).astype(np.float32)  # 50 millionths
        m = assist.measure_offset(a, b)
        self.assertGreater(m["clear"], assist.SYNC_CLEAR, "a long recording is still found")
        self.assertAlmostEqual(abs(m["drift"]), .044, delta=.005)
        self.assertAlmostEqual(assist.measure_offset(b[:30 * self.RATE], a)["offset"], -5, delta=.003)  # short against long

    def test_other_sounds_are_not_clear(self):
        self.assertLess(assist.measure_offset(self.sound(30, 1), self.sound(25, 2))["clear"], assist.SYNC_CLEAR)
        with self.assertRaises(BridgeError):
            assist.measure_offset(self.sound(30), self.sound(1))


@unittest.skipUnless(np is not None, "needs numpy")
class SyncClipsTest(FakePanelCase):
    def setUp(self):
        super().setUp()
        self.fake.STATE["items"] += [{"name": n, "bin": "Cams", "mediaPath": f"/fake/{n}", "hasTranscript": False, "duration": 30.0}
                                     for n in ("camA.mp4", "camB.mp4", "rec.wav")]
        self.video([], [], [])
        self.fake.STATE["audio"] = [[], [], []]
        made = MeasureOffsetTest().sound(60)
        starts = {"camA.mp4": 10, "camB.mp4": 12.5, "rec.wav": 9}
        self.kw = dict(refs=["Cams/camA.mp4", "camB.mp4", "rec.wav"], at=2.0,
                       read=lambda p: made[int(starts[p.rsplit("/", 1)[1]] * 16000):][:30 * 16000],
                       probe_media=lambda p: {"duration": 30.0, "hasAudio": True} if p.endswith(".wav") else
                       dict(MEDIA, duration=30.0))

    def test_measure_only(self):
        out = assist.sync_clips(self.rpc, **self.kw)
        self.assertEqual([round(r["offset"], 2) for r in out["items"]], [0, 2.5, -1])
        self.assertEqual((out["placed"], self.writes()), (False, []))

    def test_places_them_in_sync_from_at(self):
        # the recorder first: the fake panel gives a .wav a picture too (Premiere does not)
        out = assist.sync_clips(self.rpc, place=True, **dict(self.kw, refs=["rec.wav", "camA.mp4", "camB.mp4"]))
        self.assertEqual([r["tracks"] for r in out["items"]], [["A1"], ["V1", "A2"], ["V2", "A3"]])
        for row, want in zip(out["items"], (2, 3, 5.5)):
            self.assertAlmostEqual(row["start"], want, delta=.02)
            self.assertLess(abs(row["offByMs"]), 17)

    def test_no_clear_match_or_no_room_places_nothing(self):
        noise = MeasureOffsetTest().sound(30, seed=7)
        real = self.kw["read"]
        self.refused(assist.sync_clips, code="PRECONDITION_FAILED", place=True,
                     **dict(self.kw, read=lambda p: noise if "camB" in p else real(p)))
        self.video([], [self.clip("broll_city.mp4", 6, 8)], [])
        self.refused(assist.sync_clips, code="PRECONDITION_FAILED", place=True, **self.kw)
        self.refused(assist.sync_clips, code="NOT_FOUND", place=True, vtrack=2, **self.kw)
        self.refused(assist.sync_clips, code="BAD_PARAMS", **dict(self.kw, refs=["camA.mp4"]))
        self.refused(assist.sync_clips, code="BAD_PARAMS", **dict(self.kw, refs=["camA.mp4", "Cams/camA.mp4"]))


class RegistrationTest(FakePanelCase):
    """The commands through the CLI, and that they call nothing actions.json does not list for them."""

    def test_cli(self):
        self.video([self.clip("interview.mp4", 0, 20)], [], [])
        for argv, code in ((["track_blur", "--track", "V1", "--at", "3", "--box", "1,2"], "BAD_PARAMS"),
                           (["auto_reframe", "--track", "A1", "--at", "3"], "BAD_PARAMS"),
                           (["sync_clips", "--item", "nope.mp4", "--item", "no.wav", "--dry-run"], "NOT_FOUND")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(argv, rpc=self.rpc), 1)
            self.assertEqual(json.loads(out.getvalue())["code"], code)

    def test_specs(self):
        for name in ("track_blur", "auto_reframe", "sync_clips"):
            command = spec.command(name)
            self.assertEqual((command["kind"], command["dryRun"]), ("write", True))


if __name__ == "__main__":
    unittest.main()
