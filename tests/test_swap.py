"""swap_item (ppro_bridge.swap): every piece of v1 swapped in every named sequence, the refusals and the partial stop,
checked against an in-memory timeline. The callables are stubs; nothing here touches Premiere or a media file."""

import helpers  # noqa: F401  (first: points PPRO_BRIDGE_URL at a dead port)

import unittest

from helpers import BridgeError

from ppro_bridge import spec, swap

V1 = {"name": "caption v1", "bin": "Captions", "mediaPath": "C:" "/Captions/v1.mov", "duration": 10.0}
V2 = {"name": "caption v2", "bin": "Captions", "mediaPath": "C:" "/Captions/v2.mov", "duration": 10.0}
TITLE = {"name": "title", "mediaPath": "C:" "/Titles/title.mov"}


def clip(item, start, end, in_point, track_name=None):
    return {"name": item["name"], "projectItem": item["name"], "mediaPath": item["mediaPath"], "start": start,
            "end": end, "inPoint": in_point, "outPoint": in_point + (end - start), "speed": 1}


class Timeline:
    """Sequences with video and audio tracks (lists of clips), the calls made, and the writes (replace, restore,
    remove). `after_write` runs after each replace: a test can switch the active sequence there."""

    def __init__(self, active, seqs):
        self.active = active
        self.seqs = seqs
        self.writes = []
        self.calls = []
        self.keep_old = False
        self.after_write = None
        self.noop = False

    def rpc(self, action, params=None):
        params = dict(params or {})
        self.calls.append(action)
        problems = spec.check_params(action, params)
        assert not problems, problems
        if action == "get_sequence":
            return {"name": self.active, "fps": 25.0, "timebase": None, "width": 1080, "height": 1920}
        if action == "list_items":
            seq = self.seqs[self.active]
            return {"sequence": self.active,
                    **{k: [{"index": i, "items": [dict(c) for c in t]} for i, t in enumerate(seq[k])]
                       for k in params["kinds"]}}
        raise AssertionError(f"unexpected call {action}")

    def activate(self, rpc, name):
        if name not in self.seqs:
            raise BridgeError(f'No sequence "{name}".', code="NOT_FOUND", outcome="not_committed")
        self.active = name

    def replace(self, rpc, track_label, at, new_ref, label):
        self.writes.append(("replace", self.active, track_label, round(at, 3), new_ref))
        idx = int(track_label[1:]) - 1
        target = next(c for c in self.seqs[self.active]["video"][idx] if c["start"] <= at < c["end"])
        if self.noop:
            return
        target.update(name=V2["name"], projectItem=V2["name"], mediaPath=V2["mediaPath"])
        if self.after_write:
            self.after_write(self)

    def restore(self, rpc):
        self.writes.append(("restore", self.active))
        return f"restore {self.active}"

    def remove_from_project(self, rpc, ref):
        self.writes.append(("remove", ref))
        if self.keep_old:
            raise BridgeError(f'"{ref}" is still used in another sequence.', code="IN_USE",
                              outcome="not_committed")

    def replaces(self):
        return [(w[1], w[3]) for w in self.writes if w[0] == "replace"]

    def names_on(self, seq, kind, idx):
        return [c["mediaPath"] for c in self.seqs[seq][kind][idx]]


def two_sequences(audio=None):
    """EN: three pieces of v1 on V1 (and the title on V2); CN: two pieces of v1 on V1."""
    en = {"video": [[clip(V1, 0, 2, 0.5), clip(V1, 2, 5, 2.5), clip(V1, 5, 9, 5.5)],
                    [clip(TITLE, 0, 9, 0)]],
          "audio": audio or [[]]}
    cn = {"video": [[clip(V1, 0, 3, 0.0), clip(V1, 3, 6, 3.0)]], "audio": [[]]}
    return {"EN": en, "CN": cn}


def run(tl, **kw):
    kw.setdefault("old", V1)
    kw.setdefault("new", V2)
    return swap.swap_item(tl.rpc, activate=tl.activate, replace=tl.replace, restore=tl.restore,
                          remove_from_project=tl.remove_from_project, **kw)


class SwapItemTest(unittest.TestCase):
    def test_three_pieces_and_two_pieces_are_swapped_last_first(self):
        tl = Timeline("EN", two_sequences())
        out = run(tl, sequences=["EN", "CN"], remove_old=True)
        self.assertEqual(tl.replaces(), [("EN", 7.0), ("EN", 3.5), ("EN", 1.0), ("CN", 4.5), ("CN", 1.5)])
        self.assertEqual(tl.writes[0], ("restore", "EN"))
        self.assertEqual(out["count"], 5)
        self.assertTrue(out["removedOld"])
        self.assertIsNone(out["oldKept"])
        self.assertFalse(out["dryRun"])
        self.assertEqual([s["name"] for s in out["sequences"]], ["EN", "CN"])
        self.assertEqual(len(out["sequences"][0]["pieces"]), 3)
        self.assertEqual(out["sequences"][0]["pieces"][0], {"track": "V1", "start": 0.0, "end": 2.0, "inPoint": 0.5})
        self.assertEqual(out["sequences"][0]["restorePoint"], "restore EN")
        self.assertIn("frames", out["next"])
        self.assertEqual(tl.names_on("EN", "video", 0), [V2["mediaPath"]] * 3)
        self.assertEqual(tl.names_on("CN", "video", 0), [V2["mediaPath"]] * 2)
        self.assertEqual(tl.names_on("EN", "video", 1), [TITLE["mediaPath"]])  # the title on V2 is untouched
        self.assertEqual(tl.active, "EN")

    def test_the_sequence_active_at_the_start_is_active_at_the_end(self):
        tl = Timeline("CN", two_sequences())
        run(tl, sequences=["EN", "CN"])
        self.assertEqual(tl.active, "CN")

    def test_a_switch_half_way_stops_partial_and_lists_what_was_done(self):
        tl = Timeline("EN", two_sequences())

        def switch_once(t):
            t.after_write = None
            t.active = "CN"

        tl.after_write = switch_once
        with self.assertRaises(BridgeError) as ctx:
            run(tl, sequences=["EN", "CN"], remove_old=True)
        err = ctx.exception
        self.assertEqual(err.code, "SEQUENCE_MISMATCH")
        self.assertEqual(err.outcome, "partial")
        completed = err.data["completed"]
        self.assertTrue(any(c.startswith("restore point") for c in completed))
        self.assertTrue(any(c.startswith("EN V1 5.000-9.000") for c in completed))
        self.assertEqual(tl.replaces(), [("EN", 7.0)])  # the two earlier EN pieces and CN were not touched
        self.assertNotIn(("remove", V1["bin"] + "/" + V1["name"]), tl.writes)
        self.assertEqual(tl.active, "EN")  # the start sequence is active again even after a stop

    def test_a_too_short_v2_is_refused_before_any_write(self):
        tl = Timeline("EN", two_sequences())
        short = dict(V2, duration=4.0)
        with self.assertRaises(BridgeError) as ctx:
            run(tl, sequences=["EN", "CN"], new=short, remove_old=True)
        self.assertEqual(ctx.exception.code, "PRECONDITION_FAILED")
        self.assertEqual(ctx.exception.outcome, "not_committed")
        too_long = ctx.exception.data["tooLong"]
        # outPoints 5.5 and 9.5 in EN, 6.0 in CN: past 4 s plus a frame
        self.assertEqual(sorted((t["sequence"], t["track"]) for t in too_long),
                         [("CN", "V1"), ("EN", "V1"), ("EN", "V1")])
        self.assertEqual(tl.writes, [])
        self.assertEqual(tl.active, "EN")

    def test_in_use_keeps_the_old_item_and_reports_it(self):
        tl = Timeline("EN", two_sequences())
        tl.keep_old = True
        out = run(tl, sequences=["EN", "CN"], remove_old=True)
        self.assertFalse(out["removedOld"])
        self.assertIn("still used in another sequence", out["oldKept"])
        self.assertEqual(len(tl.replaces()), 5)  # the swaps still happened
        self.assertIn(("remove", V1["bin"] + "/" + V1["name"]), tl.writes)

    def test_audio_pieces_are_reported_not_swapped(self):
        audio = [[clip(V1, 0, 9, 0.0)]]
        tl = Timeline("EN", two_sequences(audio=audio))
        out = run(tl, sequences=["EN"])
        self.assertEqual(len(out["audioLeft"]), 1)
        self.assertEqual(out["audioLeft"][0]["track"], "A1")
        self.assertEqual(out["audioLeft"][0]["sequence"], "EN")
        self.assertIn("not swapped", out["audioLeft"][0]["note"])
        self.assertEqual(len(tl.replaces()), 3)
        self.assertEqual(tl.seqs["EN"]["audio"][0][0]["mediaPath"], V1["mediaPath"])

    def test_dry_run_writes_nothing_and_returns_the_plan(self):
        tl = Timeline("EN", two_sequences())
        out = run(tl, sequences=["EN", "CN"], remove_old=True, dry_run=True)
        self.assertTrue(out["dryRun"])
        self.assertFalse(out["removedOld"])
        self.assertEqual(out["count"], 5)
        self.assertEqual(len(out["sequences"][1]["pieces"]), 2)
        self.assertEqual([w for w in tl.writes], [])
        self.assertEqual(tl.active, "EN")

    def test_the_first_sequence_is_active_again_when_every_step_passes(self):
        tl = Timeline("EN", two_sequences())
        run(tl, sequences=["EN", "CN"])
        self.assertEqual(tl.active, "EN")

    def test_a_verify_mismatch_is_committed_and_keeps_v1(self):
        tl = Timeline("EN", two_sequences())
        tl.noop = True
        with self.assertRaises(BridgeError) as ctx:
            run(tl, sequences=["EN"], remove_old=True)
        self.assertEqual(ctx.exception.code, "VERIFY_FAILED")
        self.assertEqual(ctx.exception.outcome, "committed")
        self.assertNotIn(("remove", V1["bin"] + "/" + V1["name"]), tl.writes)

    def test_the_same_item_twice_is_bad_params(self):
        tl = Timeline("EN", two_sequences())
        with self.assertRaises(BridgeError) as ctx:
            run(tl, new=dict(V1))
        self.assertEqual(ctx.exception.code, "BAD_PARAMS")
        self.assertEqual(tl.writes, [])

    def test_no_piece_anywhere_is_not_found(self):
        tl = Timeline("EN", two_sequences())
        with self.assertRaises(BridgeError) as ctx:
            run(tl, old={"name": "caption v0", "mediaPath": "C:" "/Captions/v0.mov"}, sequences=["EN", "CN"])
        self.assertEqual(ctx.exception.code, "NOT_FOUND")
        self.assertEqual(tl.writes, [])

    def test_only_the_active_sequence_when_sequences_is_none(self):
        tl = Timeline("CN", two_sequences())
        out = run(tl)
        self.assertEqual([s["name"] for s in out["sequences"]], ["CN"])
        self.assertEqual(out["count"], 2)
        self.assertEqual(tl.active, "CN")


if __name__ == "__main__":
    unittest.main()
