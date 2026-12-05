"""Settings -> "Add suggested tags to all recipes" (POST /api/tags/auto-apply).

app.* is imported inside tests only; see the note in test_backup.py.
"""


def _make(client, title, ingredients, tags=()):
    r = client.post("/api/recipes", json={
        "title": title, "source_type": "manual", "steps": ["Simmer gently."],
        "ingredients": [{"raw_line": i} for i in ingredients],
        "tags": [{"name": n, "category": c} for n, c in tags],
    })
    assert r.status_code == 200
    return r.json()["id"]


def _tags(client, rid):
    return {(t["name"], t["category"]) for t in client.get(f"/api/recipes/{rid}").json()["tags"]}


def test_adds_missing_tags_without_duplicates_and_keeps_existing(client):
    rid = _make(client, "Auto Clam Linguine", ["1 lb clams", "linguine", "garlic"],
                tags=[("Vegetarian", "main_ingredient"), ("Weeknight", "custom")])
    before = _tags(client, rid)
    r = client.post("/api/tags/auto-apply").json()
    after = _tags(client, rid)
    assert ("Seafood", "main_ingredient") in after and ("Stovetop", "cooking_style") in after
    # Nothing removed but Vegetarian, which isn't kept beside a meat, fish
    # or seafood tag (owner, 0280: the owner saw both on one recipe).
    assert before - {("Vegetarian", "main_ingredient")} <= after
    assert ("Vegetarian", "main_ingredient") not in after
    assert any(c["id"] == rid for c in r["changes"])

    again = client.post("/api/tags/auto-apply").json()
    assert all(c["id"] != rid for c in again["changes"])     # second run adds nothing here
    assert _tags(client, rid) == after
    names = [t["name"] for t in client.get(f"/api/recipes/{rid}").json()["tags"]]
    assert len(names) == len(set(names))


def test_dry_run_changes_nothing(client):
    rid = _make(client, "Auto Dry Salmon", ["2 salmon fillets", "lemon"])
    before = _tags(client, rid)
    r = client.post("/api/tags/auto-apply?dry_run=true").json()
    assert r["dry_run"] is True and any(c["id"] == rid and "Fish" in c["added"] for c in r["changes"])
    assert _tags(client, rid) == before


def test_vegetarian_not_added_next_to_a_meat_tag(client):
    """A hand-added Beef tag on a recipe whose text names no cut: the tagger
    alone would call it Vegetarian."""
    rid = _make(client, "Auto Sunday Dinner", ["potatoes", "carrots", "1 packet soup mix"],
                tags=[("Beef", "main_ingredient")])
    client.post("/api/tags/auto-apply")
    assert ("Vegetarian", "main_ingredient") not in _tags(client, rid)


def test_added_tags_are_searchable(client):
    """Search covers tag names through recipes.tags_text, which has to be
    updated along with the tags."""
    rid = _make(client, "Auto Search Prawns", ["12 prawns", "chili"])
    assert rid not in {h["id"] for h in client.get("/api/recipes?q=seafood").json()}
    client.post("/api/tags/auto-apply")
    assert rid in {h["id"] for h in client.get("/api/recipes?q=seafood").json()}


def test_needs_the_app_header(client):
    from fastapi.testclient import TestClient
    from app.main import app
    bare = TestClient(app)
    assert bare.post("/api/tags/auto-apply?dry_run=true").status_code == 403


def test_only_ticked_suggestions_are_added(client):
    a = _make(client, "Auto Pick Salmon", ["2 salmon fillets"])          # would get Fish, Stovetop
    b = _make(client, "Auto Pick Shrimp", ["1 lb shrimp"])              # would get Fish, Stovetop
    client.post("/api/tags/auto-apply", json={"selections": [
        {"id": a, "tags": ["Fish", "Made Up Tag"]},   # Stovetop unticked; a name the tagger didn't suggest
    ]})
    names_a = {n for n, _ in _tags(client, a)}
    assert "Fish" in names_a and "Stovetop" not in names_a and "Made Up Tag" not in names_a
    assert not {n for n, _ in _tags(client, b)}      # b not ticked at all: unchanged


# ---------------------------------------------------------------------------
# 0280 (owner): Seafood apart from Fish; Vegetarian never beside meat
# ---------------------------------------------------------------------------
def test_fish_and_seafood_apart():
    from app.ingestion.tagger import suggest_tags
    names = lambda title, ings: {n for n, c, _ in suggest_tags(title, ings) if c == "main_ingredient"}  # noqa: E731
    assert names("Baked Salmon", ["2 salmon fillets"]) == {"Fish"}
    assert names("Garlic Shrimp", ["1 lb shrimp"]) == {"Seafood"}
    assert names("Paella", ["1 lb shrimp", "1 lb cod", "saffron"]) == {"Fish", "Seafood"}
    assert names("Crevettes à l'ail", ["500 g de crevettes"]) == {"Seafood"}
    assert names("Morue au four", ["1 filet de morue"]) == {"Fish"}


def test_vegetarian_is_never_kept_beside_meat(client):
    """Whatever saves the recipe: the form, Tags… on selected recipes."""
    rid = _make(client, "Veg rule chili", ["beans"], tags=[("Vegetarian", "main_ingredient"), ("Chicken", "main_ingredient")])
    assert _tags(client, rid) == {("Chicken", "main_ingredient")}
    rid2 = _make(client, "Veg rule stew", ["lentils"], tags=[("Vegetarian", "main_ingredient")])
    seafood = next(t["id"] for t in client.get("/api/tags").json()
                   if t["name"] == "Seafood" and t["category"] == "main_ingredient")
    r = client.post("/api/recipes/batch-tags", json={"ids": [rid2], "action": "add", "tag_id": seafood})
    assert r.status_code == 200, r.text
    assert _tags(client, rid2) == {("Seafood", "main_ingredient")}
    # Without a meat tag, Vegetarian stays.
    rid3 = _make(client, "Veg rule salad", ["lettuce"], tags=[("Vegetarian", "main_ingredient"), ("Lunch", "meal_type")])
    assert ("Vegetarian", "main_ingredient") in _tags(client, rid3)
    for r_id in (rid, rid2, rid3):
        client.delete(f"/api/recipes/{r_id}")
        client.delete(f"/api/recently-deleted/{r_id}")


def test_existing_recipes_split_and_cleaned_once(client):
    """At start-up: Fish recipes the tagger calls Seafood move (or get it
    beside Fish); Vegetarian goes from recipes with a meat tag."""
    from app import init_db, models
    from app.database import SessionLocal
    ids = [_make(client, "Old shrimp", ["1 lb shrimp"], tags=[("Fish", "main_ingredient")]),
           _make(client, "Old paella", ["shrimp", "cod"], tags=[("Fish", "main_ingredient")]),
           _make(client, "Old salmon", ["salmon"], tags=[("Fish", "main_ingredient")])]
    db = SessionLocal()
    try:
        # As saved before 0280, past the session's rule: Vegetarian beside Beef.
        veg = db.query(models.Tag).filter_by(name="Vegetarian", category="main_ingredient").one()
        beef = db.query(models.Tag).filter_by(name="Beef", category="main_ingredient").one()
        db.execute(models.recipe_tags.insert().values(recipe_id=ids[2], tag_id=veg.id))
        db.execute(models.recipe_tags.insert().values(recipe_id=ids[2], tag_id=beef.id))
        db.commit()
        db.expire_all()
        init_db._split_fish_from_seafood(db, models)
        init_db._drop_vegetarian_beside_meat(db, models)
        db.commit()
    finally:
        db.close()
    main = lambda rid: {n for n, c in _tags(client, rid) if c == "main_ingredient"}  # noqa: E731
    assert main(ids[0]) == {"Seafood"}
    assert main(ids[1]) == {"Fish", "Seafood"}
    assert main(ids[2]) == {"Fish", "Beef"}
    for r_id in ids:
        client.delete(f"/api/recipes/{r_id}")
        client.delete(f"/api/recently-deleted/{r_id}")
