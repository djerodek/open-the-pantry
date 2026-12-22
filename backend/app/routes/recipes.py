"""Recipes: create, list and search, edit, delete, merge, duplicate, Recently deleted, ratings,
notes, photos, the review queue, a tag on or off many recipes, and the single-recipe exports.
Tags and tag groups are in routes/tags.py, What can I make with… in routes/have.py and
Settings -> Learning in routes/settings.py (review-0316 addendum B)."""
import json
import os
import uuid
from typing import Literal, Optional
from datetime import datetime, timedelta
from fastapi import Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from sqlalchemy import and_, case, asc, desc, func, not_, or_
from sqlalchemy.orm import Session, selectinload
from .. import models, schemas
from ..database import get_db, SessionLocal, UPLOADS_DIR, TMP_DIR
from ..ingestion.tagger import meat_tag_names
from ..backup import remove_upload_file
from ..time_utils import available_time_buckets
from .. import review
from .. import i18n
from .. import picker
from .. import search
from .. import seasons
from .. import have as have_mod
from .. import duplicates
from .. import similar
from .. import originals
from ..ml import service as learning
from ..file_validation import safe_join
from ..tag_cleanup import drop_unused_tags
from .common import recipe_export_response, _add_lines, _apply_tags, _copy_upload, _demote_to_tmp, _ingredient_fields, _iso_utc, _logged_minutes, _promote_temp_file, _remove_photo, _utc_now
from fastapi import APIRouter
from ..logging_setup import get_logger
from ..db_helpers import ingredient_lines

log = get_logger("app")
router = APIRouter()


# ---------------------------------------------------------------------------
# Recipe CRUD
# ---------------------------------------------------------------------------

@router.post("/api/recipes", response_model=schemas.RecipeOut)
def create_recipe(payload: schemas.RecipeCreate, db: Session = Depends(get_db)):
    return insert_recipe(payload, db)


def insert_recipe(payload: schemas.RecipeCreate, db: Session, before_commit=None):
    """create_recipe's work. before_commit(recipe), if given, sets more on
    the recipe inside the same transaction: an import's notes, review flag
    and date are saved with the recipe or not at all (GPT review of 0233:
    a second commit could fail after the first had saved the recipe, which
    the import then reported as failed)."""
    # Promoting the file (a filesystem move) can't be rolled back by the DB
    # transaction below it -- if anything after this fails, the except
    # block demotes it back to TMP_DIR so it doesn't become a permanent
    # orphan with no recipe referencing it.
    promoted_image = _promote_temp_file(payload.image_path)
    kept_files: list[str] = []
    try:
        recipe = models.Recipe(
            title=payload.title,
            source_type=payload.source_type,
            source_url=payload.source_url,
            servings=payload.servings,
            prep_time=payload.prep_time,
            cook_time=payload.cook_time,
            total_time=payload.total_time,
            image_path=promoted_image,
            raw_text=payload.raw_text,
            ocr_confidence=payload.ocr_confidence,
            favorite=payload.favorite,
            tastiness_rating=payload.tastiness_rating,
            cook_time_rating=payload.cook_time_rating,
            difficulty_rating=payload.difficulty_rating,
            language=payload.language,
            actual_cook_time_minutes=_logged_minutes(payload.actual_cook_time),
        )
        db.add(recipe)
        db.flush()
        _add_lines(db, recipe, [_ingredient_fields(i) for i in payload.ingredients], payload.steps)
        _apply_tags(db, recipe, payload.tags)
        kept_files = originals.promote(db, recipe, payload.originals)
        if before_commit is not None:
            before_commit(recipe)
        db.commit()
    except Exception:
        log.debug("create_recipe: caught error, continuing", exc_info=True)
        db.rollback()
        _demote_to_tmp(promoted_image)
        originals.undo(kept_files)
        raise

    db.refresh(recipe)
    return recipe


MAX_TAG_FILTERS = 50


@router.get("/api/recipes", response_model=list[schemas.RecipeSummaryOut])
def list_recipes(
    response: Response,
    q: str | None = Query(default=None, max_length=500),
    tags: list[str] | None = Query(default=None),        # repeated ?tags=A&tags=B, AND logic
    max_minutes: Optional[schemas.DbInt] = None,   # actual_cook_time_minutes <= max_minutes
    # Pace rating: repeated ?pace=quick&pace=moderate, OR logic (a recipe has
    # one pace, so AND across values could never match).
    pace: list[Literal["quick", "moderate", "long"]] | None = Query(default=None),
    favorite: bool | None = None,
    # Every filter can also leave recipes out (owner, 2026-11-18): not_tags
    # (none of these), not_pace, minutes_out (leave out those within
    # max_minutes), to_review=false (leave out those to review).
    not_tags: list[str] | None = Query(default=None),
    not_pace: list[Literal["quick", "moderate", "long"]] | None = Query(default=None),
    minutes_out: bool = False,
    to_review: bool | None = None,
    # In season (seasons.py, Quebec): true keeps recipes with produce in
    # high season in `month` (the device's month, 1-12; the server's when
    # left out), false leaves them out.
    in_season: bool | None = None,
    month: int | None = Query(default=None, ge=1, le=12),
    sort: Literal["created", "title", "rating", "cook_time", "difficulty", "relevance"] = "created",
    direction: Literal["asc", "desc"] = "desc",
    # What can I make with… (0278): repeated ?have=chicken&have=rice. Only
    # recipes using at least one, most used first, then the largest share
    # of the recipe they cover, then the order asked for.
    have: list[str] | None = Query(default=None),
    db: Session = Depends(get_db),
):
    if have is not None and (len(have) > have_mod.MAX_HAVE or any(len(h) > have_mod.HAVE_CHARS for h in have)):
        raise HTTPException(status_code=422, detail=f"At most {have_mod.MAX_HAVE} ingredients of "
                                                    f"{have_mod.HAVE_CHARS} characters can be chosen.")
    matched_via: dict[int, set[str]] = {}
    found = None

    if q and q.strip():
        # search.py: words to find (typos corrected when nothing matches),
        # "-word" to leave out, best-match ranks and excerpts. Every word
        # reaches FTS5 quoted; column sets are fixed literals there.
        found = search.run(db, q)
        query = db.query(models.Recipe)
        if found["matched"] is not None:
            matched_via = found["matched"]
            if not matched_via:
                if found["corrected"]:
                    response.headers["X-Search-Corrected"] = json.dumps(found["corrected"])
                return []
            query = query.filter(models.Recipe.id.in_(matched_via.keys()))
        if found["excluded"]:
            query = query.filter(models.Recipe.id.notin_(found["excluded"]))
        if found["corrected"]:
            # ASCII JSON, so it fits a header; the page shows "Showing results for".
            response.headers["X-Search-Corrected"] = json.dumps(found["corrected"])
    else:
        query = db.query(models.Recipe)

    if favorite:
        query = query.filter(models.Recipe.favorite.is_(True))

    if to_review:
        query = query.filter(models.Recipe.needs_review.is_(True))
    elif to_review is False:
        query = query.filter(models.Recipe.needs_review.isnot(True))

    if pace:
        query = query.filter(models.Recipe.cook_time_rating.in_(pace))
    if not_pace:
        # A recipe without a pace isn't one of them: it stays.
        query = query.filter(or_(models.Recipe.cook_time_rating.is_(None),
                                 models.Recipe.cook_time_rating.notin_(not_pace)))

    if max_minutes is not None:
        within = and_(models.Recipe.actual_cook_time_minutes.isnot(None),
                      models.Recipe.actual_cook_time_minutes <= max_minutes)
        # Left out: those within it; a recipe without a logged time stays.
        query = query.filter(not_(within) if minutes_out else within)

    # Stacked tag filters: AND logic -- a recipe must carry every selected tag.
    # At most MAX_TAG_FILTERS (as tags on a recipe): about 1,000 gave a 500
    # (SQLite's expression depth) and a 240 KB log entry each (review of 0158).
    if len(tags or []) + len(not_tags or []) > MAX_TAG_FILTERS:
        raise HTTPException(status_code=422, detail=f"At most {MAX_TAG_FILTERS} tags can be selected at once.")
    for tag_name in not_tags or []:
        query = query.filter(
            models.Recipe.id.notin_(
                db.query(models.Recipe.id).join(models.Recipe.tags).filter(models.Tag.name == tag_name)
            )
        )
    if tags:
        for tag_name in tags:
            query = query.filter(
                models.Recipe.id.in_(
                    db.query(models.Recipe.id)
                    .join(models.Recipe.tags)
                    .filter(models.Tag.name == tag_name)
                )
            )

    # selectinload: the summaries below read each recipe's tags, which
    # otherwise costs one extra query per recipe in the list.
    # "relevance" is best match first, while searching for words; without
    # any it's the default order.
    by_rank = sort == "relevance" and found is not None and found["matched"] is not None
    results = query.options(selectinload(models.Recipe.tags)).order_by(
        *_sort_clauses("created" if sort == "relevance" else sort, "desc" if sort == "relevance" else direction)).all()
    if by_rank:
        results.sort(key=lambda r: found["rank"].get(r.id, 0.0))     # stable: ties keep newest first
    # Filtered here, after the query and its order, since it reads every
    # ingredient line; the list has no pages. If it ever gets them, this
    # has to move into the query (review of 0216).
    chosen = have_mod.clean_have(have or [])
    if not chosen and any((h or "").strip() for h in have or []):
        # Chosen, but nothing in it to match ("&", "%"): no recipe uses it,
        # rather than every recipe without a word on why (review-0278 #6).
        return []
    lines: dict[int, list[str]] = {}
    if (in_season is not None or chosen) and results:
        lines = ingredient_lines(db, [r.id for r in results])
    if in_season is not None and results:
        when = month or datetime.now().month
        results = [r for r in results if seasons.in_season(lines.get(r.id, ()), when) == in_season]
    scores: dict[int, have_mod.Result] = {}
    if chosen:
        staples = have_mod.active_staples(db)
        for r in results:
            scored = have_mod.score(lines.get(r.id, []), chosen, staples)
            if scored.uses:
                scores[r.id] = scored
        # Stable: recipes using as many and covering as much keep the order
        # asked for.
        results = sorted((r for r in results if r.id in scores),
                         key=lambda r: (-len(scores[r.id].uses), -scores[r.id].share))

    summaries = []
    for r in results:
        summary = schemas.RecipeSummaryOut.model_validate(r)
        summary.has_notes = bool((r.notes or "").strip())
        if r.id in matched_via:
            summary.matched_via = sorted(matched_via[r.id])
        if found and r.id in found["snippets"]:
            summary.match_snippet = found["snippets"][r.id][:300]
        if r.id in scores:
            s = scores[r.id]
            summary.have = {"uses": s.uses, "of": s.of, "others": s.others, "share": round(s.share, 4)}
        summaries.append(summary)
    return summaries



def _sort_clauses(sort: str, direction: str):
    """ORDER BY terms for the recipe list.

    Two things worth knowing about this:

    Unrated / untimed recipes always sort LAST, in both directions. Most
    recipes have no rating and no logged cook time, so a plain ascending
    sort by rating opens with a wall of blanks -- correct, and useless. The
    null-flag term below is deliberately not reversed with the direction,
    which means ascending and descending are not strict mirrors of each
    other. That is the intended trade.

    `NULLS LAST` is avoided in favour of an `x IS NULL` flag column: the
    former needs SQLite 3.30+, and this app ships wherever the host's
    Python happens to link its SQLite from.
    """
    is_desc = direction == "desc"
    order = desc if is_desc else asc

    if sort == "title":
        # Case-insensitive, or "apple" sorts after "Zucchini".
        primary = order(func.lower(models.Recipe.title))
        return (primary, models.Recipe.id.asc())

    if sort == "rating":
        col = models.Recipe.tastiness_rating
    elif sort == "cook_time":
        col = models.Recipe.actual_cook_time_minutes
    elif sort == "difficulty":
        # Stored as text, so it needs an explicit ordinal -- alphabetically
        # "hard" < "medium", which is not the order anyone means.
        col = case(
            (models.Recipe.difficulty_rating == "easy", 1),
            (models.Recipe.difficulty_rating == "medium", 2),
            (models.Recipe.difficulty_rating == "hard", 3),
            else_=None,
        )
    else:  # "created"
        # created_at is never null, so no null-flag term is needed.
        return (order(models.Recipe.created_at), models.Recipe.id.asc())

    # (col IS NULL) sorts 0 before 1, i.e. real values first, always.
    return (asc(col.is_(None)), order(col), models.Recipe.id.asc())


@router.get("/api/recipes/duplicates")
def recipe_duplicates(title: str | None = Query(default=None, max_length=500),
                      url: str | None = Query(default=None, max_length=4000),
                      exclude: Optional[schemas.DbInt] = None,
                      db: Session = Depends(get_db)):
    """Saved recipes with the same link or title (duplicates.py), for the
    warning on the review screen and Add manually. Declared before
    /api/recipes/{recipe_id}, which would otherwise take "duplicates"."""
    return duplicates.find(db, title=title, url=url, exclude_id=exclude)


@router.get("/api/time-buckets")
def get_time_buckets(db: Session = Depends(get_db)):
    """Available '<= X' time-filter options, generated only from data on
    hand (see time_utils.available_time_buckets)."""
    rows = db.query(models.Recipe.actual_cook_time_minutes).filter(
        models.Recipe.actual_cook_time_minutes.isnot(None)
    ).all()
    logged = [r[0] for r in rows]
    return available_time_buckets(logged)


@router.get("/api/library-check")
def library_check(db: Session = Depends(get_db)):
    """Settings -> Library check (0111): recipes missing something, and
    sets that look like the same recipe (duplicates.groups). Read only."""
    ing = dict(db.query(models.Ingredient.recipe_id, func.count()).group_by(models.Ingredient.recipe_id).all())
    steps = dict(db.query(models.Step.recipe_id, func.count()).group_by(models.Step.recipe_id).all())
    tagged = {rid for (rid,) in db.query(models.recipe_tags.c.recipe_id).distinct()}
    checks = {k: [] for k in ("no_ingredients", "no_steps", "no_tags", "no_photo", "photo_missing", "to_review")}
    rows = db.query(models.Recipe.id, models.Recipe.title, models.Recipe.image_path, models.Recipe.needs_review).all()
    for rid, title, image, to_review in sorted(rows, key=lambda r: (r[1] or "").casefold()):
        item = {"id": rid, "title": title}
        if not ing.get(rid):
            checks["no_ingredients"].append(item)
        if not steps.get(rid):
            checks["no_steps"].append(item)
        if rid not in tagged:
            checks["no_tags"].append(item)
        if not image:
            checks["no_photo"].append(item)
        else:
            path = safe_join(UPLOADS_DIR, image)
            if not path or not os.path.isfile(path):
                checks["photo_missing"].append(item)
        if to_review:
            checks["to_review"].append(item)
    return {"total": len(rows), "checks": checks, "duplicates": duplicates.groups(db)}


@router.get("/api/review-queue")
def review_queue(db: Session = Depends(get_db)):
    """How many recipes are still to review (the sidebar's "To review")."""
    return {"count": db.query(models.Recipe).filter(models.Recipe.needs_review.is_(True)).count()}


@router.get("/api/recipes/{recipe_id}/review-hints")
def recipe_review_hints(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    """What to check in a recipe saved without review (review.py)."""
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    uncertain = learning.uncertain_lines(recipe.raw_text) if recipe.raw_text else None
    return review.hints(recipe, uncertain)


@router.get("/api/recipe-files/{file_id}")
def recipe_file(file_id: schemas.DbId, db: Session = Depends(get_db)):
    """A kept original (originals.py). Only through here: /uploads serves
    photos only. A photo is shown in the browser; a PDF, Word or text file
    is downloaded under its name as imported (a phone opens it in its own
    viewer). All in a sandbox (main._security_headers): browsers refuse to
    show a PDF in one, hence the download rather than a weaker policy."""
    row = db.get(models.RecipeFile, file_id)
    recipe = db.get(models.Recipe, row.recipe_id) if row else None   # Recently deleted: not found
    path = originals.path_of(row) if recipe else None
    if not path:
        raise HTTPException(status_code=404, detail="File not found")
    ext = os.path.splitext(row.filename)[1].lower()
    inline = ext in (".jpg", ".png", ".gif", ".webp")
    name = row.name or f"original{ext}"
    if not name.lower().endswith(ext):
        name += ext
    response = FileResponse(path, media_type=originals.MEDIA_TYPES[ext], filename=name,
                            content_disposition_type="inline" if inline else "attachment")
    # Asked again each time (a 304 when unchanged): an id reused for another
    # file showed the old one from the browser's cache for a day
    # (review-0329 #5). Its sandbox: main._security_headers.
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@router.get("/api/recipes/{recipe_id}/similar")
def recipe_similar(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    """More like this (similar.py): up to six recipes, best first, with
    what each shares with this one."""
    found = similar.similar(db, recipe_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return {"similar": found}


@router.post("/api/recipes/{recipe_id}/reviewed", response_model=schemas.RecipeOut)
def mark_reviewed(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    """"Looks right": off the review list, and a training example from the
    next retrain (scheduled by retrain_after_changes)."""
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    recipe.needs_review = False
    db.commit()
    db.refresh(recipe)
    return recipe


@router.post("/api/recipes/{recipe_id}/duplicate", response_model=schemas.RecipeOut)
def duplicate_recipe(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    """A copy to make a variant from: everything the recipe has (title with
    " (copy)", ingredients, steps, tags, times, servings, notes, ratings,
    source and original text), with its own copy of the photo so deleting
    one leaves the other's. Not copied: favourite and the "To review" mark.
    The page opens the copy in Edit."""
    src = db.get(models.Recipe, recipe_id)
    if not src:
        raise HTTPException(status_code=404, detail="Recipe not found")
    suffix = " (copie)" if i18n.current_lang.get() == "fr" else " (copy)"
    image = None
    if src.image_path:
        old_path = safe_join(UPLOADS_DIR, src.image_path)
        if old_path and os.path.isfile(old_path):
            image = f"copy-{uuid.uuid4().hex}{os.path.splitext(src.image_path)[1]}"
            _copy_upload(old_path, image, "duplicate_recipe")
    try:
        copy = models.Recipe(
            title=(src.title or "")[:500 - len(suffix)] + suffix,
            source_type=src.source_type, source_url=src.source_url, servings=src.servings,
            prep_time=src.prep_time, cook_time=src.cook_time, total_time=src.total_time,
            image_path=image, raw_text=src.raw_text, notes=src.notes, ocr_confidence=src.ocr_confidence,
            autotag_ignored=src.autotag_ignored, tastiness_rating=src.tastiness_rating,
            cook_time_rating=src.cook_time_rating, difficulty_rating=src.difficulty_rating,
            language=src.language, actual_cook_time_minutes=src.actual_cook_time_minutes,
        )
        db.add(copy)
        db.flush()
        for ing in src.ingredients:
            db.add(models.Ingredient(recipe_id=copy.id, position=ing.position, raw_line=ing.raw_line,
                                     quantity=ing.quantity, unit=ing.unit, name=ing.name))
        for step in src.steps:
            db.add(models.Step(recipe_id=copy.id, position=step.position, text=step.text))
        _apply_tags(db, copy, [schemas.TagIn(name=t.name, category=t.category, subgroup=t.subgroup) for t in src.tags])
        # The originals are shared, not copied: a file goes with the last
        # recipe naming it (originals.remove_unused).
        for f in src.originals:
            copy.originals.append(models.RecipeFile(position=f.position, filename=f.filename, kind=f.kind,
                                                    name=f.name, size=f.size))
        db.commit()
    except Exception:
        log.warning("duplicate_recipe: copy of %s not saved", recipe_id, exc_info=True)
        db.rollback()
        if image:
            remove_upload_file(os.path.join(UPLOADS_DIR, image))
        raise
    db.refresh(copy)
    log.info("Recipe %s duplicated as %s", recipe_id, copy.id)
    return copy


NOTES_MAX = 50_000   # schemas.NotesUpdate


@router.post("/api/recipes/merge", response_model=schemas.RecipeOut)
def merge_recipes(payload: schemas.MergeRequest, db: Session = Depends(get_db)):
    """Two recipes into one (0110). The "keep" recipe is updated in place
    with the part chosen from each; the other goes to Recently deleted, so
    it can be put back. Tags: both sets. Notes or tags that together go
    over a recipe's limits refuse the merge rather than being cut. A photo taken from the other recipe is copied, since
    the other keeps its own while it waits. The result counts as checked
    (not "To review")."""
    if payload.keep_id == payload.other_id:
        raise HTTPException(status_code=400, detail="Pick two different recipes.")
    keep, other = db.get(models.Recipe, payload.keep_id), db.get(models.Recipe, payload.other_id)
    if keep is None or other is None:
        raise HTTPException(status_code=404, detail="Recipe not found")
    take = payload.take
    pick = lambda part: other if getattr(take, part) == "other" else keep    # noqa: E731

    notes = {"keep": keep.notes, "other": other.notes,
             "both": "\n\n".join(n.strip() for n in (keep.notes, other.notes) if n and n.strip())}[take.notes]
    # Nothing is cut off without saying so (GPT review of 0119): the merge
    # is refused and the page shows why.
    if notes and len(notes) > NOTES_MAX:
        raise HTTPException(status_code=400, detail=f"The two recipes' notes together are longer than "
                            f"{NOTES_MAX:,} characters. Keep one recipe's notes, or shorten them first.")
    tag_count = len(keep.tags) + len([t for t in other.tags if t not in keep.tags])
    if tag_count > MAX_TAGS_PER_RECIPE:
        raise HTTPException(status_code=400, detail=f"Together these recipes have {tag_count} tags; a recipe "
                            f"can have at most {MAX_TAGS_PER_RECIPE}. Remove some tags first.")

    # The photo is copied only once the merge can go ahead: a refusal above
    # left the copy behind with nothing pointing at it (GPT review of 0123).
    new_image, dropped_image = keep.image_path, None
    if take.photo == "other" and other.image_path:
        src = safe_join(UPLOADS_DIR, other.image_path)
        if src and os.path.isfile(src):
            new_image = f"merge-{uuid.uuid4().hex}{os.path.splitext(other.image_path)[1]}"
            _copy_upload(src, new_image, "merge_recipes")
    elif take.photo == "other" or take.photo == "none":
        new_image = None
    if new_image != keep.image_path:
        dropped_image = keep.image_path
    try:
        keep.title = pick("title").title
        keep.image_path = new_image
        if take.content == "other":
            db.query(models.Ingredient).filter_by(recipe_id=keep.id).delete()
            db.query(models.Step).filter_by(recipe_id=keep.id).delete()
            for ing in other.ingredients:
                db.add(models.Ingredient(recipe_id=keep.id, position=ing.position, raw_line=ing.raw_line,
                                         quantity=ing.quantity, unit=ing.unit, name=ing.name))
            for step in other.steps:
                db.add(models.Step(recipe_id=keep.id, position=step.position, text=step.text))
            keep.raw_text, keep.source_type, keep.ocr_confidence = other.raw_text, other.source_type, other.ocr_confidence
            # A language set by hand describes the text it came with.
            keep.language = other.language
        d = pick("details")
        keep.servings, keep.prep_time, keep.cook_time, keep.total_time = d.servings, d.prep_time, d.cook_time, d.total_time
        # A text read from a web page keeps a link to it: taking the text of a
        # link import and the link of a recipe without one left it marked
        # "Link" with none (open since the review of 0138; the owner's call,
        # 0193). The link of the recipe the text came from is used then; read
        # before keep's own link is replaced. keep.source_type has already
        # followed the content pick above.
        content_link = pick("content").source_url
        keep.source_url = pick("source").source_url
        if keep.source_type in ("url", "feed") and not keep.source_url:
            keep.source_url = content_link
        r = pick("ratings")
        (keep.favorite, keep.tastiness_rating, keep.cook_time_rating, keep.difficulty_rating,
         keep.actual_cook_time_minutes) = (r.favorite, r.tastiness_rating, r.cook_time_rating,
                                           r.difficulty_rating, r.actual_cook_time_minutes)
        keep.notes = notes or None
        keep.tags = list(keep.tags) + [t for t in other.tags if t not in keep.tags]
        keep.tags_text = " ".join(t.name for t in keep.tags)
        keep.needs_review = False
        # Both recipes' originals: the other's are shared, as it keeps them
        # in Recently deleted (originals.py).
        have_files = {f.filename for f in keep.originals}
        for f in other.originals:
            if f.filename not in have_files:
                keep.originals.append(models.RecipeFile(position=len(keep.originals), filename=f.filename,
                                                        kind=f.kind, name=f.name, size=f.size))
        other.deleted_at = _utc_now()
        db.commit()
        picker.forget_language(keep.id)
    except Exception:
        log.warning("merge_recipes: %s + %s not saved", keep.id, other.id, exc_info=True)
        db.rollback()
        if new_image and new_image != keep.image_path and new_image.startswith("merge-"):
            remove_upload_file(os.path.join(UPLOADS_DIR, new_image))
        raise
    _remove_photo(db, dropped_image, "merge_recipes")
    db.refresh(keep)
    log.info("Recipes merged: %s kept, %s to Recently deleted", keep.id, other.id)
    return keep


@router.get("/api/recipes/{recipe_id}", response_model=schemas.RecipeOut)
def get_recipe(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@router.delete("/api/recipes/{recipe_id}")
def delete_recipe(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    """To Recently deleted: hidden everywhere, restorable for
    RECENTLY_DELETED_DAYS, then deleted for good (with its files) by the
    sweep, or sooner from Recently deleted."""
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    recipe.deleted_at = _utc_now()
    db.commit()
    return {"ok": True, "days": RECENTLY_DELETED_DAYS}


@router.post("/api/recipes/batch-delete")
def batch_delete_recipes(payload: schemas.BatchDeleteRequest, db: Session = Depends(get_db)):
    """To Recently deleted, like a single delete. Per-item commit, so a
    failure mid-batch leaves the ones before it done and reported."""
    deleted, missing, failed = [], [], []
    for recipe_id in payload.ids:
        recipe = db.get(models.Recipe, recipe_id)
        if not recipe:
            missing.append(recipe_id)
            continue
        try:
            recipe.deleted_at = _utc_now()
            db.commit()
        except Exception as e:
            log.warning("batch_delete_recipes: caught error, continuing", exc_info=True)
            db.rollback()
            failed.append({"id": recipe_id, "error": str(e)})
            continue
        deleted.append(recipe_id)
    return {"deleted": deleted, "missing": missing, "failed": failed, "days": RECENTLY_DELETED_DAYS}


# ---------------------------------------------------------------------------
# Recently deleted (0109). A deleted recipe keeps its row and files, with
# deleted_at set, and is hidden from every query (models._hide_recently_
# deleted). It can be put back for RECENTLY_DELETED_DAYS; after that the
# sweep (start-up and every 6 hours) deletes it for good, files included.
# ---------------------------------------------------------------------------
RECENTLY_DELETED_DAYS = 30


def _binned(db: Session):
    return (db.query(models.Recipe).execution_options(include_deleted=True)
            .filter(models.Recipe.deleted_at.isnot(None)))


# Recipes deleted for good per commit: other writes get the lock between
# chunks instead of waiting for the whole batch (Claude review of 0138).
DELETE_CHUNK = 100


def _delete_for_good(db: Session, recipes: list) -> int:
    """Rows first, files once the commit has landed (a file deleted before
    a failed commit would leave a row pointing at nothing), a chunk at a
    time."""
    done = 0
    for start in range(0, len(recipes), DELETE_CHUNK):
        chunk = recipes[start:start + DELETE_CHUNK]
        photos = [r.image_path for r in chunk]
        files = [f.filename for r in chunk for f in r.originals]
        tags = [t for r in chunk for t in r.tags]
        for r in chunk:
            db.delete(r)
        drop_unused_tags(db, tags)           # typed tags only these recipes had (tag_cleanup)
        db.commit()
        for photo in photos:
            _remove_photo(db, photo, "delete_for_good")
        originals.remove_unused(db, files, "delete_for_good")
        done += len(chunk)
    return done


def purge_recently_deleted() -> int:
    """The sweep's part: recipes deleted more than RECENTLY_DELETED_DAYS ago."""
    db = SessionLocal()
    try:
        cutoff = _utc_now() - timedelta(days=RECENTLY_DELETED_DAYS)
        gone = _delete_for_good(db, _binned(db).filter(models.Recipe.deleted_at < cutoff).all())
    finally:
        db.close()
    if gone:
        log.info("Recently deleted: %d recipe(s) older than %d days deleted for good", gone, RECENTLY_DELETED_DAYS)
    return gone


@router.get("/api/recently-deleted")
def recently_deleted(db: Session = Depends(get_db)):
    now = _utc_now()
    out = []
    for r in _binned(db).order_by(models.Recipe.deleted_at.desc(), models.Recipe.id.desc()).all():
        left = r.deleted_at + timedelta(days=RECENTLY_DELETED_DAYS) - now
        out.append({"id": r.id, "title": r.title, "image_path": r.image_path,
                    "deleted_at": _iso_utc(r.deleted_at),
                    "days_left": max(0, left.days + (1 if left.seconds or left.microseconds else 0))})
    return {"days": RECENTLY_DELETED_DAYS, "recipes": out}


@router.post("/api/recently-deleted/{recipe_id}/restore")
def restore_deleted_recipe(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    recipe = _binned(db).filter(models.Recipe.id == recipe_id).first()
    if recipe is None:
        raise HTTPException(status_code=404, detail="Not in Recently deleted")
    recipe.deleted_at = None
    # A tag deleted meanwhile left its name in the search column.
    recipe.tags_text = " ".join(t.name for t in recipe.tags)
    db.commit()
    return {"ok": True, "id": recipe.id, "title": recipe.title}


@router.delete("/api/recently-deleted/{recipe_id}")
def delete_recipe_for_good(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    recipe = _binned(db).filter(models.Recipe.id == recipe_id).first()
    if recipe is None:
        raise HTTPException(status_code=404, detail="Not in Recently deleted")
    _delete_for_good(db, [recipe])
    return {"ok": True}


@router.delete("/api/recently-deleted")
def empty_recently_deleted(db: Session = Depends(get_db)):
    return {"deleted": _delete_for_good(db, _binned(db).all())}


# A recipe holds at most this many tags (RecipeCreate.tags).
MAX_TAGS_PER_RECIPE = 50


@router.post("/api/recipes/batch-tags")
def batch_tag_recipes(payload: schemas.BatchTagRequest, db: Session = Depends(get_db)):
    """Select mode -> Tags: add one existing tag to, or remove it from,
    every selected recipe, in one commit. Reports which recipes changed,
    which already had it (or didn't), which have no room for another tag
    and which no longer exist. The retrain middleware picks this path up."""
    tag = db.get(models.Tag, payload.tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    changed, unchanged, full, missing, meat = [], [], [], [], []
    meat_names = meat_tag_names()
    adding_veg = payload.action == "add" and tag.name == "Vegetarian" and tag.category == "main_ingredient"
    adding_meat = payload.action == "add" and (tag.rules_out_vegetarian or (tag.category == "main_ingredient"
                                                                            and tag.name in meat_names))
    veg_dropped = 0
    for recipe_id in dict.fromkeys(payload.ids):
        recipe = db.get(models.Recipe, recipe_id)
        if recipe is None:
            missing.append(recipe_id)
            continue
        has = any(t.id == tag.id for t in recipe.tags)
        if adding_veg and not has and any(t.rules_out_vegetarian or (t.category == "main_ingredient"
                                                                      and t.name in meat_names) for t in recipe.tags):
            # Not kept beside a meat or fish tag (models._vegetarian_rule):
            # said so, not reported as added (review-0280 #4).
            meat.append(recipe_id)
            continue
        if payload.action == "add" and not has:
            if len(recipe.tags) >= MAX_TAGS_PER_RECIPE:
                full.append(recipe_id)
                continue
            recipe.tags.append(tag)
            if adding_meat and any(t.name == "Vegetarian" and t.category == "main_ingredient" for t in recipe.tags):
                veg_dropped += 1             # taken off by models._vegetarian_rule
        elif payload.action == "remove" and has:
            recipe.tags = [t for t in recipe.tags if t.id != tag.id]
        else:
            unchanged.append(recipe_id)
            continue
        recipe.tags_text = " ".join(t.name for t in recipe.tags)   # search column, see _apply_tags
        changed.append(recipe_id)
    if payload.action == "remove" and changed:
        drop_unused_tags(db, [tag])          # a typed tag taken off its last recipes (tag_cleanup)
    db.commit()
    log.info("Batch tags: %s %r on %d recipe(s)", payload.action, tag.name, len(changed))
    return {"changed": changed, "unchanged": unchanged, "full": full, "missing": missing, "meat": meat,
            "vegetarian_removed": veg_dropped}


@router.put("/api/recipes/{recipe_id}", response_model=schemas.RecipeOut)
def update_recipe(recipe_id: schemas.DbId, payload: schemas.RecipeCreate, db: Session = Depends(get_db)):
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    new_image = _promote_temp_file(payload.image_path, current=recipe.image_path)
    old_image = recipe.image_path
    try:
        recipe.title = payload.title
        recipe.servings = payload.servings
        recipe.prep_time = payload.prep_time
        recipe.cook_time = payload.cook_time
        recipe.total_time = payload.total_time
        recipe.image_path = new_image
        recipe.raw_text = payload.raw_text
        recipe.favorite = payload.favorite
        recipe.tastiness_rating = payload.tastiness_rating
        recipe.cook_time_rating = payload.cook_time_rating
        recipe.difficulty_rating = payload.difficulty_rating
        # Left out of the request: unchanged (schemas.RecipeCreate).
        if "language" in payload.model_fields_set:
            recipe.language = payload.language
        recipe.actual_cook_time_minutes = _logged_minutes(payload.actual_cook_time)
        # Saved from Edit: someone has looked at it.
        recipe.needs_review = False

        db.query(models.Ingredient).filter_by(recipe_id=recipe.id).delete()
        db.query(models.Step).filter_by(recipe_id=recipe.id).delete()
        _add_lines(db, recipe, [_ingredient_fields(i) for i in payload.ingredients], payload.steps)

        _apply_tags(db, recipe, payload.tags)

        db.commit()
        picker.forget_language(recipe.id)          # its text may have changed
    except Exception:
        log.debug("update_recipe: caught error, continuing", exc_info=True)
        db.rollback()
        # New image was promoted on the assumption this commit would
        # succeed -- demote it back to TMP_DIR rather than leaving an
        # orphan, and leave the old image file untouched since the recipe
        # row wasn't actually updated.
        if old_image != new_image:
            _demote_to_tmp(new_image)
        raise

    # Only remove the superseded file once the swap has actually committed.
    if old_image != new_image:
        _remove_photo(db, old_image, "update_recipe")

    db.refresh(recipe)
    return recipe


@router.patch("/api/recipes/{recipe_id}/rating", response_model=schemas.RecipeOut)
def update_rating(recipe_id: schemas.DbId, payload: schemas.RatingUpdate, db: Session = Depends(get_db)):
    """Lightweight endpoint for the card-level quick controls (favorite
    toggle, tastiness/pace/difficulty popovers) -- avoids resending the
    full recipe payload just to change one rating."""
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    # The three ratings are cleared by sending an explicit null, so "omitted"
    # and "set to null" have to be told apart -- `is not None` collapses them
    # and makes clearing silently do nothing (200 OK, no change). Pydantic's
    # model_fields_set only contains keys the client actually sent.
    provided = payload.model_fields_set

    # favorite is a non-nullable bool: absent means "leave alone", and there
    # is no null case to honour.
    if payload.favorite is not None:
        recipe.favorite = payload.favorite
    if "tastiness_rating" in provided:
        recipe.tastiness_rating = payload.tastiness_rating
    if "cook_time_rating" in provided:
        recipe.cook_time_rating = payload.cook_time_rating
    if "difficulty_rating" in provided:
        recipe.difficulty_rating = payload.difficulty_rating
    # Like the ratings: null or "" clears, absent leaves it alone.
    if "actual_cook_time" in provided:
        recipe.actual_cook_time_minutes = _logged_minutes(payload.actual_cook_time)
    if "servings" in provided:
        recipe.servings = (payload.servings or "").strip() or None

    db.commit()
    db.refresh(recipe)
    return recipe


@router.patch("/api/recipes/{recipe_id}/notes", response_model=schemas.RecipeOut)
def update_notes(recipe_id: schemas.DbId, payload: schemas.NotesUpdate, db: Session = Depends(get_db)):
    """Lightweight endpoint for the recipe-detail notes button -- avoids
    resending the full recipe payload just to add/edit/clear notes."""
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    recipe.notes = payload.notes or None  # '' and None both clear

    db.commit()
    db.refresh(recipe)
    return recipe


@router.patch("/api/recipes/{recipe_id}/image", response_model=schemas.RecipeOut)
def update_image(recipe_id: schemas.DbId, payload: schemas.ImageUpdate, db: Session = Depends(get_db)):
    """Lightweight endpoint for manually uploading, replacing, or removing
    a recipe's showcase image without resending the full recipe payload.
    payload.image_path is either a TMP_DIR draft filename from a prior
    POST /api/upload-image call (to promote as the new image) or omitted/
    null (to remove the current image entirely)."""
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")

    old_image = recipe.image_path
    if payload.image_path:
        # The contract is "pass a filename returned by a prior
        # POST /api/upload-image". Verify it actually exists as a draft
        # rather than storing a reference to a file that was never
        # uploaded -- _promote_temp_file passes unknown names through
        # unchanged, which would leave a permanently-broken image link.
        draft_path = safe_join(TMP_DIR, payload.image_path)
        if not (draft_path and os.path.isfile(draft_path)):
            raise HTTPException(
                status_code=400,
                detail="Unknown image reference -- upload the image first.",
            )
    new_image = _promote_temp_file(payload.image_path) if payload.image_path else None

    try:
        recipe.image_path = new_image
        db.commit()
    except Exception:
        log.debug("update_image: caught error, continuing", exc_info=True)
        db.rollback()
        if new_image and new_image != old_image:
            _demote_to_tmp(new_image)
        raise

    # Only remove the superseded file once the swap has actually committed.
    if old_image != new_image:
        _remove_photo(db, old_image, "update_image")

    db.refresh(recipe)
    return recipe




def _recipe_or_404(db: Session, recipe_id: int):
    recipe = db.get(models.Recipe, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@router.get("/api/recipes/{recipe_id}/export.pdf")
def export_pdf(recipe_id: schemas.DbId, include_notes: bool = False, db: Session = Depends(get_db)):
    return recipe_export_response(_recipe_or_404(db, recipe_id), "pdf", include_notes)


@router.get("/api/recipes/{recipe_id}/export.html")
def export_html(recipe_id: schemas.DbId, include_notes: bool = False, db: Session = Depends(get_db)):
    return recipe_export_response(_recipe_or_404(db, recipe_id), "html", include_notes)


@router.get("/api/recipes/{recipe_id}/export.json")
def export_json(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    """One recipe as a schema.org Recipe .json (Share -> Download JSON)."""
    return recipe_export_response(_recipe_or_404(db, recipe_id), "json")
