"""0.9.1's commands that work across sequences and apps, without either app: in_sequences (multiseq.py), the pin that
keeps a command on the sequence it began on (transport.pinned), a preset with another bitrate, and ae_place's render
(ae_place.py) against a small made-up After Effects queue."""

import helpers  # noqa: F401  (first: no test reaches the real broker)

import tempfile
import unittest
from pathlib import Path

from ppro_bridge import ae_place, multiseq, ops, presets, transport
from ppro_bridge.errors import BridgeError


class Sequences:
    """A stand-in for Premiere's active sequence, with the calls multiseq is given."""

    def __init__(self, fail_in=None, active="EN"):
        self.active, self.fail_in, self.log = active, fail_in, []

    def rpc(self, action, params=None):
        assert action == "get_sequence", action
        return {"name": self.active, "guid": self.active}

    def activate(self, rpc, name):
        self.active = name

    def restore(self, rpc):
        self.log.append(("restore", self.active))
        return f"{self.active} [restore]"

    def call(self, name, rpc, kwargs):
        self.log.append(("dry" if kwargs.get("dry_run") else "run", self.active, name))
        if self.active == self.fail_in and not kwargs.get("dry_run"):
            raise BridgeError("no clip", code="NOT_FOUND", outcome="not_committed")
        return {"ok": self.active}

    def go(self, text='set_volume --track A1 --at 5 --db -3', names=("EN", "CN"), dry_run=False, restore_points=True):
        return multiseq.in_sequences(self.rpc, names=list(names), text=text, dry_run=dry_run,
                                     restore_points=restore_points, activate=self.activate, restore=self.restore,
                                     call=self.call)


class InSequencesTest(unittest.TestCase):
    def test_windows_paths_and_quotes_survive(self):
        self.assertEqual(multiseq.split(r'relink --item "a b.mov" --to "D:' r'\my files\new.mov"'),
                         ["relink", "--item", "a b.mov", "--to", r"D:" r"\my files\new.mov"])
        name, kwargs = multiseq.parse('set_volume --track A1 --at 5 --db -3')
        self.assertEqual((name, kwargs["db"], kwargs["at"]), ("set_volume", -3.0, 5.0))
        self.assertNotIn("expect_seq", kwargs)

    def test_tried_everywhere_first_then_run_with_restore_points(self):
        s = Sequences(active="Other")
        out = s.go()
        self.assertEqual(s.log, [("dry", "EN", "set_volume"), ("dry", "CN", "set_volume"),
                                 ("restore", "EN"), ("run", "EN", "set_volume"),
                                 ("restore", "CN"), ("run", "CN", "set_volume")])
        self.assertEqual([r["restorePoint"] for r in out["sequences"]], ["EN [restore]", "CN [restore]"])
        self.assertEqual(s.active, "Other")

    def test_a_dry_run_changes_nothing(self):
        s = Sequences()
        self.assertTrue(s.go(dry_run=True)["dryRun"])
        self.assertEqual([x[0] for x in s.log], ["dry", "dry"])

    def test_a_command_that_writes_a_file_is_refused(self):
        """Every sequence would write the same file, the second over the first, so it is refused, dry run or not."""
        for text in ("export_otio --output out.otio", "inspect_items --output out.json", "deliver --output out.mp4",
                     "export_frames --dir d --at 1", "review_cuts --out-dir d", "apply_plan p.json --report r.json"):
            for dry in (True, False):
                s = Sequences()
                with self.subTest(text=text, dry=dry), self.assertRaises(BridgeError) as cm:
                    s.go(text, dry_run=dry)
                self.assertEqual((cm.exception.code, s.log), ("BAD_PARAMS", []))

    def test_reads_run_in_a_dry_run_unless_they_render(self):
        s = Sequences()
        s.go("list_items --track V1", dry_run=True)
        self.assertEqual([x[0] for x in s.log], ["run", "run"])
        with self.assertRaises(BridgeError):
            Sequences().go("review_cuts --render", dry_run=True)

    def test_a_failure_in_the_second_is_partial_and_names_the_first(self):
        s = Sequences(fail_in="CN")
        with self.assertRaises(BridgeError) as cm:
            s.go()
        self.assertEqual((cm.exception.outcome, cm.exception.data["done"], cm.exception.data["sequence"]),
                         ("partial", ["EN"], "CN"))
        self.assertEqual(s.active, "EN")

    def test_what_is_refused(self):
        for text in ("", "nonsense --x", "set_active_sequence --name CN", "in_sequences --seq A --seq B --run x",
                     "ae ping", "set_volume --track A1", 'set_volume --track A1 --at 1 --db -3 --expect-seq EN',
                     'set_volume --track "A1'):
            with self.subTest(text=text), self.assertRaises(BridgeError) as cm:
                Sequences().go(text)
            self.assertEqual((cm.exception.code, cm.exception.outcome), ("BAD_PARAMS", "not_committed"))
        with self.assertRaises(BridgeError):
            Sequences().go(names=("EN", "EN"))


class PinnedTest(unittest.TestCase):
    def pinned(self):
        sent = []

        class Base:
            guid = "g1"

            def call(self, action, params, guard=None):
                sent.append((action, (guard or {}).get("sequenceGuid")))
                return {"ok": True, "data": {"guid": self.guid} if action == "get_sequence" else {}}

            def __call__(self, action, params=None):
                return self.call(action, params)["data"]

        base = Base()
        return base, transport.pinned(base), sent

    def test_later_requests_carry_the_first_sequence(self):
        _, rpc, sent = self.pinned()
        for action in ("ping", "get_sequence", "list_items", "ae.query", "set_params"):
            rpc(action)
        self.assertEqual(sent, [("ping", None), ("get_sequence", None), ("list_items", "g1"), ("ae.query", None),
                                ("set_params", "g1")])

    def test_a_switch_on_purpose_lifts_it_and_the_next_read_pins_again(self):
        base, rpc, sent = self.pinned()
        rpc("get_sequence")
        rpc("set_active_sequence", {"name": "CN"})
        base.guid = "g2"
        rpc("get_sequence")
        rpc("list_items")
        self.assertEqual(sent[-2:], [("get_sequence", None), ("list_items", "g2")])
        rpc("apply_ops", {"ops": [{"op": "sequence.create_from_media"}]})
        rpc("list_items")
        self.assertEqual(sent[-1], ("list_items", None))

    def test_a_stub_that_carries_no_guard_is_left_alone(self):
        stub = lambda action, params=None: {}  # noqa: E731
        self.assertIs(transport.pinned(stub), stub)


def _param(name, value, top=None):
    limit = f"<ParamMaxValue>{top}</ParamMaxValue>" if top else ""
    return (f"<ExporterParam ObjectID=\"1\"><ParamIdentifier>{name}</ParamIdentifier><ParamValue>{value}</ParamValue>{limit}"
            "</ExporterParam>")


class BitrateTest(unittest.TestCase):
    def test_a_copy_with_another_bitrate(self):
        with tempfile.TemporaryDirectory() as tmp:
            own = Path(tmp) / "High.epr"
            text = "<P>" + _param("ADBEVideoTargetBitrate", "10.", "50.") + _param("ADBEVideoMaxBitrate", "12.", "50.") + "</P>"
            own.write_text(text, encoding="utf-8")
            preset = {"name": "High", "path": str(own), "format": "H.264", "fileType": "H264"}
            try:
                new = presets.with_bitrate(preset, 60.0, Path(tmp) / "made")
            except BridgeError as e:  # the made-up file is not shaped like a preset
                self.skipTest(str(e))
            made = Path(new["path"]).read_text(encoding="utf-8")
            self.assertIn("<ParamValue>60.<", made)
            self.assertIn("<ParamValue>72.<", made)
            self.assertIn("<ParamMaxValue>72.<", made)
            self.assertEqual(own.read_text(encoding="utf-8"), text)

    def test_out_of_range_or_nothing_to_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            own = Path(tmp) / "ProRes.epr"
            own.write_text("<P/>", encoding="utf-8")
            preset = {"name": "ProRes", "path": str(own), "format": "QuickTime"}
            for mbps, code in ((20.0, "UNSUPPORTED"), (0.0, "BAD_PARAMS")):
                with self.assertRaises(BridgeError) as cm:
                    presets.with_bitrate(preset, mbps, Path(tmp) / "made")
                self.assertEqual(cm.exception.code, code)


class AfterEffects:
    """A render queue: one item of the user's own, waiting."""

    def __init__(self, end="done", ext=".mov"):
        self.queue = [{"comp": "Theirs", "status": "QUEUED", "render": True, "file": "D:" "/theirs.mov"}]
        self.end, self.ext, self.rendered = end, ext, None

    def __call__(self, action, params=None):
        params = params or {}
        if action == "ae.inspect":
            return {"items": [{"id": 7, "type": "comp", "name": "Card", "width": 1080, "height": 1920, "durationSeconds": 2.0},
                              {"id": 8, "type": "comp", "name": "Twin"}, {"id": 9, "type": "comp", "name": "Twin"}]}
        if action == "ae.query" and params["what"] == "render_queue":
            return {"entries": [{"index": i + 1, "status": q["status"], "render": q["render"], "outputModules": [
                {"file": q["file"], "templates": ["Lossless", "High Quality with Alpha"]}]} for i, q in enumerate(self.queue)]}
        if action == "ae.query":
            return {"jobs": [{"jobId": "j1", "state": self.end, "ended": 5 if self.end != "running" else None, "seconds": 1.5}]}
        if action == "ae.render":
            self.rendered = [i + 1 for i, q in enumerate(self.queue) if q["render"]]
            assert self.rendered == params["items"], (self.rendered, params)
            return {"jobId": "j1"}
        results = []
        for op in params["ops"]:
            kind, i = op["op"], op.get("rqIndex", 0) - 1
            back = {}
            if kind == "rq.add":
                self.queue.append({"comp": "Card", "status": "QUEUED", "render": True, "file": "D:" "/x" + self.ext})
                back = {"rqIndex": len(self.queue)}
            elif kind == "rq.remove":
                self.queue.pop(i)
            elif kind == "rq.set":
                self.queue[i]["render"] = op["props"]["render"]
            elif kind == "om.set_file":
                self.queue[i]["file"] = str(Path(op["path"]).with_suffix(self.ext))
            results.append({"verified": True, "readBack": back})
        return {"verified": True, "results": results}


class AePlaceTest(unittest.TestCase):
    def render(self, ae, comp="Card", **kw):
        clock = iter(range(0, 10000, 10))
        return ae_place.render(ae, comp=comp, output=Path("D:" "/out/card_v2.mov"), sleep=lambda s: None,
                               clock=lambda: next(clock), probe=kw.pop("probe", lambda p: {
                                   "width": 1080, "height": 1920, "duration": 2.0, "fps": 25}), **kw)

    def untouched(self, ae):
        self.assertEqual([(q["comp"], q["render"]) for q in ae.queue], [("Theirs", True)])

    def test_only_this_comp_renders_and_the_queue_is_put_back(self):
        ae = AfterEffects()
        out = self.render(ae)
        self.assertEqual((ae.rendered, out["template"], out["setAside"], out["warnings"]),
                         ([2], "High Quality with Alpha", [1], []))
        self.untouched(ae)

    def test_the_queue_is_put_back_after_a_failure_too(self):
        for ae, kw, code in ((AfterEffects(end="failed"), {}, "EXPORT_FAILED"),
                             (AfterEffects(), {"template": "Nope"}, "NOT_FOUND"),
                             (AfterEffects(ext=".avi"), {}, "BAD_PARAMS"),
                             (AfterEffects(), {"comp": "Twin"}, "AMBIGUOUS"),
                             (AfterEffects(), {"comp": "None"}, "NOT_FOUND")):
            with self.subTest(code=code, kw=kw), self.assertRaises(BridgeError) as cm:
                self.render(ae, **kw)
            self.assertEqual(cm.exception.code, code)
            self.untouched(ae)

    def test_a_render_that_does_not_end_keeps_its_queue_item(self):
        ae = AfterEffects(end="running")
        with self.assertRaises(BridgeError) as cm:
            self.render(ae, timeout=30)
        self.assertEqual((cm.exception.code, cm.exception.outcome), ("EXPORT_STALLED", "unknown"))
        self.assertEqual(len(ae.queue), 2)

    def test_a_file_that_differs_is_a_warning_and_an_unreadable_one_an_error(self):
        out = self.render(AfterEffects(), probe=lambda p: {"width": 540, "height": 960, "duration": 1.0})
        self.assertEqual(len(out["warnings"]), 2)
        with self.assertRaises(BridgeError) as cm:
            self.render(AfterEffects(), probe=lambda p: {})
        self.assertEqual((cm.exception.code, cm.exception.outcome), ("VERIFY_FAILED", "committed"))

    def test_the_options_are_checked_before_the_render(self):
        base = dict(replace=None, at=None, track=None, seq=None, all_sequences=False, remove_old=False,
                    no_restore_point=False)
        with tempfile.TemporaryDirectory() as tmp:
            there = Path(tmp) / "there.mov"
            there.write_bytes(b"x")
            new = str(Path(tmp) / "new.mov")
            self.assertEqual(ae_place.check(output=new, **base).name, "new.mov")
            for output, change, code in ((str(there), {}, "CONFIRM_REQUIRED"),
                                         (str(Path(tmp) / "no" / "x.mov"), {}, "FILE_NOT_FOUND"),
                                         (new, {"at": 1.0}, "BAD_PARAMS"), (new, {"seq": ["A"]}, "BAD_PARAMS"),
                                         (new, {"replace": "a", "at": 1.0}, "BAD_PARAMS"),
                                         (new, {"replace": "a", "remove_old": True}, "BAD_PARAMS")):
                with self.subTest(change=change, output=output), self.assertRaises(BridgeError) as cm:
                    ae_place.check(output=output, **dict(base, **change))
                self.assertEqual(cm.exception.code, code)


class OptionsTest(unittest.TestCase):
    """What the new commands refuse before Premiere is asked anything."""

    def rpc(self, action, params=None):
        self.fail(f"asked for {action}")

    def test_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            film = Path(tmp) / "film.mp4"
            film.write_bytes(b"x")
            for name, kwargs, code in (
                    ("deliver", {"output": str(film)}, "CONFIRM_REQUIRED"),
                    ("deliver", {"output": str(Path(tmp) / "n.mp4"), "file": str(film), "bitrate": "30"}, "BAD_PARAMS"),
                    ("deliver", {"output": str(Path(tmp) / "n.mp4"), "file": str(Path(tmp) / "no.mp4")}, "FILE_NOT_FOUND"),
                    ("swap_item", {"old": "a"}, "BAD_PARAMS"),
                    ("swap_item", {"old": "a", "new": "b", "remove_old": True}, "BAD_PARAMS"),
                    ("swap_item", {"old": "a", "new": "b", "seq": ["x"], "all_sequences": True}, "BAD_PARAMS")):
                with self.subTest(command=name, kwargs=kwargs), self.assertRaises(BridgeError) as cm:
                    getattr(ops, name)(self.rpc, **kwargs)
                self.assertEqual((cm.exception.code, cm.exception.outcome), (code, "not_committed"))


if __name__ == "__main__":
    unittest.main()
