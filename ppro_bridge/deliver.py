"""Finishing a file Premiere has rendered (deliver.finish): sound to a loudness target, metadata stripped, the
picture and the length checked against the source, and an optional small phone copy.

Nothing here talks to Premiere. The source is only read. The result is written under a temporary name beside the output
and moved into place with os.replace, so a failed run leaves no half-written file. Whenever the sound is normalised the
picture is copied bit for bit (-c:v copy): only the sound is re-encoded.
"""

import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import media, paths, review
from .errors import BridgeError

LUFS_RANGE = (-30.0, -8.0)
TRUE_PEAK_RANGE = (-9.0, 0.0)
LRA_FLOOR, LRA_CAP = 7.0, 50.0  # the target loudness range is the measured one, kept between these
LOUDNESS_TOLERANCE = 0.6  # LU from the target before a warning (not an error)
PEAK_TOLERANCE = 0.3  # dB over the true-peak limit before a warning
PICTURE_TOLERANCE = 0.05  # seconds beyond one frame that the length may differ
PHONE_RATE_MAX = 12e6  # bits/s: a bigger picture gains nothing on a phone
PHONE_RATE_SCALE = 1.8e6  # below this the picture is scaled down to PHONE_SIDE
PHONE_RATE_MIN = 0.35e6  # below this the clip is too long for the limit
PHONE_AUDIO = 128000
PHONE_SIDE = 720
PHONE_SAFETY = 0.94  # the container and the audio take the rest of the limit
MP4_TYPES = (".mp4", ".m4v")
STRIP = ["-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
         "-flags:a", "+bitexact"]  # Premiere writes the project path and file names into XMP
MEASURED = ("integrated", "truePeak", "range", "threshold", "offset")
_JSON = re.compile(r"\{[^{}]*\}")


def _bad(message: str, code: str = "BAD_PARAMS", outcome: str = "not_committed", data=None) -> BridgeError:
    return BridgeError(message, code=code, outcome=outcome, data=data)


def _number(text) -> float | None:
    """A loudnorm value as a float; None for "-inf" (digital silence) or anything that is not a finite number."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _tail(text: str, lines: int = 4) -> str:
    return " | ".join((text or "").strip().splitlines()[-lines:]) or "no output"


def measure_loudness(path, *, run=subprocess.run) -> dict:
    """ffmpeg's loudnorm first pass over the sound: integrated loudness (LUFS), true peak (dBTP), loudness range (LU),
    threshold and offset. A number that would be -inf (digital silence) comes back None, so such a file is never
    normalised. A file without sound is NO_MEDIA."""
    ffmpeg = review._require_ffmpeg()
    proc = run([ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-i", str(path), "-vn", "-af",
                "loudnorm=print_format=json", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8",
               errors="replace")
    text = proc.stderr or ""
    if proc.returncode != 0 and re.search(r"matches no streams|does not contain any stream", text):
        raise _bad(f"{Path(str(path)).name} has no audio to measure.", code="NO_MEDIA")
    blocks = _JSON.findall(text)
    if not blocks:
        raise _bad(f"ffmpeg gave no loudness report for {Path(str(path)).name}: {_tail(text)}", code="IO_ERROR",
                   outcome="not_committed")
    try:
        doc = json.loads(blocks[-1])
    except ValueError:
        raise _bad(f"ffmpeg's loudness report for {Path(str(path)).name} is not JSON.", code="IO_ERROR")
    return {"integrated": _number(doc.get("input_i")), "truePeak": _number(doc.get("input_tp")),
            "range": _number(doc.get("input_lra")), "threshold": _number(doc.get("input_thresh")),
            "offset": _number(doc.get("target_offset"))}


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _number_in(value, low: float, high: float) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            and low <= value <= high)


def _folder_ok(path: str, what: str) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        raise _bad(f"The folder for {what} does not exist: {folder}")


def _refuse_existing(path: str, overwrite: bool, what: str) -> None:
    if os.path.exists(path) and not overwrite:
        raise _bad(f"{what} {path!r} already exists. Pass overwrite to replace it.", code="CONFIRM_REQUIRED")


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _loudnorm(lufs: float, true_peak: float, measured: dict, lra: float) -> str:
    """The second loudnorm pass: linear gain to the target, using the numbers the first pass measured."""
    return (f"loudnorm=I={lufs:.2f}:TP={true_peak:.2f}:LRA={lra:.2f}:measured_I={measured['integrated']:.2f}"
            f":measured_TP={measured['truePeak']:.2f}:measured_LRA={measured['range']:.2f}"
            f":measured_thresh={measured['threshold']:.2f}:offset={measured['offset']:.2f}:linear=true"
            ":print_format=summary")


def _write_command(ffmpeg: str, src: str, dst: str, ext: str, lufs, true_peak, measured, strip: bool,
                   seconds=None) -> list:
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a:0?"]
    if lufs is None:
        cmd += ["-c", "copy"]
    else:
        lra = min(max(measured["range"], LRA_FLOOR), LRA_CAP)
        sound = _loudnorm(lufs, true_peak, measured, lra)
        if seconds:  # loudnorm leaves up to ~0.1 s of silence at the end (measured): cut to the source's length
            sound += f",aresample=48000,atrim=end={seconds:.6f}"
        cmd += ["-c:v", "copy", "-af", sound]
        if ext == ".mov":
            cmd += ["-c:a", "pcm_s24le", "-ar", "48000"]
        else:  # mp4, m4v and anything else
            cmd += ["-c:a", "aac", "-b:a", "320k", "-ar", "48000"]
    if strip:
        cmd += STRIP
    if ext in (".mp4", ".m4v", ".mov"):
        cmd += ["-movflags", "+faststart"]
    return cmd + [dst]


def _verify(src_info: dict, out_info: dict, out: str) -> dict:
    """Same picture size, same frame count when both know it, and the same length within one frame + 0.05 s. A
    mismatch keeps the file (it is committed) and says where it is."""
    reasons = []
    if not out_info:
        reasons.append("the output cannot be read back")
    else:
        if (src_info.get("width"), src_info.get("height")) != (out_info.get("width"), out_info.get("height")):
            reasons.append(f"picture size {src_info.get('width')}x{src_info.get('height')} became "
                           f"{out_info.get('width')}x{out_info.get('height')}")
        a, b = src_info.get("frames"), out_info.get("frames")
        if a is not None and b is not None and a != b:
            reasons.append(f"frame count {a} became {b}")
    fps = src_info.get("fps")
    tolerance = (1.0 / fps if fps else 0.0) + PICTURE_TOLERANCE
    delta = None
    if out_info and src_info.get("duration") is not None and out_info.get("duration") is not None:
        delta = abs(src_info["duration"] - out_info["duration"])
        if delta > tolerance:
            reasons.append(f"length differs by {delta:.3f} s (limit {tolerance:.3f} s)")
    if reasons:
        raise _bad(f"The file was written to {out} but does not match the source: {'; '.join(reasons)}. It is kept "
                   "there: check it before use.", code="VERIFY_FAILED", outcome="committed",
                   data={"output": out, "reasons": reasons})
    return {"width": src_info.get("width"), "height": src_info.get("height"), "frames": src_info.get("frames"),
            "durationDeltaSeconds": None if delta is None else round(delta, 3), "toleranceSeconds": round(tolerance, 3),
            "ok": True}


def _phone_plan(duration, width: int, height: int, phone_mb: float) -> dict:
    """The picture bitrate that fits phone_mb for this length, and the picture size to use. Refused, before anything is
    written, when the clip is too long for the limit at the lowest bitrate worth sending."""
    if not duration or duration <= 0:
        raise _bad("A phone copy needs a known length; the source has none.", code="PRECONDITION_FAILED")
    limit_bits = phone_mb * 1e6 * 8 * PHONE_SAFETY
    rate = limit_bits / duration - PHONE_AUDIO
    if rate < PHONE_RATE_MIN:
        longest = limit_bits / (PHONE_RATE_MIN + PHONE_AUDIO)
        raise _bad(f"A {phone_mb:g} MB phone copy of this {duration:.1f} s clip would need {rate / 1e3:.0f} kbps of "
                   f"picture, under 350 kbps. The longest clip that fits {phone_mb:g} MB is {longest:.0f} s.",
                   code="PRECONDITION_FAILED")
    rate = min(rate, PHONE_RATE_MAX)
    w, h = width, height
    if rate < PHONE_RATE_SCALE and min(w, h) > PHONE_SIDE:
        short = min(w, h)
        w, h = w * PHONE_SIDE // short, h * PHONE_SIDE // short  # whole numbers: no float drift
    w, h = w // 2 * 2, h // 2 * 2  # yuv420p needs even sizes; rounding down never upscales
    return {"rate": int(rate), "size": (w, h), "scaled": (w, h) != (width, height)}


def _phone_pass(ffmpeg: str, src: str, rate: int, plan: dict, passlog: str, pass_no: int) -> list:
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", src, "-map", "0:v:0", "-c:v", "libx264", "-preset",
           "medium", "-b:v", str(rate), "-pix_fmt", "yuv420p"]
    if plan["scaled"]:
        cmd += ["-vf", "scale=%d:%d" % plan["size"]]
    return cmd + ["-pass", str(pass_no), "-passlogfile", passlog]


def _encode_phone(run, ffmpeg: str, src: str, dst: str, rate: int, plan: dict, strip: bool, passdir: str) -> None:
    passlog = os.path.join(passdir, "pass")
    first = _phone_pass(ffmpeg, src, rate, plan, passlog, 1) + ["-an", "-f", "null", "-"]
    second = _phone_pass(ffmpeg, src, rate, plan, passlog, 2) + ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "128k"]
    second += (STRIP if strip else []) + ["-movflags", "+faststart", dst]
    for cmd in (first, second):
        proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise _bad(f"ffmpeg failed on the phone copy: {_tail(proc.stderr)}", code="IO_ERROR")


def _make_phone(run, ffmpeg: str, src: str, dst: str, plan: dict, phone_mb: float, strip: bool,
                warnings: list) -> dict:
    """Two-pass H.264 of the delivered file. One retry with a lower bitrate when it comes out over the limit; a
    second miss is a warning, and the file is kept. Pass logs live in a temporary folder that is always removed."""
    limit = phone_mb * 1e6
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(dst)), prefix=".deliver-phone-", suffix=".mp4")
    os.close(fd)
    try:
        rate, retried = plan["rate"], False
        with tempfile.TemporaryDirectory(prefix="deliver-pass-") as passdir:
            _encode_phone(run, ffmpeg, src, tmp, rate, plan, strip, passdir)
            size = os.path.getsize(tmp)
            if size > limit:
                retried = True
                rate = int(rate * limit / (size * 1.03))
                _encode_phone(run, ffmpeg, src, tmp, rate, plan, strip, passdir)
                size = os.path.getsize(tmp)
        if size > limit:
            warnings.append(f"The phone copy is {size / 1e6:.2f} MB, over the {phone_mb:g} MB limit after one retry. "
                            "It is kept; shorten the clip or lower phone_mb.")
        os.replace(tmp, dst)
    except BaseException:
        _remove(tmp)
        raise
    return {"path": dst, "bytes": size, "megabytes": round(size / 1e6, 2), "limitMB": phone_mb,
            "overLimit": size > limit, "videoBitrate": rate, "size": list(plan["size"]), "retried": retried}


def finish(src, out, *, lufs=None, true_peak=-1.0, strip_metadata=True, phone=None, phone_mb=30.0,
           overwrite=False, run=subprocess.run, probe=None) -> dict:
    """Write `out` from the rendered `src`: sound to `lufs` (-30 to -8, two-pass loudnorm, true peak at `true_peak`)
    when given, else a straight copy; metadata stripped unless strip_metadata; checked against the source; and a
    phone copy at `phone` (an .mp4) under phone_mb megabytes when given. Returns the report; the source is never
    changed."""
    probe = probe or media.probe_media
    src_text = paths.check(src, what="src")
    if not os.path.isfile(src_text):
        raise _bad(f"src {src_text!r} does not exist.", code="FILE_NOT_FOUND")
    out_text = paths.check(out, what="out")
    ext = Path(src_text).suffix.lower()
    if not ext or Path(out_text).suffix.lower() != ext:
        raise _bad(f"out {out_text!r} must end in the same extension as src ({ext or 'none'}).")
    if _same(src_text, out_text):
        raise _bad("out is the same file as src: the source is never changed.")
    _folder_ok(out_text, "out")
    _refuse_existing(out_text, overwrite, "out")
    if lufs is not None:
        if not _number_in(lufs, *LUFS_RANGE):
            raise _bad(f"lufs must be between -30 and -8, not {lufs!r}.")
        if not _number_in(true_peak, *TRUE_PEAK_RANGE):
            raise _bad(f"true_peak must be between -9 and 0 dBTP, not {true_peak!r}.")
    phone_text = None
    if phone is not None:
        phone_text = paths.check(phone, what="phone", ext=".mp4")
        if _same(phone_text, src_text) or _same(phone_text, out_text):
            raise _bad("phone must be a file of its own: not src and not out.")
        _folder_ok(phone_text, "phone")
        _refuse_existing(phone_text, overwrite, "phone")
        if not _number_in(phone_mb, 0.001, 100000):
            raise _bad(f"phone_mb must be a positive number of megabytes, not {phone_mb!r}.")

    src_info = probe(src_text) or {}
    if not src_info:
        raise BridgeError(f"ffprobe could not read {src_text!r}.", code="IO_ERROR", outcome="not_committed")
    if not src_info.get("width") or not src_info.get("height"):
        raise _bad(f"src {src_text!r} has no picture: only a video file can be finished.")
    phone_plan = _phone_plan(src_info.get("duration"), src_info["width"], src_info["height"], phone_mb) \
        if phone_text else None  # refused before anything is written

    before = None
    if lufs is not None:
        before = measure_loudness(src_text, run=run)
        missing = [key for key in MEASURED if before[key] is None]
        if missing:
            raise _bad(f"The sound of {Path(src_text).name} is silent or unmeasurable ({', '.join(missing)} is -inf): "
                       "it is not normalised.", code="PRECONDITION_FAILED")

    ffmpeg = review._require_ffmpeg()
    src_path, out_path = str(paths.resolved(src_text)), str(paths.resolved(out_text))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(out_path), prefix=".deliver-", suffix=ext)
    os.close(fd)
    warnings = []
    try:
        cmd = _write_command(ffmpeg, src_path, tmp, ext, lufs, true_peak, before, strip_metadata,
                             src_info.get("duration"))
        proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise _bad(f"ffmpeg failed: {_tail(proc.stderr)}", code="IO_ERROR")
        os.replace(tmp, out_path)
    except BaseException:
        _remove(tmp)
        raise

    checks = _verify(src_info, probe(out_path) or {}, out_path)
    loudness = None
    if lufs is not None:
        after = measure_loudness(out_path, run=run)
        lra = min(max(before["range"], LRA_FLOOR), LRA_CAP)
        loudness = {"before": before, "after": after,
                    "target": {"lufs": lufs, "truePeak": true_peak, "range": round(lra, 2)}}
        if after["integrated"] is None:
            warnings.append("The delivered sound has no measurable loudness.")
        elif abs(after["integrated"] - lufs) > LOUDNESS_TOLERANCE:
            warnings.append(f"Loudness is {after['integrated']:.1f} LUFS, {abs(after['integrated'] - lufs):.1f} LU "
                            f"from the {lufs:g} target.")
        if after["truePeak"] is not None and after["truePeak"] > true_peak + PEAK_TOLERANCE:
            warnings.append(f"True peak is {after['truePeak']:.1f} dBTP, over the {true_peak:g} dBTP limit.")

    phone_report = None
    if phone_plan is not None:
        phone_report = _make_phone(run, ffmpeg, out_path, str(paths.resolved(phone_text)), phone_plan, phone_mb,
                                   strip_metadata, warnings)
    return {"source": src_path, "output": out_path, "bytes": os.path.getsize(out_path), "loudness": loudness,
            "metadataStripped": bool(strip_metadata), "checks": checks, "phone": phone_report, "warnings": warnings}
