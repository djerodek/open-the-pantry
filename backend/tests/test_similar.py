"""More like this (owner, 2026-12-17): the recipes most like one, by the
ingredients, tags and title words they share, rarer ones counting more.
app/similar.py, GET /api/recipes/{id}/similar."""
import uuid

H = {"X-Requested-With": "OpenThePantry"}


def _recipe(client, title, lines, tags=()):
    body = {"title": title, "source_type": "manual", "ingredients": [{"raw_line": x} for x in lines],
            "steps": ["Cook."], "tags": [{"name": t, "category": "meal_type"} for t in tags]}
    r = client.post("/api/recipes", json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _similar(client, rid):
    r = client.get(f"/api/recipes/{rid}/similar")
    assert r.status_code == 200, r.text
    return r.json()["similar"]


def test_more_like_this_ranks_by_what_recipes_share(client):
    sfx = uuid.uuid4().hex[:6]
    spice = f"zatar{sfx}"            # a word no other test's recipe has
    stew = _recipe(client, f"Tamarind chicken {sfx}", [
        "4 boneless chicken thighs", f"2 tbsp {spice} paste", "3 cloves garlic", "1 tsp salt", "1 cup water"])
    pork = _recipe(client, f"Tamarind pork {sfx}", [
        "1 lb pork shoulder", f"2 tbsp {spice} paste", "2 cloves garlic", "1 tsp salt"])
    tray = _recipe(client, f"Chicken thigh traybake {sfx}", [
        "6 chicken thighs", "1 lemon", "2 cloves garlic", "salt"])
    cake = _recipe(client, f"Vanilla sponge {sfx}", [
        "2 cups flour", "1 cup sugar", "3 eggs", "1 tsp salt", "1 cup water"])
    got = _similar(client, stew)
    ids = [s["id"] for s in got]
    assert pork in ids and tray in ids
    assert cake not in ids                     # salt and water alone: not alike (staples left out)
    assert stew not in ids                                  # not itself
    by_id = {s["id"]: s for s in got}
    # What each shares, most telling first, as this recipe writes it.
    assert by_id[pork]["ingredients"][0] == f"{spice} paste"
    assert by_id[tray]["ingredients"][0] == "chicken thighs"
    assert "chicken" not in by_id[tray]["ingredients"]      # not listed beside "chicken thighs"
    assert all(0 < s["score"] <= 1 for s in got)
    assert [s["score"] for s in got] == sorted((s["score"] for s in got), reverse=True)


def test_more_like_this_follows_the_library(client):
    """A recipe saved after the list was built is in the next one (main.py
    forgets the index with search's); a deleted one isn't; an unknown or
    deleted recipe is a 404."""
    sfx = uuid.uuid4().hex[:6]
    spice = f"sumac{sfx}"
    one = _recipe(client, f"Fattoush {sfx}", [f"1 tbsp {spice}", "2 pitas", "1 cucumber"], tags=["Salad"])
    assert all(spice not in s["ingredients"] for s in _similar(client, one))     # builds the index
    two = _recipe(client, f"Sumac onions {sfx}", [f"2 tsp {spice}", "1 red onion"], tags=["Salad"])
    got = _similar(client, one)
    assert got and got[0]["id"] == two and got[0]["ingredients"] == [spice]
    assert got[0]["tags"] == ["Salad"]
    assert client.delete(f"/api/recipes/{two}", headers=H).status_code == 200
    assert two not in [s["id"] for s in _similar(client, one)]
    assert client.get(f"/api/recipes/{two}/similar").status_code == 404
    assert client.get("/api/recipes/99999999/similar").status_code == 404


def test_more_like_this_reads_names_as_what_can_i_make_with_does():
    """Ingredient lines are read by have.read_line: amounts, describing
    words and notes aside, each alternative its own name; optional lines
    and part headings left out."""
    from app import similar
    feats, labels = similar._features("Lemon chicken", ["Main dish"], [
        "2 lb boneless, skinless chicken breasts", "1 cup cream or milk", "Sauce:", "Parsley, to garnish"])
    ingredients = sorted(f for f in feats if f.startswith("i:"))
    assert ingredients == ["i:breast", "i:chicken", "i:chicken breast", "i:cream", "i:milk"]
    assert labels["i:chicken breast"] == "chicken breasts"
    assert feats["t:Main dish"] == similar.TAG_WEIGHT
    assert {f for f in feats if f.startswith("w:")} == {"w:lemon", "w:chicken"}


def test_a_change_during_a_build_isnt_lost(client, monkeypatch):
    """review-0329 #3: an index built while a recipe changed was stored as
    current, undoing forget() for up to five minutes; and a request reading
    the index while another refilled it could raise KeyError. Now a build
    replaces the index whole, and isn't kept if forget() came during it."""
    from app import similar
    from app.database import SessionLocal
    real = similar._build

    def build_then_change(db):
        built = real(db)
        similar.forget()                                  # a recipe saved meanwhile
        return built
    similar.forget()
    monkeypatch.setattr(similar, "_build", build_then_change)
    with SessionLocal() as db:
        first = similar._get(db)
        assert similar._current is None                   # used, not kept
        monkeypatch.setattr(similar, "_build", real)
        second = similar._get(db)
        assert second is not first and similar._current is second
        assert set(second) >= {"vectors", "postings", "norms", "titles", "labels"}


def test_how_a_thing_is_cut_isnt_an_ingredient():
    """review-0329 #4: "finely", "freshly"… were kept as ingredient words
    ("finely parsley"), rare enough to weigh a lot."""
    from app import similar
    feats, labels = similar._features("x", [], [
        "¼ cup finely chopped parsley", "1 tsp freshly ground black pepper", "2 cups packed brown sugar",
        "1 oignon finement haché"])
    ingredients = {labels[f] for f in feats if f.startswith("i:") and " " in f[2:]}
    assert ingredients == {"black pepper", "brown sugar"}
    assert "i:parsley" in feats and "i:oignon" in feats
