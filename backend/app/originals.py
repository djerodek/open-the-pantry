"""The files a recipe was read from (owner, 2026-12-17): every photo of a
photo import, a PDF, Word or text file from the Document button, and an
email's PDF, document or photo attachment. Kept in uploads/ beside the
photos, so full backups and restores carry them, named "orig-<hex>.<ext>".

- An import keeps them in tmp/ as drafts (stash) and lists them in its
  answer as "originals"; saving the draft names them back and they move to
  uploads/ (promote). A draft never saved goes with the tmp sweep.
  Batch and email imports save at once, the same way.
- Photos are the upload as the app stored it (re-encoded, metadata gone);
  documents are the bytes as sent, after the same checks as any upload.
- Served only by GET /api/recipe-files/{id}, sandboxed: /uploads and
  /tmp-preview serve photos only (main.py). A photo is shown; a PDF, Word
  or text file is downloaded.
- A file goes when the last recipe naming it is deleted for good (two
  can: Duplicate); Merge moves the other recipe's to the one kept.
"""
from __future__ import annotations

import os
import re
import shutil
import uuid

from sqlalchemy.orm import Session

from .file_validation import is_safe_stored_filename, safe_join
from .logging_setup import get_logger

log = get_logger("originals")

PREFIX = "orig"
KINDS = {".jpg": "image", ".png": "image", ".gif": "image", ".webp": "image",
         ".pdf": "pdf", ".docx": "docx", ".txt": "text"}
MEDIA_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
               ".pdf": "application/pdf",
               ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               ".txt": "text/plain; charset=utf-8"}
NAME_CHARS = 200


def _tmp() -> str:
    # The database module (and models, which loads it) reads the data
    # folder when imported, so both are imported when called:
    # email_processing imports this module, and tests import that before
    # their data folder is set.
    from .database import TMP_DIR
    return TMP_DIR


def _uploads() -> str:
    from .database import UPLOADS_DIR
    return UPLOADS_DIR


def kind_of(filename: str) -> str | None:
    return KINDS.get(os.path.splitext(filename)[1].lower())


def clean_name(name: str | None) -> str | None:
    """A file's name as sent, for showing and as the download's name: no
    folders, no control characters, at most NAME_CHARS."""
    if not name:
        return None
    name = re.split(r"[\\/]", str(name))[-1]
    name = "".join(c for c in name if c.isprintable()).strip()
    return name[:NAME_CHARS] or None


def new_name(ext: str) -> str:
    return f"{PREFIX}-{uuid.uuid4().hex}{ext}"


def stash(path: str, label: str | None = None, move: bool = False, dest_dir: str | None = None) -> dict | None:
    """A copy (or the file itself, moved) under an original's name in
    dest_dir: {"file", "name"}, as an import answers it. None when it can't
    be kept, which never fails the import."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in KINDS or not os.path.isfile(path):
        return None
    dest_dir = dest_dir or _tmp()
    name = new_name(ext)
    try:
        (shutil.move if move else shutil.copyfile)(path, os.path.join(dest_dir, name))
    except OSError:
        log.warning("Couldn't keep %s as an original", os.path.basename(path), exc_info=True)
        return None
    return {"file": name, "name": clean_name(label)}


def stash_bytes(data: bytes, ext: str, label: str | None = None, dest_dir: str | None = None) -> dict | None:
    """Bytes already checked (an email's document attachment) kept as an
    original."""
    if ext not in KINDS:
        return None
    name = new_name(ext)
    try:
        with open(os.path.join(dest_dir or _tmp(), name), "wb") as f:
            f.write(data)
    except OSError:
        log.warning("Couldn't keep an attachment as an original", exc_info=True)
        return None
    return {"file": name, "name": clean_name(label)}


def discard(entries, folder: str | None = None) -> None:
    """Drafts not saved (an import refused after all): removed now rather
    than left for the sweep. None entries are skipped."""
    for e in entries or []:
        if not e:
            continue
        path = safe_join(folder or _tmp(), e.get("file") if isinstance(e, dict) else e)
        if path and os.path.isfile(path):
            try:
                os.remove(path)
            except OSError:
                log.debug("discard: %s not removed", path, exc_info=True)


def _attach(db: Session, recipe, entries, from_dir: str) -> list[str]:
    """Moves each original from from_dir into uploads/ and adds its row.
    Returns the names moved, for undo() if the commit fails. A name that
    isn't a waiting draft is skipped (and logged): an original is never
    worth failing the save for."""
    from . import models
    moved = []
    start = len(recipe.originals)
    for e in entries or []:
        file = e.get("file") if isinstance(e, dict) else e.file
        label = e.get("name") if isinstance(e, dict) else e.name
        src = safe_join(from_dir, file) if is_safe_stored_filename(file) and file.startswith(PREFIX + "-") else None
        dest = safe_join(_uploads(), file) if src else None
        if not src or not dest or not os.path.isfile(src) or kind_of(file) is None:
            log.info("Original %r isn't waiting in %s; not kept", file, os.path.basename(from_dir.rstrip("/")))
            continue
        if src != dest:
            shutil.move(src, dest)
        moved.append(file)
        recipe.originals.append(models.RecipeFile(
            position=start + len(moved) - 1, filename=file, kind=kind_of(file),
            name=clean_name(label), size=os.path.getsize(dest)))
    return moved


def promote(db: Session, recipe, entries) -> list[str]:
    """A saved draft's originals, from tmp/ (a batch or email import's too,
    put there by stash)."""
    return _attach(db, recipe, entries, _tmp())


def undo(names: list[str]) -> None:
    """The commit that would have named them failed: back to tmp/, for the
    sweep."""
    for name in names or []:
        src, dest = safe_join(_uploads(), name), safe_join(_tmp(), name)
        if src and dest and os.path.isfile(src):
            try:
                shutil.move(src, dest)
            except OSError:
                log.debug("undo: %s not moved back", name, exc_info=True)


def remove_unused(db: Session, names, where: str) -> None:
    """After a commit that dropped rows: each file no row (Recently deleted
    included) and no recipe photo names any more is deleted."""
    from . import models
    from .backup import remove_upload_file
    for name in set(names or []):
        path = safe_join(_uploads(), name)
        if not path or not os.path.isfile(path):
            continue
        if db.query(models.RecipeFile.id).filter(models.RecipeFile.filename == name).first() or \
                db.query(models.Recipe.id).execution_options(include_deleted=True) \
                .filter(models.Recipe.image_path == name).first():
            continue
        try:
            remove_upload_file(path)
        except OSError:
            log.debug("%s: original %s not removed", where, name, exc_info=True)


def path_of(row) -> str | None:
    path = safe_join(_uploads(), row.filename)
    return path if path and os.path.isfile(path) else None
