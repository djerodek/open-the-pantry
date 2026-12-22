"""What can I make with… (0278; specs/what-can-i-make-spec.md): recipes
ranked by how many of the chosen ingredients they use, then by the share
of the recipe those make up; staples counted as on hand unless switched
off; the panel's suggestions from the library's own ingredient names.
app/have.py."""
import uuid

import pytest

H = {"X-Requested-With": "OpenThePantry"}
# app.have is imported inside each test: it imports the database module,
# which reads the data folder when imported, and a test module's top level
# runs before the session's data_dir fixture sets it.




def uses(item, line):
    from app import have
    parsed = have.read_line(line)
    return parsed is not None and have.line_matches(have.forms(item), parsed)


@pytest.mark.parametrize("item, line", [
    ("eggs", "1 egg"),
    ("egg", "3 large eggs"),
    ("creme", "1 tasse de crème"),
    ("chicken thigh", "2 boneless chicken thighs, cut up"),     # any order, a plural
    ("thigh chicken", "2 boneless chicken thighs"),
    ("onion", "1 onion, finely chopped"),                       # the name cut at its comma
    ("milk", "1 cup cream or milk"),                            # either alternative
    ("cream", "1 cup cream or milk"),
    ("lait", "1/2 tasse de crème ou de lait"),
    ("tomato", "3 tomatoes, diced"),
    ("blueberries", "1 cup blueberry"),
    ("chickpeas", "1 (540 ml) can chickpeas, drained"),
    ("olive oil", "2 tbsp extra-virgin olive oil"),
    # Review-0278: plurals by their forms, a name past "boneless, skinless",
    # alternatives in brackets, products chosen as such.
    ("chili", "2 dried chilies"),
    ("chile flakes", "1 tsp chili flakes"),            # flakes asked for since 0294, as powder is
    ("cookie", "2 cookies"),
    ("berries", "1 cup berry"),
    ("poireau", "2 poireaux"),
    ("chicken", "1 lb boneless, skinless chicken breasts"),
    ("onion", "1 large, sweet onion"),
    ("feta", "crumbled Cotija (Queso Fresco or Feta Cheese)"),
    ("butter", "2 tbsp (butter)"),
    ("chicken broth", "8 cups chicken broth"),
    ("rice vinegar", "2 tbsp rice vinegar"),
    ("lemon", "2 tbsp lemon juice"),
    ("vinegar", "2 tbsp rice vinegar"),
    # Review-0280: only a name's head word is a product word.
    ("pepper", "Salt and pepper"),
    ("black pepper", "Kosher salt and freshly ground black pepper"),
    ("vinegar", "2 tbsp red wine vinegar"),
    ("tomato", "1 can no-salt-added diced tomatoes"),
    ("pork", "1 lb salt pork, diced"),
    ("chicken stock", "1 cup salt-free chicken stock"),
    ("chicken stock", "3 cups low-sodium chicken or vegetable stock or broth"),
    ("pâtes", "500 g de pâtes"),                       # pasta, not "pâte"
    ("bay leaf", "2 bay leaves"),                      # f/fe → ves
    ("chicken", "1 lb bone-in, skin-on chicken thighs"),
    ("cream", "1 cup milk (or heavy cream)"),
    # Review-0289 #1: only what a broth is made of takes its product word.
    ("water", "2 tbsp water or unsalted chicken broth"),
    ("milk", "1 cup milk or chicken broth"),
    ("rice", "12 oz cooked rice or udon noodles"),
    ("sriracha", "1 tbsp Sriracha or chili sauce"),
    ("tamari", "60 ml tamari or all-purpose soy sauce"),
    ("lemon", "2 tbsp lemon juice or white wine vinegar"),
    ("beer", "1 cup beer or beef broth"),
    ("chicken stock", "3 cups no-salt-added or low-sodium chicken or vegetable stock or broth"),
    ("vegetable broth", "2 cups low-sodium vegetable or chicken broth"),
    # Review-0289 #4: a cube is a product only as a bouillon or stock cube.
    ("sugar", "1 sugar cube"),
    ("ice", "2 cups ice cubes"),
    ("bouillon", "1 chicken bouillon cube"),
    # Review-0289 #3: a French product word first, "de" or not.
    ("sauce tomate", "1 tasse de sauce tomate"),
    ("vinaigre", "2 c. à soupe de vinaigre balsamique"),
    # Owner, 2026-12-05: a compound with the word that makes it so; a
    # comma list's every item.
    ("peanut butter", "2 tbsp peanut butter"),
    ("peanut", "2 tbsp peanut butter"),
    ("butter", "1/4 cup garlic butter"),
    ("almond butter", "2 tbsp almond or peanut butter"),
    ("pepper flakes", "1 tsp red pepper flakes"),
    ("chili flakes", "1 tsp chili or red pepper flakes"),
    ("arachide", "1 c. à soupe de beurre d'arachide"),
    ("flocons de piment", "1 c. à thé de flocons de piment"),
    ("lo mein", "8 oz wheat noodles, lo mein, or ramen noodles"),
    ("ramen noodles", "8 oz wheat noodles, lo mein, or ramen noodles"),
    ("shallot", "1 onion, chopped, or 1 shallot"),
    ("onion", "1 onion, chopped, or 1 shallot"),
    ("cheese", "4 oz cream cheese"),                                 # owner: fine as it is
    ("ramen", "8 oz wheat noodles, lo mein, or ramen noodles"),     # a noodle named by its kind
    ("udon", "1 lb udon noodles"),
    ("bouillon", "1 cube de bouillon de poulet"),
    ("sucre", "1 cube de sucre"),                                    # DeepSeek review of 0301
    ("peanut butter", "1 cup peanut butter chips"),
    # Perplexity review of 0290: œ written out.
    ("boeuf", "500 g de bœuf haché"),
    ("bœuf broth", "1 cup bœuf or vegetable broth"),
])
def test_an_ingredient_used(item, line):
    assert uses(item, line)


@pytest.mark.parametrize("item, line", [
    ("pea", "1 cup peanuts"),               # not a word inside another
    ("rice", "2 sticks licorice"),
    ("egg", "1 eggplant"),
    ("corn", "2 tbsp cornstarch"),
    ("chicken", "Chicken:"),                # a part heading
    ("salt", ""),
    ("parsley", "2 cups flour, sifted"),
    # Review-0278 #1: products named after an ingredient.
    ("chicken", "8 cups chicken broth"),
    ("chicken", "4 cups chicken stock"),
    ("rice", "2 tbsp rice vinegar"),
    ("rice", "1 tbsp rice wine"),
    ("garlic", "1 tsp garlic powder"),
    ("tomato", "1 can tomato sauce"),
    ("tomato", "2 tbsp tomato paste"),
    ("egg", "1 cup egg noodles"),
    ("poulet", "4 tasses de bouillon de poulet"),
    ("riz", "2 c. à soupe de vinaigre de riz"),
    # Review-0278 #3: other words, not forms of one.
    ("pasta", "2 tbsp tomato paste"),
    ("pear", "1 pearl onion"),
    ("cream", "1 cup creamy peanut butter"),
    ("rice", "2 cups riced cauliflower"),
    ("spice", "1 tsp spicy mustard"),
    ("salt", "2 tbsp salted butter"),
    ("cheese", "1 cup cheesy sauce"),
    # Review-0280.
    ("wine", "2 tbsp red wine vinegar"),
    ("chicken", "3 cups low-sodium chicken or vegetable stock or broth"),
    ("tomate", "2 c. à soupe de pâte de tomate"),
    ("poulet", "1 consommé de poulet"),
    ("pepper", "1 tsp white pepper powder"),
    ("diced", "1 yellow onion (peeled and diced)"),     # a note in brackets isn't a name
    ("optional", "1 tsp sugar (optional)"),
    # Review-0289 #3 and #4.
    ("tomate", "1 tasse de sauce tomate"),
    ("soya", "2 c. à soupe de sauce soya"),
    ("balsamique", "2 c. à soupe de vinaigre balsamique"),
    ("poulet", "bouillon poulet"),
    ("chicken", "1 chicken bouillon cube"),
    ("chicken", "2 chicken cubes"),
    # Owner, 2026-12-05: another ingredient than the last word.
    ("butter", "2 tbsp peanut butter"),
    ("butter", "1 cup apple butter"),
    ("butter", "2 tbsp almond or peanut butter"),
    ("beurre", "1 c. à soupe de beurre d'arachide"),
    ("pepper", "1 tsp red pepper flakes"),
    ("piment", "1 c. à thé de flocons de piment"),
    ("chopped", "1 onion, chopped, or 1 shallot"),
    ("egg", "8 oz egg noodles"),
    ("rice", "8 oz rice noodles"),
    # review-0300 #3 and N2.
    ("poulet", "1 cube de bouillon de poulet"),
    ("butter", "1 cup peanut butter chips"),
    ("butter", "12 peanut butter cups"),
])
def test_an_ingredient_not_used(item, line):
    assert not uses(item, line)


def test_score_counts_lines_once_and_leaves_out_optional_and_staples():
    from app import have
    lines = ["2 chicken breasts", "1 cup rice", "1 cup cream or milk", "Salt, to taste", "2 tbsp olive oil",
             "Parsley, for garnish", "1 lime (optional)", "Sauce:", "2 cloves garlic"]
    chosen = have.clean_have(["chicken", "milk", "cream", "lime", "Chicken "])
    assert [label for label, _ in chosen] == ["chicken", "milk", "cream", "lime"]   # repeat dropped
    staples = [have.forms(s) for s in have.DEFAULT_STAPLES]
    r = have.score(lines, chosen, staples)
    # Counted: chicken, rice, cream-or-milk, garlic (salt and oil are
    # staples; parsley and lime aren't needed; "Sauce:" is a heading).
    assert r.uses == ["chicken", "milk", "cream", "lime"]     # the optional lime still counts as used
    assert (r.of, r.others) == (4, 2) and r.share == 0.5        # rice and garlic are the others
    # Staples off: salt and oil are ordinary ingredients.
    off = have.score(lines, chosen, [])
    assert off.others == 4 and off.share == pytest.approx(2 / 6)
    # Neither alternative: one other ingredient, not two.
    assert have.score(["1 cup cream or milk"], have.clean_have(["rice"]), staples).others == 1
    assert have.score([], chosen, staples).share == 0.0


def _recipe(client, title, lines):
    body = {"title": title, "source_type": "manual", "ingredients": [{"raw_line": x} for x in lines],
            "steps": ["Cook."], "tags": []}
    r = client.post("/api/recipes", json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


@pytest.fixture
def kitchen(client):
    sfx = uuid.uuid4().hex[:8]
    made = {
        "garlic-lime": _recipe(client, f"Garlic-lime chicken {sfx}",
                               ["4 chicken thighs", "1 cup rice", "3 cloves garlic", "2 limes", "1 tbsp honey",
                                "Salt, to taste", "2 tbsp oil"]),
        "stir-fry": _recipe(client, f"Chicken broccoli stir-fry {sfx}",
                            ["1 lb chicken breast", "2 cups broccoli florets", "2 cloves garlic", "3 tbsp soy sauce",
                             "1 tbsp cornstarch"]),
        "fried-rice": _recipe(client, f"Chicken fried rice {sfx}",
                              ["2 cups cooked rice", "1 cup chicken", "2 cloves garlic", "2 eggs", "2 green onions",
                               "2 tbsp soy sauce", "1 cup peas", "1 carrot"]),
        "lime-rice": _recipe(client, f"Lime rice {sfx}", ["1 cup rice", "1 lime", "2 cups water"]),
        "cake": _recipe(client, f"Plain cake {sfx}", ["2 cups flour", "1 cup sugar", "2 eggs"]),
    }
    yield sfx, made
    client.post("/api/recipes/batch-delete", headers=H, json={"ids": list(made.values())})
    for rid in made.values():
        client.delete(f"/api/recently-deleted/{rid}", headers=H)


def test_the_list_ranked_by_what_you_have(client, kitchen):
    sfx, made = kitchen
    r = client.get("/api/recipes", params={"q": sfx, "have": ["chicken", "rice", "broccoli", "garlic", "lime"]})
    assert r.status_code == 200, r.text
    got = r.json()
    names = {v: k for k, v in made.items()}
    order = [names[x["id"]] for x in got]
    # 4 used; then 3 used, the stir-fry covering 3 of 5 (60%) before the
    # fried rice's 3 of 8; then lime rice (2 of 2, water a staple). The
    # cake uses none: left out.
    assert order == ["garlic-lime", "stir-fry", "fried-rice", "lime-rice"]
    first = got[0]["have"]
    assert first["uses"] == ["chicken", "rice", "garlic", "lime"] and first["of"] == 5 and first["others"] == 1
    assert got[3]["have"] == {"uses": ["rice", "lime"], "of": 5, "others": 0, "share": 1.0}
    # Without have: no have object, every recipe.
    plain = client.get("/api/recipes", params={"q": sfx}).json()
    assert len(plain) == 5 and all(x["have"] is None for x in plain)


def test_ties_keep_the_order_asked_for(client, kitchen):
    sfx, made = kitchen
    got = client.get("/api/recipes", params={"q": sfx, "have": ["eggs"], "sort": "title", "direction": "asc"}).json()
    # Fried rice (2 eggs of 8 counted lines) and cake (eggs of 1: flour and
    # sugar are staples): the cake's share is larger.
    assert [x["id"] for x in got] == [made["cake"], made["fried-rice"]]


def test_staples_switched_off_and_with_other_filters(client, kitchen):
    sfx, made = kitchen
    try:
        assert client.put("/api/staples", headers=H, json={"enabled": False}).json()["enabled"] is False
        got = client.get("/api/recipes", params={"q": sfx, "have": ["rice", "lime"]}).json()
        lime_rice = next(x for x in got if x["id"] == made["lime-rice"])["have"]
        assert lime_rice["others"] == 1                              # water counts now
    finally:
        client.put("/api/staples", headers=H, json={"enabled": True})
    # With a search too: only what it leaves.
    got = client.get("/api/recipes", params={"q": f"stir-fry {sfx}", "have": ["chicken"]}).json()
    assert [x["id"] for x in got] == [made["stir-fry"]]


def test_a_staple_switched_off_counts_like_any_ingredient(client, kitchen):
    """0310 (owner): one staple off is kept in the list and counts as an
    other ingredient, as all of them do with the switch for them all off."""
    sfx, made = kitchen
    from app import have
    try:
        items = client.get("/api/staples").json()["items"]
        r = client.put("/api/staples", headers=H, json={"items": items, "off": ["Water", "not one"]}).json()
        assert r["off"] == ["water"] and r["items"] == items and r["enabled"] is True
        got = client.get("/api/recipes", params={"q": sfx, "have": ["rice", "lime"]}).json()
        assert next(x for x in got if x["id"] == made["lime-rice"])["have"]["others"] == 1
        # A body with the list but no "off" keeps those still in it off;
        # one dropped from the list goes from "off" too.
        assert client.put("/api/staples", headers=H, json={"items": items}).json()["off"] == ["water"]
        rest = [x for x in items if x != "water"]
        assert client.put("/api/staples", headers=H, json={"items": rest}).json()["off"] == []
        # Reset switches all on again.
        client.put("/api/staples", headers=H, json={"items": items, "off": ["water"]})
        assert client.put("/api/staples", headers=H, json={"reset": True}).json()["off"] == []
    finally:
        client.put("/api/staples", headers=H, json={"items": have.DEFAULT_STAPLES, "off": [], "enabled": True})


def test_have_limits(client):
    assert client.get("/api/recipes", params={"have": [f"i{n}" for n in range(13)]}).status_code == 422
    assert client.get("/api/recipes", params={"have": ["x" * 61]}).status_code == 422
    assert client.get("/api/recipes", params={"have": ["  ", ""]}).status_code == 200    # nothing chosen
    # Chosen, but nothing to match in it: no recipe, not every one (review-0278 #6).
    r = client.get("/api/recipes", params={"have": ["&", "%"]})
    assert r.status_code == 200 and r.json() == []


def test_staples_list(client):
    from app import have
    try:
        body = client.get("/api/staples").json()
        assert body["enabled"] is True and {"salt", "sugar", "flour", "butter", "sel", "beurre"} <= set(body["items"])
        saved = client.put("/api/staples", headers=H, json={"items": ["Salt", "salt ", "", "ghee"]}).json()
        assert saved["items"] == ["Salt", "ghee"]
        r = client.put("/api/staples", headers=H, json={"items": ["x" * 41]})
        assert r.status_code == 400 and r.json()["detail"] == "A staple is at most 40 characters."
        r = client.put("/api/staples", headers=H, json={"items": [f"s{n}" for n in range(101)]})
        assert r.status_code == 400 and r.json()["detail"] == "At most 100 staples."
        r = client.put("/api/staples", headers={**H, "X-App-Lang": "fr"}, json={"items": ["x" * 41]})
        assert r.json()["detail"] == "Un produit de base a au plus 40 caractères."
    finally:
        assert client.put("/api/staples", headers=H, json={"reset": True}).json()["items"] == have.DEFAULT_STAPLES


def test_suggestions(client):
    """Names from the library's own lines, most used first, grouped by
    their stems; a word inside a name too; Recently deleted left out; a
    saved recipe's names offered at once. Made-up names, so other tests'
    recipes don't count."""
    sfx = uuid.uuid4().hex[:6]
    ids = [_recipe(client, f"A {sfx}", ["2 cups qwanzo beans (peeled and qwanzo-diced)", "1 tbsp qwanzo flour",
                                        "2or 3qwanzo onions",
                                        "qwanzo yeast splash vanilla extract branches fresh rosemary"]),
           _recipe(client, f"B {sfx}", ["1 cup qwanzo bean", "Qwanzo beans, to serve"]),
           _recipe(client, f"C {sfx}", ["1 tsp smoked qwanzo"])]
    try:
        get = lambda prefix: client.get("/api/ingredient-names", params={"prefix": prefix}).json()["names"]  # noqa: E731
        # "qwanzo beans" in two recipes (as "qwanzo bean" in one): first,
        # in its most common form; then "qwanzo flour"; "smoked qwanzo"
        # after them, its second word matching.
        # Not a parse's leftovers (an amount, OCR lines run together; review-0278 #9).
        assert get("qwa") == ["qwanzo beans", "qwanzo flour", "smoked qwanzo"]
        assert get("qwanzo f") == ["qwanzo flour"]
        assert client.get("/api/ingredient-names", params={"prefix": ""}).status_code == 422
        rid = _recipe(client, f"D {sfx}", ["1 cup zorbleberries"])
        ids.append(rid)
        assert get("zorb") == ["zorbleberries"]
        client.delete(f"/api/recipes/{rid}", headers=H)
        assert get("zorb") == []
        # Not notes (review-0289 N2): describing words alone, sentences,
        # lists cut at a comma.
        ids.append(_recipe(client, f"E {sfx}", ["1 cup zibbo cream or zibbo milk will work",
                                                 "2 zibbo cloves minced or pressed"]))
        assert set(get("zibbo")) == {"zibbo cloves minced", "zibbo cream"}
        assert "pressed" not in get("pressed")
        # review-0300 N3: comma-list notes, and "of water" is water.
        ids.append(_recipe(client, f"F {sfx}", ["2 cans zibbo beans, such as lima, or great Northern",
                                                 "1 tsp zibbo sauce or zibbo flakes, or both!",
                                                 "3 cups of zibbowater or chicken broth"]))
        names = get("such") + get("both") + get("of ")
        assert not any(n.startswith(("such", "both", "of ")) for n in names), names
        assert "zibbowater" in get("zibbowat")
        # A name starting with "de" keeps it: "demi-glace" isn't "mi-glace"
        # (DeepSeek review of 0301).
        ids.append(_recipe(client, f"G {sfx}", ["2 tbsp demizibbo-glace"]))
        assert get("demizibbo") == ["demizibbo-glace"]
    finally:
        client.post("/api/recipes/batch-delete", headers=H, json={"ids": ids})
        for rid in ids:
            client.delete(f"/api/recently-deleted/{rid}", headers=H)


def test_backup_keeps_the_staples(client):
    import io
    import json
    import os
    import sqlite3
    import zipfile
    try:
        client.put("/api/staples", headers=H, json={"items": ["ghee"], "enabled": False})
        backup = client.get("/api/backup/database.zip").content
        path = f"/tmp/staples-backup-{uuid.uuid4().hex}.db"
        try:
            with zipfile.ZipFile(io.BytesIO(backup)) as zf:
                open(path, "wb").write(zf.read("recipes.db"))
            con = sqlite3.connect(path)
            items, enabled = con.execute("SELECT items, enabled FROM staples").fetchone()
            con.close()
            assert json.loads(items) == ["ghee"] and enabled == 0
        finally:
            os.remove(path)
    finally:
        client.put("/api/staples", headers=H, json={"reset": True, "enabled": True})


def test_irregular_plurals_are_one_chosen_ingredient(client):
    """GPT review of 0322: word_forms() matched "leaves" to "leaf", but the
    repeat check's key didn't, so "bay leaf" and "bay leaves" were two
    chosen ingredients and one line counted for both."""
    from app import have
    for one, many in (("bay leaf", "bay leaves"), ("knife", "knives"), ("chili", "chilies"),
                      ("chile", "chilies"), ("poireau", "poireaux"), ("loaf", "loaves")):
        assert have.stems(one) == have.stems(many), (one, many)
        assert [label for label, _ in have.clean_have([one, many])] == [one]
    for a, b in (("olive", "olives"), ("glass", "glasses"), ("berry", "berries"), ("kiwi", "kiwis")):
        assert have.stems(a) == have.stems(b)
    assert have.stems("leaf") != have.stems("leek") and have.stems("olive") != have.stems("olf")
    r = have.score(["2 bay leaves", "1 onion"], have.clean_have(["bay leaf", "bay leaves"]), [])
    assert r.uses == ["bay leaf"] and r.of == 1


def test_the_names_built_while_a_recipe_changed_arent_kept(client, monkeypatch):
    """review-0329 #3: forget_names() during a build was undone when the
    build stored its list."""
    from app import have
    from app.database import SessionLocal
    rid = client.post("/api/recipes", json={"title": "Names race", "source_type": "manual", "tags": [], "steps": [],
                                            "ingredients": [{"raw_line": "2 cups racing lentils"}]}).json()["id"]
    real = have.read_line
    have.forget_names()

    def read_then_change(raw):
        have.forget_names()
        return real(raw)
    monkeypatch.setattr(have, "read_line", read_then_change)
    with SessionLocal() as db:
        names = have._name_list(db)
    assert "racing lentils" in names and have._names["list"] == []      # answered, not kept
    client.delete(f"/api/recipes/{rid}", headers={"X-Requested-With": "OpenThePantry"})
