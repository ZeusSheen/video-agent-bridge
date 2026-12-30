"""scripts/build_atlas.py and ATLAS.md: the file is what the script writes, every action / op / read of the spec is a
leaf of its tree, the Imagine section names only real ✓ / · leaves, the two skill copies equal the master, and the
evidence snapshot is read the way the docstring says (latest decided outcome; a NO_PANEL fail does not count)."""

import helpers  # noqa: F401  (first: points PPRO_BRIDGE_URL at a dead port, so nothing here can reach 8017)

import contextlib
import importlib.util
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ba = _load("_test_build_atlas", REPO / "scripts" / "build_atlas.py")
LEAF = re.compile(r"([✓⚠✗·]) (action|op|read)\*?\s+(\S+)\s")


def atlas_text():
    return (REPO / ba.MASTER).read_bytes().decode("utf-8")


def tree_leaves(text):
    """{(kind, name): mark} from the fenced tree of ATLAS.md."""
    section = text.split("## The tree", 1)[1].split("```", 2)[1]
    out = {}
    for line in section.splitlines():
        m = LEAF.search(line)
        if m:
            key = (m.group(2), m.group(3))
            if key in out:
                raise AssertionError(f"{key} listed twice")
            out[key] = m.group(1)
    return out


class AtlasIsGenerated(unittest.TestCase):
    def test_master_and_copies_are_what_the_script_writes(self):
        want = ba.wanted(REPO)
        self.assertEqual(ba.drift(REPO, want), [], "run python -X utf8 scripts/build_atlas.py")

    def test_copies_equal_the_master(self):
        master = (REPO / ba.MASTER).read_bytes()
        for rel in ba.COPIES:
            self.assertEqual((REPO / rel).read_bytes(), master, rel)

    def test_check_mode_passes(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ba.main(["--check"])
        self.assertEqual(code, 0, out.getvalue())

    def test_frontmatter(self):
        text = atlas_text()
        self.assertTrue(text.startswith("---\nname: ppro-atlas\ndescription: "))
        front = text.split("\n---\n", 1)[0]
        description = front.split("description: ", 1)[1]
        self.assertNotIn("\n", description)
        self.assertNotIn(": ", description)  # one plain YAML scalar
        for word in ("ambitious", "impossible", "what the bridge can do", "in the middle of a job", "After Effects"):
            self.assertIn(word, description)

    def test_size_and_sections(self):
        text = atlas_text()
        self.assertLess(text.count("\n"), 700)
        positions = [text.index(h) for h in ("## Start here: route the request", "### Six places a result can be made",
                                            "### The tests, in order", "### Habits to resist",
                                            "### What the editor says", "### Recipes that cross a border",
                                            "## The tree", "## After Effects", "## How pieces combine", "## Imagine",
                                            "## Limits worth knowing")]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("\r", text)


class TreeCoversTheSpec(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = json.loads((REPO / "ppro_bridge" / "actions.json").read_bytes().decode("utf-8"))
        cls.leaves = tree_leaves(atlas_text())

    def test_every_op_read_and_command_is_a_leaf(self):
        actions = {a["name"]: a for a in self.spec["actions"]}
        want = {("op", n) for n in actions["apply_ops"]["params"]["ops"]["items"]["variants"]}
        want |= {("read", n) for n in actions["query"]["variants"]}
        want |= {("action", c["name"]) for c in self.spec["commands"] if not c.get("devOnly")}
        self.assertEqual(set(self.leaves), want)

    def test_counts_in_the_intro_match_the_spec(self):
        actions = {a["name"]: a for a in self.spec["actions"]}
        n_ops = len(actions["apply_ops"]["params"]["ops"]["items"]["variants"])
        n_reads = len(actions["query"]["variants"])
        n_cmds = len([c for c in self.spec["commands"] if not c.get("devOnly")])
        text = atlas_text()
        self.assertIn(f"**{n_cmds} CLI actions**, **{n_ops} `apply_ops` ops**, **{n_reads} `query` reads**", text)

    def test_marks_follow_the_evidence(self):
        # the cases that crashed Premiere or are switched off never read ✓
        self.assertEqual(self.leaves[("op", "selection.set")], "✗")
        self.assertEqual(self.leaves[("action", "select_items")], "⚠")
        self.assertEqual(self.leaves[("op", "scene.detect_edits")], "✗")
        self.assertEqual(self.leaves[("op", "export.batch_start")], "⚠")
        self.assertEqual(self.leaves[("op", "export.sequence_area")], "✗")
        self.assertEqual(self.leaves[("op", "project.close")], "⚠")  # its doc says CAUTION
        # a case that passed on b72 after an earlier fail
        self.assertEqual(self.leaves[("op", "keyframes.set_interpolation")], "✓")

    def test_reasons_sit_only_next_to_warning_marks(self):
        section = atlas_text().split("## The tree", 1)[1].split("```", 2)[1]
        for line in section.splitlines():
            m = LEAF.search(line)
            if m:
                self.assertEqual(m.group(1) in "⚠✗", line.rstrip().endswith("]"), line)


class RoutesAreReal(unittest.TestCase):
    """The routing section: it comes before the tree, every name in it exists, and After Effects is listed in full."""

    def test_the_routing_section_comes_first_and_is_short_enough_to_read(self):
        text = atlas_text()
        head = text.split("## The tree", 1)[0]
        self.assertLess(head.count("\n"), 282)  # a look-up: the rule, the places, the tests, the table, the recipes
        # (280 until 21 Dec 2026; the gyro_stabilize route needed two lines)
        flat = " ".join(head.split())
        for words in ("The editor's word wins", "Small things go straight through", "say one plain sentence to the editor",
                      "Stop and wait only when all three hold", "The sentence travels"):
            self.assertIn(words, flat)
        self.assertNotIn("Routes: <A>", head)  # a line for the editor, not a ritual on every request
        for key, *_ in ba.PLACES:
            self.assertIn(f"- **{key} - ", head)

    def test_every_route_names_real_commands(self):
        spec = ba.load_spec(REPO)
        ae = ba.load_ae(REPO)
        premiere = set(ba.name_index(spec))
        after_effects = ae["ops"] | ae["reads"] | ae["verbs"]
        seen = 0
        for _family, rows in ba.ROUTES:
            for says, zh, _route, moves, _note in rows:
                self.assertTrue(zh and moves, says)
                for n in moves:
                    seen += 1
                    self.assertIn(n[3:] if n.startswith("ae:") else n, after_effects if n.startswith("ae:") else premiere, says)
        self.assertGreater(seen, 100)
        self.assertGreaterEqual(sum(len(rows) for _f, rows in ba.ROUTES), 35)

    def test_build_refuses_a_route_with_an_invented_or_switched_off_command(self):
        saved = ba.ROUTES
        for move, word in (("make_it_pretty", "is not an action"), ("ae:layer.add_magic", "not an After Effects"),
                           ("selection.set", "is ✗")):
            ba.ROUTES = saved + (("Test", (("A test request", "测试", "P", [move], ""),)),)
            try:
                with self.assertRaises(ba.AtlasError) as e:
                    ba.render(REPO)
                self.assertIn(word, str(e.exception))
            finally:
                ba.ROUTES = saved

    def test_after_effects_is_listed_in_full(self):
        text = atlas_text()
        section = text.split("## After Effects", 1)[1].split("## How pieces combine", 1)[0]
        ae = ba.load_ae(REPO)
        listed = set(re.findall(r"`([a-z_]+\.[a-z_]+|[a-z_]+)`", section))
        self.assertLessEqual(ae["ops"] | ae["reads"], listed)
        self.assertIn(f"({len(ae['ops'])} ops", section)
        tree = text.split("## The tree", 1)[1].split("## After Effects", 1)[0]
        self.assertRegex(tree, r"✓ action ae\s")  # no longer the one leaf marked not yet live


class ImagineNamesAreReal(unittest.TestCase):
    def test_uses_lines_name_only_live_or_pending_leaves(self):
        text = atlas_text()
        leaves = tree_leaves(text)
        by_name = {name: mark for (_kind, name), mark in leaves.items()}
        self.assertEqual(len(by_name), len(leaves), "a name two kinds share")
        imagine = text.split("## Imagine", 1)[1].split("## Limits worth knowing", 1)[0]
        # a uses: paragraph may wrap: it runs until the next caveat:, idea or blank line
        uses, current = [], None
        for line in imagine.splitlines():
            if line.startswith("uses: "):
                current = line
                uses.append(current)
            elif current is not None and line and not line.startswith(("caveat: ", "**")):
                uses[-1] += " " + line
            else:
                current = None
        self.assertGreaterEqual(len(uses), 12)
        self.assertLessEqual(len(uses), 18)
        for line in uses:
            names = re.findall(r"`([^`]+)`", line)
            self.assertTrue(names, line)
            for name in names:
                self.assertIn(name, by_name, f"{name} is not an action, op or read")
                self.assertIn(by_name[name], "✓·", f"{name} is {by_name[name]}")

    def test_build_refuses_an_invented_name(self):
        saved = ba.IMAGINE
        try:
            ba.IMAGINE = saved + (("Invented", "pitch", ["timeline.teleport"], ""),)
            with self.assertRaisesRegex(ba.AtlasError, "timeline.teleport is not an action, op or read"):
                ba.render(REPO)
            ba.IMAGINE = saved + (("Risky", "pitch", ["selection.set"], ""),)
            with self.assertRaisesRegex(ba.AtlasError, "selection.set is ✗"):
                ba.render(REPO)
        finally:
            ba.IMAGINE = saved


class EvidenceSnapshot(unittest.TestCase):
    def write(self, root, rel, data):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((data if isinstance(data, str) else json.dumps(data)).encode("utf-8"))

    def run_report(self, date, cases, results=()):
        return {"runId": date, "date": date, "host": {"version": "27.1.0", "build": "72"},
                "cases": cases, "results": list(results)}

    def test_refresh_reads_latest_decided_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write(root, "cov.csv", "class,method,status,note\nA,m1,verified,x\nA,m2,excluded,y\nA,m3,,\n"
                                        "B,m4,broken,z\n")
            self.write(root, "runs/r1/uxp_live.json", self.run_report("2026-12-09T10", [
                {"name": "c1", "status": "pass", "steps": []},
                {"name": "c2", "status": "pass", "steps": []},
                {"name": "c3", "status": "pass", "steps": ["c3 step"]}]))
            self.write(root, "runs/r2/uxp_live.json", self.run_report("2026-12-10T01", [
                {"name": "c1", "status": "fail", "steps": ["c1 step"]},
                {"name": "c2", "status": "skipped", "steps": []},
                {"name": "c3", "status": "fail", "steps": ["c3 step"]},
                {"name": "c4", "status": "skipped", "steps": []}], results=[
                {"status": "FAIL", "name": "c1 step", "detail": "VERIFY_FAILED: no"},
                {"status": "FAIL", "name": "c3 step", "detail": "NO_PANEL (not_committed): ping: gone"}]))
            self.write(root, "runs/old/uxp_live.json", dict(self.run_report("2026-10-22", [
                {"name": "c4", "status": "pass", "steps": []}]), host={"version": "27.1.0", "build": "21"}))
            ev = ba.refresh_evidence(root, root / "cov.csv", root / "runs")
        self.assertEqual(ev["coverage"], {"rows": 4, "verified": 1, "excluded": 1, "broken": 1, "unclassified": 1})
        self.assertEqual(ev["methods"]["A#m3"], "unclassified")
        self.assertEqual(ev["cases"], {"c1": "fail", "c2": "pass", "c3": "pass", "c4": "skipped"})
        self.assertEqual(ev["host"], "Premiere Pro 27.1.0 build 72")

    def test_snapshot_in_the_repo_is_well_formed(self):
        ev = json.loads((REPO / ba.EVIDENCE).read_bytes().decode("utf-8"))
        cov = ev["coverage"]
        self.assertEqual(cov["rows"], cov["verified"] + cov["excluded"] + cov["broken"] + cov["unclassified"])
        self.assertEqual(len(ev["methods"]), cov["rows"])
        self.assertTrue(set(ev["cases"].values()) <= {"pass", "fail", "skipped"})


if __name__ == "__main__":
    unittest.main()
