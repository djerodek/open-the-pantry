"""What can I make with…: the ingredient-name suggestions and the staples
(moved from routes/recipes.py; review-0316 addendum B)."""
import json
from fastapi import Depends, HTTPException, Query
from sqlalchemy.orm import Session
from .. import models, schemas
from ..database import get_db
from .. import have as have_mod
from .. import similar
from fastapi import APIRouter
from ..logging_setup import get_logger

log = get_logger("app")
router = APIRouter()


# ---------------------------------------------------------------------------
# What can I make with… (0278): suggestions and staples
# ---------------------------------------------------------------------------
@router.get("/api/ingredient-names")
def ingredient_names(prefix: str = Query(..., min_length=1, max_length=have_mod.HAVE_CHARS),
                     db: Session = Depends(get_db)):
    """The library's ingredient names that start with what's typed, most
    used first (at most 8), for the panel's suggestions."""
    return {"names": have_mod.suggestions(db, prefix)}


def _staples_out(row: models.Staples) -> dict:
    return {"items": have_mod.staple_list(row), "off": have_mod.staples_off(row), "enabled": bool(row.enabled),
            "default": have_mod.DEFAULT_STAPLES,
            "max": have_mod.MAX_STAPLES, "chars": have_mod.STAPLE_CHARS}


@router.get("/api/staples")
def get_staples(db: Session = Depends(get_db)):
    return _staples_out(have_mod.staples_row(db))


@router.put("/api/staples")
def save_staples(payload: schemas.StaplesUpdate, db: Session = Depends(get_db)):
    """The list (or back to the built-in one with reset) and whether
    staples count as on hand."""
    row = have_mod.staples_row(db)
    if payload.reset:
        row.items = json.dumps(have_mod.DEFAULT_STAPLES, ensure_ascii=False)
        row.off = "[]"
    elif payload.items is not None:
        try:
            items = have_mod.clean_staples(payload.items)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        row.items = json.dumps(items, ensure_ascii=False)
        # Switched off (0310): with the list, the body's "off"; a body
        # without it keeps those still in the list off.
        off = payload.off if payload.off is not None else have_mod.staples_off(row)
        row.off = json.dumps(have_mod.clean_staples_off(off, items), ensure_ascii=False)
    if payload.enabled is not None:
        row.enabled = payload.enabled
    db.commit()
    similar.forget()            # More like this leaves staples out (review-0329 nit)
    return _staples_out(row)
