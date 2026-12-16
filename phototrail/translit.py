"""Make place names readable in English when no English name exists.

Greek is transliterated with ELOT 743 style rules, and common landmark words are
translated (Θέατρο -> Theatre). Other scripts are left unchanged.
"""
from __future__ import annotations

import re
import unicodedata

_GREEK_RE = re.compile(r"[Ͱ-Ͽἀ-῿]")

_SINGLE = {
    "α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i", "κ": "k",
    "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s", "ς": "s", "τ": "t",
    "υ": "y", "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o",
}
_VOICED_OR_VOWEL = set("αεηιουωβγδζλμνρ")

# word glossary (accent-free, lower case Greek) -> English
GLOSSARY = {
    "θεατρο": "Theatre", "αρχαιο": "Ancient", "αρχαια": "Ancient", "αρχαιας": "Ancient", "αρχαιου": "Ancient",
    "αρχαιος": "Ancient", "αρχαιων": "Ancient", "αρχαιολογικο": "Archaeological", "αρχαιολογικος": "Archaeological",
    "μουσειο": "Museum", "χωρος": "Site", "ιερα": "Holy", "ιερο": "Sanctuary", "μονη": "Monastery",
    "ναος": "Temple", "εκκλησια": "Church", "βυζαντινες": "Byzantine", "βυζαντινο": "Byzantine",
    "οχυρωσεις": "Fortifications", "καστρο": "Castle", "φρουριο": "Fortress", "τειχη": "Walls",
    "λουτρα": "Baths", "σταδιο": "Stadium", "ακροπολη": "Acropolis", "πυλη": "Gate", "πλατεια": "Square",
    "λιμανι": "Port", "παραλια": "Beach", "φαρος": "Lighthouse", "σπηλαιο": "Cave", "φαραγγι": "Gorge",
    "λιμνη": "Lake", "οδος": "Street", "λεωφορος": "Avenue", "ρολοι": "Clock", "ανθινο": "Flower",
    "θεα": "View", "παρατηρητηριο": "Viewpoint", "ταφικος": "Grave", "κυκλος": "Circle", "τυμβος": "Tomb",
}

_WORD_RE = re.compile(r"[Ͱ-Ͽἀ-῿]+")


def has_greek(s: str) -> bool:
    return bool(s) and bool(_GREEK_RE.search(s))


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def _translit_word(word: str) -> str:
    """Transliterate one Greek word, keeping its capitalisation style."""
    raw = unicodedata.normalize("NFD", word)
    diaer = set()                       # indices of letters carrying a diaeresis (no diphthong)
    base = []
    for c in raw:
        if c == "̈" and base:
            diaer.add(len(base) - 1)
        elif unicodedata.category(c) != "Mn":
            base.append(c)
    w = "".join(base)
    lw = w.lower()
    out, i, n = [], 0, len(lw)
    while i < n:
        c = lw[i]
        nxt = lw[i + 1] if i + 1 < n else ""
        two = c + nxt
        if two in ("αυ", "ευ", "ηυ") and (i + 1) not in diaer:
            after = lw[i + 2] if i + 2 < n else ""
            out.append(_SINGLE[c] + ("v" if after and after in _VOICED_OR_VOWEL else "f"))
            i += 2
            continue
        if two == "ου" and (i + 1) not in diaer:
            out.append("ou"); i += 2; continue
        if two == "μπ":
            out.append("b" if i == 0 or (i + 2 == n) else "mp"); i += 2; continue
        if two == "ντ":
            out.append("d" if i == 0 else "nt"); i += 2; continue
        if two == "γκ":
            out.append("g" if i == 0 else "gk"); i += 2; continue
        if two == "γγ":
            out.append("ng"); i += 2; continue
        if two in ("γξ", "γχ"):
            out.append("n" + _SINGLE[nxt]); i += 2; continue
        out.append(_SINGLE.get(c, c))
        i += 1
    s = "".join(out)
    if w.isupper() and len(w) > 1:
        return s.upper()
    if w[:1].isupper():
        return s[:1].upper() + s[1:]
    return s


def to_english(name: str) -> str:
    """Translate known landmark words and transliterate the rest; non-Greek text is unchanged."""
    if not has_greek(name):
        return name

    def repl(m):
        word = m.group(0)
        key = _strip_accents(word).lower()
        if key in GLOSSARY:
            return GLOSSARY[key]
        return _translit_word(word)

    out = _WORD_RE.sub(repl, name)
    # "Theatre Ancient Nikopolis" -> "Ancient Theatre of Nikopolis" style tidy-ups
    out = re.sub(r"^(Theatre|Museum|Stadium|Baths|Walls|Castle) Ancient (\w+)$", r"Ancient \1 of \2", out)
    out = re.sub(r"^Archaeological Museum (\w+)$", r"Archaeological Museum of \1", out)
    return out
