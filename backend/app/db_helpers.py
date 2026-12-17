"""Small database helpers used across the app (review-0316 #2 and #4): the
same few lines had been written in several modules."""
import json

from sqlalchemy.orm import Session

from . import models

# SQLite's limit on bound parameters in one statement is 999 in older
# builds; ids are sent 500 at a time.
IN_CHUNK = 500


def chunks(ids: list, size: int = IN_CHUNK):
    for start in range(0, len(ids), size):
        yield ids[start:start + size]


def ingredient_lines(db: Session, ids: list[int]) -> dict[int, list[str]]:
    """Each recipe's ingredient lines as written, in order, by recipe id; a
    recipe without any isn't a key. The recipe list (In season, What can I
    make with…) and What to eat? (In season)."""
    lines: dict[int, list[str]] = {}
    for part in chunks(ids):
        for rid, line in (db.query(models.Ingredient.recipe_id, models.Ingredient.raw_line)
                          .filter(models.Ingredient.recipe_id.in_(part))
                          .order_by(models.Ingredient.recipe_id, models.Ingredient.position, models.Ingredient.id)):
            lines.setdefault(rid, []).append(line)
    return lines


def singleton(db: Session, model, create: bool = True, commit: bool = False, **defaults):
    """The one row (id=1) of a settings table: email, HTTPS, What to eat?,
    automatic backups, staples, feed rules. Made with defaults when missing
    (flushed, so a second call in the same session finds it). Committed
    and read back, server defaults included, only with commit True (and
    only when it made the row). With create False, None when missing."""
    row = db.get(model, 1)
    if row is None and create:
        row = model(id=1, **defaults)
        db.add(row)
        db.flush()
        if commit:
            db.commit()
            db.refresh(row)
    return row


def json_list(text: str | None, kind: type = str) -> list:
    """A JSON list column read leniently: anything that isn't a JSON list is
    an empty list, and items that aren't of kind are dropped (a damaged
    database or an old backup can hold anything)."""
    try:
        value = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return [x for x in value if isinstance(x, kind)] if isinstance(value, list) else []
