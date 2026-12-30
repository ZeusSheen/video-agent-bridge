"""ae_place: a comp from After Effects into Premiere in one go: render it, check the file, import it, and put it on the
timeline - in place of the version it replaces, or at a time on a track.

Both apps are asked through the same broker. In After Effects: the comp is added to the render queue, the output module
template applied, the file set, the render followed to its end. The user's own QUEUED items are set aside first
(rq.set render: false) and put back afterwards, because After Effects renders every queued item. In Premiere the rest is
swap_item (a new version of something already cut in) or import_media + insert_clip.
"""

import time
from pathlib import Path

from . import paths
from .errors import BridgeError

# After Effects' own "High Quality with Alpha" output module (QuickTime, RGB + Alpha, premultiplied), as its UI language
# names it: the default when no template is given
ALPHA_TEMPLATES = ("High Quality with Alpha", "具有 Alpha 的高品质")
STARTING = 30.0  # seconds a render may take to show up as running or done


def _bad(message: str, code="BAD_PARAMS", outcome="not_committed", **data) -> BridgeError:
    return BridgeError(message, code=code, outcome=outcome, data=data or None)


def _ops(rpc, ops: list, label: str) -> list:
    data = rpc("ae.apply_ops", {"ops": ops, "undoLabel": label})
    results = data.get("results") or []
    if data.get("verified") is not True:
        raise _bad(f"After Effects did not take every step of {label!r}.", code="VERIFY_FAILED", outcome="partial",
                   results=results)
    return results


def find_comp(rpc, name) -> dict:
    found = [i for i in rpc("ae.inspect", {}).get("items", []) if i.get("type") == "comp"
             and (i.get("name") == name or str(i.get("id")) == str(name))]
    if not found:
        raise _bad(f"After Effects has no comp {name!r}.", code="NOT_FOUND")
    if len(found) > 1:
        raise _bad(f"{len(found)} comps are called {name!r}: give the comp's id.", code="AMBIGUOUS",
                   ids=[i.get("id") for i in found])
    return found[0]


def _entries(rpc) -> list:
    return rpc("ae.query", {"what": "render_queue"}).get("entries") or []


def _template(entry: dict, wanted: str | None) -> str:
    offered = entry["outputModules"][0].get("templates") or []
    for name in ([wanted] if wanted else ALPHA_TEMPLATES):
        if name in offered:
            return name
    raise _bad(f"No output module template {wanted!r}." if wanted else "Give --template: After Effects' own alpha "
               "template was not found under its English or Chinese name.", code="NOT_FOUND",
               templates=[t for t in offered if not t.startswith("_HIDDEN")])


def _wait(rpc, job: str, *, sleep, poll: float, stall: float, clock) -> dict:
    began = clock()
    while True:
        now = next((j for j in rpc("ae.query", {"what": "render_status"}).get("jobs", []) if j.get("jobId") == job), {})
        if now.get("ended") or now.get("state") in ("done", "failed", "stopped"):
            return now
        if clock() - began > stall:
            raise _bad(f"The render is not done after {stall:g} s. It is still After Effects' job {job}: "
                       "ae query render_status follows it, ae render_stop stops it.", code="EXPORT_STALLED",
                       outcome="unknown", jobId=job)
        sleep(poll)


def render(rpc, *, comp, output, template=None, timeout=1800.0, poll=1.0, sleep=time.sleep, clock=time.monotonic,
           probe) -> dict:
    """Render one comp to `output` and check the file. The queue is left as it was found."""
    target = find_comp(rpc, comp)
    label = f"Agent: render {target['name']}"
    mine, aside = None, []
    problem = None
    try:
        aside = [e["index"] for e in _entries(rpc) if e.get("status") == "QUEUED" and e.get("render") is not False]
        if aside:
            _ops(rpc, [{"op": "rq.set", "rqIndex": i, "props": {"render": False}} for i in aside], label)
        added = _ops(rpc, [{"op": "rq.add", "compId": target["id"]}], label)
        mine = added[0]["readBack"]["rqIndex"]
        entry = next(e for e in _entries(rpc) if e["index"] == mine)
        used = _template(entry, template)
        _ops(rpc, [{"op": "om.apply_template", "rqIndex": mine, "omIndex": 1, "template": used},
                   {"op": "om.set_file", "rqIndex": mine, "omIndex": 1, "path": str(output)}], label)
        file = next(e for e in _entries(rpc) if e["index"] == mine)["outputModules"][0]["file"]
        if Path(file).suffix.lower() != Path(output).suffix.lower():
            raise _bad(f"The template {used!r} writes {Path(file).suffix} files, not {Path(output).suffix}: name the "
                       "output that way or give another --template.", template=used)
        job = rpc("ae.render", {"items": [mine]})
        end = _wait(rpc, job["jobId"], sleep=sleep, poll=poll, stall=timeout, clock=clock)
        if end.get("state") != "done":
            raise _bad(f"After Effects' render ended as {end.get('state')}: {end.get('error') or 'no reason given'}.",
                       code="EXPORT_FAILED", outcome="unknown", job=end)
    except BridgeError as e:
        problem = e
        raise
    finally:
        # a render still going keeps its queue item; everything else goes back as it was
        if not (problem is not None and problem.code == "EXPORT_STALLED"):
            back = [{"op": "rq.remove", "rqIndex": mine}] if mine else []
            back += [{"op": "rq.set", "rqIndex": i, "props": {"render": True}} for i in aside]
            for op in back:
                try:
                    _ops(rpc, [op], label)
                except BridgeError:
                    if problem is None:
                        raise
    info = probe(str(output)) or {}
    if not info.get("duration"):
        raise _bad(f"After Effects says it is done, but {output} cannot be read.", code="VERIFY_FAILED",
                   outcome="committed", output=str(output))
    reasons = []
    if (info.get("width"), info.get("height")) != (target.get("width"), target.get("height")):
        reasons.append(f"{info.get('width')}x{info.get('height')}, the comp is {target.get('width')}x{target.get('height')}")
    if target.get("durationSeconds") and abs(info["duration"] - target["durationSeconds"]) > 0.1:
        reasons.append(f"{info['duration']:.2f} s, the comp is {target['durationSeconds']:.2f} s (its render settings "
                       "may render the work area only)")
    return {"comp": target["name"], "compId": target["id"], "output": str(output), "template": used,
            "renderSeconds": end.get("seconds"), "file": {k: info.get(k) for k in ("width", "height", "fps", "duration",
                                                                                   "videoCodec")},
            "warnings": [f"The file is {r}." for r in reasons], "setAside": aside}


def check(*, output, replace, at, track, seq, all_sequences, remove_old, no_restore_point):
    """The options, before anything is rendered: the output's path."""
    out = paths.resolved(paths.check(output, what="--output"))
    if not out.parent.is_dir():
        raise _bad(f"No folder {out.parent}", code="FILE_NOT_FOUND")
    if out.exists():
        raise _bad(f"{out} exists: give the new version a name of its own (After Effects would stop on an overwrite "
                   "question, and Premiere keeps showing a file it has open).", code="CONFIRM_REQUIRED", output=str(out))
    if replace and at is not None:
        raise _bad("--replace puts the render where the old version is: --at does not go with it.")
    if (at is None) != (track is None) and not replace:
        raise _bad("--at and --track go together.")
    if not replace and (seq or all_sequences or remove_old):
        raise _bad("--seq, --all-sequences and --remove-old go with --replace.")
    if remove_old and not no_restore_point:
        raise _bad("--remove-old needs --no-restore-point: a restore point would still use the old item.")
    return out
