"""Tags typed on a recipe go when no recipe has them (owner, 2026-11-28;
review-0248 #4). A typo, or a tag tried once, used to stay in the side
menu and the filter panel for good: nothing in the app could remove it.

Kept whatever happens:
- built-in tags (init_db.SEED_TAGS);
- tags added in Settings (user_defined), which Settings can delete;
- tags given keywords or the vegetarian rule in Settings, which hold
  something the owner set.

A recipe in Recently deleted still has its tags: they stay while it can be
put back.
"""
from sqlalchemy.orm import Session

from . import models
from .init_db import SEED_TAGS
from .ml import service as learning

BUILT_IN = {(name, category) for name, category, _ in SEED_TAGS}


def _kept(tag: models.Tag) -> bool:
    return bool(tag.user_defined or (tag.name, tag.category) in BUILT_IN
                or (tag.keywords or "").strip() or tag.rules_out_vegetarian)


def drop_unused_tags(db: Session, tags) -> int:
    """Deletes those of tags (just taken off a recipe, or the recipe
    deleted) that no recipe has any more and that aren't kept. In the
    caller's transaction; returns how many went."""
    candidates = [t for t in {t.id: t for t in tags if t is not None}.values() if not _kept(t)]
    if not candidates:
        return 0
    db.flush()   # the caller's pending changes too, so the count sees them
    gone = [t for t in candidates
            if db.query(models.recipe_tags.c.recipe_id).filter(models.recipe_tags.c.tag_id == t.id).first() is None]
    if gone:
        # As the Settings delete does: out of the learned tagger's known
        # tags first, so it can't suggest (and an import recreate) a tag
        # that's going (GPT review of 0252). If the caller's transaction is
        # rolled back, the tag stays and is only missing from the learned
        # suggestions until the next retrain or restart.
        learning.drop_known_tags([(t.name, t.category) for t in gone])
    for tag in gone:
        db.delete(tag)
    return len(gone)


def drop_all_unused_tags(db: Session) -> int:
    """Start-up: the unused typed tags left from before this rule."""
    used = db.query(models.recipe_tags.c.tag_id)
    return drop_unused_tags(db, db.query(models.Tag).filter(models.Tag.id.notin_(used)).all())
