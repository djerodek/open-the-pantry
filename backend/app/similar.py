"""More like this (owner, 2026-12-17): the recipes most like one recipe,
by what they share, with no model.

Each recipe is a set of features: its ingredients (each line read as What
can I make with… reads it, have.read_line: "2 boneless chicken thighs" is
chicken thigh, and also chicken and thigh), its tags and its title's
words. A feature counts for more the fewer recipes have it (inverse
document frequency), so two recipes sharing salt or "easy" are barely
alike and two sharing tamarind are; staples (Settings → Recipes, the ones
switched on, whether or not they count as on hand) are left out, as in a
small library salt and water still look rare. Ingredients count most,
then tags, then title words. Two recipes' score is their cosine: the weight of what
they share over the size of each. Recently deleted recipes are left out.

The index is built once and kept until a recipe or tag changes (main.py
forgets it with search's and What can I make with…'s caches), or for
TTL_SECONDS at most. Building it reads every ingredient line once;
read_line keeps its answers, so a rebuild after one edit is quick.
"""
from __future__ import annotations

import math
import re
import threading
import time
from collections import defaultdict
from functools import lru_cache

from sqlalchemy.orm import Session

from . import have, models

MAX_SIMILAR = 6
MIN_SCORE = 0.12           # below this a "similar" recipe shares only a common word or two
TTL_SECONDS = 300

INGREDIENT_WEIGHT = 1.0
TAG_WEIGHT = 0.6
TITLE_WEIGHT = 0.6

# Title words that say nothing about the dish.
_TITLE_STOP = frozenset(have.word_key(w) for w in (
    "the", "a", "an", "and", "with", "of", "in", "on", "for", "my", "best", "easy", "quick", "simple", "recipe",
    "homemade", "style", "le", "la", "les", "l", "de", "du", "des", "d", "et", "au", "aux", "a", "en", "avec",
    "pour", "un", "une", "recette", "facile", "rapide", "maison",
))

_lock = threading.Lock()
# The current index, replaced whole (never refilled: a request reading it
# while another rebuilt it got a KeyError; review-0329 #3), and how many
# times it has been forgotten.
_current: dict | None = None
_generation = 0


@lru_cache(maxsize=50000)
def _line_features(raw: str, staples: tuple) -> tuple[tuple[str, float, str], ...]:
    """One ingredient line's features: (feature, weight, name as written).
    Kept, so rebuilding the index after an edit reads only new lines."""
    line = have.read_line(raw)
    if line is None or line.optional or any(have.line_matches(s, line) for s in staples):
        return ()
    out = []
    for name in line.names:
        # "of water" is water, as in What can I make with…'s names.
        name = re.sub(r"^(?:(?:of|de)\b|d')\s*", "", " ".join(name.lower().split()))
        keys = have.stems(name)
        written = re.findall(r"\w+", name)
        if len(written) != len(keys):
            written = list(keys)
        kept = [(k, w) for k, w in zip(keys, written) if k not in have._DESCRIBING]
        if not kept or len(kept) > 5:
            continue
        out.append(("i:" + " ".join(k for k, _ in kept), INGREDIENT_WEIGHT, " ".join(w for _, w in kept)))
        if len(kept) > 1:
            # Its words too, at half weight: "chicken thigh" and "chicken
            # breast" share chicken.
            out.extend(("i:" + k, INGREDIENT_WEIGHT / 2, w) for k, w in kept)
    return tuple(out)


def _features(title: str, tags: list[str], lines: list[str],
              staples: tuple = ()) -> tuple[dict[str, float], dict[str, str]]:
    """A recipe's features and their kind's weight, and each ingredient
    feature's name as this recipe writes it ("chicken thighs")."""
    out: dict[str, float] = {}
    labels: dict[str, str] = {}
    for raw in lines:
        for feature, weight, label in _line_features(raw, staples):
            if out.get(feature, 0) < weight:
                out[feature] = weight
            labels.setdefault(feature, label)
    for tag in tags:
        out["t:" + tag] = TAG_WEIGHT
        labels["t:" + tag] = tag
    for w in have.stems(title or ""):
        if w not in _TITLE_STOP and len(w) > 1 and not w.isdigit():
            out["w:" + w] = TITLE_WEIGHT
    return out, labels


def _build(db: Session) -> dict:
    titles = {}
    tags: dict[int, list[str]] = defaultdict(list)
    lines: dict[int, list[str]] = defaultdict(list)
    for rid, title in db.query(models.Recipe.id, models.Recipe.title):
        titles[rid] = title
    for rid, name in db.query(models.recipe_tags.c.recipe_id, models.Tag.name).join(
            models.Tag, models.Tag.id == models.recipe_tags.c.tag_id):
        if rid in titles:
            tags[rid].append(name)
    for rid, raw in db.query(models.Ingredient.recipe_id, models.Ingredient.raw_line).order_by(
            models.Ingredient.recipe_id, models.Ingredient.position, models.Ingredient.id):
        if rid in titles:
            lines[rid].append(raw)

    row = have.staples_row(db)
    off = set(have.staples_off(row))
    staples = tuple(have.forms(s) for s in have.staple_list(row) if s not in off)
    raw_features: dict[int, dict[str, float]] = {}
    labels: dict[int, dict[str, str]] = {}
    for rid in titles:
        raw_features[rid], labels[rid] = _features(titles[rid], tags[rid], lines[rid], staples)
    df: dict[str, int] = defaultdict(int)
    for feats in raw_features.values():
        for f in feats:
            df[f] += 1
    n = len(raw_features)
    vectors: dict[int, dict[str, float]] = {}
    postings: dict[str, list[int]] = defaultdict(list)
    norms: dict[int, float] = {}
    for rid, feats in raw_features.items():
        # Smoothed IDF; a feature every recipe has is worth nothing.
        vec = {f: w * math.log((n + 1) / (df[f] + 0.5)) for f, w in feats.items()}
        vec = {f: v for f, v in vec.items() if v > 0}
        vectors[rid] = vec
        norms[rid] = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        for f in vec:
            postings[f].append(rid)
    return {"at": time.monotonic(), "titles": titles, "vectors": vectors,
            "postings": postings, "norms": norms, "labels": labels}


def _get(db: Session) -> dict:
    global _current
    with _lock:
        if _current is not None and time.monotonic() - _current["at"] < TTL_SECONDS:
            return _current
        generation = _generation
    built = _build(db)
    with _lock:
        # A recipe changed while it was built: used for this request, not
        # kept, as it may not have the change (review-0329 #3).
        if _generation == generation:
            _current = built
    return built


def forget():
    global _current, _generation
    with _lock:
        _current = None
        _generation += 1


def similar(db: Session, recipe_id: int, limit: int = MAX_SIMILAR) -> list[dict] | None:
    """The recipes most like this one, best first, each with what they
    share (up to three ingredients and two tags, most telling first);
    None when the recipe isn't in the library."""
    index = _get(db)
    vec = index["vectors"].get(recipe_id)
    if vec is None:
        return None
    scores: dict[int, float] = defaultdict(float)
    for f, v in vec.items():
        for other in index["postings"][f]:
            if other != recipe_id:
                scores[other] += v * index["vectors"][other][f]
    norm = index["norms"][recipe_id]
    ranked = sorted(((s / (norm * index["norms"][o]), o) for o, s in scores.items()), key=lambda x: (-x[0], x[1]))
    out = []
    for score, other in ranked:
        if score < MIN_SCORE or len(out) >= limit:
            break
        ovec = index["vectors"][other]
        shared = sorted((f for f in vec if f in ovec), key=lambda f: -vec[f] * ovec[f])
        # An ingredient's own words aren't listed beside it ("chicken
        # thigh", not also "chicken"); names as this recipe writes them.
        whole = [f for f in shared if f.startswith("i:") and " " in f]
        ingredients = [f for f in shared if f.startswith("i:")
                       and not any(f != w and f[2:] in w[2:].split() for w in whole)]
        names = index["labels"][recipe_id]
        out.append({
            "id": other,
            "title": index["titles"][other],
            "score": round(score, 3),
            "ingredients": [names[f] for f in ingredients[:3]],
            "tags": [names[f] for f in shared if f.startswith("t:")][:2],
        })
    return out
