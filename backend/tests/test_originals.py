"""The files a recipe was read from (owner, 2026-12-17; app/originals.py):
every photo of a photo import, a PDF, Word or text file, an email's
attachment. Kept in uploads/ with the recipe, in full backups, served only
by GET /api/recipe-files/{id} in a sandbox (documents as downloads)."""
import io
import os
import time
import uuid
import zipfile

H = {"X-Requested-With": "OpenThePantry"}
RECIPE_LINES = ["Ingredients", "1 cup flour", "2 eggs", "Steps", "Mix everything together.", "Cook until golden."]


def _text_draft(client, title, name="r.txt"):
    r = client.post("/api/ingest/pdf", files={"file": (name, "\n".join([title] + RECIPE_LINES).encode(), "text/plain")})
    assert r.status_code == 200, r.text
    return r.json()


def _save(client, draft, **extra):
    body = {"title": draft["title"], "source_type": draft["source_type"], "raw_text": draft["raw_text"],
            "ingredients": draft["ingredients"], "steps": [s["text"] for s in draft["steps"]], "tags": [],
            "originals": draft["originals"], **extra}
    r = client.post("/api/recipes", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _forget(client, rid):
    client.delete(f"/api/recipes/{rid}", headers=H)
    client.delete(f"/api/recently-deleted/{rid}", headers=H)


def test_a_documents_file_is_kept_with_its_recipe_and_downloaded(client):
    from app.database import TMP_DIR, UPLOADS_DIR
    sfx = uuid.uuid4().hex[:6]
    draft = _text_draft(client, f"Kept crepes {sfx}", name="Grand-maman's crêpes.txt")
    [draft_file] = draft["originals"]
    assert os.path.isfile(os.path.join(TMP_DIR, draft_file["file"]))
    # A draft's document is never served from /tmp-preview (photos only).
    assert client.get(f"/tmp-preview/{draft_file['file']}").status_code == 404

    recipe = _save(client, draft)
    try:
        [kept] = recipe["originals"]
        assert kept["kind"] == "text" and kept["name"] == "Grand-maman's crêpes.txt"
        assert not os.path.exists(os.path.join(TMP_DIR, draft_file["file"]))
        assert os.path.isfile(os.path.join(UPLOADS_DIR, draft_file["file"]))
        assert client.get(f"/uploads/{draft_file['file']}").status_code == 404       # photos only there

        r = client.get(f"/api/recipe-files/{kept['id']}")
        assert r.status_code == 200 and r.text.startswith(f"Kept crepes {sfx}")
        assert r.headers["content-type"].startswith("text/plain")
        assert r.headers["content-disposition"].startswith("attachment;")
        assert "crêpes.txt" in r.headers["content-disposition"] or "cr%C3%AApes.txt" in r.headers["content-disposition"]
        assert r.headers["content-security-policy"].startswith("sandbox;")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert client.get(f"/api/recipes/{recipe['id']}").json()["originals"] == recipe["originals"]
    finally:
        _forget(client, recipe["id"])
    # Deleted for good: the file goes, and the link with it.
    assert not os.path.exists(os.path.join(UPLOADS_DIR, draft_file["file"]))
    assert client.get(f"/api/recipe-files/{kept['id']}").status_code == 404


def test_every_photo_of_a_photo_import_is_kept_and_shown(client):
    from tests.test_showcase_image import _make_text_screenshot
    shot1 = _make_text_screenshot(["Kept pancakes", "Ingredients", "1 cup flour", "2 eggs"])
    shot2 = _make_text_screenshot(["Instructions", "1. Mix everything", "2. Cook in a pan"])
    r = client.post("/api/ingest/images", files=[("files", ("p1.png", shot1, "image/png")),
                                                 ("files", ("p2.png", shot2, "image/png"))])
    assert r.status_code == 200, r.text
    draft = r.json()
    recipe = _save(client, draft, image_path=draft["image_path"])
    try:
        assert [(o["kind"], o["name"]) for o in recipe["originals"]] == [("image", "p1.png"), ("image", "p2.png")]
        # Apart from the recipe's photo, which can be replaced.
        assert recipe["image_path"] not in [o["file"] for o in draft["originals"]]
        r = client.get(f"/api/recipe-files/{recipe['originals'][1]['id']}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert r.headers["content-disposition"].startswith("inline;")
        assert r.headers["content-security-policy"].startswith("sandbox;")
    finally:
        _forget(client, recipe["id"])


def test_only_a_waiting_original_is_kept(client):
    """The photo field never names a document, an original must be one the
    app made ("orig-…"), and one that isn't waiting in tmp/ is skipped
    without failing the save."""
    draft = _text_draft(client, f"Guarded {uuid.uuid4().hex[:6]}")
    file = draft["originals"][0]["file"]
    body = {"title": "x", "source_type": "manual", "ingredients": [], "steps": [], "tags": []}
    assert client.post("/api/recipes", json={**body, "image_path": file}).status_code == 422
    assert client.post("/api/recipes", json={**body, "originals": [{"file": "img-" + "0" * 32 + ".png"}]}).status_code == 422
    assert client.post("/api/recipes", json={**body, "originals": [{"file": "../" + file}]}).status_code == 422
    r = client.post("/api/recipes", json={**body, "originals": [{"file": f"orig-{uuid.uuid4().hex}.txt"}]})
    assert r.status_code == 200 and r.json()["originals"] == []
    _forget(client, r.json()["id"])
    client.delete(f"/api/ingest/draft/{file}")


def test_a_shared_original_goes_with_the_last_recipe(client):
    """Duplicate shares the file; Merge gives the kept recipe the other's
    (the other keeps them in Recently deleted)."""
    from app.database import UPLOADS_DIR
    sfx = uuid.uuid4().hex[:6]
    a = _save(client, _text_draft(client, f"Shared a {sfx}"))
    path = os.path.join(UPLOADS_DIR, _file_of(a["originals"][0]["id"]))
    copy = client.post(f"/api/recipes/{a['id']}/duplicate", headers=H).json()
    assert [o["name"] for o in copy["originals"]] == [o["name"] for o in a["originals"]]
    b = _save(client, _text_draft(client, f"Shared b {sfx}", name="b.txt"))
    merged = client.post("/api/recipes/merge", headers=H, json={"keep_id": copy["id"], "other_id": b["id"], "take": {
        "title": "keep", "photo": "keep", "content": "keep", "details": "keep", "source": "keep",
        "ratings": "keep", "notes": "keep"}})
    assert merged.status_code == 200, merged.text
    assert [o["name"] for o in merged.json()["originals"]] == ["r.txt", "b.txt"]
    _forget(client, a["id"])
    assert os.path.isfile(path)                         # the copy still names it
    _forget(client, copy["id"])
    assert not os.path.exists(path)
    _forget(client, b["id"])


def _file_of(file_id):
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        return db.get(models.RecipeFile, file_id).filename


def test_originals_are_in_full_backups_and_never_swept(client):
    from app import main
    from app.database import UPLOADS_DIR
    recipe = _save(client, _text_draft(client, f"Backed up {uuid.uuid4().hex[:6]}"))
    try:
        name = _file_of(recipe["originals"][0]["id"])
        path = os.path.join(UPLOADS_DIR, name)
        res = client.get("/api/backup/database.zip")
        assert res.status_code == 200
        assert f"uploads/{name}" in zipfile.ZipFile(io.BytesIO(res.content)).namelist()
        old = time.time() - main.TMP_FILE_MAX_AGE_SECONDS - 60
        os.utime(path, (old, old))
        main._sweep_orphaned_upload_files()
        assert os.path.isfile(path)
    finally:
        _forget(client, recipe["id"])


def test_a_restored_original_must_be_what_its_name_says(tmp_path):
    """Restore holds kept originals to the upload standard: a Word file is
    a Word file, text is text, by their bytes."""
    from app import restore
    from tests.test_document_import import _docx
    cases = {
        f"orig-{'1' * 32}.txt": ("\n".join(RECIPE_LINES).encode(), True),
        f"orig-{'2' * 32}.txt": (b"\x00\x01binary", False),
        f"orig-{'3' * 32}.docx": (_docx(["A recipe"]), True),
        f"orig-{'4' * 32}.docx": ("\n".join(RECIPE_LINES).encode(), False),
    }
    for name, (data, ok) in cases.items():
        p = tmp_path / name
        p.write_bytes(data)
        assert restore._content_ok(str(p), name) is ok, name


def test_a_batch_documents_file_is_kept(client):
    sfx = uuid.uuid4().hex[:6]
    data = "\n".join([f"Batch kept {sfx}"] + RECIPE_LINES).encode()
    r = client.post("/api/ingest/pdf/batch", files=[("files", ("batch.txt", data, "text/plain"))])
    assert r.status_code == 200, r.text
    [done] = r.json()["succeeded"]
    try:
        [kept] = client.get(f"/api/recipes/{done['recipe_id']}").json()["originals"]
        assert kept["name"] == "batch.txt" and client.get(f"/api/recipe-files/{kept['id']}").content == data
    finally:
        _forget(client, done["recipe_id"])


def test_an_emailed_attachment_is_kept_with_its_recipe(client):
    from app.database import SessionLocal, TMP_DIR
    from app.ingestion.email_processing import process_tagged_email
    from app.routes.common import save_unreviewed_recipe
    from tests.test_email_ingest import _make_email
    sfx = uuid.uuid4().hex[:6]
    data = "\n".join([f"Mailed kept {sfx}"] + RECIPE_LINES).encode()
    result = process_tagged_email(_make_email(body="Here.", attachment=data, attach_type="text/plain",
                                              filename="mailed.txt"), TMP_DIR)
    assert result["success"], result
    with SessionLocal() as db:
        rid = save_unreviewed_recipe(db, result, "email")
    try:
        [kept] = client.get(f"/api/recipes/{rid}").json()["originals"]
        assert kept["name"] == "mailed.txt" and client.get(f"/api/recipe-files/{kept['id']}").content == data
    finally:
        _forget(client, rid)


def test_a_file_id_is_never_given_to_another_file(client):
    """review-0329 #5: ids were reused, and the browser kept a file a day
    under its id, so a new recipe's original could open as a deleted
    recipe's. Now ids aren't reused and each opening asks the server."""
    sfx = uuid.uuid4().hex[:6]
    first = _save(client, _text_draft(client, f"First file {sfx}"))
    old_id = first["originals"][0]["id"]
    r = client.get(f"/api/recipe-files/{old_id}")
    assert r.headers["cache-control"] == "private, no-cache"
    _forget(client, first["id"])                       # the newest file, gone for good
    second = _save(client, _text_draft(client, f"Second file {sfx}"))
    try:
        assert second["originals"][0]["id"] > old_id
        assert client.get(f"/api/recipe-files/{old_id}").status_code == 404
    finally:
        _forget(client, second["id"])
