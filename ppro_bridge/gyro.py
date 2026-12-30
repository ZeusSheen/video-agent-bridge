"""The camera's own motion data in a video file, and Gyroflow, which stabilises the clip from it (gyro_stabilize).

Sony cameras write a timed-metadata track ("rtmd") with one packet per frame. Measured on ILCE-7CR XAVC files,
1080p 59.94, 21 Dec 2026 (three clips):
- a packet is a 28-byte header, then SMPTE KLV sets: a 16-byte UL, a BER length, then items (2-byte tag, 2-byte
  length, value), all big-endian;
- 0xe43b gyro: a count and an element size (u32 each), then int16 x, y, z; 0xe435 its rate (2000 Hz: 172,151 samples
  in 86.086 s); 0xe439 its scale (float 70.0): raw / 70 = degrees per second, checked against gravity through a 90-degree
  turn and a 36-degree tilt (within 0.3-5.4 degrees); 0xe437 the first sample's time from the frame, in microseconds;
- 0x8005 the focal length: a 4-bit exponent (minus 16) over a 12-bit mantissa, in metres (0xc1f4 = 50 mm, 0xbdac =
  35 mm, as the lens named in the file's own XML);
- 0xe40d exposure and 0xe40e sensor readout in microseconds (969 = 1/1024 s; 12,992 = 13.0 ms);
- 0xe300 = 1: the in-body stabiliser was on. Its movement is recorded too (0xe40f); Gyroflow reads it, this module does
  not, so a correction from the gyro alone is never made here.
Tag names follow telemetry-parser (github.com/AdrianEddy/telemetry-parser, MIT / Apache-2.0) and Gyroflow's Sony reader.

Gyroflow (github.com/gyroflow/gyroflow, GPL-3) is a separate program the user installs; the bridge calls it and ships
nothing of it. Measured with 1.7.1 on a 57 s clip (1080p 59.94, 10-bit 4:2:2 H.264, Sony lens profile from the file):
141 s for the whole clip (the 4:2:2 H.264 is decoded on the CPU); frame for frame (3420 = 3420, same timecode, each
sampled frame matched its own number); levels unchanged (1 code in 255 after warping back); zoom 1.16-1.34x at its
defaults (smoothness 0.5, max zoom 130 %). Its ProRes encoder takes YUV422P10LE, not P210LE.
"""

import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
from pathlib import Path

from . import console
from .errors import BridgeError

UL = b"\x06\x0e\x2b\x34"
GYRO, GYRO_RATE, GYRO_SCALE = 0xe43b, 0xe435, 0xe439
ACCEL, ACCEL_SCALE = 0xe44b, 0xe449
FOCAL, EXPOSURE, READOUT, STABILISER, MODEL = 0x8005, 0xe40d, 0xe40e, 0xe300, 0x8114

SHAKE_BAND = (2.0, 8.0)       # Hz: hand shake; slower turns are the framing, which a stabiliser keeps
WINDOW_S = 4.0
DEFAULT_SMOOTHNESS, DEFAULT_MAX_ZOOM = 0.5, 130.0   # Gyroflow 1.7.1's own defaults
RENDER_PACE = 2.5             # s of rendering per s of 1080p footage, measured (141 s for 57 s); for estimates only
RENDER_BYTES = 58e6           # bytes per s of 1080p59.94 ProRes 422 HQ, measured (3.31 GB for 57 s); for estimates only
SETTING, ENV = "gyroflowPath", "PAB_GYROFLOW"
SUFFIX = "_gyro"
KEEP_WHOLE = 0.8              # a cut that would keep more of the render than this is not made


def _refuse(message: str, code: str = "PRECONDITION_FAILED", **data) -> BridgeError:
    return BridgeError(message, code=code, outcome="not_committed", data=data or None)


def _numpy():
    try:
        import numpy
    except ImportError as e:
        raise _refuse("Reading the camera's motion data needs numpy. Install it with: " + console.pip_command("numpy"),
                      code="MISSING_DEPENDENCY") from e
    return numpy


def _tool(name: str) -> str:
    exe = shutil.which(name)
    if not exe:
        raise _refuse(f"{name} is not on PATH: gyro_stabilize reads the camera's motion data with it. Install FFmpeg.",
                      code="MISSING_DEPENDENCY")
    return exe


def _clean(path) -> str:
    s = str(path)
    return s[4:] if s.startswith("\\\\?\\") else s


# ---------------------------------------------------------------- the rtmd track

def _ber(b: bytes, i: int) -> tuple[int, int]:
    first = b[i]
    if first < 0x80:
        return first, i + 1
    n = first & 0x7f
    return int.from_bytes(b[i + 1:i + 1 + n], "big"), i + 1 + n


def packet_tags(packet: bytes) -> dict:
    """{tag: [value, ...]} of one rtmd packet (a tag such as 0xe000 comes once per set)."""
    tags = {}
    i = packet.find(UL)
    while 0 <= i and i + 17 <= len(packet):
        n, k = _ber(packet, i + 16)
        body, j = packet[k:k + n], 0
        while j + 4 <= len(body):
            tag, size = struct.unpack_from(">HH", body, j)
            tags.setdefault(tag, []).append(body[j + 4:j + 4 + size])
            j += 4 + size
        i = packet.find(UL, k + n)
    return tags


def focal_mm(value: bytes) -> float | None:
    """0x8005: a 4-bit exponent (minus 16) over a 12-bit mantissa, in metres."""
    if len(value) != 2:
        return None
    v = struct.unpack(">H", value)[0]
    return round((v & 0xfff) * 10.0 ** ((v >> 12) - 16) * 1000, 2) or None


def read_packets(path, run=subprocess.run) -> list[bytes] | None:
    """The rtmd packets of a video file, one per frame; None when it has no such track."""
    probe = run([_tool("ffprobe"), "-v", "error", "-show_entries", "stream=index,codec_tag_string,nb_frames", "-of", "json",
                 _clean(path)], capture_output=True, text=True, timeout=120)
    streams = json.loads(probe.stdout or "{}").get("streams") or []
    track = next((s for s in streams if s.get("codec_tag_string") == "rtmd"), None)
    if track is None:
        return None
    raw = run([_tool("ffmpeg"), "-v", "error", "-nostdin", "-i", _clean(path), "-map", f"0:{track['index']}", "-c", "copy",
               "-f", "data", "-"], capture_output=True, timeout=1800).stdout or b""
    frames = int(track.get("nb_frames") or 0)
    if frames and raw and len(raw) % frames == 0:
        size = len(raw) // frames
        return [raw[i:i + size] for i in range(0, len(raw), size)]
    sizes = run([_tool("ffprobe"), "-v", "error", "-select_streams", str(track["index"]), "-show_entries", "packet=size",
                 "-of", "csv=p=0", _clean(path)], capture_output=True, text=True, timeout=1800).stdout.split()
    out, at = [], 0
    for s in sizes:
        out.append(raw[at:at + int(s)])
        at += int(s)
    return out


def _xml_names(path) -> dict:
    """Camera and lens names from the XML Sony puts at the end of the file (empty when there is none)."""
    try:
        with open(_clean(path), "rb") as f:
            f.seek(max(0, os.path.getsize(_clean(path)) - 2_000_000))
            tail = f.read()
    except OSError:
        return {}
    out = {}
    for key, pattern in (("camera", rb'<Device [^>]*modelName="([^"]*)"'), ("lens", rb'<Lens [^>]*modelName="([^"]*)"')):
        m = re.search(pattern, tail)
        if m:
            out[key] = m.group(1).decode("utf-8", "replace")
    return out


def read_motion(path, run=subprocess.run, packets=None) -> dict | None:
    """What the file records of the camera's motion: the gyro in degrees per second, its rate, the lens, the shutter,
    the sensor readout, whether the in-body stabiliser was on. None: no rtmd track, or no gyro in it."""
    np = _numpy()
    packets = read_packets(path, run) if packets is None else packets
    if not packets:
        return None
    first = packet_tags(packets[0])
    if GYRO not in first or GYRO_RATE not in first or GYRO_SCALE not in first:
        return None
    if len(first[GYRO_RATE][0]) != 4 or len(first[GYRO_SCALE][0]) != 4:
        return None  # damaged
    rate = struct.unpack(">I", first[GYRO_RATE][0])[0]
    scale = struct.unpack(">f", first[GYRO_SCALE][0])[0]
    if not rate or not scale:
        return None
    blocks = []
    for p in packets:
        v = (packet_tags(p).get(GYRO) or [None])[0]
        if v is None or len(v) < 8:
            continue
        count, size = struct.unpack_from(">II", v, 0)
        if size != 6 or len(v) < 8 + count * 6:
            continue
        blocks.append(np.frombuffer(v, ">i2", count * 3, 8).reshape(count, 3))
    if not blocks:
        return None
    gyro = np.concatenate(blocks).astype(np.float64) / scale

    def u32(tag):
        v = (first.get(tag) or [b""])[0]
        return struct.unpack(">I", v)[0] if len(v) == 4 else None
    names = _xml_names(path)
    model = (first.get(MODEL) or [b""])[0].split(b"\0")[0].decode("ascii", "replace").strip()
    return {"gyro": gyro, "rate": rate, "frames": len(packets), "focalMm": focal_mm((first.get(FOCAL) or [b""])[0]),
            "exposureUs": u32(EXPOSURE), "readoutUs": u32(READOUT),
            "inBodyStabiliser": (first.get(STABILISER) or [b""])[0] == b"\x01",
            "camera": names.get("camera") or (model.split(" ")[0] if model else None), "lens": names.get("lens")}


def shake(gyro, rate: float, focal: float | None, long_side: int, start: float = 0.0, end: float | None = None) -> dict:
    """Hand shake in [start, end] s, from the gyro alone: the 2-8 Hz part of the camera's turning (pan and tilt), as
    pixels on the picture's long side for a full-frame sensor (an estimate: the crop and the lens are not modelled).
    Also the worst 4 s and each second's figure."""
    np = _numpy()
    a, b = int(max(0.0, start) * rate), int((end if end is not None else len(gyro) / rate) * rate)
    if min(b, len(gyro)) - a < rate:
        return {"px": None, "note": "less than a second of motion data"}
    # filtered over the whole clip, then cut: filtering only the range would add its own edges as shake
    angle = np.cumsum(np.radians(gyro[:, :2]), axis=0) / rate
    angle -= np.linspace(angle[0], angle[-1], len(angle))
    spectrum = np.fft.rfft(angle, axis=0)
    hz = np.fft.rfftfreq(len(angle), 1.0 / rate)
    spectrum[(hz < SHAKE_BAND[0]) | (hz > SHAKE_BAND[1])] = 0
    band = np.fft.irfft(spectrum, n=len(angle), axis=0)[a:b]
    px_per_rad = (focal or 35.0) / 36.0 * long_side
    per_s = [float(np.sqrt((band[i:i + int(rate)] ** 2).sum(1).mean()) * px_per_rad)
             for i in range(0, len(band) - int(rate) + 1, int(rate))]
    w = max(1, int(WINDOW_S))
    worst = max(((sum(per_s[i:i + w]) / len(per_s[i:i + w]), i) for i in range(max(1, len(per_s) - w + 1))),
                default=(0.0, 0))
    return {"px": round(float(np.sqrt((band ** 2).sum(1).mean()) * px_per_rad), 1),
            "worstPx": round(worst[0], 1), "worstAt": round(start + worst[1], 1),
            "perSecondPx": [round(v, 1) for v in per_s], "focalAssumedMm": None if focal else 35.0}


# ---------------------------------------------------------------- Gyroflow

def find_gyroflow(explicit=None, settings=None, environ=None) -> str | None:
    """Gyroflow.exe: --gyroflow, else PAB_GYROFLOW, else settings.json gyroflowPath, else PATH, else where its installer
    puts it. A folder is taken to hold Gyroflow.exe. Only a file of that name is ever run: the path can come from a
    caller (an MCP client has no other way to start a program), so any other program named in it is refused."""
    environ = os.environ if environ is None else environ
    on_path = shutil.which("gyroflow")
    if on_path and not os.path.isabs(on_path):
        on_path = None  # Windows looks in the current folder first: never run a program from there
    tries = [explicit, environ.get(ENV), (settings or {}).get(SETTING), on_path]
    for base in (environ.get("ProgramFiles"), environ.get("LOCALAPPDATA") and Path(environ["LOCALAPPDATA"]) / "Programs"):
        if base:
            tries.append(Path(base) / "Gyroflow" / "Gyroflow.exe")
    for t in tries:
        if not t:
            continue
        p = Path(_clean(t))
        if p.is_dir():
            p = p / "Gyroflow.exe"
        if p.name.lower() != "gyroflow.exe":
            if t == explicit:
                raise _refuse(f"--gyroflow takes Gyroflow.exe or the folder it is in: {str(p)!r} is not a folder that exists, "
                              "and not a file named Gyroflow.exe.", code="BAD_PARAMS")
            continue
        if p.is_file():
            return str(p)
    return None


STABILISED_NAME = re.compile(re.escape(SUFFIX) + r"(_s\d+_z\d+)?(_f\d+-\d+)?(_tv)?$", re.IGNORECASE)


def is_stabilised(media: str) -> bool:
    """A render of this command: it still carries the camera's motion data (Gyroflow keeps the other tracks), which no
    longer matches its picture."""
    return bool(STABILISED_NAME.search(Path(_clean(media)).stem))


def output_path(media: str, out_dir=None, smoothness=DEFAULT_SMOOTHNESS, max_zoom=DEFAULT_MAX_ZOOM) -> Path:
    """<folder of the media>/stabilised/<name>_gyro.mov; other settings get their own file, so a render the project
    already uses is never written over: <name>_gyro_s30_z110.mov = smoothness 0.30, max zoom 110 %."""
    src = Path(_clean(media))
    tag = ""
    if abs(smoothness - DEFAULT_SMOOTHNESS) > 1e-9 or abs(max_zoom - DEFAULT_MAX_ZOOM) > 1e-9:
        tag = f"_s{round(smoothness * 100):02d}_z{round(max_zoom)}"
    return Path(out_dir or src.parent / "stabilised") / f"{src.stem}{SUFFIX}{tag}.mov"


def used_frames(clips: list, handles: float, info: dict) -> tuple[int, int] | None:
    """(first, last + 1): the camera file's frames the clips use, with `handles` seconds on each side. None: keep the
    whole render (nearly all of it is used, or the length is not known)."""
    fps, total = info.get("fps"), info.get("frames")
    if not fps or not total or any(c.get("outPoint") is None for c in clips):
        return None
    a = max(0, math.floor((min(c.get("inPoint") or 0.0 for c in clips) - handles) * fps + 1e-6))
    b = min(total, math.ceil((max(c["outPoint"] for c in clips) + handles) * fps - 1e-6))
    return None if b - a > KEEP_WHOLE * total or b <= a else (a, b)


def full_range(media: str, run=subprocess.run) -> bool:
    """Whether the camera file is flagged full range (Sony S-Log3). Gyroflow copies the code values into a ProRes, which
    has no such flag, so Premiere stretches them: black 34 became 21 on S-Log3 footage (30 Dec 2026)."""
    proc = run([_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_range", "-of",
                "csv=p=0", _clean(media)], capture_output=True, text=True, timeout=60)
    return (proc.stdout or "").strip().strip(",") == "pc"


def final_path(whole: Path, frames: tuple[int, int] | None, to_video: bool) -> Path:
    """The file that goes on the timeline: the render itself, or C1601_gyro_f1200-1800.mov (cut to those camera frames),
    with _tv when its levels were brought to video range."""
    return whole.with_name(whole.stem + (f"_f{frames[0]}-{frames[1]}" if frames else "") + ("_tv" if to_video else "")
                           + whole.suffix)


def finish_render(whole: Path, out: Path, frames: tuple[int, int] | None, fps: float, to_video: bool,
                  run=subprocess.run) -> None:
    """`out` from the whole render: only `frames`, copied bit for bit (every ProRes frame is a key frame: exact, checked by
    hash, 0.2 s of work), or encoded again as ProRes 422 HQ in video range when the camera file is full range. The
    timecode track is left out: it would still say the camera file's first frame."""
    args = [_tool("ffmpeg"), "-v", "error", "-nostdin", "-y"]
    if frames:  # a quarter frame past the first frame's time: a copy starts at the last frame at or before it
        args += ["-ss", f"{(frames[0] + (-0.25 if to_video else 0.25)) / fps:.6f}" if frames[0] else "0"]
    args += ["-i", str(whole), "-map", "0:v:0"]
    if frames:
        args += ["-frames:v", str(frames[1] - frames[0])]
    if to_video:
        args += ["-vf", "scale=in_range=full:out_range=limited:flags=lanczos+accurate_rnd+full_chroma_int,"
                        "format=yuv422p10le", "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0"]
    else:
        args += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    proc = run(args + ["-write_tmcd", "0", str(out)], capture_output=True, text=True, errors="replace", timeout=3600)
    if proc.returncode != 0 or not out.is_file():
        raise _refuse(f"ffmpeg could not finish {whole.name}: {(proc.stderr or 'no file written').strip()[-300:]}",
                      code="RENDER_FAILED")


def ask_gyroflow(exe: str, media: str, run=subprocess.run) -> dict:
    """What Gyroflow itself finds in a file that is not Sony's: {"camera", "hasMotion"}, from a project file it writes in
    about a second. A camera can be known and still record no motion: DJI's Osmo Pocket 3 and Mavic 4 do (30 Dec 2026)."""
    with tempfile.TemporaryDirectory(prefix="pab_gyro_") as folder:
        out = Path(folder) / "ask.mov"
        try:
            run([exe, _clean(media), "-f", "--export-project", "2", "-p", json.dumps(
                {"codec": "ProRes", "audio": False, "output_path": str(out).replace("\\", "/")})], capture_output=True,
                timeout=120)
            source = json.loads(out.with_suffix(".gyroflow").read_text(encoding="utf-8")).get("gyro_source") or {}
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"camera": None, "hasMotion": False}
    data = source.get("file_metadata")  # packed text: 400-700 characters without samples, 540,000 with (13 s of Sony)
    return {"camera": source.get("detected_source") or None, "hasMotion": isinstance(data, str) and len(data) > 5000}


def render_args(exe: str, media: str, out: Path, smoothness: float, max_zoom: float) -> list[str]:
    """Gyroflow's command line: the whole clip, picture only (the sound stays on the timeline), ProRes 422 HQ 10-bit,
    the timecode kept, and its .gyroflow project beside the file (open it in Gyroflow to fine-tune by hand)."""
    params = {"codec": "ProRes", "codec_options": "ProRes 422 HQ", "pixel_format": "YUV422P10LE", "audio": False,
              "preserve_other_tracks": True, "output_path": str(out).replace("\\", "/")}
    preset = {"version": 2, "stabilization": {"max_zoom": float(max_zoom),
                                              "smoothing_params": [{"name": "smoothness", "value": float(smoothness)}]}}
    return [exe, _clean(media), "-f", "--export-project", "4", "-p", json.dumps(params), "--preset", json.dumps(preset)]


def same_frames(src: dict, out: dict) -> str | None:
    """Why the render cannot stand in for the camera file frame for frame (None: it can)."""
    if not out:
        return "ffprobe could not read the render"
    for key in ("frames", "width", "height"):
        if src.get(key) and out.get(key) != src.get(key):
            return f"{key} is {out.get(key)}, the camera file's {src.get(key)}"
    if src.get("fps") and out.get("fps") and abs(src["fps"] - out["fps"]) > 1e-3:
        return f"frame rate is {out['fps']}, the camera file's {src['fps']}"
    return None


def render(exe: str, media: str, out: Path, smoothness: float, max_zoom: float, run=subprocess.run,
           duration: float | None = None) -> dict:
    """Run Gyroflow; the seconds it took and its last lines. Refuses (RENDER_FAILED) when it fails or writes nothing."""
    out.parent.mkdir(parents=True, exist_ok=True)
    args = render_args(exe, media, out, smoothness, max_zoom)
    t0 = time.monotonic()
    proc = run(args, capture_output=True, text=True, errors="replace",
               timeout=max(600.0, 10 * RENDER_PACE * (duration or 60.0)))
    took = round(time.monotonic() - t0, 1)
    lines = [ln for ln in re.sub(r"\x1b\[[0-9;]*m", "", (proc.stdout or "") + (proc.stderr or "")).splitlines()
             if ln.strip() and "progress" not in ln.lower()]
    if proc.returncode != 0 or not out.is_file():
        errors = [ln for ln in lines if "ERROR" in ln or "fail" in ln.lower()][-4:]
        raise BridgeError(f"Gyroflow did not render {Path(_clean(media)).name} (exit {proc.returncode}): "
                          f"{' | '.join(errors) or 'no file written'}", code="RENDER_FAILED", outcome="not_committed",
                          data={"command": args, "log": lines[-12:]})
    return {"seconds": took, "project": str(out.with_suffix(".gyroflow")) if out.with_suffix(".gyroflow").is_file() else None}


def estimate_seconds(duration: float | None) -> float | None:
    return None if not duration else round(RENDER_PACE * duration)


def estimate_gb(info: dict) -> float | None:
    """Disk space of the render: the whole camera file, ProRes 422 HQ, scaled by picture size and frame rate."""
    if not info.get("duration"):
        return None
    pixels = (info.get("width") or 1920) * (info.get("height") or 1080) / (1920 * 1080)
    return round(RENDER_BYTES * pixels * (info.get("fps") or 59.94) / 59.94 * info["duration"] / 1e9, 1)


def fmt_shutter(us) -> str | None:
    return None if not us else (f"1/{round(1e6 / us)} s" if us < 1e6 else f"{us / 1e6:g} s")


def summary(motion: dict) -> dict:
    """The parts of read_motion's answer worth reporting (no samples)."""
    return {"camera": motion.get("camera"), "lens": motion.get("lens"), "focalMm": motion.get("focalMm"),
            "gyroHz": motion.get("rate"), "shutter": fmt_shutter(motion.get("exposureUs")),
            "readoutMs": None if not motion.get("readoutUs") else round(motion["readoutUs"] / 1000, 2),
            "inBodyStabiliser": motion.get("inBodyStabiliser")}


def ok_number(value, lo, hi, what) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = math.nan
    if not (math.isfinite(v) and lo <= v <= hi):
        raise BridgeError(f"{what} must be between {lo:g} and {hi:g}.", code="BAD_PARAMS", outcome="not_committed")
    return v
