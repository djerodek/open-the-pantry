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
from .db_helpers import json_list, singleton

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


# Plural forms, for comparing whole words (review-0278 #3: "pasta" had
# matched "paste", "cream" "creamy", "rice" "riced", through a rule that
# let a word be another with two more letters). A word matches another when
# their forms meet: "eggs" (eggs, egg) and "egg"; "berries" (… berry) and
# "berry"; "chilies" (… chili) and "chili"; "cookies" (… cookie) and
# "cookie". Spellings of one word, below, count as the same.
_ALIASES = {"chile": "chili", "chilli": "chili", "chilly": "chili"}


@lru_cache(maxsize=50000)
def word_forms(word: str) -> frozenset:
    out = {word}
    if len(word) > 3:
        if word.endswith("ies"):
            out.update({word[:-3] + "y", word[:-3] + "i", word[:-1]})
        elif word.endswith("es"):
            out.update({word[:-2], word[:-1]})
        elif word.endswith("s") and not word.endswith("ss"):
            out.add(word[:-1])
        elif word.endswith("x"):                    # French: choux, poireaux (… poireau)
            out.add(word[:-1])
        if word.endswith("ves"):                    # leaves, knives (review-0280 #9)
            out.update({word[:-3] + "f", word[:-3] + "fe"})
    out.update(_ALIASES[w] for w in list(out) if w in _ALIASES)
    return frozenset(out)


def word_key(word: str) -> str:
    """One form standing for a word's forms, for telling repeats apart and
    grouping suggestions: "beans" and "bean" are one ingredient. Two words
    word_forms() calls the same get the same key (GPT review of 0322:
    "bay leaf" and "bay leaves" were two chosen ingredients, both counted
    for one line). An internal key, never shown: "leaf" and "leaves" are
    "leave", "chili" and "chilies" "chily"."""
    if len(word) > 3:
        if word.endswith("ies"):
            word = word[:-3] + "y"
        elif word.endswith("es") and word[:-2].endswith(("s", "x", "z", "ch", "sh", "o")):
            word = word[:-2]
        elif word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        elif word.endswith("x"):                    # French: poireaux, choux
            word = word[:-1]
    word = _ALIASES.get(word, word)
    if word.endswith("fe"):                         # knife, knives -> "knive"
        word = word[:-2] + "ve"
    elif word.endswith("f"):                        # leaf, leaves -> "leave"
        word = word[:-1] + "ve"
    if word.endswith("i"):                          # chili, chilies -> "chily"
        word = word[:-1] + "y"
    return word


def stems(text: str) -> tuple[str, ...]:
    """A text's words by their key (case, accents and plurals aside)."""
    return tuple(word_key(w) for w in _words(text))


def _words(text: str) -> tuple[str, ...]:
    # œ and æ written out, so "bœuf" and "boeuf" are one word (Perplexity
    # review of 0290); the library's search is left as it is.
    folded = search.normalize(text or "").replace("œ", "oe").replace("æ", "ae")
    return tuple(re.findall(r"\w+", folded))


def forms(text: str) -> tuple[frozenset, ...]:
    return tuple(word_forms(w) for w in _words(text))


# Products named after an ingredient (review-0278 #1: 12 of 21 recipes
# found for "chicken" had only chicken broth). A name whose head word is
# one of these matches only an ingredient chosen with it: "chicken" doesn't
# match "chicken broth", "chicken broth" does; "rice" not "rice vinegar";
# "garlic" not "garlic powder". Lemon juice and zest are still lemon. Only
# the head counts (review-0280 #1): "salt and pepper" is pepper, "red wine
# vinegar" vinegar, "salt pork" pork, "no-salt-added tomatoes" tomatoes.
# The head is the last word, or in French the first when "de", "à"… follows
# ("bouillon de poulet", "poudre d'ail", "pâte de tomate").
_PRODUCTS = ("broth", "stock", "bouillon", "consommé", "vinegar", "wine", "powder", "paste", "sauce", "soup",
             "noodle", "salt", "seasoning",
             "fond", "vinaigre", "vin", "poudre", "pâte", "soupe", "nouille", "sel", "assaisonnement")
# Folded, as lines are read (review-0280 #10: "pâte" and "consommé" kept
# their accents and never matched), singular and plural, but not "pâtes",
# which is pasta.
PRODUCT_WORDS = frozenset(
    f for w in _PRODUCTS for f in word_forms(search.normalize(w)) | {search.normalize(w) + "s", search.normalize(w) + "x"}
) - {"pates"}
_FRENCH_LINK = frozenset({"de", "d", "du", "des", "a", "au", "aux", "en"})
# French product words, which come first however the name goes on: "sauce
# tomate", "vinaigre balsamique", "bouillon poulet" (review-0289 #3). Not
# English ones: "salt pork" is pork.
_FRENCH_FIRST = frozenset(
    f for w in ("bouillon", "consommé", "fond", "vinaigre", "vin", "poudre", "pâte", "sauce", "soupe", "nouille",
                "sel", "assaisonnement")
    for f in word_forms(search.normalize(w)) | {search.normalize(w) + "s", search.normalize(w) + "x"}
) - {"pates"}
# What a broth, stock or cube is made of: the words an alternative before a
# product word can take it from ("chicken or vegetable stock": chicken
# stock), and the words before "cube" that make it one ("chicken cube").
# Not water, milk, rice, Sriracha… ("water or chicken broth" is water;
# review-0289 #1). The modifiers carry it on: "no-salt-added or low-sodium
# chicken stock".
_KINDS = frozenset(word_key(w) for w in (
    "chicken", "beef", "vegetable", "veggie", "veal", "fish", "seafood", "shellfish", "mushroom", "bone", "pork",
    "turkey", "lamb", "shrimp", "duck", "ham", "dashi",
    "low", "sodium", "reduced", "added", "free", "unsalted", "homemade",
    "poulet", "boeuf", "légume", "legume", "veau", "poisson", "champignon", "porc", "dinde", "canard",
))
_CUBES = frozenset({"cube", "cubes"})
_NOODLES = frozenset(word_key(w) for w in ("ramen", "udon", "soba", "somen", "mein", "vermicelli", "lasagna",
                                           "lasagne", "pho", "glass", "cellophane", "shirataki", "yakisoba"))


# Names that are another ingredient than their last word (owner,
# 2026-12-05): peanut butter isn't butter, red pepper flakes aren't pepper.
# The word that makes the difference must be chosen too: "peanut butter"
# or "peanut" finds peanut butter, "butter" doesn't. Garlic or herb butter
# is still butter.
_NOT_BUTTER = frozenset(word_key(w) for w in (
    "peanut", "almond", "cashew", "apple", "cocoa", "cacao", "nut", "seed", "sunflower", "pumpkin", "hazelnut",
    "pistachio", "shea", "macadamia", "pecan", "walnut", "soy", "tahini",
    "arachide", "amande", "cajou", "pomme", "noix", "noisette", "pistache", "karité", "karite",
))
_FLAKY = frozenset(word_key(w) for w in ("pepper", "chili", "chile", "chilli", "piment"))


def _required(words: tuple[str, ...]) -> str | None:
    """The word a chosen ingredient must have besides the last one, for a
    name that is another ingredient than its last word."""
    if len(words) < 2:
        return None
    last, before = word_key(words[-1]), word_key(words[-2])
    # Peanut butter anywhere in the name: "peanut butter chips" and "cups"
    # aren't butter either (review-0300 N2).
    for mod, word in zip(words, words[1:], strict=False):
        if word_key(word) == "butter" and word_key(mod) in _NOT_BUTTER:
            return mod
    if last == "flake" and before in _FLAKY:
        return words[-1]
    # French: "beurre d'arachide", "flocons de piment".
    if len(words) > 2 and words[1] in _FRENCH_LINK:
        if words[0] == "beurre" and word_key(words[2]) in _NOT_BUTTER:
            return words[2]
        if words[0] == "flocons" and word_key(words[2]) in _FLAKY:
            return words[0]
    return None


def _head(words: tuple[str, ...]) -> str | None:
    """The name's head word (folded), when it's a product word."""
    if not words:
        return None
    if len(words) > 1 and (words[0] in _FRENCH_FIRST
                           or (len(words) > 2 and words[0] in PRODUCT_WORDS and words[1] in _FRENCH_LINK)):
        return words[0]
    # A cube is a product only as a bouillon or stock cube (its head is the
    # bouillon) or after what it's made of ("chicken cube"); a sugar cube is
    # sugar, ice cubes are ice (review-0289 #4).
    # French: "1 cube de bouillon de poulet" is bouillon (review-0300 #3);
    # "cube de poulet" a cube, as "chicken cube" is. Anything else, such as
    # "1 cube de sucre", has no head and is its own word: sucre, as a sugar
    # cube is sugar.
    if len(words) > 2 and words[0] in _CUBES and words[1] in _FRENCH_LINK:
        if words[2] in PRODUCT_WORDS:
            return words[2]
        if word_key(words[2]) in _KINDS:
            return words[0]
    if words[-1] in _CUBES:
        if len(words) > 1 and words[-2] in PRODUCT_WORDS:
            return words[-2]
        if len(words) > 1 and word_key(words[-2]) in _KINDS:
            return words[-1]
        return None
    # A noodle named by its kind is that noodle: "ramen" finds ramen
    # noodles (owner, 2026-12-05); egg or rice noodles aren't egg or rice.
    if len(words) > 1 and word_key(words[-1]) == "noodle" and word_key(words[-2]) in _NOODLES:
        return None
    return words[-1] if words[-1] in PRODUCT_WORDS else None


# A name cut at its comma that is only a describing word ("boneless" of
# "boneless, skinless chicken breasts", review-0278 #2) takes the words
# after the comma too.
# By their keys as stems() gives them, accents aside: built with word_key
# alone, "haché", "désossé", "râpé"… never matched a name's words, so
# "oignon haché" was its own name (found with review-0329 #4).
_DESCRIBING = frozenset(k for w in (
    "boneless", "skinless", "bone-in", "skin-on", "bone", "in", "skin", "on", "free", "range", "large", "small", "medium", "extra", "ripe", "fresh", "frozen",
    "thawed", "sliced", "chopped", "diced", "minced", "grated", "shredded", "cooked", "uncooked", "raw", "whole",
    "lean", "trimmed", "peeled", "seeded", "pitted", "halved", "quartered", "crushed", "ground", "dried", "warm",
    "cold", "softened", "melted", "organic", "free-range", "thin", "thick", "sweet", "unsalted", "salted", "plain",
    "désossé", "désossés", "sans", "peau", "gros", "grosse", "petit", "petite", "frais", "fraîche", "haché",
    "hachée", "tranché", "émincé", "râpé", "cuit", "cru", "entier", "entière", "mûr", "mûre",
    # How it's cut or measured ("¼ cup finely chopped parsley" is parsley,
    # not "finely parsley"; review-0329 #4).
    "finely", "freshly", "thinly", "roughly", "coarsely", "loosely", "lightly", "firmly", "packed",
    "finement", "grossièrement", "fraîchement",
) for k in {word_key(w), *stems(w)})


@dataclass(frozen=True)
class Line:
    names: tuple[str, ...]                    # the name and each alternative, as written (trimmed)
    words: tuple[tuple[frozenset, ...], ...]  # each name's words, as their forms
    heads: tuple[str | None, ...]             # each name's head word, when it's a product word
    optional: bool


_SPLIT = re.compile(r"[,;]")
_BRACKETS = re.compile(r"\(([^)]*)\)|\[([^\]]*)\]")


def _name_of(name: str) -> tuple[str, list[str]]:
    """The name before its first comma, bracket or semicolon, with the next
    parts while it's only describing words; and what brackets hold when it
    gives alternatives ("crumbled Cotija (Queso Fresco or Feta Cheese)").
    Other brackets are notes ("(peeled and diced)", "(optional)", "(540
    ml)"), not names (review-0280 #2: they filled the suggestions)."""
    brackets = [m.group(1) or m.group(2) or "" for m in _BRACKETS.finditer(name)]
    notes = re.compile(r"\b(?:see|such as|sub|substitute|i used|optional)\b|\*", re.I)
    # "(Queso Fresco or Feta Cheese)", and "(or heavy cream)" after its name.
    inside = [re.sub(r"^\s*(?:or|ou)\s+", "", t, flags=re.I) for t in brackets
              if _ALTERNATIVES.search(f" {t}") and not re.search(r"\d", t) and not notes.search(t)]
    plain = _BRACKETS.sub(",", name)
    segments = [x for x in _SPLIT.split(plain)]
    # A list of alternatives: "wheat noodles, lo mein, or ramen noodles"
    # is each of the three, not wheat noodles alone (owner, 2026-12-05).
    for k, seg in enumerate(segments[1:], 1):
        if re.match(r"\s*(?:or|ou)\s", seg, re.I):
            listed = [re.sub(r"^\s*(?:or|ou)\s+", "", x, flags=re.I) for x in segments[:k + 1]]
            return " or ".join(x.strip() for x in listed if x.strip()), inside
    kept = segments[0]
    for nxt in segments[1:]:
        words = stems(kept)
        if words and not all(w in _DESCRIBING for w in words):
            break
        kept = f"{kept} {nxt}"
    if not _words(kept):
        # Nothing outside brackets ("(butter)", an OCR line): what they hold.
        inside = [t for t in brackets if _words(t) and not re.search(r"\d", t) and not notes.search(t)]
    return kept, inside


@lru_cache(maxsize=50000)
def read_line(raw: str) -> Line | None:
    """An ingredient line as matching reads it; None for a line that isn't
    an ingredient (empty, a part heading)."""
    text = (raw or "").strip()
    if not text or is_part_name(text):
        return None
    optional = bool(_OPTIONAL.search(text))
    name, inside = _name_of((parse_ingredient_line(text).get("name") or text).strip())
    parts: list[str] = []
    for chunk in [name, *inside]:
        alts = [p.strip(" .-–") for p in _ALTERNATIVES.split(chunk)]
        # Not a describing word alone ("1 onion, chopped, or 1 shallot").
        alts = [p for p in alts if _words(p) and not all(w in _DESCRIBING for w in stems(p))]
        # "chicken or vegetable stock": the product word after the last "or"
        # completes the alternatives before it that name what it's made of:
        # chicken stock (review-0280 #1); "water or chicken broth" stays
        # water (review-0289 #1).
        heads = [_head(_words(p)) for p in alts]
        for i, head in enumerate(heads):
            if head:
                for j in range(i):
                    last = _words(alts[j])[-1:]
                    if not heads[j] and last and word_key(last[0]) in _KINDS:
                        alts[j] = f"{alts[j]} {head}"
                        heads[j] = head
        # "almond or peanut butter", "chili or red pepper flakes": the
        # compound's last word completes the alternatives that name its kind.
        for i, alt in enumerate(alts):
            words = _words(alt)
            if _required(words):
                for j in range(i):
                    if not heads[j] and not _required(_words(alts[j])) and \
                            _required(_words(f"{alts[j]} {words[-1]}")):
                        alts[j] = f"{alts[j]} {words[-1]}"
        parts.extend(alts)
    if not parts:
        return None
    return Line(names=tuple(parts), words=tuple(forms(p) for p in parts),
                heads=tuple(_head(_words(p)) or _required(_words(p)) for p in parts), optional=optional)


def _uses(item: tuple[frozenset, ...], words: tuple[frozenset, ...], head: str | None) -> bool:
    if not item or not all(any(f & w for w in words) for f in item):
        return False
    # A product head must be one the ingredient names too.
    return head is None or any(word_forms(head) & f for f in item)


def line_matches(item: tuple[frozenset, ...], line: Line) -> bool:
    return any(_uses(item, words, head) for words, head in zip(line.words, line.heads))


@dataclass
class Result:
    uses: list[str]          # the chosen ingredients this recipe uses, in the order chosen
    of: int                  # how many were chosen
    others: int              # counted lines none of them (nor a staple) covers
    share: float             # covered counted lines / counted lines


def clean_have(values: list[str]) -> list[tuple[str, tuple[frozenset, ...]]]:
    """(as typed, its words' forms) for each chosen ingredient, empty and
    repeated ones (by their words' keys) dropped."""
    out, seen = [], set()
    for value in values:
        label = " ".join((value or "").split())
        key = stems(label)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append((label, forms(label)))
    return out


def score(lines: list[str], have: list[tuple[str, tuple[frozenset, ...]]], staples: list[tuple[frozenset, ...]]) -> Result:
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
    row = singleton(db, models.Staples, commit=True,
                    items=json.dumps(DEFAULT_STAPLES, ensure_ascii=False), enabled=True)
    return row


def staple_list(row: models.Staples) -> list[str]:
    return json_list(row.items)


def staples_off(row: models.Staples) -> list[str]:
    """The staples switched off (0310), as spelled in the list."""
    return json_list(row.off)


def clean_staples_off(off: list, items: list[str]) -> list[str]:
    """Of the list, the ones named in off (by stems, so case and plural
    aside), in the list's order and spelling; anything else dropped."""
    keys = {stems(" ".join(str(x).split())) for x in off}
    return [s for s in items if stems(s) in keys]


def active_staples(db: Session) -> list[tuple[frozenset, ...]]:
    row = staples_row(db)
    if not row.enabled:
        return []
    off = set(staples_off(row))
    return [forms(s) for s in staple_list(row) if s not in off]


# ---------------------------------------------------------------------------
# Suggestions: the library's ingredient names
# ---------------------------------------------------------------------------
NAMES_TTL_SECONDS = 300
_names_lock = threading.Lock()
_names: dict = {"at": 0.0, "list": [], "generation": 0}


_NOT_NAMES = frozenset(word_key(w) for w in ("more", "less", "pressed", "plus", "divided", "packed", "needed",
                                              "about", "extra", "optional", "both"))
_NOTE_WORDS = frozenset(word_key(w) for w in ("will", "if", "equivalent", "liking", "taste", "work", "works",
                                              "use", "your", "you", "such"))


def _name_list(db: Session) -> list[str]:
    """Each ingredient name in the library (alternatives apart), grouped by
    its stems, in its most common written form, most used first (by how
    many recipes have it). Recently deleted recipes are left out (the
    session's default filter). Cached; a recipe saved forgets it."""
    with _names_lock:
        if _names["list"] and time.monotonic() - _names["at"] < NAMES_TTL_SECONDS:
            return _names["list"]
        generation = _names["generation"]
    recipes_with: dict[tuple, set] = {}
    forms: dict[tuple, Counter] = {}
    rows = db.query(models.Ingredient.recipe_id, models.Ingredient.raw_line).join(
        models.Recipe, models.Recipe.id == models.Ingredient.recipe_id)
    for rid, raw in rows:
        line = read_line(raw)
        if line is None:
            continue
        for name in line.names:
            # "of water" ("3 cups of water or…") is water (review-0300 N3);
            # "demi-glace" keeps its "de" (DeepSeek review of 0301).
            label = re.sub(r"^(?:(?:of|de)\b|d')\s*", "", " ".join(name.lower().split()))[:HAVE_CHARS]
            key = stems(label)
            # Not a parse's leftovers: an amount the parser left ("180g
            # bacon", "11b. boneless") or OCR lines run together (review-0278
            # #9: 49 of 522 names).
            if not key or len(label) < 2 or re.search(r"\d", label) or len(key) > 5:
                continue
            # Nor a note: only describing words ("minced", "more"), a
            # sentence ("regular milk will work"), or a list cut at a
            # comma ("peanut, canola,"; review-0289 N2).
            if all(w in _DESCRIBING or w in _NOT_NAMES for w in key) or any(w in _NOTE_WORDS for w in key) \
                    or "," in label:
                continue
            recipes_with.setdefault(key, set()).add(rid)
            forms.setdefault(key, Counter())[label] += 1
    ranked = sorted(recipes_with, key=lambda k: (-len(recipes_with[k]), forms[k].most_common(1)[0][0]))
    names = [forms[k].most_common(1)[0][0] for k in ranked]
    with _names_lock:
        # Not kept if a recipe changed while it was built (review-0329 #3):
        # it may not have the change.
        if _names["generation"] == generation:
            _names.update(at=time.monotonic(), list=names)
    return names


def forget_names():
    with _names_lock:
        _names.update(at=0.0, list=[], generation=_names["generation"] + 1)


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
