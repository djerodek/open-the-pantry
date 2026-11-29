"""Settings -> Tag groups: adding groups and tags, keywords the tagger
uses, and deleting what was added.

app.* is imported inside tests only; see the note in test_backup.py.
"""


import pytest


@pytest.fixture(autouse=True)
def _remove_what_each_test_added(client):
    """The test database lasts the whole session, and keywords added here
    feed the tagger for every later test. Delete the groups and tags each
    test created, so results don't depend on test order (DeepSeek review)."""
    groups_before = {g["key"] for g in client.get("/api/tag-groups").json()}
    tags_before = {t["id"]: t["keywords"] for t in client.get("/api/tags").json()}
    yield
    for g in client.get("/api/tag-groups").json():
        if g["key"] not in groups_before:
            client.delete(f"/api/tag-groups/{g['key']}")
    for t in client.get("/api/tags").json():
        if t["id"] not in tags_before and t["user_defined"]:
            client.delete(f"/api/tags/{t['id']}")
        elif t["id"] in tags_before and t["keywords"] != tags_before[t["id"]]:
            client.put(f"/api/tags/{t['id']}", json={"keywords": tags_before[t["id"]]})
    # The cleanup is checked here, after every test, rather than by a test
    # named to run last: that relied on file order, which random-order or
    # parallel runs don't keep (Gemini review).
    from app.ingestion import tagger
    assert {g["key"] for g in client.get("/api/tag-groups").json()} == groups_before
    after = {t["id"]: t["keywords"] for t in client.get("/api/tags").json() if t["user_defined"] or t["id"] in tags_before}
    assert {i: k for i, k in after.items() if i in tags_before} == tags_before
    assert set(after) <= set(tags_before)
    names_before = {t["name"] for t in client.get("/api/tags").json() if t["id"] in tags_before}
    assert {n for n, *_ in tagger._user_keywords} <= names_before


def _recipe(client, title, ingredients, tags=()):
    r = client.post("/api/recipes", json={
        "title": title, "source_type": "manual", "steps": ["Cook it."],
        "ingredients": [{"raw_line": i} for i in ingredients],
        "tags": [{"name": n, "category": c} for n, c in tags]})
    assert r.status_code == 200
    return r.json()["id"]


def test_builtin_groups_are_listed_in_order(client):
    keys = [g["key"] for g in client.get("/api/tag-groups").json()]
    assert keys[:3] == ["meal_type", "cooking_style", "main_ingredient"]
    assert keys[-1] == "custom"


def test_new_group_with_a_keyword_tag_is_suggested_and_scanned(client):
    g = client.post("/api/tag-groups", json={"label": "Cuisine TG"}).json()
    assert g["key"].startswith("g-") and g["builtin"] is False
    assert client.get("/api/tag-groups").json()[-1]["key"] == "custom"          # custom stays last
    assert client.post("/api/tag-groups", json={"label": "cuisine tg"}).status_code == 409

    t = client.post("/api/tags", json={"name": "Thai", "category": g["key"],
                                       "keywords": "Lemongrass, fish sauce; galangal"}).json()
    assert t["keywords"] == "lemongrass, fish sauce, galangal" and t["user_defined"] is True

    got = client.post("/api/tags/suggest", json={"title": "Green curry", "ingredients": ["2 stalks lemongrass"]}).json()
    assert {"name": "Thai", "category": g["key"], "subgroup": None} in \
        [{k: t[k] for k in ("name", "category", "subgroup")} for t in got]
    # ...and says which keyword brought it (backlog item 5).
    assert {"source": "keyword", "keyword": "lemongrass"}.items() <= next(t for t in got if t["name"] == "Thai").items()

    rid = _recipe(client, "TG Tom Yum", ["1 stalk lemongrass", "shrimp"])
    ch = client.post("/api/tags/auto-apply?dry_run=true").json()["changes"]
    assert any(c["id"] == rid and "Thai" in c["added"] for c in ch)


def test_keywords_on_a_builtin_tag(client):
    beef = next(t for t in client.get("/api/tags").json() if t["name"] == "Beef" and t["category"] == "main_ingredient")
    client.put(f"/api/tags/{beef['id']}", json={"keywords": "bavette"})
    names = {t["name"] for t in client.post("/api/tags/suggest", json={"title": "Grilled bavette", "ingredients": ["1 bavette"]}).json()}
    assert "Beef" in names and "Vegetarian" not in names
    client.put(f"/api/tags/{beef['id']}", json={"keywords": ""})
    assert client.delete(f"/api/tags/{beef['id']}").status_code == 400          # built-in: not deletable


def test_new_meat_tag_rules_out_vegetarian(client):
    client.post("/api/tags", json={"name": "Lamb TG", "category": "main_ingredient",
                                   "keywords": "lamb shoulder", "rules_out_vegetarian": True})
    names = {t["name"] for t in client.post("/api/tags/suggest", json={
        "title": "Slow roast", "ingredients": ["1 lamb shoulder", "rosemary"]}).json()}
    assert "Lamb TG" in names and "Vegetarian" not in names


def test_deleting_a_group_removes_its_tags_from_recipes(client):
    g = client.post("/api/tag-groups", json={"label": "Occasion TG"}).json()
    client.post("/api/tags", json={"name": "Holiday TG", "category": g["key"], "keywords": "holiday"})
    rid = _recipe(client, "TG Holiday Ham", ["1 ham"], tags=[("Holiday TG", g["key"])])
    assert rid in {h["id"] for h in client.get("/api/recipes?q=Holiday").json()}

    r = client.delete(f"/api/tag-groups/{g['key']}").json()
    assert r == {"deleted_tags": 1, "recipes_changed": 1}
    assert not any(t["name"] == "Holiday TG" for t in client.get(f"/api/recipes/{rid}").json()["tags"])
    suggested = client.post("/api/tags/suggest", json={"title": "holiday roast"}).json()
    assert not any(t["name"] == "Holiday TG" for t in suggested)          # its keywords are gone too
    assert client.delete("/api/tag-groups/meal_type").status_code == 400


def test_old_database_gets_the_new_columns_and_groups(tmp_path):
    import sqlite3
    from unittest.mock import patch
    from app import init_db
    db = tmp_path / "recipes.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, subgroup TEXT)")
    with patch.object(init_db, "DB_PATH", str(db)):
        init_db._migrate_and_setup_schema()
    with sqlite3.connect(db) as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(tags)")}
    assert {"keywords", "rules_out_vegetarian", "user_defined"} <= cols


def test_tag_in_a_missing_group_moves_to_custom(client):
    """A group row deleted outside the app left its tags in no group."""
    from app.database import SessionLocal
    from app import models
    from app.init_db import init_db
    db = SessionLocal()
    t = models.Tag(name="Orphan TG", category="g-vanished", user_defined=True)
    db.add(t); db.commit(); db.close()
    init_db()
    cats = {x["name"]: x["category"] for x in client.get("/api/tags").json()}
    assert cats["Orphan TG"] == "custom"
    tid = next(x["id"] for x in client.get("/api/tags").json() if x["name"] == "Orphan TG")
    client.delete(f"/api/tags/{tid}")




def test_a_typed_tag_goes_with_its_last_recipe(client):
    """Owner, 2026-11-28 (review-0248 #4): a tag typed on a recipe goes when
    no recipe has it any more: taken off by editing, by Select -> Tags, or
    its last recipe deleted for good. A recipe in Recently deleted still
    holds it. Built-in tags, tags added in Settings and tags given keywords
    stay."""
    import uuid
    from app.database import SessionLocal
    from app import models
    from app.tag_cleanup import drop_all_unused_tags

    def names():
        return {t["name"] for t in client.get("/api/tags").json()}

    def recipe(tags):
        r = client.post("/api/recipes", json={"title": f"Tag rule {uuid.uuid4().hex[:6]}", "source_type": "manual",
                                               "ingredients": [], "steps": [], "tags": tags})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def put_tags(rid, tags):
        full = client.get(f"/api/recipes/{rid}").json()
        body = {k: full[k] for k in ("title", "source_type", "servings", "prep_time", "cook_time", "total_time",
                                     "source_url")}
        body.update(ingredients=[{"raw_line": i["raw_line"], "name": i["raw_line"]} for i in full["ingredients"]],
                    steps=[s["text"] for s in full["steps"]], tags=tags)
        assert client.put(f"/api/recipes/{rid}", json=body).status_code == 200

    tag = f"Zz{uuid.uuid4().hex[:6]}"
    typed = [{"name": tag, "category": "custom"}, {"name": "Dinner", "category": "meal_type"}]
    # Edit: taken off its only recipe.
    a = recipe(typed)
    assert tag in names()
    put_tags(a, [{"name": "Dinner", "category": "meal_type"}])
    assert tag not in names() and "Dinner" in names()       # the built-in one stays
    # Select -> Tags on two recipes, and Recently deleted holding it.
    b, c = recipe(typed), recipe(typed)
    tid = next(t["id"] for t in client.get("/api/tags").json() if t["name"] == tag)
    assert client.post("/api/recipes/batch-tags", json={"ids": [b], "tag_id": tid, "action": "remove"}).status_code == 200
    assert tag in names()                                   # c still has it
    assert client.delete(f"/api/recipes/{c}").status_code == 200
    assert tag in names()                                   # c can still be put back
    assert client.delete(f"/api/recently-deleted/{c}").status_code == 200
    assert tag not in names()
    # Kept: a tag added in Settings, and one given keywords.
    kept = f"Zk{uuid.uuid4().hex[:6]}"
    assert client.post("/api/tags", json={"name": kept, "category": "custom", "keywords": ""}).status_code == 200
    d = recipe([{"name": kept, "category": "custom"}])
    put_tags(d, [])
    assert kept in names()
    worded = f"Zw{uuid.uuid4().hex[:6]}"
    e = recipe([{"name": worded, "category": "custom"}])
    db = SessionLocal()
    try:
        db.query(models.Tag).filter_by(name=worded).one().keywords = "zwword"
        db.commit()
    finally:
        db.close()
    put_tags(e, [])
    assert worded in names()
    # Start-up: one left unused from before the rule goes.
    db = SessionLocal()
    try:
        db.add(models.Tag(name=f"Zold{uuid.uuid4().hex[:6]}", category="custom"))
        db.commit()
        before = db.query(models.Tag).count()
        assert drop_all_unused_tags(db) >= 1
        db.commit()
        assert db.query(models.Tag).count() < before
        assert db.query(models.Tag).filter_by(name="Dinner", category="meal_type").count() == 1
    finally:
        db.close()
    for rid in (b, d, e):
        client.delete(f"/api/recipes/{rid}")
        client.delete(f"/api/recently-deleted/{rid}")
    db = SessionLocal()
    try:
        for n in (kept, worded):
            t = db.query(models.Tag).filter_by(name=n).first()
            if t:
                db.delete(t)
        db.commit()
    finally:
        db.close()


def test_tag_cleanup_and_settings_review_0252(client):
    """GPT review of 0252: a tag removed with its last recipe leaves the
    learned tagger's known tags too; a tag first typed on a recipe and then
    added in Settings becomes the owner's (kept, deletable there); a
    built-in one added in Settings stays built-in."""
    import uuid
    from app.database import SessionLocal
    from app.ml import service as learning
    from app import models
    from app.tag_cleanup import drop_unused_tags

    name = f"Zg{uuid.uuid4().hex[:6]}"
    db = SessionLocal()
    try:
        tag = models.Tag(name=name, category="custom")
        db.add(tag)
        db.commit()
        learning.refresh_known_tags(lambda: [(name, "custom"), ("Dinner", "meal_type")])
        assert (name, "custom") in learning._known_tags
        assert drop_unused_tags(db, [tag]) == 1
        db.commit()
        assert (name, "custom") not in learning._known_tags and ("Dinner", "meal_type") in learning._known_tags
    finally:
        db.close()
        learning._refresh_known_from_db()

    typed = f"Zs{uuid.uuid4().hex[:6]}"
    r = client.post("/api/recipes", json={"title": f"Promote {typed}", "source_type": "manual", "ingredients": [],
                                           "steps": [], "tags": [{"name": typed, "category": "custom"}]})
    rid = r.json()["id"]
    out = client.post("/api/tags", json={"name": typed, "category": "custom", "keywords": ""}).json()
    assert out["user_defined"] is True
    full = client.get(f"/api/recipes/{rid}").json()
    body = {k: full[k] for k in ("title", "source_type", "servings", "prep_time", "cook_time", "total_time", "source_url")}
    body.update(ingredients=[], steps=[], tags=[])
    assert client.put(f"/api/recipes/{rid}", json=body).status_code == 200
    assert typed in {t["name"] for t in client.get("/api/tags").json()}      # kept: it's the owner's now
    assert client.post("/api/tags", json={"name": "Dinner", "category": "meal_type", "keywords": ""}).json()[
        "user_defined"] is False
    tid = next(t["id"] for t in client.get("/api/tags").json() if t["name"] == typed)
    assert client.delete(f"/api/tags/{tid}").status_code == 200              # deletable in Settings
    client.delete(f"/api/recipes/{rid}")
    client.delete(f"/api/recently-deleted/{rid}")
