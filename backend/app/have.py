"""What can I make with… (0278; specs/what-can-i-make-spec.md): the
library ranked by how many of a few chosen ingredients each recipe uses,
then by the share of the recipe they make up; staples (salt, oil…) count
as on hand unless switched off. Also the names the panel suggests, from
the library's own ingredient lines.

Matching reads an ingredient line's name (ingredient_parser, without the
amount and unit), cut at its first comma or bracket, each alternative
("cream or milk", "crème ou lait") on its own. A chosen ingredient is used
when each of its words is a word of a name, plurals and accents aside, in
any order: "chicken thigh" matches "2 boneless chicken thighs", "eggs"
matches "1 egg", "pea" doesn't match "peanuts". No synonyms, no
translation."""
from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy.orm import Session

from . import models, search
from .ingestion.ingredient_parser import parse_ingredient_line
from .text_rules import is_part_name

MAX_HAVE = 12
HAVE_CHARS = 60
MAX_STAPLES = 100
STAPLE_CHARS = 40
MAX_SUGGESTIONS = 8

DEFAULT_STAPLES = [
    "salt", "pepper", "black pepper", "water", "ice", "oil", "olive oil", "vegetable oil", "cooking spray",
    "sugar", "flour", "butter",
    "sel", "poivre", "eau", "glace", "glaçons", "huile", "huile d'olive", "huile végétale",
    "sucre", "farine", "beurre",
]
TOO_MANY_STAPLES = f"At most {MAX_STAPLES} staples."
STAPLE_TOO_LONG = f"A staple is at most {STAPLE_CHARS} characters."

# Lines that aren't needed: "optional", "if desired", "facultatif"; and the
# garnish and serving ones ("to serve", "for garnish", "pour servir"):
# neither another ingredient nor in the share. "To taste" and "as needed"
# say how much, not that a line can be left out ("Chili flakes, to taste").
_OPTIONAL = re.compile(
    r"\b(?:optional|if desired|if you like|facultatif|si d[ée]sir[ée]e?s?|for serving|to serve|for garnish|"
    r"to garnish|for dusting|pour servir|pour garnir|pour d[ée]corer)\b", re.I)
_NAME_END = re.compile(r"[,(\[;]")
_ALTERNATIVES = re.compile(r"\s+(?:or|ou)\s+|/", re.I)


def word_stem(word: str) -> str:
    """A word without its plural or final-vowel ending, for comparing whole
    words: search.stem from five letters ("berries", "berry": berr;
    "tomatoes": tomato), a plain plural s below ("eggs": egg, "peas": pea)."""
    if len(word) >= 5:
        return search.stem(word)
    if len(word) >= 4 and word.endswith("s"):
        return word[:-1]
    return word


def stems(text: str) -> tuple[str, ...]:
    return tuple(word_stem(w) for w in re.findall(r"\w+", search.normalize(text or "")))


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", search.normalize(text or "")))


@dataclass(frozen=True)
class Line:
    names: tuple[str, ...]                # the name and each alternative, as written (trimmed)
    words: tuple[tuple[str, ...], ...]    # their words' stems
    optional: bool


@lru_cache(maxsize=50000)
def read_line(raw: str) -> Line | None:
    """An ingredient line as matching reads it; None for a line that isn't
    an ingredient (empty, a part heading)."""
    text = (raw or "").strip()
    if not text or is_part_name(text):
        return None
    optional = bool(_OPTIONAL.search(text))
    name = (parse_ingredient_line(text).get("name") or text).strip()
    end = _NAME_END.search(name)
    if end:
        name = name[:end.start()]
    parts = [p.strip(" .-–") for p in _ALTERNATIVES.split(name)]
    parts = [p for p in parts if _words(p)]
    if not parts:
        return None
    return Line(names=tuple(parts), words=tuple(stems(p) for p in parts), optional=optional)


def same_word(a: str, b: str) -> bool:
    """Two stems of one word: equal, or one the other with up to two more
    letters once both have four ("chil", "chili"). Not a word inside
    another: "pea" isn't "peanut", "rice" isn't "licorice", "egg" isn't
    "eggplant"."""
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 4 and long_.startswith(short) and len(long_) - len(short) <= 2


def _uses(item: tuple[str, ...], words: tuple[str, ...]) -> bool:
    return bool(item) and all(any(same_word(s, w) for w in words) for s in item)


def line_matches(item: tuple[str, ...], line: Line) -> bool:
    return any(_uses(item, words) for words in line.words)


@dataclass
class Result:
    uses: list[str]          # the chosen ingredients this recipe uses, in the order chosen
    of: int                  # how many were chosen
    others: int              # counted lines none of them (nor a staple) covers
    share: float             # covered counted lines / counted lines


def clean_have(values: list[str]) -> list[tuple[str, tuple[str, ...]]]:
    """(as typed, stems) for each chosen ingredient, empty and repeated
    ones (by their stems) dropped."""
    out, seen = [], set()
    for value in values:
        label = " ".join((value or "").split())
        key = stems(label)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append((label, key))
    return out


def score(lines: list[str], have: list[tuple[str, tuple[str, ...]]], staples: list[tuple[str, ...]]) -> Result:
    """How a recipe's ingredient lines meet the chosen ingredients. A line
    is counted unless it's optional (or garnish); a staple's line, while
    staples count as on hand (staples given), isn't counted either. A line
    covered by one alternative counts once."""
    used = set()
    counted = covered = 0
    for raw in lines:
        line = read_line(raw)
        if line is None:
            continue
        hits = [label for label, item in have if line_matches(item, line)]
        used.update(hits)
        if line.optional:
            continue
        if not hits and any(line_matches(s, line) for s in staples):
            continue
        counted += 1
        if hits:
            covered += 1
    return Result(uses=[label for label, _ in have if label in used], of=len(have),
                  others=counted - covered, share=covered / counted if counted else 0.0)


# ---------------------------------------------------------------------------
# Staples
# ---------------------------------------------------------------------------
def clean_staples(values: list[str]) -> list[str]:
    out, seen = [], set()
    for value in values:
        item = " ".join(str(value).split())
        if not item or not stems(item):
            continue
        if len(item) > STAPLE_CHARS:
            raise ValueError(STAPLE_TOO_LONG)
        key = stems(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    if len(out) > MAX_STAPLES:
        raise ValueError(TOO_MANY_STAPLES)
    return out


def staples_row(db: Session) -> models.Staples:
    """The one row (id=1), made with the built-in list the first time."""
    row = db.get(models.Staples, 1)
    if row is None:
        row = models.Staples(id=1, items=json.dumps(DEFAULT_STAPLES, ensure_ascii=False), enabled=True)
        db.add(row)
        db.commit()
    return row


def staple_list(row: models.Staples) -> list[str]:
    try:
        value = json.loads(row.items or "[]")
    except ValueError:
        return []
    return [s for s in value if isinstance(s, str)] if isinstance(value, list) else []


def active_staples(db: Session) -> list[tuple[str, ...]]:
    row = staples_row(db)
    return [stems(s) for s in staple_list(row)] if row.enabled else []


# ---------------------------------------------------------------------------
# Suggestions: the library's ingredient names
# ---------------------------------------------------------------------------
NAMES_TTL_SECONDS = 300
_names_lock = threading.Lock()
_names: dict = {"at": 0.0, "list": []}


def _name_list(db: Session) -> list[str]:
    """Each ingredient name in the library (alternatives apart), grouped by
    its stems, in its most common written form, most used first (by how
    many recipes have it). Recently deleted recipes are left out (the
    session's default filter). Cached; a recipe saved forgets it."""
    with _names_lock:
        if _names["list"] and time.monotonic() - _names["at"] < NAMES_TTL_SECONDS:
            return _names["list"]
    recipes_with: dict[tuple, set] = {}
    forms: dict[tuple, Counter] = {}
    rows = db.query(models.Ingredient.recipe_id, models.Ingredient.raw_line).join(
        models.Recipe, models.Recipe.id == models.Ingredient.recipe_id)
    for rid, raw in rows:
        line = read_line(raw)
        if line is None:
            continue
        for name in line.names:
            label = " ".join(name.lower().split())[:HAVE_CHARS]
            key = stems(label)
            if not key or len(label) < 2:
                continue
            recipes_with.setdefault(key, set()).add(rid)
            forms.setdefault(key, Counter())[label] += 1
    ranked = sorted(recipes_with, key=lambda k: (-len(recipes_with[k]), forms[k].most_common(1)[0][0]))
    names = [forms[k].most_common(1)[0][0] for k in ranked]
    with _names_lock:
        _names.update(at=time.monotonic(), list=names)
    return names


def forget_names():
    with _names_lock:
        _names["at"] = 0.0
        _names["list"] = []


def suggestions(db: Session, prefix: str) -> list[str]:
    """Names any of whose words starts with what was typed ("chi": chicken,
    chickpeas, "red chili flakes"), the ones starting with it first, most
    used first within each."""
    want = _words(prefix)
    if not want:
        return []
    starts, inside = [], []
    for name in _name_list(db):
        words = _words(name)
        if words[:len(want) - 1] == want[:-1] and words and words[len(want) - 1:len(want)] \
                and words[len(want) - 1].startswith(want[-1]):
            starts.append(name)
        elif len(want) == 1 and any(w.startswith(want[0]) for w in words[1:]):
            inside.append(name)
        if len(starts) >= MAX_SUGGESTIONS:
            break
    return (starts + inside)[:MAX_SUGGESTIONS]
