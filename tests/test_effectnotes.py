"""effect_notes (ppro_bridge.effectnotes) on a made-up Dictionaries folder: no text of Adobe's is in here."""

import helpers  # noqa: F401  (first: points PPRO_BRIDGE_URL at a dead port)

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import BridgeError

from ppro_bridge import effectnotes, ops

EN = """"$$$/AE/Fog/Description/Density=How thick; 0 to 10, not percent.#{comment}DVAGENAI-1 guidance"
"$$$/AE/Fog/Description/EdgeSoftness=Say \\"soft\\".#{comment}DVAGENAI-1"
"$$$/AE/FogLight2/Description/Angle=Degrees.#{comment}DVAGENAI-1"
"$$$/AE/Wobble/Description/Speed=Turns a second.#{comment}DVAGENAI-1"
"$$$/AE/File/New/Description/Guide=A menu text, not a note"
"$$$/dva/Plugin/Description/Fog=Adds fog.#{comment}x"
"$$$/App/Effect/Name/17=Fog"
"""
ZH = """"$$$/AE/Fog/Description/Density=\u6d53\u5ea6\uff0c0 \u5230 10\u3002#{comment}DVAGENAI-1"
"$$$/App/Effect/Name/17=\u96fe"
"""


class EffectNotesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        for lang, text in (("en_US", EN), ("zh_CN", ZH)):
            (root / lang).mkdir()
            (root / lang / f"zdictionary_PPRO_{lang}.dat").write_text(text, encoding="utf-8")
        patch = mock.patch.dict(os.environ, {effectnotes.FOLDER_ENV: str(root)})
        patch.start()
        self.addCleanup(patch.stop)

    def notes(self, **kw):
        return ops.effect_notes(None, **kw)

    def test_the_list_leaves_other_texts_out(self):
        self.assertEqual([(e["effect"], e["about"], e["params"]) for e in self.notes()["effects"]],
                         [("Fog", "Adds fog.", 2), ("FogLight2", "Adds fog.", 1), ("Wobble", None, 1)])

    def test_by_name_match_name_and_local_name(self):
        for name in ("fog", "Fog", "AE.ADBE Fog", "\u96fe"):
            with self.subTest(name=name):
                effect, = self.notes(effect=name)["effects"]
                self.assertEqual(effect["params"]["Density"], "How thick; 0 to 10, not percent.")
        self.assertEqual(effect["params"]["EdgeSoftness"], 'Say "soft".')
        self.assertEqual(self.notes(effect="\u96fe", lang="zh_CN")["effects"][0]["params"], {"Density": "\u6d53\u5ea6\uff0c0 \u5230 10\u3002"})

    def test_search(self):
        self.assertEqual([(r["effect"], r["param"]) for r in self.notes(search="degrees")["found"]], [("FogLight2", "Angle")])

    def test_refusals(self):
        for kw, code in (({"effect": "Crop"}, "NOT_FOUND"), ({"lang": "../x"}, "BAD_PARAMS"), ({"lang": "fr_FR"}, "UNSUPPORTED")):
            with self.subTest(kw=kw), self.assertRaises(BridgeError) as cm:
                self.notes(**kw)
            self.assertEqual(cm.exception.code, code)
        with mock.patch.dict(os.environ, {effectnotes.FOLDER_ENV: str(Path(self.dir.name) / "none")}):
            with self.assertRaises(BridgeError) as cm:
                self.notes()
            self.assertEqual(cm.exception.code, "FILE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
