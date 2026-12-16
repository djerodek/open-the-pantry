"""Tags: the tagger (suggestions for every recipe, a recipe left out of them,
suggestions for the form), tag groups and tag definitions (moved from
routes/recipes.py; review-0316 addendum B)."""
import re
from typing import Optional
from fastapi import Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload
from .. import models, schemas
from ..database import get_db
from ..ingestion.tagger import suggest_tags, explain_tags, meat_tag_names
from ..ml import service as learning
from ..tag_cleanup import BUILT_IN
from .common import _get_or_create_tags, _split_keywords, refresh_user_keywords
from fastapi import APIRouter
from ..logging_setup import get_logger

log = get_logger("app")
router = APIRouter()


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

@router.post("/api/tags/auto-apply", response_model=schemas.AutoTagResult)
def auto_apply_tags(dry_run: bool = False, payload: Optional[schemas.AutoTagApply] = None,
                    db: Session = Depends(get_db)):
    """Run the tagger over every recipe and add the suggested tags each one
    is missing. Only adds -- tags already on a recipe, including ones added
    by hand, are left as they are, and removing unwanted ones is up to the
    user. dry_run=true reports what would be added without saving, for the
    confirmation step in Settings.

    Suggestions are otherwise made only when a recipe is added, so recipes
    saved before a tagger fix keep the old result (e.g. clams tagged
    Vegetarian before shellfish counted as Fish). The saved steps stand in
    for the page text used at import; imported page text includes site
    navigation that would add noise."""
    recipes = (db.query(models.Recipe)
               .options(selectinload(models.Recipe.ingredients), selectinload(models.Recipe.steps),
                        selectinload(models.Recipe.tags))
               .order_by(models.Recipe.id).all())
    picks = {s.id: set(s.tags) for s in (payload.selections or [])} if payload else {}
    meat_names = meat_tag_names()
    ignored = [r for r in recipes if r.autotag_ignored]
    recipes = [r for r in recipes if not r.autotag_ignored]
    changes = []
    for r in recipes:
        have = {(t.name, t.category) for t in r.tags}
        # Vegetarian is the tagger's "no meat keyword found"; if a meat or fish
        # tag is already on the recipe (say, added by hand), it's wrong.
        has_meat = any(t.category == "main_ingredient" and t.name in meat_names for t in r.tags)
        suggested = suggest_tags(
            r.title, [i.name or i.raw_line for i in r.ingredients], " ".join(s.text for s in r.steps)
        )
        new = [(n, c, sg) for n, c, sg in suggested
               if (n, c) not in have and not (n == "Vegetarian" and has_meat)]
        if payload is not None and payload.selections is not None and not dry_run:
            # Only what was left ticked in the preview. Names are checked
            # against the fresh suggestions, so the category always comes
            # from the tagger and a stale or made-up entry does nothing.
            picked = picks.get(r.id, set())
            new = [t for t in new if t[0] in picked]
        if new:
            changes.append((r, new))

    if not dry_run and changes:
        for r, new in changes:
            r.tags.extend(_get_or_create_tags(
                db, [schemas.TagIn(name=n, category=c, subgroup=sg) for n, c, sg in new]))
            r.tags_text = " ".join(t.name for t in r.tags)   # search column, see _apply_tags
        db.commit()
        log.info("Auto-tag: added %d tag(s) to %d recipe(s)", sum(len(n) for _, n in changes), len(changes))

    return schemas.AutoTagResult(
        dry_run=dry_run,
        recipes_ignored=len(ignored),
        recipes_scanned=len(recipes),
        recipes_changed=len(changes),
        tags_added=sum(len(n) for _, n in changes),
        changes=[schemas.AutoTagChange(id=r.id, title=r.title, added=[n for n, _, _ in new]) for r, new in changes],
    )


@router.patch("/api/recipes/{recipe_id}/autotag-ignore", response_model=schemas.RecipeOut)
def set_autotag_ignored(recipe_id: schemas.DbId, payload: schemas.AutoTagIgnore, db: Session = Depends(get_db)):
    """Leave a recipe out of (or put it back into) the Settings tag scan, so
    the list doesn't fill up with suggestions already turned down."""
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    recipe.autotag_ignored = payload.ignored
    db.commit()
    db.refresh(recipe)
    return recipe


@router.post("/api/tags/suggest", response_model=list[schemas.TagSuggestionOut])
def suggest_tags_for_form(payload: schemas.TagSuggestRequest):
    """The edit form's Suggest tags button: suggestions for what's typed in
    the form (saved or not), minus tags it already lists, each with where
    it came from. Saves nothing. Works for recipes skipped by the Settings
    scan too."""
    current = {t.strip().lower() for t in payload.current_tags}
    suggested = explain_tags(payload.title, payload.ingredients, " ".join(payload.steps))
    meat = meat_tag_names()
    has_meat = any(t in {m.lower() for m in meat} for t in current) or any(t["name"] in meat for t in suggested)
    return [t for t in suggested
            if t["name"].lower() not in current and not (t["name"] == "Vegetarian" and has_meat)]



# ---------------------------------------------------------------------------
# Tag groups and tag definitions (Settings -> Tag groups)
# ---------------------------------------------------------------------------

@router.get("/api/tag-groups", response_model=list[schemas.TagGroupOut])
def list_tag_groups(db: Session = Depends(get_db)):
    return db.query(models.TagGroup).order_by(models.TagGroup.position, models.TagGroup.label).all()


@router.post("/api/tag-groups", response_model=schemas.TagGroupOut)
def create_tag_group(payload: schemas.TagGroupIn, db: Session = Depends(get_db)):
    label = payload.label.strip()
    if db.query(models.TagGroup).filter(func.lower(models.TagGroup.label) == label.lower()).first():
        raise HTTPException(status_code=409, detail=f'There is already a group called "{label}".')
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "group"
    key, n = f"g-{slug}", 2
    while db.get(models.TagGroup, key):
        key, n = f"g-{slug}-{n}", n + 1
    group = models.TagGroup(key=key, label=label, builtin=False,
                            position=100 + db.query(models.TagGroup).count())
    db.add(group)
    db.commit()
    return group


@router.delete("/api/tag-groups/{key}")
def delete_tag_group(key: str, db: Session = Depends(get_db)):
    """Deletes a group added in Settings and its tags, which are removed
    from any recipes that have them. Built-in groups can't be deleted."""
    group = db.get(models.TagGroup, key)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    if group.builtin:
        raise HTTPException(status_code=400, detail="Built-in groups can't be deleted.")
    tags = db.query(models.Tag).filter_by(category=key).all()
    learning.drop_known_tags([(t.name, t.category) for t in tags])
    touched = _remove_tags(db, tags)
    db.delete(group)
    db.commit()
    refresh_user_keywords(db)
    return {"deleted_tags": len(tags), "recipes_changed": touched}


def _remove_tags(db: Session, tags: list) -> int:
    """Detach tags from their recipes (keeping each recipe's search column
    right) and delete them. Returns how many recipes changed."""
    touched = set()
    for tag in tags:
        for r in list(tag.recipes):
            r.tags.remove(tag)
            r.tags_text = " ".join(t.name for t in r.tags)
            touched.add(r.id)
        db.delete(tag)
    return len(touched)


def _rules_out(wanted: bool, name: str, category: str) -> bool:
    """"Rules out Vegetarian": main ingredients only, and never Vegetarian
    itself (review-0280 #6: the page hides the box, the API took it, and
    every recipe then lost Vegetarian)."""
    if wanted and name.strip().lower() == "vegetarian":
        raise HTTPException(status_code=400, detail="Vegetarian can't rule out Vegetarian.")
    return wanted and category == "main_ingredient"


def _saved_tag(db: Session, tag: models.Tag):
    """Committed, the keyword cache refreshed, and recipes that now have
    Vegetarian beside a tag ruling it out lose it at once rather than at
    the next start (review-0280 #5); the answer says how many."""
    from ..init_db import drop_vegetarian_beside_meat
    db.flush()
    removed = drop_vegetarian_beside_meat(db, models) if tag.rules_out_vegetarian else 0
    db.commit()
    db.refresh(tag)
    refresh_user_keywords(db)
    out = schemas.TagOut.model_validate(tag)
    out.vegetarian_removed = removed
    return out


@router.post("/api/tags", response_model=schemas.TagOut)
def create_tag(payload: schemas.TagDefIn, db: Session = Depends(get_db)):
    """Add a tag to a group, with the words the tagger should look for.
    If the tag already exists there, its keywords are updated instead."""
    if not db.get(models.TagGroup, payload.category):
        raise HTTPException(status_code=400, detail="No such group.")
    name = payload.name.strip()
    tag = db.query(models.Tag).filter(models.Tag.category == payload.category,
                                      func.lower(models.Tag.name) == name.lower()).first()
    if not tag:
        tag = models.Tag(name=name, category=payload.category, subgroup=None, user_defined=True)
        db.add(tag)
    elif (tag.name, tag.category) not in BUILT_IN:
        # A tag first typed on a recipe, now added here: it's the owner's,
        # kept when no recipe has it and deletable here (GPT review of
        # 0252). A built-in one stays built-in.
        tag.user_defined = True
    tag.keywords = ", ".join(_split_keywords(payload.keywords))
    tag.rules_out_vegetarian = _rules_out(payload.rules_out_vegetarian, tag.name, payload.category)
    return _saved_tag(db, tag)


@router.put("/api/tags/{tag_id}", response_model=schemas.TagOut)
def update_tag(tag_id: schemas.DbId, payload: schemas.TagDefUpdate, db: Session = Depends(get_db)):
    """Change the extra keywords of any tag, built-in ones included."""
    tag = db.get(models.Tag, tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    tag.keywords = ", ".join(_split_keywords(payload.keywords))
    tag.rules_out_vegetarian = _rules_out(payload.rules_out_vegetarian, tag.name, tag.category)
    return _saved_tag(db, tag)


@router.delete("/api/tags/{tag_id}")
def delete_tag(tag_id: schemas.DbId, db: Session = Depends(get_db)):
    """Delete a tag added in Settings, removing it from any recipes."""
    tag = db.get(models.Tag, tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    if not tag.user_defined:
        raise HTTPException(status_code=400, detail="Only tags added in Settings can be deleted here.")
    learning.drop_known_tags([(tag.name, tag.category)])
    touched = _remove_tags(db, [tag])
    db.commit()
    refresh_user_keywords(db)
    return {"recipes_changed": touched}


@router.get("/api/tags", response_model=list[schemas.TagOut])
def list_tags(db: Session = Depends(get_db)):
    return db.query(models.Tag).order_by(models.Tag.category, models.Tag.subgroup, models.Tag.name).all()
