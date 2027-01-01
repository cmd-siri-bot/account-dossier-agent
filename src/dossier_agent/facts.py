"""Deterministic text checks shared by the extractor, the verifier and the outreach gate.

Nothing here calls a model. These functions answer three questions:
  - is this quote really in the page?            (find_quote)
  - do these numbers appear in that text?        (unsupported_numbers)
  - do two statements say the same thing, or
    different things in the same words?          (same_fact, contradicts)
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from functools import lru_cache

SIMILARITY = 0.82
MIN_QUOTE_CHARS = 12

_TRANSLATE = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
    "\u2011": "-", "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u200b": None, "\u00ad": None,
})


def normalize(text: str) -> str:
    """Folds typography and whitespace only. Words, numbers and case are untouched."""
    text = re.sub(r"\s+", " ", text.translate(_TRANSLATE))
    return re.sub(r" ([.,;:!?)])", r"\1", text).strip()


def find_quote(quote: str, page: str) -> bool:
    """True when `quote` is a verbatim span of `page`, ignoring typography and line breaks."""
    q = normalize(quote).strip('"').strip()
    return len(q) >= MIN_QUOTE_CHARS and q in normalize(page)


# --- Numbers -----------------------------------------------------------------

_SCALE = {
    "k": 1e3, "thousand": 1e3, "m": 1e6, "mm": 1e6, "mn": 1e6, "million": 1e6,
    "b": 1e9, "bn": 1e9, "billion": 1e9, "t": 1e12, "trillion": 1e12,
}
_WORDS = {w: float(i) for i, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split(), start=2)}
_NUMBER_RE = re.compile(
    r"(?P<cur>[$\u20ac\u00a3])?\s?(?<![\w.])(?P<num>\d[\d,]*(?:\.\d+)?)"
    r"(?:\s?(?P<pct>%|percent\b)|[\s-]?(?P<scale>thousand|million|billion|trillion|mm|mn|bn|[kmbt])\b)?",
    re.IGNORECASE,
)
_WORD_RE = re.compile(
    r"\b(" + "|".join(_WORDS) + r")\b(?:[\s-](thousand|million|billion))?", re.IGNORECASE)


@dataclass(frozen=True)
class Number:
    value: float
    kind: str  # "pct", "money" or "plain"


@lru_cache(maxsize=8192)
def numbers(text: str, words: bool = True) -> frozenset[Number]:
    found = set()
    for m in _NUMBER_RE.finditer(normalize(text)):
        value = float(m["num"].replace(",", ""))
        if m["scale"]:
            value *= _SCALE[m["scale"].lower()]
        found.add(Number(value, "pct" if m["pct"] else "money" if m["cur"] else "plain"))
    if words:
        for m in _WORD_RE.finditer(text):
            scale = _SCALE[m[2].lower()] if m[2] else 1
            found.add(Number(_WORDS[m[1].lower()] * scale, "plain"))
    return frozenset(found)


def _matches(a: Number, b: Number, scaled: bool = False) -> bool:
    if (a.kind == "pct") != (b.kind == "pct"):
        return False
    for factor in (1, 1e3, 1e6) if scaled else (1,):
        for x, y in ((a.value, b.value * factor), (a.value * factor, b.value)):
            # Large figures may be rounded ("$937.5 million" -> "$938 million"). Years are exact.
            slack = 0.01 * max(x, y) if max(x, y) >= 10_000 else 1e-9
            if abs(x - y) <= slack:
                return True
    return False


def unsupported_numbers(statement: str, *evidence: str, scaled: bool = False) -> list[float]:
    """Digits in `statement` that appear in none of the `evidence` texts.

    `scaled` lets "$312.5 million" match a filing table that prints 312,456 in thousands."""
    have = set().union(*(numbers(e) for e in evidence)) if evidence else set()
    return sorted(n.value for n in numbers(statement, words=False)
                  if not any(_matches(n, h, scaled) for h in have))


_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_DATE_RES = [re.compile(p, re.I) for p in (  # longest forms first
    rf"\b(?:{_MONTHS}) \d{{1,2}}, (?:19|20)\d{{2}}\b", rf"\b\d{{1,2}} (?:{_MONTHS}) (?:19|20)\d{{2}}\b",
    rf"\b(?:{_MONTHS}) \d{{1,2}}\b", r"\b(?:19|20)\d{2}\b")]


def only_dates_missing(statement: str, page: str, *evidence: str, scaled: bool = False) -> bool:
    """True when the sole numbers missing from the evidence are dates printed elsewhere on the page.

    "Revenue was $387 million in Q3 2026" quoted from a table row: the figure is in the row, the
    year is in the heading. Usable, but the pairing was made by a model, so it is not verified."""
    page = normalize(page).lower()
    rest = normalize(statement)
    for pattern in _DATE_RES:
        rest = pattern.sub(lambda m: " " if m[0].lower() in page else m[0], rest)
    return not unsupported_numbers(rest, *evidence, scaled=scaled)


# --- Same fact, or a contradiction? ------------------------------------------

_NEGATION_RE = re.compile(r"\b(not|no|never|without|neither|nor|cannot|denied|denies)\b|n't\b", re.I)
_POLARITY_RE = re.compile(r"\b(do|does|did|is|are|was|were|has|have|not|no|never)\b|n't\b")
_PROPER_RE = re.compile(r"(?<![.!?] )(?<!^)\b[A-Z][\w&-]*")
_PERIOD_RE = re.compile(
    r"\b(?:19|20)\d{2}\b|\b(?:fy|q[1-4]|h[12])\s?\d{0,4}\b|"
    r"\b(?:first|second|third|fourth)[ -]quarter\b", re.I)
_ALL_NUMBERS_RE = re.compile(f"{_NUMBER_RE.pattern}|{_WORD_RE.pattern}", re.IGNORECASE)


def _similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _mask(text: str) -> str:
    return re.sub(r"\s+", " ", _ALL_NUMBERS_RE.sub(" # ", normalize(text))).lower().strip(" .")


def proper_nouns(text: str, ignore: str = "") -> set[str]:
    skip = {w.lower() for w in re.findall(r"\w[\w&-]*", ignore)}
    return {w.lower() for w in _PROPER_RE.findall(normalize(text))} - skip


def _periods(text: str) -> set[str]:
    return {re.sub(r"\s+", "", p.lower()) for p in _PERIOD_RE.findall(normalize(text))}


def _compatible_names(a: str, b: str, company: str) -> bool:
    x, y = proper_nouns(a, company), proper_nouns(b, company)
    return x <= y or y <= x


def same_fact(a: str, b: str, company: str = "") -> bool:
    """Similar wording AND the same numbers, names and polarity.

    Wording alone is not enough: "revenue was $210M" and "revenue was $940M" are
    97% similar, and so are "9 open Sales roles" and "9 open Legal roles"."""
    raw = _similarity(normalize(a).lower(), normalize(b).lower())
    if max(raw, _similarity(_mask(a), _mask(b))) < SIMILARITY:
        return False
    if bool(_NEGATION_RE.search(a)) != bool(_NEGATION_RE.search(b)):
        return False
    x, y = numbers(a), numbers(b)
    if not (all(any(_matches(n, m) for m in y) for n in x) and all(any(_matches(n, m) for m in x) for n in y)):
        return False
    return _compatible_names(a, b, company)


def contradicts(a: str, b: str, company: str = "") -> bool:
    """The same sentence about the same period with a different value in it."""
    if not _compatible_names(a, b, company) or _periods(a) != _periods(b):
        return False
    if bool(_NEGATION_RE.search(a)) != bool(_NEGATION_RE.search(b)):
        plain = lambda t: re.sub(r"\s+", " ", _POLARITY_RE.sub(" ", normalize(t).lower()))  # noqa: E731
        return _similarity(plain(a), plain(b)) >= 0.9
    if _similarity(_mask(a), _mask(b)) < SIMILARITY:
        return False
    strip = lambda t: _PERIOD_RE.sub(" ", normalize(t))  # noqa: E731
    x, y = numbers(strip(a)), numbers(strip(b))
    if not x or not y:
        return False
    return not any(_matches(n, m) for n in x for m in y)
