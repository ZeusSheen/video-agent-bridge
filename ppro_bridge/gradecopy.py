"""copy_grade: the Lumetri grade of the clips in one sequence, copied onto the same footage in another.

The English and the Chinese cut of a video hold the same shots in another order and at other times. Clips are matched
by footage, never by time: a target clip takes the grade of the source clip with the same media file whose source range
overlaps it most (at least half a second, or half of the shorter one). Only what the API can set is written: numbers,
booleans and lists of numbers. Curves, LUT and Look names and HSL key colours are reported under notCopied, not sent.

Order: remember the active sequence, activate the source and read it, activate the target and plan, then (unless
dry run) make a restore point of the target, write clip by clip, read every clip back, and activate the sequence that
was active at the start, also after an error.
"""

import os

from .errors import BridgeError

LUMETRI = "AE.ADBE Lumetri"
TOL = 1e-4        # two numbers count as the same below this difference
EPS = 1e-3        # overlaps closer than this count as equal (seconds)
# params that point at a LUT or a Look by its place in a list, or belong to one (27.1 and 27.2: input LUT 6 and 7, Look 34
# and 35 with its colour space 37, LUT data and analysis 122-129): a number copied here could name another LUT
LISTED = {6, 7, 34, 35, 37} | set(range(122, 130))
HALF = 0.5        # s: an overlap this long, or half the shorter clip, makes two clips the same shot


def _bad(message: str, **data) -> BridgeError:
    return BridgeError(message, code="BAD_PARAMS", outcome="not_committed", data=data or None)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _settable(v) -> bool:
    """A value set_params can write: a number, a boolean or a list of numbers."""
    if isinstance(v, bool) or _is_number(v):
        return True
    return isinstance(v, list) and bool(v) and all(_is_number(x) for x in v)


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return abs(a - b) <= TOL
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _lumetri(clip: dict) -> list[dict]:
    return [c for c in clip.get("components") or [] if c.get("matchName") == LUMETRI]


def _params(component: dict | None) -> dict:
    return {p.get("index"): p for p in (component or {}).get("params") or []}


def _same_grade(a: list[dict], b: list[dict]) -> bool:
    """Two grades are the same when every occurrence holds the same value for every param."""
    if len(a) != len(b):
        return False
    for ca, cb in zip(a, b):
        pa, pb = _params(ca), _params(cb)
        for index in set(pa) | set(pb):
            if not _same((pa.get(index) or {}).get("value"), (pb.get(index) or {}).get("value")):
                return False
    return True


def _label(clip: dict) -> dict:
    return {"track": clip["track"], "name": clip.get("name"), "start": clip.get("start")}


def _read(rpc, tracks: list[int]) -> list[dict]:
    """Every video clip on `tracks` with its components (inspect_items rows carry the list_items fields too)."""
    doc = rpc("list_items", {"kinds": ["video"]})
    indexes = [t["index"] for t in doc.get("video") or [] if t.get("index") in tracks] if tracks is not None else \
        [t["index"] for t in doc.get("video") or []]
    if not indexes:
        return []
    ends = [i["end"] for t in doc.get("video") or [] for i in t.get("items") or [] if i.get("end") is not None]
    span = max(ends or [0.0]) + 1.0
    data = rpc("inspect_items", {"videoTracks": indexes, "fromSeconds": 0.0, "toSeconds": span})
    clips = []
    for t in data.get("tracks") or []:
        if t.get("kind", "video") != "video":
            continue
        for c in t.get("clips") or []:
            if c.get("start") is None or c.get("end") is None:
                continue
            clips.append(dict(c, track=t["index"]))
    return clips


def _overlap(t: dict, s: dict) -> float:
    lo = max(t["inPoint"], s["inPoint"])
    hi = min(t["outPoint"], s["outPoint"])
    return hi - lo


def _is_match(ov: float, t: dict, s: dict) -> bool:
    shorter = min(t["outPoint"] - t["inPoint"], s["outPoint"] - s["inPoint"])
    return ov > 0 and (ov >= HALF or ov >= shorter / 2)


def _partner(t: dict, source: list[dict]) -> tuple[str, dict | None, list[dict]]:
    """(status, source clip, candidates). status: "none" (no partner), "ok", or "ambiguous" (equal overlaps with
    different grades). The largest overlap wins."""
    if not t.get("mediaPath") or t.get("inPoint") is None or t.get("outPoint") is None:
        return "none", None, []
    key = os.path.normcase(t["mediaPath"])
    cands = []
    for s in source:
        if not s.get("mediaPath") or s.get("inPoint") is None or s.get("outPoint") is None:
            continue
        if os.path.normcase(s["mediaPath"]) != key:
            continue
        ov = _overlap(t, s)
        if _is_match(ov, t, s):
            cands.append((ov, s))
    if not cands:
        return "none", None, []
    best = max(ov for ov, _ in cands)
    top = [s for ov, s in cands if best - ov <= EPS]
    if len(top) > 1 and not all(_same_grade(_lumetri(top[0]), _lumetri(s)) for s in top[1:]):
        return "ambiguous", None, top
    return "ok", top[0], top


def _plan_clip(t: dict, s: dict) -> tuple[list[dict], list[str]]:
    """(components to write on the target, names of params that were not copied) for one target clip."""
    comps, skipped = [], []
    t_grade = _lumetri(t)
    for i, sc in enumerate(_lumetri(s)):
        tc = t_grade[i] if i < len(t_grade) else None
        tp = _params(tc)
        params = []
        for p in sc.get("params") or []:
            name, index, value = p.get("name") or str(p.get("index")), p.get("index"), p.get("value")
            other = tp.get(index) or {}
            tval = other.get("value") if tc is not None else None
            differs = value is not None and (tc is None or not _same(value, tval))
            if p.get("keyframed") or p.get("keyframes"):
                skipped.append(name)  # keys on the source: never sent, always named
                continue
            if index in LISTED or not _settable(value):
                if differs:
                    skipped.append(name)
                continue
            if tc is not None and other.get("keyframed") and differs:
                skipped.append(name)  # the target's own keys would hide a static value
                continue
            if tc is None:
                if value is not None:
                    params.append({"index": index, "value": value})
            elif differs or index not in tp:
                params.append({"index": index, "value": value})
        if params:
            comps.append({"matchName": LUMETRI, "occurrence": i + 1, "params": params})
    return comps, list(dict.fromkeys(skipped))


def _check_sequence(rpc, want: str, written: bool, completed: list):
    now = rpc("get_sequence").get("name")
    if now != want:
        raise BridgeError(f'The active sequence changed to "{now}" while the command ran (another client of the bridge '
                          f'or a click in Premiere); stopped before writing to "{want}".', code="SEQUENCE_MISMATCH",
                          outcome="partial" if written else "not_committed",
                          data={"completed": completed} if written else None)


def _values_match(comps: list[dict], read: list[dict]) -> list[str]:
    """Names of the params whose read-back differs from what was sent."""
    bad = []
    for sent in comps:
        got = _params(read[sent["occurrence"] - 1]) if sent["occurrence"] - 1 < len(read) else {}
        for p in sent["params"]:
            if not _same(p["value"], (got.get(p["index"]) or {}).get("value")):
                bad.append(str(p["index"]))
    return bad


def copy_grade(rpc, *, from_seq, to_seq, tracks=None, dry_run=False, label=None, activate, restore) -> dict:
    """Copy the Lumetri grade of the clips of `from_seq` onto the matching clips of `to_seq` (see the module doc).

    `activate(rpc, name)` makes a sequence active; `restore(rpc)` makes a restore point of the active sequence and
    returns its name. `tracks`: video track indexes of the target (None: all)."""
    if from_seq == to_seq:
        raise _bad("from and to are the same sequence: there is nothing to copy.", sequence=from_seq)
    if tracks is not None and (not isinstance(tracks, list) or not all(isinstance(i, int) and i >= 0 for i in tracks)):
        raise _bad("tracks must be a list of video track indexes (0-based), or omitted for all.")
    start = rpc("get_sequence").get("name")
    report = {"from": from_seq, "to": to_seq, "dryRun": bool(dry_run), "restorePoint": None, "clips": [],
              "ambiguous": [], "withoutGrade": [], "notCopied": [], "unmatched": [], "undoSteps": 0, "mismatch": []}
    try:
        _run(rpc, report, from_seq, to_seq, tracks, dry_run, label, activate, restore)
    except BaseException as err:
        _back(rpc, activate, start, err)
        raise
    _back(rpc, activate, start, None, report)
    return report


def _run(rpc, report, from_seq, to_seq, tracks, dry_run, label, activate, restore):
    activate(rpc, from_seq)
    _check_sequence(rpc, from_seq, False, [])
    source = _read(rpc, None)
    activate(rpc, to_seq)
    _check_sequence(rpc, to_seq, False, [])
    target = _read(rpc, tracks)

    plan = []
    for t in target:
        status, s, cands = _partner(t, source)
        row = _label(t)
        if status == "none":
            report["unmatched"].append(row)
            continue
        if status == "ambiguous":
            report["ambiguous"].append(dict(row, candidates=[c.get("name") for c in cands]))
            continue
        if not _lumetri(s):
            report["withoutGrade"].append(dict(row, source=s.get("name"), **{"from": s.get("start")}))
            continue
        comps, skipped = _plan_clip(t, s)
        if skipped:
            report["notCopied"].append(dict(row, params=skipped))
        count = sum(len(c["params"]) for c in comps)
        entry = dict(row, **{"from": s.get("start"), "params": count})
        report["clips"].append(entry)
        if comps:
            plan.append((t, comps, entry))
    if dry_run or not plan:  # nothing to write: no restore point either
        return

    _check_sequence(rpc, to_seq, False, [])
    report["restorePoint"] = restore(rpc)
    done = []
    try:
        for t, comps, entry in plan:
            _check_sequence(rpc, to_seq, bool(done), list(done))
            mid = (t["start"] + t["end"]) / 2
            rpc("set_params", {"videoTrack": t["track"], "atSeconds": mid, "components": comps,
                               "undoLabel": f"{label or 'Agent: copy grade'} {t.get('name')}"})
            done.append(entry)
            report["undoSteps"] += 1
    except BridgeError as e:
        if done and e.outcome != "unknown":
            e.outcome = "partial"
        e.data = dict(e.data or {}, completed=done, report=report)
        raise

    for (t, comps, entry) in plan:
        try:  # every write has landed: a switch now stops the read-back, not the result
            _check_sequence(rpc, to_seq, False, [])
        except BridgeError as e:
            e.outcome, e.data = "committed", dict(e.data or {}, report=report)
            raise
        mid = (t["start"] + t["end"]) / 2
        read = _read_at(rpc, t["track"], mid)
        bad = _values_match(comps, _lumetri(read) if read else [])
        if bad:
            report["mismatch"].append(dict(_label(t), params=bad))
    if report["mismatch"]:
        raise BridgeError(f"{len(report['mismatch'])} clip(s) do not read back the grade that was written.",
                          code="VERIFY_FAILED", outcome="committed", data={"mismatch": report["mismatch"],
                                                                           "report": report})


def _read_at(rpc, track: int, at: float):
    data = rpc("inspect_items", {"videoTracks": [track], "fromSeconds": at, "toSeconds": at})
    for t in data.get("tracks") or []:
        for c in t.get("clips") or []:
            if c.get("start") is not None and c["start"] <= at < c["end"]:
                return c
    return None


def _back(rpc, activate, start: str, error, report: dict | None = None):
    """Make `start` the active sequence again. Never hides an error already on its way: it is reported as a hint."""
    try:
        if rpc("get_sequence").get("name") != start:
            activate(rpc, start)
    except BridgeError as e:
        note = f'Could not make "{start}" the active sequence again: {e}'
        if error is not None and isinstance(error, BridgeError):
            error.hint = f"{error.hint or ''} {note}".strip()
            return
        if error is None:
            raise BridgeError(note, code="PRECONDITION_FAILED",
                              outcome="committed" if report and report.get("undoSteps") else "not_committed")
