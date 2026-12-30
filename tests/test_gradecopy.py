"""copy_grade (ppro_bridge.gradecopy): clips matched by footage, only differing settable params written, skipped params
named, ambiguity, sequence switches, dry run and the active sequence restored after an error. A small stub panel holds
two sequences; nothing here touches Premiere or a media file."""

import helpers  # noqa: F401  (first: points PPRO_BRIDGE_URL at a dead port)

import copy
import unittest

from helpers import BridgeError, stub_rpc

from ppro_bridge import gradecopy

LUM = gradecopy.LUMETRI


def param(index, name, value, keyed=False, keys=None):
    return {"index": index, "name": name, "value": copy.deepcopy(value), "keyframed": keyed,
            "keyframes": keys or []}


def grade(exposure=0.5, contrast=10.0, saturation=100.0, lut="Rec709", curves=None, hue_keyed=False):
    """One Lumetri occurrence. Index 0 is a LUT name (not settable), 4 a curves blob (not settable), 5 a hue that
    may be keyframed."""
    hue = [param(5, "Hue", 0.0, True, [{"t": 0, "value": 0.0}, {"t": 1, "value": 30.0}])] if hue_keyed \
        else [param(5, "Hue", 0.0)]
    return [{"matchName": LUM, "displayName": "Lumetri Color",
             "params": [param(0, "Input LUT", lut), param(1, "Exposure", exposure), param(2, "Contrast", contrast),
                        param(3, "Saturation", saturation), param(4, "Curves", curves)] + hue}]


def clip(name, start, end, n_in, n_out, media, components=None):
    return {"name": name, "start": start, "end": end, "inPoint": n_in, "outPoint": n_out, "mediaPath": media,
            "components": components or []}


class Studio:
    """Two (or three) sequences: {name: {track index: [clip]}}; the active one is `active`. Writes land on the clip
    under the time, like set_params does; `on_write(studio)` runs after each one."""

    def __init__(self, seqs: dict, active: str):
        self.seqs = seqs
        self.active = active
        self.writes = []
        self.on_write = None
        self.drop_writes = False
        self.fail_write = None
        self.restores = 0
        self.rpc = stub_rpc({
            "get_sequence": lambda p: {"name": self.active, "fps": 25.0, "durationSeconds": 30.0, "width": 1920,
                                       "height": 1080, "timebase": "10000"},
            "set_active_sequence": self._switch,
            "list_items": self._list,
            "inspect_items": self._inspect,
            "set_params": self._set,
        })

    def _switch(self, p):
        if p["name"] not in self.seqs:
            raise BridgeError(f"no sequence {p['name']}", code="NOT_FOUND", outcome="not_committed")
        self.active = p["name"]
        return {"switched": True, "activeSequence": self.active}

    def _list(self, p):
        return {"sequence": self.active,
                "video": [{"index": i, "label": f"V{i + 1}", "items": [
                    {k: c[k] for k in ("name", "start", "end", "inPoint", "outPoint", "mediaPath")}
                    for c in sorted(cs, key=lambda c: c["start"])]}
                          for i, cs in sorted(self.seqs[self.active].items())]}

    def _inspect(self, p):
        tracks = self.seqs[self.active]
        return {"sequence": self.active, "tracks": [
            {"index": i, "kind": "video", "clips": [copy.deepcopy(c) for c in sorted(tracks.get(i, []),
                                                                                   key=lambda c: c["start"])]}
            for i in p["videoTracks"]]}

    def _set(self, p):
        if self.fail_write:
            raise self.fail_write
        self.writes.append(copy.deepcopy(p))
        if not self.drop_writes:
            c = self._at(p["videoTrack"], p["atSeconds"])
            for comp in p["components"]:
                occ = [x for x in c["components"] if x["matchName"] == comp["matchName"]]
                n = comp.get("occurrence", 1)
                if len(occ) < n:
                    c["components"].append({"matchName": comp["matchName"], "displayName": "x", "params": []})
                    occ = [x for x in c["components"] if x["matchName"] == comp["matchName"]]
                target = occ[n - 1]
                for sent in comp["params"]:
                    row = next((q for q in target["params"] if q["index"] == sent["index"]), None)
                    if row is None:
                        row = {"index": sent["index"], "name": f"p{sent['index']}", "keyframed": False,
                               "keyframes": []}
                        target["params"].append(row)
                    row["value"] = copy.deepcopy(sent["value"])
        if self.on_write:
            self.on_write(self)
        return {"written": len(p["components"])}

    def _at(self, track, at):
        return next(c for c in self.seqs[self.active][track] if c["start"] <= at < c["end"])

    def restore(self, rpc):
        self.restores += 1
        return f"Restore point {self.restores}"

    def activate(self, rpc, name):
        rpc("set_active_sequence", {"name": name})

    def run(self, **kw):
        return gradecopy.copy_grade(self.rpc, activate=self.activate, restore=self.restore, **kw)

    def get(self, seq, track, index):
        return self.seqs[seq][track][index]


def english():
    """V1: A = a.mov 0-10 s (source 0-10) with a grade; B = b.mov 10-14 (source 20-24) with another; C = c.mov
    with no grade."""
    return {0: [clip("A", 0, 10, 0, 10, "C:" "/media/a.mov", grade(curves={"points": [1]}, hue_keyed=True)),
                clip("B", 10, 14, 20, 24, "C:" "/media/b.mov", grade(exposure=1.0, contrast=12.0, saturation=90.0)),
                clip("C", 14, 16, 0, 2, "C:" "/media/c.mov")]}


def chinese():
    """V1, other order and other times: Y = a.mov 0-2 (source 0-2) with its own grade; X = b.mov 2-5 (source 21-24)
    with no grade; Z = d.mov, not in English."""
    return {0: [clip("Y", 0, 2, 0, 2, "c:" "/MEDIA/A.mov", grade(exposure=0.5, contrast=9.0, lut="Log")),
                clip("X", 2, 5, 21, 24, "C:" "/media/b.mov"),
                clip("Z", 5, 6, 0, 1, "C:" "/media/d.mov")]}


class CopyGradeTest(unittest.TestCase):
    def studio(self, en=None, cn=None, active="CN"):
        return Studio({"EN": en if en is not None else english(), "CN": cn if cn is not None else chinese(),
                       "Other": {0: []}}, active)

    def test_same_sequence_is_refused_before_anything_is_read(self):
        st = self.studio()
        with self.assertRaises(BridgeError) as cm:
            st.run(from_seq="CN", to_seq="CN")
        self.assertEqual(cm.exception.code, "BAD_PARAMS")
        self.assertEqual(st.rpc.calls, [])

    def test_matches_by_footage_and_only_differing_params_are_written(self):
        st = self.studio()
        out = st.run(from_seq="EN", to_seq="CN")
        self.assertEqual([(c["name"], c["from"], c["params"]) for c in out["clips"]], [("Y", 0, 1), ("X", 10, 4)])
        self.assertEqual(out["restorePoint"], "Restore point 1")
        self.assertEqual(out["undoSteps"], 2)
        self.assertEqual(out["unmatched"], [{"track": 0, "name": "Z", "start": 5}])
        sent_y = st.writes[0]
        self.assertEqual((sent_y["videoTrack"], sent_y["atSeconds"]), (0, 1.0))
        self.assertEqual(sent_y["components"], [{"matchName": LUM, "occurrence": 1,
                                                 "params": [{"index": 2, "value": 10.0}]}])
        self.assertEqual(sent_y["undoLabel"], "Agent: copy grade Y")

    def test_a_target_without_a_grade_gets_every_settable_value(self):
        st = self.studio()
        st.run(from_seq="EN", to_seq="CN")
        sent_x = st.writes[1]["components"][0]["params"]
        self.assertEqual([(p["index"], p["value"]) for p in sent_x], [(1, 1.0), (2, 12.0), (3, 90.0), (5, 0.0)])
        row = {p["index"]: p["value"] for p in st.get("CN", 0, 1)["components"][0]["params"]}
        self.assertEqual(row[2], 12.0)

    def test_keyframed_none_and_other_types_are_never_sent_and_are_named(self):
        st = self.studio()
        out = st.run(from_seq="EN", to_seq="CN")
        y = next(n for n in out["notCopied"] if n["name"] == "Y")
        self.assertEqual(y["params"], ["Input LUT", "Curves", "Hue"])
        x = next(n for n in out["notCopied"] if n["name"] == "X")
        self.assertEqual(x["params"], ["Input LUT"])
        sent = [p["index"] for w in st.writes for c in w["components"] for p in c["params"]]
        self.assertNotIn(0, sent)
        self.assertNotIn(4, sent)

    def test_keyframes_on_the_source_are_named_even_when_equal(self):
        en = {0: [clip("A", 0, 10, 0, 10, "C:" "/media/a.mov", grade(hue_keyed=True))]}
        cn = {0: [clip("Y", 0, 2, 0, 2, "C:" "/media/a.mov", grade())]}
        st = self.studio(en, cn)
        out = st.run(from_seq="EN", to_seq="CN")
        self.assertEqual(out["notCopied"], [{"track": 0, "name": "Y", "start": 0, "params": ["Hue"]}])
        self.assertEqual(out["clips"][0]["params"], 0)
        self.assertEqual(st.writes, [])   # nothing differs: no write

    def test_largest_overlap_wins_and_a_clip_without_grade_is_listed(self):
        en = {0: [clip("A1", 0, 2, 0, 2, "C:" "/m/a.mov", grade(exposure=0.1)),
                  clip("A2", 2, 9, 2, 9, "C:" "/m/a.mov", grade(exposure=0.9))]}
        cn = {0: [clip("T", 0, 5, 1, 6, "c:" "/m/A.MOV")]}
        st = self.studio(en, cn)
        out = st.run(from_seq="EN", to_seq="CN")
        # A1 overlaps 1 s, A2 overlaps 4 s: A2 wins
        self.assertEqual(out["clips"][0]["from"], 2)
        self.assertEqual(st.writes[0]["components"][0]["params"][0], {"index": 1, "value": 0.9})
        en2 = {0: [clip("C", 0, 4, 0, 4, "C:" "/m/c.mov")]}
        cn2 = {0: [clip("T", 0, 4, 0, 4, "C:" "/m/c.mov")]}
        out2 = self.studio(en2, cn2).run(from_seq="EN", to_seq="CN")
        self.assertEqual(out2["withoutGrade"], [{"track": 0, "name": "T", "start": 0, "source": "C", "from": 0}])
        self.assertEqual(out2["clips"], [])

    def test_equal_overlaps_with_different_grades_are_ambiguous_and_left_alone(self):
        en = {0: [clip("A1", 0, 2, 0, 2, "C:" "/m/a.mov", grade(exposure=0.1)),
                  clip("A2", 2, 4, 2, 4, "C:" "/m/a.mov", grade(exposure=0.9))]}
        cn = {0: [clip("W", 0, 4, 0, 4, "C:" "/m/a.mov")]}
        st = self.studio(en, cn)
        out = st.run(from_seq="EN", to_seq="CN")
        self.assertEqual(out["ambiguous"], [{"track": 0, "name": "W", "start": 0, "candidates": ["A1", "A2"]}])
        self.assertEqual(st.writes, [])
        self.assertEqual(out["clips"], [])

    def test_equal_overlaps_with_the_same_grade_are_not_ambiguous(self):
        en = {0: [clip("A1", 0, 2, 0, 2, "C:" "/m/a.mov", grade()), clip("A2", 2, 4, 2, 4, "C:" "/m/a.mov", grade())]}
        cn = {0: [clip("W", 0, 4, 0, 4, "C:" "/m/a.mov")]}
        out = self.studio(en, cn).run(from_seq="EN", to_seq="CN")
        self.assertEqual(out["ambiguous"], [])
        self.assertEqual(len(out["clips"]), 1)

    def test_tracks_limit_the_target_clips(self):
        cn = {0: [clip("Y", 0, 2, 0, 2, "C:" "/media/a.mov", grade(exposure=0.5, contrast=9.0))],
              1: [clip("X", 0, 3, 21, 24, "C:" "/media/b.mov")]}
        st = self.studio(cn=cn)
        out = st.run(from_seq="EN", to_seq="CN", tracks=[1])
        self.assertEqual([c["name"] for c in out["clips"]], ["X"])
        self.assertEqual(out["unmatched"], [])
        self.assertEqual(st.writes[0]["videoTrack"], 1)

    def test_dry_run_writes_nothing_and_takes_no_restore_point(self):
        st = self.studio()
        out = st.run(from_seq="EN", to_seq="CN", dry_run=True)
        self.assertTrue(out["dryRun"])
        self.assertIsNone(out["restorePoint"])
        self.assertEqual(out["undoSteps"], 0)
        self.assertEqual([c["name"] for c in out["clips"]], ["Y", "X"])
        self.assertEqual(st.writes, [])
        self.assertEqual(st.restores, 0)
        self.assertFalse([a for a, _ in st.rpc.calls if a == "set_params"])
        self.assertEqual(st.active, "CN")

    def test_the_restore_point_is_taken_before_the_first_write(self):
        st = self.studio()
        order = []
        st.restore = lambda rpc, _s=st: (order.append("restore"), "Restore point 7")[1]
        original = st._set

        def traced(p):
            order.append("write")
            return original(p)
        st.rpc = stub_rpc({"get_sequence": lambda p: {"name": st.active},
                           "set_active_sequence": st._switch, "list_items": st._list,
                           "inspect_items": st._inspect, "set_params": traced})
        out = gradecopy.copy_grade(st.rpc, from_seq="EN", to_seq="CN", activate=st.activate, restore=st.restore)
        self.assertEqual(order[:2], ["restore", "write"])
        self.assertEqual(out["restorePoint"], "Restore point 7")

    def test_a_sequence_switch_midway_stops_with_partial(self):
        st = self.studio()
        st.on_write = lambda s: setattr(s, "active", "Other") if len(s.writes) == 1 else None
        with self.assertRaises(BridgeError) as cm:
            st.run(from_seq="EN", to_seq="CN")
        e = cm.exception
        self.assertEqual((e.code, e.outcome), ("SEQUENCE_MISMATCH", "partial"))
        self.assertEqual([c["name"] for c in e.data["completed"]], ["Y"])
        self.assertEqual(len(st.writes), 1)
        self.assertEqual(st.active, "CN")    # the sequence active at the start is back

    def test_a_switch_before_the_first_write_is_not_committed(self):
        st = self.studio()
        original = st.restore

        def switch_then_restore(rpc):
            st.active = "Other"
            return original(rpc)
        st.restore = switch_then_restore
        with self.assertRaises(BridgeError) as cm:
            st.run(from_seq="EN", to_seq="CN")
        self.assertEqual((cm.exception.code, cm.exception.outcome), ("SEQUENCE_MISMATCH", "not_committed"))
        self.assertEqual(st.writes, [])
        self.assertEqual(st.active, "CN")

    def test_the_first_sequence_is_active_again_after_a_write_error(self):
        st = self.studio()
        st.fail_write = BridgeError("the panel refused", code="UNSUPPORTED", outcome="not_committed")
        with self.assertRaises(BridgeError) as cm:
            st.run(from_seq="EN", to_seq="CN")
        self.assertEqual(cm.exception.outcome, "not_committed")
        self.assertEqual(st.active, "CN")

    def test_the_first_sequence_is_active_again_after_a_read_error(self):
        st = self.studio()
        original = st._inspect

        def broken(p):
            if st.active == "EN":
                raise BridgeError("read failed", code="INTERNAL", outcome="not_committed")
            return original(p)
        st.rpc = stub_rpc({"get_sequence": lambda p: {"name": st.active}, "set_active_sequence": st._switch,
                           "list_items": st._list, "inspect_items": broken, "set_params": st._set})
        with self.assertRaises(BridgeError):
            gradecopy.copy_grade(st.rpc, from_seq="EN", to_seq="CN", activate=st.activate, restore=st.restore)
        self.assertEqual(st.active, "CN")

    def test_a_write_that_does_not_read_back_is_verify_failed_committed(self):
        st = self.studio()
        st.drop_writes = True
        with self.assertRaises(BridgeError) as cm:
            st.run(from_seq="EN", to_seq="CN")
        e = cm.exception
        self.assertEqual((e.code, e.outcome), ("VERIFY_FAILED", "committed"))
        self.assertEqual([m["name"] for m in e.data["mismatch"]], ["Y", "X"])
        self.assertEqual(st.active, "CN")

    def test_bad_tracks_are_refused(self):
        st = self.studio()
        with self.assertRaises(BridgeError) as cm:
            st.run(from_seq="EN", to_seq="CN", tracks="V1")
        self.assertEqual(cm.exception.code, "BAD_PARAMS")
        self.assertEqual(st.writes, [])


if __name__ == "__main__":
    unittest.main()
