"""Commands made of several small ones: auto_reframe, track_blur, sync_clips and gyro_stabilize.

They only use actions the panel already has. What each rests on was measured in Premiere (Beta) 27.2, 17 Dec 2026:

auto_reframe  adds Premiere's own Auto Reframe effect (AE.ADBE AEFilterAutoFramer). Premiere starts the analysis by
              itself and writes the Position keys; the command waits until they are there and have stopped changing.
track_blur    a blur that follows one thing (a face, a number plate). UXP cannot make a Premiere mask, so: the clip is
              cloned to a free track above (grade, scale and position come with the clone), blurred, and cropped to a
              circle whose centre and size are keyframes measured in the clip's own media (track_box). Afterwards the
              program picture is compared with the one before: still sharp where the box is = the command fails.
sync_clips    finds by sound how far recordings are apart and, if asked, places them on tracks above one another.
gyro_stabilize  steadies clips from the camera's own gyro (gyro.py: the Sony rtmd track; Gyroflow renders). Measured
              21 Dec 2026 on a 57 s Sony clip: the render matches the camera file frame for frame with the same
              timecode, so replace_clip swaps it in over the same source range; levels unchanged.

The rounded crop (AE.Impact_Crop_FX): shape 2 is a circle whose diameter is Size % of the LONGER side of the picture;
Position is the centre's distance from the middle as a fraction of width and height; the feather only adds outside the
circle. All of it is in the clip's own picture: before Motion and before a flip, wherever the flip is in the chain. On
an adjustment layer it does nothing.

track_blur needs OpenCV, numpy and ffmpeg, sync_clips numpy and ffmpeg; they are looked for when used.
"""

import math
import os
import subprocess
import tempfile
import time
from pathlib import Path

from . import console, framegrid, items, media as _media, review
from .errors import BridgeError

REFRAME = "AE.ADBE AEFilterAutoFramer"
REFRAME_KEYS, REFRAME_OFFSET, REFRAME_SCALE = 2, 10, 11  # param indexes: Position (the keys), Reframe Offset / Scale
CROP, BLUR, MOTION = "AE.Impact_Crop_FX", "AE.Impact_Blur_FX", "AE.ADBE Motion"
CROP_SHAPE, CROP_SIZE, CROP_FEATHER, CROP_POSITION, CIRCLE = 2, 10, 18, 22, 2
BLUR_AMOUNT = 4
MIRRORS = {"AE.ADBE Horizontal Flip": 0, "AE.ADBE Vertical Flip": 1}  # the axis each turns round
MOVES_PICTURE = {REFRAME, "AE.ADBE Geometry", "AE.ADBE Geometry2", "AE.ADBE SubspaceStabilizer",
                 "AE.ADBE Corner Pin"}  # effects after which a place of the footage is somewhere else

TRACK_FPS = 30          # positions measured per second; Premiere interpolates between the keys
TRACK_LONG_SIDE = 640   # pictures are read at this size (larger when the box would be under MIN_BOX_PX)
MIN_BOX_PX = 32
MAX_TRACK_BYTES = 1_500_000_000
GOOD = 0.55             # template match (0-1) from which a position counts
SEEN_AGAIN = 0.65       # a match this good anywhere later: it had not left the picture
GAP_S = 0.4             # hidden for less than this, it is picked up again (positions between are interpolated)
PARK_MARGIN = 10.0      # s of empty timeline between the sequence end and a parked copy
BLURRED = 0.5           # after the blur each part of the box may keep at most this share of its fine detail
FLAT = 8.0              # less fine detail than this before the blur: nothing there to judge by

SYNC_RATE, COARSE_RATE = 16000, 2000
SYNC_CHUNK = 20.0       # s of the shorter recording looked for in the other at a time: short, since two clocks run
                        # apart (measured over an hour: tenths of a second), which smears a long comparison
SYNC_CHUNKS = 12
SYNC_WINDOW = 10.0      # s of sound one fine measurement uses
SYNC_MIN = 2.0          # s the recordings must share
SYNC_CLEAR = 1.5        # the best offset's peak must be this many times the next best


def _bad(message: str, **data) -> BridgeError:
    return BridgeError(message, code="BAD_PARAMS", outcome="not_committed", data=data or None)


def _refuse(message: str, code: str = "PRECONDITION_FAILED", **data) -> BridgeError:
    return BridgeError(message, code=code, outcome="not_committed", data=data or None)


def _fps(seq: dict) -> float:
    fps = framegrid.fps_from_timebase(seq.get("timebase"), seq.get("fps") or None)
    if not fps:
        raise _refuse("get_sequence returned neither a timebase nor an fps.", code="INTERNAL")
    return fps


def _tracks(rpc, *kinds) -> dict:
    """{(kind, index): the clips on it that have a position}."""
    doc = rpc("list_items", {"kinds": list(kinds)})
    return {(kind, t["index"]): [i for i in t.get("items") or [] if i.get("start") is not None and i.get("end") is not None]
            for kind in kinds for t in doc.get(kind) or []}


def _busy(clips: list, a: float, b: float, half: float) -> bool:
    return any(i["start"] < b - half and i["end"] > a + half for i in clips)


def _under(clips: list, at: float, where: str) -> dict:
    hit = next((c for c in clips if c["start"] <= at < c["end"]), None)
    if hit is None:
        raise _refuse(f"No clip on {where} at {at}s.", code="NOT_FOUND")
    return hit


def _components(rpc, idx: int, at: float) -> list[dict]:
    data = rpc("inspect_items", {"videoTracks": [idx], "fromSeconds": at, "toSeconds": at})
    for t in data.get("tracks") or []:
        for c in t.get("clips") or []:
            if c.get("start") is not None and c["start"] <= at < c["end"]:
                return c.get("components") or []
    return []


def _find(components: list, match_name: str) -> dict | None:
    return next((c for c in components if c.get("matchName") == match_name), None)


def _param(component: dict | None, index: int) -> dict:
    return next((p for p in (component or {}).get("params") or [] if p.get("index") == index), {})


def _opencv():
    try:
        import cv2
        import numpy
    except ImportError as e:
        raise _refuse(f"Following something in the picture needs OpenCV and numpy ({e}). Install them with: "
                      + console.pip_command("opencv-python-headless", "numpy"), code="MISSING_DEPENDENCY") from e
    return cv2, numpy


def _numpy():
    np = review._np()
    if np is None:
        raise _refuse("Comparing sound needs numpy. Install it with: " + console.pip_command("numpy"),
                      code="MISSING_DEPENDENCY")
    return np


# ================================================================ auto_reframe

def auto_reframe(rpc, *, idx, clips, seq, offset=None, scale=None, wait=60.0, dry_run=False, label=None, poll=1.0,
                 sleep=time.sleep) -> dict:
    """Premiere's Auto Reframe on each of `clips` (list_items rows of video track `idx`)."""
    out = {"track": f"V{idx + 1}", "sequence": [seq.get("width"), seq.get("height")], "dryRun": bool(dry_run),
           "count": 0, "undoSteps": 0, "clips": []}
    values = []
    if offset is not None:
        values.append({"index": REFRAME_OFFSET, "value": list(offset)})
    if scale is not None:
        values.append({"index": REFRAME_SCALE, "value": scale})
    for c in clips:
        mid = (c["start"] + c["end"]) / 2
        row = {"name": c.get("name"), "start": c["start"], "end": c["end"]}
        out["clips"].append(row)
        if _find(_components(rpc, idx, mid), REFRAME):
            row["skipped"] = "already has Auto Reframe (remove_effect takes it off)"
            continue
        out["count"] += 1
        if dry_run:
            continue
        try:
            rpc("set_params", {"videoTrack": idx, "atSeconds": mid,
                               "undoLabel": f"{label or 'Agent: auto reframe'} {c.get('name')}",
                               "components": [{"matchName": REFRAME, "params": values}]})
            out["undoSteps"] += 1
            row["keys"], row["settled"] = _await_reframe(rpc, idx, mid, wait, poll, sleep)
        except BridgeError as e:
            if out["undoSteps"] and e.outcome != "unknown":
                e.outcome = "partial"
            e.data = dict(e.data or {}, report=out)
            raise
    late = [str(r["name"]) for r in out["clips"] if r.get("settled") is False]
    if late:
        out["warning"] = (f"No finished analysis for {', '.join(late)} after {wait:g} s: the effect is on, its keys may "
                          "still come (inspect_items shows them).")
    if not dry_run and out["count"]:
        out["next"] = ("Look at it with export_frames: whoever is talked to or pointed at must be in the picture, not only "
                       "the biggest thing that moves.")
    return out


def _await_reframe(rpc, idx, at, wait, poll, sleep) -> tuple[int, bool]:
    """(keys, settled): the Position keys Premiere has written, once two reads in a row give the same number."""
    last, waited = 0, 0.0
    while True:
        n = len(_param(_find(_components(rpc, idx, at), REFRAME), REFRAME_KEYS).get("keyframes") or [])
        if n and n == last:
            return n, True
        if waited >= wait:
            return n, False
        last = n
        sleep(poll)
        waited += poll


# ================================================================ track_blur: the geometry

def _xy(v):
    return (v["x"], v["y"]) if isinstance(v, dict) else v


def value_at(param: dict, t: float, default):
    """A param's value at a media time, linear between its keys ({"t": media seconds, "value"})."""
    keys = [(k["t"], k["value"]) for k in param.get("keyframes") or [] if k.get("t") is not None]
    if not keys:
        return default if param.get("value") is None else param["value"]
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, a), (t1, b) in zip(keys, keys[1:]):
        if t <= t1:
            f = (t - t0) / (t1 - t0) if t1 > t0 else 1.0
            a, b = _xy(a), _xy(b)
            return [x + (y - x) * f for x, y in zip(a, b)] if isinstance(a, (list, tuple)) else a + (b - a) * f
    return keys[-1][1]


class Placement:
    """Where a place of the footage appears in the sequence frame (both as fractions, 0-1): the clip's Motion and the
    flips on it."""

    def __init__(self, components: list, media_size, seq_size):
        self.motion = _find(components, MOTION)
        self.media, self.seq = media_size, seq_size
        self.mirror = [sum(MIRRORS.get(c.get("matchName")) == axis for c in components) % 2 for axis in (0, 1)]
        moving = [c.get("displayName") or c["matchName"] for c in components if c.get("matchName") in MOVES_PICTURE]
        if moving:
            raise _refuse(f"The clip has {', '.join(moving)}, which moves the picture inside the clip: a place in the frame "
                          "cannot be followed back to the footage. Blur first and add that effect to both clips after, or "
                          "ask the user to nest the clip.", code="UNSUPPORTED")
        turn = _param(self.motion, 4)
        if turn.get("keyframes") or abs(turn.get("value") or 0) > 0.01:
            raise _refuse("The clip is rotated in Motion; track_blur follows upright clips only.", code="UNSUPPORTED")

    def _motion(self, t):
        m = self.motion
        sy = value_at(_param(m, 1), t, 100) / 100
        sx = sy if value_at(_param(m, 3), t, True) else value_at(_param(m, 2), t, 100) / 100
        return (_xy(value_at(_param(m, 0), t, (.5, .5))), _xy(value_at(_param(m, 5), t, (.5, .5))),
                (sx * self.media[0] / self.seq[0], sy * self.media[1] / self.seq[1]))

    def scale(self, t):
        """Size in the frame (fraction) / size in the footage (fraction), across and down."""
        return self._motion(t)[2]

    def flipped(self, point):
        """The footage <-> the picture Motion places (a flip undoes itself)."""
        return [1 - v if m else v for v, m in zip(point, self.mirror)]

    def to_footage(self, point, t):
        pos, anchor, k = self._motion(t)
        return self.flipped([(point[i] - pos[i]) / k[i] + anchor[i] for i in (0, 1)])

    def to_frame(self, point, t):
        pos, anchor, k = self._motion(t)
        p = self.flipped(point)
        return [(p[i] - anchor[i]) * k[i] + pos[i] for i in (0, 1)]


def circle_size(w: float, h: float, long_side: float, margin: float) -> float:
    """The crop's Size % for a circle round a w x h box, corners included, `margin` times that."""
    return round(min(100.0, 100 * margin * math.hypot(w, h) / long_side), 2)


# ================================================================ track_blur: following

def read_gray(path, start: float, seconds: float, size, fps: float = TRACK_FPS):
    """Grey pictures of the media from `start`, `fps` a second, as a numpy array (n, h, w)."""
    _, np = _opencv()
    w, h = size
    proc = subprocess.run([review._require_ffmpeg(), "-v", "error", "-nostdin", "-ss", f"{max(0.0, start):.6f}",
                           "-t", f"{seconds:.6f}", "-i", review._clean_path(path), "-map", "0:v:0", "-an",
                           "-vf", f"fps={fps}:round=near,scale={w}:{h}:flags=area,format=gray",
                           "-f", "rawvideo", "-"], capture_output=True, timeout=1200)
    n = len(proc.stdout) // (w * h)
    if proc.returncode != 0 or not n:
        tail = (proc.stderr or b"").decode("utf-8", "replace").strip()[-300:]
        raise _refuse(f"ffmpeg could not read the picture of {Path(str(path)).name}: {tail or 'no pictures'}",
                      code="IO_ERROR")
    return np.frombuffer(proc.stdout[:n * w * h], np.uint8).reshape(n, h, w)


def track_box(pictures, first: int, box, *, good: float = GOOD, gap: int = round(GAP_S * TRACK_FPS)):
    """Follow `box` (cx, cy, w, h in pixels of picture `first`) both ways through `pictures`. Returns (points,
    lost, left): points [(index, cx, cy, scale, match)] in order, no hole longer than `gap`; lost {"before", "after"}:
    the index of the last sure position where it gave up, else None; left: the same for a box that went out over the
    edge of the picture (the points then carry it out the way it was going). A position is the best match, over a few sizes, of either the
    first look of the box or its last sure one, near where it was."""
    cv2, _ = _opencv()
    h_, w_ = pictures.shape[1:]
    cx, cy, w, h = box
    x0, y0 = max(0, round(cx - w / 2)), max(0, round(cy - h / 2))
    look = pictures[first][y0:min(h_, round(cy + h / 2)), x0:min(w_, round(cx + w / 2))]
    if look.size == 0 or min(look.shape) < 8:
        raise _bad("The box is too small, or outside the footage.")
    if float(look.std()) < 4:
        raise _refuse("There is nothing in the box to follow (almost one flat tone). Give a box round something with "
                      "detail, or another --at.")
    h, w = look.shape
    cx, cy = x0 + w / 2, y0 + h / 2

    def go(order):
        x, y, s, missed, out = cx, cy, 1.0, 0, []
        recent = (look, 1.0)  # (its last sure look, the scale it had)
        for i in order:
            best = None
            reach = max(24.0, 0.9 * max(w, h) * s) * (1 + missed)
            for view, had, bonus in ((look, 1.0, 0.03), (*recent, 0.0)):
                for step in (0.92, 0.96, 1.0, 1.04, 1.08, 1.14):
                    tw, th = round(view.shape[1] * s * step / had), round(view.shape[0] * s * step / had)
                    ax, ay = max(0, int(x - tw / 2 - reach)), max(0, int(y - th / 2 - reach))
                    area = pictures[i][ay:int(y + th / 2 + reach) + 1, ax:int(x + tw / 2 + reach) + 1]
                    if min(tw, th) < 8 or area.shape[0] < th or area.shape[1] < tw:
                        continue
                    _, v, _, p = cv2.minMaxLoc(cv2.matchTemplate(
                        area, cv2.resize(view, (tw, th), interpolation=cv2.INTER_AREA), cv2.TM_CCOEFF_NORMED))
                    if math.isfinite(v) and (best is None or v + bonus > best[0]):
                        best = (v + bonus, v, ax + p[0] + tw / 2, ay + p[1] + th / 2, s * step)
            if best is None or best[1] < good:
                missed += 1
                if missed > gap:
                    break
                continue
            _, v, x, y, s = best
            missed = 0
            out.append((i, x, y, s, round(float(v), 3)))
            a, b, sw, sh = round(x - w * s / 2), round(y - h * s / 2), round(w * s), round(h * s)
            if v > 0.8 and a >= 0 and b >= 0 and a + sw <= w_ and b + sh <= h_:
                recent = (pictures[i][b:b + sh, a:a + sw], s)
        if not missed:
            return out, None, None
        last = out[-1][0] if out else first
        way = leaving(out, order)
        if way and seen_again([i for i in order if abs(i - first) > abs(last - first)], (look, 1.0), recent, s):
            way = []  # it turned or was covered near the edge, it did not go
        return (out + way, None, last) if way else (out, last, None)

    def seen_again(rest, *views_and_scale):
        """Is it anywhere in the pictures after the last sure one? (about five looks a second, the whole picture)"""
        *views, s = views_and_scale
        for i in rest[::max(1, TRACK_FPS // 5)]:
            for view, had in views:
                for step in (0.8, 0.9, 1.0, 1.1, 1.25):
                    tw, th = round(view.shape[1] * s * step / had), round(view.shape[0] * s * step / had)
                    if 8 <= tw <= w_ and 8 <= th <= h_ and cv2.matchTemplate(
                            pictures[i], cv2.resize(view, (tw, th), interpolation=cv2.INTER_AREA),
                            cv2.TM_CCOEFF_NORMED).max() >= SEEN_AGAIN:
                        return True
        return False

    def leaving(out, order):
        """The positions that carry the box out of the picture, when it was on its way over an edge; else []."""
        if len(out) < 4:
            return []
        (i0, xa, ya, sa, _), (i1, x, y, s, match) = out[-4], out[-1]
        steps = abs(i1 - i0)
        dx, dy, grow = (x - xa) / steps, (y - ya) / steps, min(1.1, max(1.0, (s / sa) ** (1 / steps)))
        near = [(v < 0 and c - size * s / 2 < 0.35 * size * s) or (v > 0 and c + size * s / 2 > full - 0.35 * size * s)
                for v, c, size, full in ((dx, x, w, w_), (dy, y, h, h_))]
        if not any(near) or max(abs(dx) * near[0] / (w * s), abs(dy) * near[1] / (h * s)) < 0.02:
            return []
        way = []
        for i in order:
            if (i - i1) * (i1 - i0) <= 0:
                continue
            x, y, s = x + dx, y + dy, s * grow
            way.append((i, x, y, s, match))
            if abs(x - w_ / 2) > (w_ + 1.5 * w * s) / 2 or abs(y - h_ / 2) > (h_ + 1.5 * h * s) / 2:
                break
        return way

    after, lost_after, left_after = go(range(first + 1, len(pictures)))
    before, lost_before, left_before = go(range(first - 1, -1, -1))
    return (before[::-1] + [(first, cx, cy, 1.0, 1.0)] + after, {"before": lost_before, "after": lost_after},
            {"before": left_before, "after": left_after})


def thin_keys(points: list, tolerance: float) -> list:
    """Leave out every point (time, values ...) that the line between its kept neighbours gives to `tolerance`."""
    if len(points) < 3:
        return list(points)
    keep, todo = {0, len(points) - 1}, [(0, len(points) - 1)]
    while todo:
        lo, hi = todo.pop()
        a, b = points[lo], points[hi]
        worst, where = tolerance, None
        for n in range(lo + 1, hi):
            f = (points[n][0] - a[0]) / (b[0] - a[0])
            off = max(abs(v - (p + (q - p) * f)) for v, p, q in zip(points[n][1:], a[1:], b[1:]))
            if off > worst:
                worst, where = off, n
        if where is not None:
            keep.add(where)
            todo += [(lo, where), (where, hi)]
    return [points[n] for n in sorted(keep)]


# ================================================================ track_blur: the command

def _target_track(tracks: dict, idx: int, on: int | None, a: float, b: float, half: float) -> int:
    """The video track above V(idx + 1) the blurred copy goes to: `on`, else the first one free from a to b."""
    above = sorted(n for kind, n in tracks if kind == "video" and n > idx)
    if on is not None:
        if on <= idx:
            raise _bad(f"--on must be a track above V{idx + 1}.")
        if on not in above:
            raise _refuse(f"There is no track V{on + 1} (the bridge cannot add one).", code="NOT_FOUND")
        if _busy(tracks["video", on], a, b, half):
            raise _refuse(f"V{on + 1} is not free from {a:.2f} to {b:.2f}s.")
        return on
    for n in above:
        if not _busy(tracks["video", n], a, b, half):
            return n
    raise _refuse(f"No video track above V{idx + 1} is free from {a:.2f} to {b:.2f}s, and the bridge cannot add one. Ask "
                  "the user to add a video track (right-click a track header), then run this again.")


def _place_copy(rpc, idx, clip, dest, taken, a, b, seq_end, half, write) -> None:
    """Clone `clip` to track `dest` and leave only [a, b) of it. Where `dest` is taken beside [a, b), the copy is cut
    to length after the sequence end and cloned into place from there (a move past clips would break it)."""
    park = _busy(taken, clip["start"], clip["end"], half)
    shift = seq_end + PARK_MARGIN - clip["start"] if park else 0.0
    write("clone_clip", {"kind": "video", "track": idx, "atSeconds": (clip["start"] + clip["end"]) / 2,
                         "offsetSeconds": shift, "trackOffset": dest - idx}, f"copy to V{dest + 1}")
    edges = {}
    if a > clip["start"] + half:
        edges["start"] = a + shift
    if b < clip["end"] - half:
        edges["end"] = b + shift
    if edges:
        write("trim_clip", {"kind": "video", "track": dest, "atSeconds": (clip["start"] + clip["end"]) / 2 + shift, **edges},
              "trim the copy")
    if park:
        write("clone_clip", {"kind": "video", "track": dest, "atSeconds": (a + b) / 2 + shift, "offsetSeconds": -shift,
                             "trackOffset": 0}, "copy into place")
        write("remove_items", {"videoTracks": [dest], "audioTracks": [], "fromSeconds": a + shift - half,
                               "toSeconds": b + shift + half, "mode": "inside", "ripple": False, "dryRun": False},
              "remove the parked copy")
    got = _under(_tracks(rpc, "video").get(("video", dest), []), (a + b) / 2, f"V{dest + 1}")
    if abs(got["start"] - a) > 2 * half or abs(got["end"] - b) > 2 * half:
        raise BridgeError(f"The copy on V{dest + 1} sits at {got['start']:.3f}-{got['end']:.3f}s, expected "
                          f"{a:.3f}-{b:.3f}s.", code="VERIFY_FAILED", outcome="committed")


def still_sharp(before, after, region) -> tuple[bool | None, float, float]:
    """(is any part of `region` (x0, y0, x1, y1 as fractions) as detailed after the blur as before, detail before,
    after): the region in 3 x 3 parts, so a blur that covers only some of it does not pass. Detail: the variance of the
    Laplacian. None when no part had enough detail to judge by."""
    cv2, _ = _opencv()
    h, w = before.shape[:2]
    x0, y0, x1, y1 = (max(0.0, min(1.0, v)) for v in region)
    xs, ys = ([int(full * (a + (b - a) * n / 3)) for n in range(4)] for full, a, b in ((w, x0, x1), (h, y0, y1)))
    pairs = []
    for top, bottom in zip(ys, ys[1:]):
        for left, right in zip(xs, xs[1:]):
            if bottom - top > 7 and right - left > 7:
                pairs.append([float(cv2.Laplacian(p[top:bottom, left:right], cv2.CV_64F).var()) for p in (before, after)])
    seen = [(was, now) for was, now in pairs if was >= FLAT]
    if not seen:
        return None, 0.0, 0.0
    was, now = max(seen, key=lambda v: v[1] / v[0])
    return now > was * BLURRED, was, now


def _program_picture(rpc, folder, name: str, at: float):
    """The program picture at `at` in grey (None when Premiere wrote none)."""
    from . import ops
    cv2, np = _opencv()
    path = ops.export_frame(rpc, dir=str(folder), name=name, at=at).get("resolvedPath")
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE) if path else None


def track_blur(rpc, *, idx, at, box, from_s=None, to_s=None, amount=30.0, margin=1.1, feather=6.0, on=None,
               dry_run=False, label=None, seq=None, probe_media=None, read=None, picture=None) -> dict:
    """Blur what `box` (x, y, width, height as fractions of the sequence frame at `at`) holds, wherever it goes in
    [from_s, to_s] (default: the whole clip). `read` / `picture` replace the footage reader and the program picture."""
    x, y, w, h = box
    if not (w > 0 and h > 0 and x >= 0 and y >= 0 and x + w <= 1.0001 and y + h <= 1.0001):
        raise _bad("--box is x,y,width,height as fractions (0-1) of the frame from its top left corner, inside the frame.")
    if amount <= 0 or not 1 <= margin <= 3 or not 0 <= feather <= 100:
        raise _bad("--amount must be above 0, --margin 1 to 3, --feather 0 to 100.")
    seq = seq or rpc("get_sequence")
    fps = _fps(seq)
    half = 0.5 / fps

    def snap(t):
        return round(t * fps) / fps

    tracks = _tracks(rpc, "video", "audio")
    where = f"V{idx + 1}"
    clip = _under(tracks.get(("video", idx), []), at, where)
    if abs((clip.get("speed") or 1) - 1) > 1e-6:
        raise _refuse("The clip's speed is changed; track_blur follows clips at 100% only.", code="UNSUPPORTED")
    if not clip.get("mediaPath"):
        raise _refuse("The clip has no media file to follow (a nested sequence or a graphic).", code="NO_MEDIA")
    a = clip["start"] if from_s is None else max(clip["start"], snap(from_s))
    b = clip["end"] if to_s is None else min(clip["end"], snap(to_s))
    if not a <= at < b:
        raise _bad("--at (the time the box is right) must lie between --from and --to.")
    info = (probe_media or _media.probe_media)(clip["mediaPath"])
    mw, mh = info.get("width"), info.get("height")
    if not mw or not mh:
        raise _refuse("Could not read the footage's size (is ffprobe on PATH?).", code="MISSING_DEPENDENCY")
    place = Placement(_components(rpc, idx, at), (mw, mh), (seq["width"], seq["height"]))
    dest = _target_track(tracks, idx, on, a, b, half)

    def media_time(t):
        return clip["inPoint"] + (t - clip["start"])

    centre, k = place.to_footage((x + w / 2, y + h / 2), media_time(at)), place.scale(media_time(at))
    bw, bh = w / k[0] * mw, h / k[1] * mh  # the box in pixels of the footage
    long_side = max(mw, mh)
    r = min(1.0, max(TRACK_LONG_SIDE / long_side, MIN_BOX_PX / max(1.0, min(bw, bh))))
    pw, ph = max(2, round(mw * r)), max(2, round(mh * r))
    if (b - a) * TRACK_FPS * pw * ph > MAX_TRACK_BYTES:
        raise _refuse(f"{b - a:.0f} s at once is too much picture to hold in memory for a box this small. Do it in parts "
                      "with --from / --to.")
    _opencv()
    pictures = (read or read_gray)(clip["mediaPath"], media_time(a), b - a, (pw, ph))
    pictures = pictures[:max(1, math.ceil((b - a) * TRACK_FPS - 1e-6))]  # ffmpeg may hand one over: no key past the clip
    first = min(len(pictures) - 1, max(0, round((at - a) * TRACK_FPS)))
    points, lost, left = track_box(pictures, first, (centre[0] * pw, centre[1] * ph, bw * r, bh * r))

    def time_of(index):
        return a + index / TRACK_FPS

    c0 = a if lost["before"] is None else snap(time_of(lost["before"]))
    c1 = b if lost["after"] is None else snap(time_of(lost["after"]))
    out = {"track": where, "clip": clip.get("name"), "blurOn": f"V{dest + 1}", "from": round(a, 4), "to": round(b, 4),
           "followed": [round(c0, 3), round(c1, 3)], "dryRun": bool(dry_run), "positions": len(points),
           "lowestMatch": min(p[4] for p in points), "weakAt": [round(time_of(p[0]), 2) for p in points if p[4] < 0.7][:12]}
    if out["weakAt"]:
        out["warning"] = "The match was weak at the times in weakAt: look there, it may have jumped to something else."
    if left["before"] is not None:
        out["cameIntoPictureAt"] = round(time_of(left["before"]), 2)
    if left["after"] is not None:
        out["leftPictureAt"] = round(time_of(left["after"]), 2)
    if any(v is not None for v in left.values()):
        out["warning"] = " ".join(filter(None, (out.get("warning"), "It seems to have gone over the edge of the picture: "
                                                "the blur goes out with it and does not come back. The program cannot "
                                                "tell that from someone turning away at the edge: look at every frame "
                                                "round that time, and if it is still there, run track_blur again from "
                                                "there with a new box.")))
    if lost["before"] is not None or lost["after"] is not None:
        raise _refuse(f"It was followed only from {c0:.2f} to {c1:.2f}s and lost outside that. Nothing was placed: a blur "
                      f"with a hole shows what it should hide. Run it for that part (--from {c0:.2f} --to {c1:.2f}); then look "
                      f"at a frame of the rest and give a new --at and --box there (--on V{dest + 1} again). Where the thing "
                      "has left the picture, the rest needs none.", **out)

    kept = thin_keys([(p[0], p[1], p[2], p[3] * max(bw, bh) * r) for p in points], max(pw, ph) * 0.002)
    scale_of = {p[0]: p[3] for p in points}
    position, sizes = [], []
    for p in kept:
        t, s = round(media_time(time_of(p[0])), 5), scale_of[p[0]]
        position.append({"t": t, "value": [round(p[1] / pw - 0.5, 5), round(p[2] / ph - 0.5, 5)]})
        sizes.append({"t": t, "value": circle_size(bw * s, bh * s, long_side, margin)})
    out["keys"] = len(kept)
    if dry_run:
        return out

    def region(t):
        """The box at t (nine tenths of it), in the sequence frame."""
        p = min(points, key=lambda q: abs(time_of(q[0]) - t))
        c, f = place.to_frame((p[1] / pw, p[2] / ph), media_time(t)), place.scale(media_time(t))
        hw, hh = 0.45 * bw * p[3] / mw * f[0], 0.45 * bh * p[3] / mh * f[1]
        return c[0] - hw, c[1] - hh, c[0] + hw, c[1] + hh

    undo, done = label or f"Agent: blur that follows on {clip.get('name')}", []

    def write(action, params, what):
        rpc(action, dict(params, undoLabel=f"{undo}: {what}"))
        done.append(f"{undo}: {what}")

    times = sorted({snap(a + (b - a) * f) for f in (0.04, 0.35, 0.65, 0.95)} | {snap(at)})
    end = max([seq.get("durationSeconds") or 0] + [i["end"] for clips in tracks.values() for i in clips])
    with tempfile.TemporaryDirectory(prefix="ppro_blur_") as folder:
        shot = picture or (lambda name, t: _program_picture(rpc, folder, name, t))
        before = [shot(f"before_{n}.png", t) for n, t in enumerate(times)]
        try:
            _place_copy(rpc, idx, clip, dest, tracks["video", dest], a, b, end, half, write)
            write("set_params", {"videoTrack": dest, "atSeconds": (a + b) / 2, "components": [
                {"matchName": BLUR, "params": [{"index": BLUR_AMOUNT, "value": amount}]},
                {"matchName": CROP, "params": [
                    {"index": CROP_SHAPE, "value": CIRCLE}, {"index": CROP_FEATHER, "value": feather},
                    {"index": CROP_POSITION, "timeBase": "media", "keyframes": position},
                    {"index": CROP_SIZE, "timeBase": "media", "keyframes": sizes}]}]}, "blur")
        except BridgeError as e:
            if done and e.outcome != "unknown":
                e.outcome = "partial"
            e.data = dict(e.data or {}, completed=done, report=out)
            if done and not e.hint:
                e.hint = f"A copy of the clip may be left on V{dest + 1}: look, then undo those steps or remove it."
            raise
        after = [shot(f"after_{n}.png", t) for n, t in enumerate(times)]
        out["checked"] = []
        for t, old, new in zip(times, before, after):
            if old is not None and new is not None:
                sharp, was, now = still_sharp(old, new, region(t))
                out["checked"].append({"at": round(t, 3), "detailBefore": round(was, 1), "detailAfter": round(now, 1),
                                       "blurred": None if sharp is None else not sharp})
    out["undoLabels"] = done
    sharp = [c["at"] for c in out["checked"] if c["blurred"] is False]
    gone = any(v is not None for v in left.values())  # the checks after that look where nothing is
    out["verified"] = not sharp and not gone and any(c["blurred"] for c in out["checked"])
    over = sorted({f"V{n + 1}" for (kind, n), clips in tracks.items() if kind == "video" and n > dest and _busy(clips, a, b, half)})
    if sharp:
        raise BridgeError(f"Part of the box is still sharp at {', '.join(f'{t:.2f}s' for t in sharp)}. The blurred copy is on "
                          f"V{dest + 1}: look at it (export_frames), then undo it or remove it."
                          + (f" Clips on {', '.join(over)} lie over it: a caption or graphic there also counts as sharp." if over else ""),
                          code="VERIFY_FAILED", outcome="committed", data=out)
    if not any(c["blurred"] for c in out["checked"]):
        out["warning"] = " ".join(filter(None, (out.get("warning"), "There was too little detail in the box to check the blur "
                                                "by itself: look at the frames yourself.")))
    out["next"] = ("Look with export_frames at several times before it goes out: this checked single frames only. For more "
                   "cover, remove the copy and run it again with a larger --margin.")
    return out


# ================================================================ sync_clips

def read_sound(path, rate: int = SYNC_RATE):
    """The first audio stream, mixed to mono, as float32 (numpy)."""
    np = _numpy()
    proc = subprocess.run([review._require_ffmpeg(), "-v", "error", "-nostdin", "-i", review._clean_path(path),
                           "-map", "0:a:0", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-acodec", "pcm_s16le", "-"],
                          capture_output=True, timeout=1800)
    if proc.returncode != 0 or len(proc.stdout) < 2:
        tail = (proc.stderr or b"").decode("utf-8", "replace").strip()[-200:]
        raise _refuse(f"No sound to compare in {Path(str(path)).name}: {tail or 'empty'}", code="NO_MEDIA")
    return np.frombuffer(proc.stdout[:len(proc.stdout) // 2 * 2], "<i2").astype(np.float32)


def _correlate(np, a, b, rate: int, share: float):
    """(lag seconds, peak, next best peak) of b against a over every lag with at least `share` s in common; a positive
    lag: b starts that much later. Normalised by the sound in common, so the same sound gives 1."""
    a, b = (np.diff(v, prepend=v[:1]) for v in (a, b))  # hum and rumble do not decide
    na, nb = len(a), len(b)
    n = 1 << (na + nb - 1).bit_length()
    c = np.fft.irfft(np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n)), n)
    lags = np.arange(-(nb - 1), na)
    c = np.concatenate([c[n - (nb - 1):], c[:na]]) if nb > 1 else c[:na]
    ea, eb = (np.concatenate([[0.0], np.cumsum(v.astype(np.float64) ** 2)]) for v in (a, b))
    lo, hi = np.maximum(lags, 0), np.minimum(lags + nb, na)
    energy = np.sqrt(np.maximum(ea[hi] - ea[lo], 0) * np.maximum(eb[hi - lags] - eb[lo - lags], 0))
    ok = (hi - lo >= share * rate) & (energy > 1e-4 * float(energy.max(initial=0.0)))
    score = np.where(ok, c / np.where(ok, energy, 1), 0.0)
    best = int(np.argmax(score))
    far = np.abs(lags - lags[best]) > 0.05 * rate
    return lags[best] / rate, float(score[best]), float(score[far].max(initial=0.0))


def measure_offset(a, b, rate: int = SYNC_RATE) -> dict:
    """How much later recording b starts than a, by their sound: {offset, match, clear, drift}. Coarse first: stretches
    of the shorter one looked for in all of the other, the clearest counts. Then fine, on up to five stretches they share; `drift`: how
    far the clocks run apart between the first and the last sure stretch (None when there is only one)."""
    np = _numpy()
    if min(len(a), len(b)) < SYNC_MIN * rate:
        raise _refuse(f"The recordings must be at least {SYNC_MIN:g} s long to compare.")
    step = rate // COARSE_RATE
    low_a, low_b = (v[:len(v) // step * step].reshape(-1, step).mean(1) for v in (a, b))
    swap = len(low_b) > len(low_a)
    short, long_ = (low_a, low_b) if swap else (low_b, low_a)
    size = int(SYNC_CHUNK * COARSE_RATE)
    spare = len(short) - size
    tries = []
    for n in (int(spare * f / (SYNC_CHUNKS - 1)) for f in range(SYNC_CHUNKS)) if spare > size else (0,):
        lag, peak, second = _correlate(np, long_, short[n:n + size] if spare > size else short, COARSE_RATE, SYNC_MIN)
        tries.append((peak / max(1e-6, second), peak, (lag - n / COARSE_RATE) * (-1 if swap else 1)))
    clear, peak, coarse = max(tries)
    lo, hi = max(0.0, coarse), min(len(a) / rate, coarse + len(b) / rate)  # what they share, in a's time
    span = min(SYNC_WINDOW, hi - lo)

    def fine(t):
        first = max(0, int((t - coarse - 0.25) * rate))
        pa, pb = a[int(t * rate):int((t + span) * rate)], b[first:int((t - coarse + span + 0.25) * rate)]
        if min(len(pa), len(pb)) < 0.5 * span * rate:
            return None
        lag, p, _ = _correlate(np, pa, pb, rate, 0.5 * span)
        return int(t * rate) / rate + lag - first / rate, p

    starts = [lo + (hi - lo - span) * f for f in ((0, .25, .5, .75, 1) if hi - lo > 1.5 * span else (0,))]
    found = [m for m in map(fine, starts) if m and abs(m[0] - coarse) < 0.25]
    top = max(found, key=lambda m: m[1], default=(coarse, peak))
    sure = [m[0] for m in found if m[1] >= 0.5 * top[1]]
    return {"offset": float(top[0]), "match": round(float(max(peak, top[1])), 3), "clear": round(float(min(99.0, clear)), 2),
            "drift": float(sure[-1] - sure[0]) if len(sure) > 1 else None}


def sync_clips(rpc, *, refs, at=0.0, vtrack=0, atrack=0, place=False, label=None, seq=None, probe_media=None,
               read=None) -> dict:
    """Measure by sound how far the recordings `refs` (project items) are apart, against the first; with `place`, put
    them on tracks one above the other, in sync, the earliest at `at`. `read` replaces the sound reader."""
    if len(refs) < 2:
        raise _bad("Give at least two --item.")
    known = rpc("list_project_items").get("items", [])
    picked = [items.resolve_item(ref, known) for ref in refs]
    if any(not p.get("mediaPath") for p in picked):
        raise _refuse("Every --item must be a recording with a media file.", code="NO_MEDIA")
    if len({str(p["mediaPath"]).lower() for p in picked}) != len(picked):
        raise _bad("The same recording is named twice.")
    read = read or read_sound
    base = read(picked[0]["mediaPath"])
    rows, unsure = [{"item": items.item_ref(picked[0]), "offset": 0.0}], []
    for p in picked[1:]:
        m = measure_offset(base, read(p["mediaPath"]))
        row = {"item": items.item_ref(p), "offset": round(m["offset"], 4), "match": m["match"], "clear": m["clear"]}
        if m["drift"] is not None:
            row["driftMs"] = round(1000 * m["drift"], 1)
        if m["clear"] < SYNC_CLEAR:
            unsure.append(row["item"])
        rows.append(row)
    out = {"placed": False, "meaning": f"offset: seconds after {rows[0]['item']} that the recording starts (negative: before)",
           "items": rows}
    drifting = [r["item"] for r in rows if abs(r.get("driftMs") or 0) > 40]
    if drifting:
        out["warning"] = (f"The clocks of {', '.join(drifting)} and {rows[0]['item']} run apart: in sync in one place, off "
                          "in another. Sync take by take, not over the whole recording.")
    if unsure:
        raise _refuse(f"No clear match by sound for {', '.join(unsure)}: the best place is hardly better than the next one. "
                      "They may not have heard the same thing, or one is nearly silent. Nothing was placed.", **out)
    if not place:
        return out

    seq = seq or rpc("get_sequence")
    fps = _fps(seq)
    half = 0.5 / fps
    early = min(r["offset"] for r in rows)
    tracks = _tracks(rpc, "video", "audio")
    plan, v = [], vtrack
    for n, (p, row) in enumerate(zip(picked, rows)):
        info = (probe_media or _media.probe_media)(p["mediaPath"])
        if not info.get("duration"):
            raise _refuse(f"Could not read the length of {row['item']} (is ffprobe on PATH?).", code="MISSING_DEPENDENCY")
        start = round((at + row["offset"] - early) * fps) / fps
        legs = [("audio", atrack + n)]
        if not _media.audio_only(info):
            legs.insert(0, ("video", v))
            v += 1
        for kind, i in legs:
            name = f"{kind[0].upper()}{i + 1}"
            if (kind, i) not in tracks:
                raise _refuse(f"{row['item']} needs track {name}, which this sequence does not have (the bridge cannot add "
                              "one).", code="NOT_FOUND", **out)
            if _busy(tracks[kind, i], start, start + info["duration"], half):
                raise _refuse(f"{name} is not free from {start:.2f} to {start + info['duration']:.2f}s. Use another --at, "
                              "--vtrack or --atrack, or an empty sequence.", **out)
        plan.append((p, row, start, legs))
    done = []
    for p, row, start, legs in plan:
        undo = f"{label or 'Agent: sync by sound'}: {p['name']}"
        where = dict(legs)
        try:
            rpc("insert_clip", {"itemName": p["name"], "binPath": p.get("bin") or "", "atSeconds": start,
                                "videoTrack": where.get("video", 0), "audioTrack": where["audio"], "mode": "overwrite",
                                "undoLabel": undo})
        except BridgeError as e:
            if done and e.outcome != "unknown":
                e.outcome = "partial"
            e.data = dict(e.data or {}, completed=done, report=out)
            raise
        done.append(undo)
    now = _tracks(rpc, "video", "audio")
    for p, row, start, legs in plan:
        row["tracks"] = [f"{kind[0].upper()}{i + 1}" for kind, i in legs]
        hit = min(now.get(legs[0], []), key=lambda i: abs(i["start"] - start), default=None)
        if hit is None or abs(hit["start"] - start) > 2 * half:
            raise BridgeError(f"{row['item']} is not at {start:.3f}s on {row['tracks'][0]}.", code="VERIFY_FAILED",
                              outcome="committed", data=out)
        row["start"] = round(hit["start"], 4)
        row["offByMs"] = round(1000 * ((hit["start"] - at) - (row["offset"] - early)), 1)
    out.update(placed=True, undoLabels=done)
    out["next"] = ("To show a lower camera, take the one above away for that time: cut_range --track V2 --from s --to s "
                   "--no-ripple. Turn down the sound you do not use with set_volume.")
    return out


# ================================================================ gyro_stabilize

LEVELS_SHIFT = 4.0      # 8-bit levels: the swapped picture, laid back over the old one, may be this much darker or brighter
LEVELS_APART = 12.0     # ... and differ by this much on average


def levels_apart(before, after) -> dict | None:
    """The swapped program picture laid over the one before (features + a similarity transform, since the stabilised
    picture is shifted and zoomed): how much darker or brighter it is, and how far apart on average, in 8-bit levels.
    None when the two cannot be laid over each other (too little detail)."""
    cv2, np = _opencv()
    if before is None or after is None or before.shape != after.shape:
        return None
    # what is the same in both pictures (captions, a name tag, a logo on a track above) is not the swapped footage: it
    # would pull the fit to no zoom and no shift, so features and the comparison come from the rest only
    equal = (cv2.absdiff(before, after) <= 1).astype(np.float32)
    dense = (cv2.blur(equal, (7, 7)) > 0.3).astype(np.uint8)          # thin text strokes included, lone pixels not
    same = cv2.dilate(dense, np.ones((9, 9), np.uint8))                # with its soft edges
    footage = cv2.erode((1 - same) * 255, np.ones((31, 31), np.uint8))  # keypoints whose patch stays off it
    if footage.mean() < 0.1 * 255:
        # hardly anything moved (a shot that was steady already): compared as it is, no fit needed
        diff = after.astype(np.float32) - before.astype(np.float32)
        return {"shift": round(float(diff.mean()), 1), "apart": round(float(np.abs(diff).mean()), 1), "zoom": 1.0,
                "note": "nearly the same picture: compared without laying one over the other"}
    orb = cv2.ORB_create(3000)
    ka, da = orb.detectAndCompute(before, footage)
    kb, db = orb.detectAndCompute(after, footage)
    if da is None or db is None:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(da, db)
    if len(pairs) < 20:
        return None
    pa = np.float32([ka[m.queryIdx].pt for m in pairs]).reshape(-1, 1, 2)
    pb = np.float32([kb[m.trainIdx].pt for m in pairs]).reshape(-1, 1, 2)
    M, inliers = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC, ransacReprojThreshold=2.0)
    if M is None or int(inliers.sum()) < 20:
        return None
    h, w = after.shape[:2]
    laid = cv2.warpAffine(before, M, (w, h)).astype(np.float32)
    inside = cv2.warpAffine(np.ones_like(before, np.uint8), M, (w, h)) > 0
    inside[:h // 20], inside[-h // 20:] = False, False
    inside &= (same == 0) & (cv2.warpAffine(same, M, (w, h)) == 0)  # the overlay where it is, and where it lands
    if inside.sum() < 0.2 * h * w:
        return None
    diff = after.astype(np.float32)[inside] - laid[inside]
    return {"shift": round(float(diff.mean()), 1), "apart": round(float(np.abs(diff).mean()), 1),
            "zoom": round(float(np.hypot(M[0, 0], M[1, 0])), 3)}


def _pinned(rpc, seq: dict):
    """`rpc` that reads the active sequence again right before every write and refuses when it is no longer `seq`:
    another client of the bridge, or a click in Premiere, can switch it while a long command runs (measured 21 Dec 2026:
    a set_active_sequence from elsewhere one second after this command's own check sent five swaps to the other
    sequence)."""
    from . import spec
    name, guid = seq.get("name"), seq.get("guid")

    def call(action, params=None):
        if spec.kind(action) == "write" and not (params or {}).get("dryRun"):
            now = rpc("get_sequence")
            if now.get("name") != name or (guid and now.get("guid") and now.get("guid") != guid):
                raise BridgeError(f'The active sequence changed to "{now.get("name")}" while the command ran (another '
                                  f'client of the bridge or a click in Premiere); stopped before writing to it instead '
                                  f'of "{name}".', code="SEQUENCE_MISMATCH", outcome="not_committed")
        return rpc(action, params)
    return call


def gyro_stabilize(rpc, *, idx, clips, seq, smoothness=0.5, max_zoom=130.0, gyroflow=None, out_dir=None,
                   bin="Stabilised", dry_run=False, label=None, handles=None, skip_under=None, probe_media=None,
                   motion=None, renderer=None, picture=None, settings=None, remember=None, ask=None, finisher=None,
                   is_full=None) -> dict:
    """Stabilise `clips` (list_items rows on video track `idx`) from their camera's gyro: Gyroflow renders each camera
    file once, whole, beside it (gyro.output_path); the render is imported into `bin` and replace_clip swaps it in for
    every clip, keeping its range, effects, keyframes and transitions. The program picture before and after each swap
    is compared. `handles`: keep only the used part of a new render, with that many seconds on each side (Gyroflow has
    to render the whole file; None keeps it). `skip_under`: leave clips alone that shake less than this many px.
    `motion`, `renderer`, `picture`, `settings`, `remember`, `ask`, `finisher` and `is_full` replace the file reader,
    Gyroflow, the program picture, settings.json, the setting's writer, Gyroflow's look into a file, ffmpeg's cut and the
    range flag (tests)."""
    from . import gyro, ops, update
    rpc = _pinned(rpc, seq)
    probe = probe_media or _media.probe_media
    motion = motion or gyro.read_motion
    renderer = renderer or gyro.render
    settings = update.read_settings() if settings is None else settings
    remember = remember or (lambda key, value: update.write_setting(key, value))
    fps = _fps(seq)
    smoothness = gyro.ok_number(smoothness, 0.01, 1.0, "--smoothness")
    max_zoom = gyro.ok_number(max_zoom, 100.0, 300.0, "--max-zoom")
    if handles is not None:
        handles = gyro.ok_number(handles, 0.0, 60.0, "--handles")
    if skip_under is not None:
        skip_under = gyro.ok_number(skip_under, 0.0, 1000.0, "--skip-under")
    exe = gyro.find_gyroflow(gyroflow, settings)

    by_media, rows = {}, []
    for c in clips:
        media = c.get("mediaPath")
        where = f"{c.get('name')} ({c['start']:.2f}-{c['end']:.2f}s on V{idx + 1})"
        if not media:
            raise _refuse(f"{where} has no media file (a graphic, a nest or an adjustment layer).", code="NO_MEDIA")
        if isinstance(c.get("speed"), (int, float)) and abs(c["speed"] - 1) > 1e-6:
            raise _refuse(f"{where} plays at {c['speed']:g}x: replace_clip cannot swap a speed-changed clip.",
                          code="UNSUPPORTED")
        if gyro.is_stabilised(media):
            raise _refuse(f"{where} is already a render of this command ({Path(str(media)).name}). Swap the camera "
                          "file back first, or run it again with other --smoothness / --max-zoom on the camera file.")
        by_media.setdefault(str(media), []).append(c)
        rows.append({"clip": c.get("name"), "start": round(c["start"], 4), "end": round(c["end"], 4), "media": str(media)})

    plans, missing, steady = [], [], []
    for media, cs in by_media.items():
        info = probe(media) or {}
        m = motion(media)
        if m is None:  # not a Sony file: Gyroflow reads other cameras too, but not how much they shake
            seen = (ask or gyro.ask_gyroflow)(exe, media) if exe else {}
            if not seen.get("hasMotion"):
                missing.append(Path(media).name + (f" ({seen['camera']})" if seen.get("camera") else ""))
                continue
            m = {"gyro": None, "camera": seen.get("camera")}
        long_side = max(info.get("width") or 1920, info.get("height") or 1080)
        shakes = [gyro.shake(m["gyro"], m["rate"], m.get("focalMm"), long_side, c.get("inPoint") or 0.0,
                             c.get("outPoint")) if m.get("rate") else {"px": None} for c in cs]
        if skip_under is not None:
            still = [s.get("px") is not None and s["px"] < skip_under for s in shakes]
            steady += [{"clip": c.get("name"), "start": round(c["start"], 3), "shakePx": s["px"]}
                       for c, s, skip in zip(cs, shakes, still) if skip]
            cs, shakes = ([x for x, skip in zip(xs, still) if not skip] for xs in (cs, shakes))
            if not cs:
                continue
        whole = gyro.output_path(media, out_dir, smoothness, max_zoom)
        to_video = bool((is_full or gyro.full_range)(media))
        out = gyro.final_path(whole, None, to_video)
        made = (probe(str(out)) or {}) if out.is_file() else {}
        # an earlier render is used again only if it is picture only: one with sound would add a second copy of it
        reuse = bool(made) and gyro.same_frames(info, made) is None and made.get("hasAudio") is False
        used = None if reuse or handles is None else gyro.used_frames(cs, handles, info)
        if used:
            out = gyro.final_path(whole, used, to_video)
            made = (probe(str(out)) or {}) if out.is_file() else {}
            reuse = made.get("frames") == used[1] - used[0] and made.get("hasAudio") is False
        plans.append({"media": media, "clips": cs, "info": info, "motion": m, "whole": whole, "used": used,
                      "out": out, "toVideo": to_video, "reuse": reuse, "shake": shakes})
    if missing:
        raise _refuse(f"No motion data from the camera in {', '.join(missing)}: Sony writes it, GoPro and some DJI and "
                      "Insta360 cameras do, a DJI Osmo Pocket 3 or Mavic 4 and most phones do not. Use Premiere's Warp "
                      "Stabilizer for these.", code="NO_MOTION_DATA", files=missing)

    renders = [p for p in plans if not p["reuse"]]
    report = {"dryRun": dry_run, "track": f"V{idx + 1}", "gyroflow": exe,
              "settings": {"smoothness": smoothness, "maxZoomPercent": max_zoom},
              "files": [{"camera": Path(p["media"]).name, **gyro.summary(p["motion"]), "render": str(p["out"]),
                         "reuse": p["reuse"], "keptFrames": list(p["used"]) if p["used"] else "all",
                         "levels": "full range, brought to video range" if p["toVideo"] else "as they are",
                         "estimateSeconds": None if p["reuse"] else gyro.estimate_seconds(p["info"].get("duration")),
                         "estimateGB": None if p["reuse"] else gyro.estimate_gb(p["info"]),  # while it renders
                         "clips": [{"clip": c.get("name"), "start": round(c["start"], 3), "end": round(c["end"], 3),
                                    "shakePx": s.get("px"), "worstPx": s.get("worstPx"), "worstAtSource": s.get("worstAt")}
                                   for c, s in zip(p["clips"], p["shake"])]} for p in plans],
              "baked": True,
              "youCanStillChange": "Motion (scale, position) on top of the stabilised picture. Smoothness and zoom limit: run "
                                   "it again with --smoothness / --max-zoom (a new file beside the first). Fine-tuning by "
                                   "hand: open the .gyroflow project beside the render in Gyroflow, render, replace_clip."}
    if skip_under is not None:
        report["skippedSteady"] = steady
        if not plans:
            return dict(report, swapped=[], note=f"Every clip shakes less than {skip_under:g} px: nothing to do.")
    if any(p["motion"].get("inBodyStabiliser") for p in plans):
        report["note"] = ("The in-body stabiliser was on: Gyroflow reads its movement from the file. Sony's own Catalyst "
                          "wants SteadyShot Off / Active / Dynamic Active; Gyroflow's docs recommend Standard.")
    if renders and not exe:
        raise _refuse("Gyroflow was not found. Install it (github.com/gyroflow/gyroflow/releases, free, GPL-3), then run "
                      "gyro_stabilize once from the command line, not as a dry run, with --gyroflow <Gyroflow.exe or its "
                      "folder>: it is remembered in settings.json. The MCP tool does not take this path.",
                      code="MISSING_DEPENDENCY", **report)
    if dry_run:
        return report

    done, imported = [], []
    try:
        for p in renders:
            there = p["whole"].is_file()  # a render from before: used as it is, and not deleted
            took = {} if there and gyro.same_frames(p["info"], probe(str(p["whole"])) or {}) is None else renderer(exe, p["media"], p["whole"], smoothness, max_zoom, duration=p["info"].get("duration"))
            why = gyro.same_frames(p["info"], probe(str(p["whole"])) or {})
            if why:
                raise _refuse(f"Gyroflow's render of {Path(p['media']).name} cannot stand in for it frame for frame: "
                              f"{why}. Nothing was swapped; the render is at {p['whole']}.", code="VERIFY_FAILED")
            if p["out"] != p["whole"]:
                (finisher or gyro.finish_render)(p["whole"], p["out"], p["used"], p["info"].get("fps"), p["toVideo"])
                kept = (probe(str(p["out"])) or {}).get("frames")
                want = p["used"][1] - p["used"][0] if p["used"] else p["info"].get("frames")
                if want and kept != want:
                    raise _refuse(f"The finished part of {p['whole'].name} came out as {kept} frames, not {want}. Nothing was "
                                  f"swapped; the whole render is at {p['whole']}.", code="VERIFY_FAILED")
                if not there:
                    p["whole"].unlink()  # made a moment ago, by this command
            row = next(f for f in report["files"] if f["render"] == str(p["out"]))
            row.update(renderSeconds=took.get("seconds"), project=took.get("project"))
        if gyroflow and exe and exe != (settings or {}).get(gyro.SETTING):
            try:
                remember(gyro.SETTING, exe)
                report["remembered"] = f"settings.json {gyro.SETTING} = {exe}"
            except Exception as e:  # noqa: BLE001 - remembering is a convenience; the swap goes on
                report["rememberFailed"] = str(e)

        known = rpc("list_project_items").get("items", [])
        same = lambda a, b: os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))
        for p in plans:
            item = next((i for i in known if i.get("mediaPath") and same(i["mediaPath"], p["out"])), None)
            if item is None:
                ops.import_media(rpc, path=str(p["out"]), bin=bin or None)
                known = rpc("list_project_items").get("items", [])
                item = next((i for i in known if i.get("mediaPath") and same(i["mediaPath"], p["out"])), None)
                if item is None:
                    raise BridgeError(f"{p['out'].name} was imported but is not in the project's list.",
                                      code="VERIFY_FAILED", outcome="unknown")
                done.append(f"import {p['out'].name}")
                imported.append(str(p["out"]))
            p["item"] = items.item_ref(item)

        with tempfile.TemporaryDirectory(prefix="pab_gyro_") as folder:
            look = picture or (lambda name, at: _program_picture(rpc, folder, name, at))
            swaps = []
            for p in plans:
                for n, c in enumerate(p["clips"]):
                    mid = (c["start"] + c["end"]) / 2
                    try:
                        before = look(f"gyro_before_{len(swaps)}.png", mid)
                    except BridgeError:
                        before = None
                    undo = f"{label or 'Agent: gyro stabilise'}: {c.get('name')} at {c['start']:.2f}s"
                    now = next((i for i in _tracks(rpc, "video").get(("video", idx), []) if i["start"] <= mid < i["end"]), None)
                    if now is None or not now.get("mediaPath") or not same(now["mediaPath"], p["media"]):
                        raise _refuse(f"The timeline changed while the command ran: at {mid:.2f}s on V{idx + 1} there is "
                                      f"{(now or {}).get('name') or 'nothing'}, not {c.get('name')}. Stopped before swapping it.")
                    part = {}
                    if p["used"]:  # the file begins at camera frame used[0]
                        first = p["used"][0] / p["info"]["fps"]
                        part = {"in_s": max(0.0, (c.get("inPoint") or 0.0) - first), "out_s": c["outPoint"] - first}
                    swapped = ops.replace_clip(rpc, track=f"V{idx + 1}", at=mid, with_item=p["item"], label=undo,
                                               probe_media=probe, **part)
                    done.append(undo)
                    try:
                        after = look(f"gyro_after_{len(swaps)}.png", mid)
                        check = levels_apart(before, after)
                    except BridgeError as e:
                        check = {"error": str(e)}
                    swaps.append({"clip": c.get("name"), "start": round(c["start"], 4), "with": p["item"],
                                  "source": swapped.get("source"), "readdEffects": swapped.get("readdEffects"),
                                  "notes": swapped.get("notes") or None, "pictureCheck": check, "undoLabel": undo})
    except BridgeError as e:
        if done and e.outcome == "not_committed":
            e.outcome = "partial"
        e.data = dict(e.data or {}, completed=done, report=report)
        raise
    report["swapped"] = swaps
    off = [s for s in swaps if isinstance(s.get("pictureCheck"), dict) and "shift" in s["pictureCheck"]
           and (abs(s["pictureCheck"]["shift"]) > LEVELS_SHIFT or s["pictureCheck"]["apart"] > LEVELS_APART)]
    if off:
        report["warning"] = (f"The picture's levels changed at {', '.join(str(s['clip']) for s in off)}: laid over the "
                             "old one it is darker, brighter or another colour. Premiere converts a camera's Log file by "
                             "itself but does not know the stabilised file is Log: select it in the bin, Modify > "
                             "Interpret Footage > Color Space Override, the camera's Log space (UXP cannot set it).")
    unchecked = [s["clip"] for s in swaps if not (isinstance(s.get("pictureCheck"), dict) and "shift" in s["pictureCheck"])]
    if unchecked:
        report["unchecked"] = unchecked
    report["imported"] = imported
    report["undoLabels"] = [s["undoLabel"] for s in swaps]
    return report
