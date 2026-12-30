"""in_sequences: the same command in several sequences, one after the other (the English and the Chinese cut).

Every sequence is tried as a dry run first when the command has one (insert_clip, import_media, add_marker and
add_transition have none), so a refusal in the second sequence is known before
the first is changed. Then, for a command that writes: activate the sequence, make a restore point, run the command
pinned to it, and go on. It stops at the first failure and says which sequences are done. The sequence that was active at
the start is active again afterwards, also after an error.
"""

import contextlib
import io
import shlex

from . import spec
from .errors import BridgeError

# commands that choose their own sequence or project, or never look at a timeline
NOT_HERE = {"select_items", "in_sequences", "swap_item", "copy_grade", "ae", "ae_place", "set_active_sequence", "open_project",
            "ping", "clone_sequence", "list_sequences", "probe_api", "effect_notes", "list_presets", "list_effect_presets"}


def _bad(message: str, **data) -> BridgeError:
    return BridgeError(message, code="BAD_PARAMS", outcome="not_committed", data=data or None)


def split(text: str) -> list[str]:
    """A command line into words: quotes group, a backslash is a plain character (Windows paths)."""
    lex = shlex.shlex(str(text), posix=True, punctuation_chars=False)
    lex.whitespace_split, lex.escape, lex.commenters = True, "", ""
    try:
        return list(lex)
    except ValueError as e:
        raise _bad(f"--run: {e} in {text!r}") from e


def parse(text: str) -> tuple[str, dict]:
    """(command, keyword arguments) of `text`, checked by the CLI's own parser."""
    from . import cli
    words = split(text)
    if not words:
        raise _bad('--run is empty: give a command, e.g. "set_volume --track A1 --at 5 --db -3".')
    name = words[0]
    if name not in spec.command_names() or name in NOT_HERE:
        raise _bad(f"--run: {name!r} is not a command that works on the active sequence.")
    said = io.StringIO()
    try:
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            args = vars(cli.build_parser(only=name).parse_args(words))
    except SystemExit:
        raise _bad(f"--run: {(said.getvalue().strip().splitlines() or ['not a valid command line'])[-1]}") from None
    if args.get("gyroflow"):
        raise _bad("--run: leave out --gyroflow: run gyro_stabilize once by itself from the command line with it (not a dry run); "
                   "settings.json remembers it.")
    for key in ("expect_seq", "expect_fingerprint"):
        if args.get(key):
            raise _bad(f"--run: leave out --{key.replace('_', '-')}: each run is pinned to its own sequence.")
    return name, {k: v for k, v in args.items() if k not in ("action", "expect_fingerprint", "expect_seq")}


def in_sequences(rpc, *, names: list[str], text: str, dry_run: bool, restore_points: bool, activate, restore, call) -> dict:
    """`call(name, rpc, kwargs)` runs one command; `activate(rpc, sequence)`; `restore(rpc)` -> the restore point's name."""
    names = list(dict.fromkeys(names))
    if len(names) < 2:
        raise _bad("Give --seq at least twice: two different sequences.")
    name, kwargs = parse(text)
    writes = spec.command(name)["kind"] == "write"
    can_try = "dry_run" in kwargs
    places = ("output", "report") if writes else ("output", "report", "out_dir", "dir", "render_dir")
    if name == "deliver" or name.startswith("export_") or any(kwargs.get(k) for k in places):
        raise _bad(f"--run: {name} writes a file here, and every sequence would write the same one: run it once in each "
                   "sequence, with a file name of its own.")
    if dry_run and not can_try and (writes or kwargs.get("render")):
        raise _bad(f"{name} has no dry run, so it cannot be tried first (over MCP: `confirm: true` runs it).")
    dry_run = dry_run or bool(kwargs.get("dry_run"))
    start = rpc("get_sequence")["name"]
    report = {"command": name, "dryRun": dry_run, "sequences": [{"name": n} for n in names]}

    def one(row, args, *, note):
        activate(rpc, row["name"])
        now = rpc("get_sequence").get("name")  # also what the requests below are pinned to
        if now != row["name"]:
            raise BridgeError(f'"{row["name"]}" did not become the active sequence ("{now}" is).',
                              code="SEQUENCE_MISMATCH", outcome="not_committed")
        if note and restore_points:
            row["restorePoint"] = restore(rpc)
        return call(name, rpc, dict(args))

    done = []
    try:
        if can_try and (writes or dry_run):
            for row in report["sequences"]:
                row["dryRun"] = one(row, dict(kwargs, dry_run=True), note=False)
        if dry_run:
            if not can_try:
                for row in report["sequences"]:
                    row["result"] = one(row, kwargs, note=False)
            return report
        for row in report["sequences"]:
            row["result"] = one(row, kwargs, note=writes)
            row.pop("dryRun", None)
            done.append(row["name"])
    except BridgeError as e:
        if done and writes and e.outcome == "not_committed":
            e.outcome = "partial"
        e.data = dict(e.data or {}, sequence=row["name"], done=done, report=report)
        raise
    finally:
        activate(rpc, start)
    return report
