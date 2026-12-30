"""swap_item: one call swaps every piece of an old project item for a new one, in every named sequence.

A caption or graphic rendered again (v2) is usually cut into several pieces on the timeline, and the same v1 is used
in more than one sequence (English and Chinese). Each video piece is swapped with the caller's `replace` (it keeps the
piece's source range, effects and keyframes), last piece first in each sequence, so a refused step leaves the earlier
pieces in place and easy to see.

Nothing is written before every named sequence is read: a v2 shorter than a piece is refused (PRECONDITION_FAILED),
since the picture would shift. Before each write the active sequence and the clip under the piece are read again; if
either changed the call stops and reports what was done (outcome "partial", data.completed). Afterwards each sequence
is read again. v1 is removed from the project only when every sequence verified and no other sequence uses it.
Audio pieces are reported (audioLeft) but not swapped.

The callables come from the caller: activate(rpc, name), replace(rpc, track_label, at_seconds, new_ref, label),
restore(rpc) -> restore point name, remove_from_project(rpc, item_ref).
"""

import os

from . import framegrid, items
from .errors import BridgeError

NEXT = ("Look at the frames before you trust the swap: export_frame at the middle of a few swapped pieces in each "
        "sequence, and check the picture and the timing against v1.")
AUDIO_NOTE = "audio pieces are not swapped; move them by hand or with replace_clip"
_EPS = 1e-6


def _bad(message: str, **data) -> BridgeError:
    return BridgeError(message, code="BAD_PARAMS", outcome="not_committed", data=data or None)


def _refuse(message: str, code: str = "PRECONDITION_FAILED", outcome: str = "not_committed", **data) -> BridgeError:
    return BridgeError(message, code=code, outcome=outcome, data=data or None)


def _same(a: dict, b: dict) -> bool:
    """Two project items are one when they share a media file; without media paths, when their refs match."""
    if a.get("mediaPath") and b.get("mediaPath"):
        return os.path.normcase(a["mediaPath"]) == os.path.normcase(b["mediaPath"])
    return items.item_ref(a) == items.item_ref(b)


def _is(clip: dict, item: dict) -> bool:
    """A clip is the item's when its media path is the item's; without one, when its project item has the name."""
    if clip.get("mediaPath") and item.get("mediaPath"):
        return os.path.normcase(clip["mediaPath"]) == os.path.normcase(item["mediaPath"])
    return clip.get("projectItem") == item["name"]


def _frame(seq: dict) -> float:
    fps = framegrid.fps_from_timebase(seq.get("timebase"), seq.get("fps") or 30.0)
    return 1.0 / fps


def _mid(piece: dict) -> float:
    return (piece["start"] + piece["end"]) / 2


def _pieces(doc: dict, old: dict, kind: str) -> list[dict]:
    """The clips of one kind (video or audio) that are old, from a list_items reply, in time order."""
    prefix = "V" if kind == "video" else "A"
    found = []
    for track in doc.get(kind) or []:
        for it in track.get("items") or []:
            if it.get("start") is None or it.get("end") is None or not _is(it, old):
                continue
            found.append({"trackIndex": track["index"], "track": f"{prefix}{track['index'] + 1}",
                          "start": float(it["start"]), "end": float(it["end"]),
                          "inPoint": float(it.get("inPoint") or 0.0), "outPoint": float(it.get("outPoint") or 0.0)})
    return sorted(found, key=lambda p: p["start"])


def _active_is(rpc, name: str) -> bool:
    return rpc("get_sequence").get("name") == name


def _plan_one(rpc, name: str, old: dict, activate, want: set | None) -> dict:
    activate(rpc, name)
    if not _active_is(rpc, name):
        raise _refuse(f'"{name}" did not become the active sequence.', code="SEQUENCE_MISMATCH")
    seq = rpc("get_sequence")
    doc = rpc("list_items", {"kinds": ["video", "audio"]})
    video = [p for p in _pieces(doc, old, "video") if want is None or p["trackIndex"] in want]
    return {"name": name, "frame": _frame(seq), "video": video, "audio": _pieces(doc, old, "audio"),
            "restorePoint": None}


def _too_long(plans: list[dict], new: dict) -> list[dict]:
    """Pieces whose source runs more than a frame past the new item's length: a shorter v2 would shift the picture."""
    length = new.get("duration")
    if length is None:
        return []
    return [{"sequence": p["name"], "track": piece["track"], "start": piece["start"], "end": piece["end"],
             "outPoint": piece["outPoint"]}
            for p in plans for piece in p["video"] if piece["outPoint"] - float(length) > p["frame"] + _EPS]


def _still_there(rpc, plan: dict, piece: dict, old: dict) -> None:
    """Before a write: the same sequence is active and the old clip is still under the piece's middle."""
    name, half = plan["name"], plan["frame"] / 2
    if not _active_is(rpc, name):
        raise _refuse(f'"{name}" is no longer the active sequence.', code="SEQUENCE_MISMATCH")
    mid = _mid(piece)
    doc = rpc("list_items", {"kinds": ["video"]})
    under = [it for t in doc.get("video") or [] if t["index"] == piece["trackIndex"] for it in t.get("items") or []
             if it.get("start") is not None and float(it["start"]) <= mid < float(it["end"])]
    if len(under) != 1 or not _is(under[0], old) or abs(float(under[0]["start"]) - piece["start"]) > half \
            or abs(float(under[0]["end"]) - piece["end"]) > half:
        raise _refuse(f'{piece["track"]} at {mid:.3f}s is not the planned piece of "{items.item_ref(old)}" any more.')


def _verify(rpc, plan: dict, old: dict, new: dict, activate) -> None:
    """After the writes: no old piece left on the swapped tracks; each new piece at the old start, end, in point.
    replace_clip puts a piece that covers the whole file back as the whole file, so its end may move by the frame the new
    file is longer or shorter: up to 1.5 frames are taken, and named in the piece's `endMoved`."""
    name, half = plan["name"], plan["frame"] / 2
    activate(rpc, name)
    if not _active_is(rpc, name):
        raise BridgeError(f'"{name}" is not the active sequence to verify.', code="SEQUENCE_MISMATCH",
                          outcome="committed")
    doc = rpc("list_items", {"kinds": ["video"]})
    by_index = {t["index"]: t.get("items") or [] for t in doc.get("video") or []}
    swapped = {p["trackIndex"] for p in plan["video"]}
    left = [{"track": f"V{i + 1}", "start": it.get("start")} for i in swapped for it in by_index.get(i, [])
            if _is(it, old)]
    if left:
        raise BridgeError(f'{len(left)} piece(s) of "{items.item_ref(old)}" still on the timeline in {name}.',
                          code="VERIFY_FAILED", outcome="committed", data={"sequence": name, "left": left})
    for piece in plan["video"]:
        hit = [it for it in by_index.get(piece["trackIndex"], []) if it.get("start") is not None
               and abs(float(it["start"]) - piece["start"]) <= half
               and abs(float(it["end"]) - piece["end"]) <= 1.5 * plan["frame"] + _EPS]
        if len(hit) != 1 or not _is(hit[0], new) or abs(float(hit[0].get("inPoint") or 0.0) - piece["inPoint"]) > half:
            raise BridgeError(f'The new piece on {piece["track"]} at {piece["start"]:.3f}s in {name} does not match '
                              "the old one.", code="VERIFY_FAILED", outcome="committed",
                              data={"sequence": name, "track": piece["track"], "start": piece["start"],
                                    "end": piece["end"], "inPoint": piece["inPoint"]})
        moved = float(hit[0]["end"]) - piece["end"]
        if abs(moved) > half:
            piece["endMoved"] = round(moved, 4)


def _summary(plans: list[dict], old_ref: str, new_ref: str, dry_run: bool, count: int) -> dict:
    audio_left = [{"sequence": p["name"], "track": a["track"], "start": a["start"], "end": a["end"],
                   "note": AUDIO_NOTE} for p in plans for a in p["audio"]]
    return {"old": old_ref, "new": new_ref, "dryRun": dry_run,
            "sequences": [{"name": p["name"], "restorePoint": p["restorePoint"],
                           "pieces": [{"track": v["track"], "start": v["start"], "end": v["end"],
                                       "inPoint": v["inPoint"],
                                       **({"endMoved": v["endMoved"]} if "endMoved" in v else {})}
                                      for v in p["video"]]} for p in plans],
            "count": count, "audioLeft": audio_left, "removedOld": False, "oldKept": None, "next": NEXT}


def swap_item(rpc, *, old: dict, new: dict, sequences: list[str] | None = None, tracks: list[int] | None = None,
              remove_old: bool = False, dry_run: bool = False, label: str | None = None, activate, replace, restore,
              remove_from_project) -> dict:
    """Swap every video piece of `old` for `new` in the named sequences (None = the active one), then optionally
    remove `old` from the project. `old` and `new` are project items as items.resolve_item returns them."""
    if _same(old, new):
        raise _bad("old and new are the same project item.")
    old_ref, new_ref = items.item_ref(old), items.item_ref(new)
    label = label or f"swap {old_ref} -> {new_ref}"
    want = None if tracks is None else {int(t) for t in tracks}
    start = rpc("get_sequence")["name"]
    names = list(dict.fromkeys(sequences or [start]))
    completed: list[str] = []
    wrote = False
    try:
        plans = [_plan_one(rpc, n, old, activate, want) for n in names]
        count = sum(len(p["video"]) for p in plans)
        if not count:
            raise _refuse(f'No video clip of "{old_ref}" in {", ".join(names)}.', code="NOT_FOUND")
        too_long = _too_long(plans, new)
        if too_long:
            raise _refuse(f'{len(too_long)} piece(s) run past the end of "{new_ref}": a shorter v2 would shift '
                          "the picture. Nothing was changed.", tooLong=too_long)
        if dry_run:
            return _summary(plans, old_ref, new_ref, True, count)

        try:
            for plan in (p for p in plans if p["video"]):
                activate(rpc, plan["name"])
                if not _active_is(rpc, plan["name"]):
                    raise _refuse(f'"{plan["name"]}" did not become the active sequence.', code="SEQUENCE_MISMATCH")
                plan["restorePoint"] = restore(rpc)
                if plan["restorePoint"]:
                    completed.append(f'restore point "{plan["restorePoint"]}" in {plan["name"]}')
                for piece in sorted(plan["video"], key=lambda p: p["start"], reverse=True):
                    _still_there(rpc, plan, piece, old)
                    replace(rpc, piece["track"], _mid(piece), new_ref, label)
                    wrote = True
                    completed.append(f'{plan["name"]} {piece["track"]} {piece["start"]:.3f}-{piece["end"]:.3f} '
                                     f"-> {new_ref}")
        except BridgeError as e:
            if not wrote:
                raise
            raise BridgeError(str(e), code=e.code, outcome="unknown" if e.outcome == "unknown" else "partial",
                              data={"completed": completed, "old": old_ref, "new": new_ref}, hint=e.hint)

        for plan in (p for p in plans if p["video"]):
            _verify(rpc, plan, old, new, activate)
        report = _summary(plans, old_ref, new_ref, False, count)
        if remove_old:
            try:
                remove_from_project(rpc, old_ref)
                report["removedOld"] = True
            except BridgeError as e:
                if e.code != "IN_USE":
                    raise BridgeError(str(e), code=e.code, outcome="committed",
                                      data={"completed": completed, "old": old_ref, "new": new_ref})
                report["oldKept"] = str(e)
        return report
    finally:
        activate(rpc, start)
