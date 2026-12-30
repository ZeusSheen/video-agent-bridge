"""What an effect's parameters mean: Adobe's own notes, read from the Premiere installed on this computer.

Since 27.2 (Beta) Premiere's text files (Dictionaries/<language>/zdictionary_PPRO_<language>.dat) hold one line for
most of its effects and a note for each of their parameters, with the scale and the useful range ("0 to 255, not
percent"). They are Adobe's texts: read where they are when asked, never copied into this repository.

    "$$$/AE/<Effect>/Description/<Parameter>=<note>#{comment}..."     a parameter
    "$$$/dva/Plugin/Description/<Effect>=<line>#{comment}..."         the effect in one line
"""

import os
import re
from pathlib import Path

from . import media
from .errors import BridgeError

ENTRY = re.compile(r'"(\$\$\$/[^"=]*)=((?:[^"\\]|\\.)*)"')
PARAM = re.compile(r"\$\$\$/(?:AE|MediaCore/AEFilters)/([^/]+)/Description/(.+)")
LINE = "$$$/dva/Plugin/Description/"
MARK = "DVAGENAI"  # in the comment of the notes written for an assistant: other texts have "Description" keys too
NOT_ALIKE = {"colorsquad": "fourcolorgradient"}  # the effect's key -> its name as written elsewhere
SAME_AS = {"geometry": "transform", "geometry2": "transform"}  # match names that hide what the effect is
FOLDER_ENV = "PPRO_DICTIONARIES"


def norm(text: str) -> str:
    """Letters and digits only, lower case: "Drop Shadow", "DropShadow" and "AE.ADBE Drop Shadow" meet."""
    text = re.sub(r"^(AE|PR)\.(ADBE )?", "", text).replace("&", "and")
    return re.sub(r"[\W_]", "", text.lower())


def folders() -> list[Path]:
    """The Dictionaries folders to read: PPRO_DICTIONARIES, else the one beside each running Premiere."""
    env = os.environ.get(FOLDER_ENV)
    found = [Path(env)] if env else [Path(exe).parent / "Dictionaries" for exe in media.premiere_executables()]
    return [f for f in found if f.is_dir()]


def load(folder: Path, lang: str) -> dict[str, str]:
    path = folder / lang / f"zdictionary_PPRO_{lang}.dat"
    if not path.is_file():
        return {}
    return dict(ENTRY.findall(path.read_bytes().decode("utf-8", "replace")))


def plain(value: str) -> str:
    return value.split("#{")[0].replace("\\n", " ").replace("\\r", " ").replace('\\"', '"').strip()


def collect(texts: dict[str, str]) -> dict[str, dict]:
    """{effect key: {"about": line or None, "params": {parameter: note}}}"""
    lines = {norm(k[len(LINE):]): plain(v) for k, v in texts.items() if k.startswith(LINE)}
    out: dict[str, dict] = {}
    for key, value in texts.items():
        m = PARAM.fullmatch(key)
        if m and MARK in value and plain(value):
            out.setdefault(m[1], {"about": None, "params": {}})["params"][m[2]] = plain(value)
    for name, row in out.items():
        n = NOT_ALIKE.get(norm(name), norm(name))
        row["about"] = lines.get(n) or next((v for k, v in lines.items() if k.startswith(n) or n.startswith(k)), None)
    return out


def match(wanted: set[str], effects) -> list[str]:
    """The effect keys that best fit the names wanted (normalised): equal, else one starts the other, else contains."""
    names = {e: {norm(e), NOT_ALIKE.get(norm(e), norm(e))} for e in effects}
    tests = (lambda a, b: a == b, lambda a, b: a.startswith(b) or b.startswith(a), lambda a, b: a in b or b in a)
    for test in tests:
        hits = [e for e, own in names.items() if any(a == b or len(min(a, b, key=len)) > 3 and test(a, b) for a in own for b in wanted)]
        if hits:
            return sorted(hits)
    return []


def effect_notes(*, effect=None, search=None, lang="en_US", where=None) -> dict:
    if not re.fullmatch(r"[a-z]{2}_[A-Z]{2}", lang or ""):
        raise BridgeError("--lang looks like en_US or zh_CN.", code="BAD_PARAMS", outcome="not_committed")
    places = folders() if where is None else where
    if not places:
        raise BridgeError(f"Open Premiere first: the notes are read beside the running program (or set {FOLDER_ENV} to its "
                          "Dictionaries folder).", code="FILE_NOT_FOUND", outcome="not_committed")
    folder, texts, effects = places[0], {}, {}
    for place in places:
        texts = load(place, lang)
        effects = collect(texts)
        if effects:
            folder = place
            break
    if not effects:
        raise BridgeError(f"This Premiere has no notes on effect parameters in {lang} (they came with 27.2 Beta).",
                          code="UNSUPPORTED", outcome="not_committed", data={"folder": str(folder)})
    out = {"source": str(folder), "lang": lang, "note": "Adobe's texts, read from the installed Premiere: use them, do not copy them into files."}
    if search:
        word = search.lower()
        rows = [{"effect": e, "param": p, "note": n} for e, r in sorted(effects.items()) for p, n in r["params"].items()
                if word in p.lower() or word in n.lower()]
        return dict(out, count=len(rows), found=rows)
    if not effect:
        return dict(out, count=len(effects), effects=[{"effect": e, "about": r["about"], "params": len(r["params"])}
                                                      for e, r in sorted(effects.items())])
    wanted = {SAME_AS.get(norm(effect), norm(effect))} - {""}
    if not effect.isascii():  # a name in Premiere's own language: the English text under the same key
        english = load(folder, "en_US")
        for sub in sorted(folder.iterdir()):
            local = load(folder, sub.name) if re.fullmatch(r"[a-z]{2}_[A-Z]{2}", sub.name) else {}
            same = {norm(plain(english.get(k, ""))) for k, v in local.items() if plain(v) == effect} - {""}
            if same:
                wanted = same
                break
    hits = match(wanted, effects)
    if not hits:
        raise BridgeError(f'No notes on "{effect}". Effects that have some: {", ".join(sorted(effects))}.',
                          code="NOT_FOUND", outcome="not_committed")
    return dict(out, effects=[{"effect": e, "about": effects[e]["about"], "params": effects[e]["params"]} for e in hits[:4]],
                next="Parameters are named in English here; inspect_items gives their index and the name in Premiere's language.")
