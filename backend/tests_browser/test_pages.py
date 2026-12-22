"""What the pages do, in headless Chromium (see conftest.py). Each test
names the patch whose bug it would have caught."""
import io
import json
import re
import uuid
import time
import zipfile

from .conftest import add_recipe, wait_until



def tap_filters(pg):
    """The Filters button, in the drawer since 0268: ☰ first when the drawer
    is closed (a phone)."""
    if pg.evaluate("document.querySelector('#sidebar').getAttribute('data-collapsed') === 'true'"):
        pg.click("#sidebar-toggle")
        wait_until(pg, "document.querySelector('#sidebar').getBoundingClientRect().left >= 0")
    pg.click("#filters-toggle")


def _open_settings(p, url):
    p.page.goto(url)
    p.page.wait_for_selector(".recipe-card, .empty-state, #recipe-list", timeout=10000)
    p.page.click("#settings-toggle")
    p.page.wait_for_selector("#settings-overlay:not([hidden])")


def _password_if_asked(p, password="browser-test-password"):
    pg = p.page
    try:
        pg.wait_for_selector("#admin-overlay:not([hidden])", timeout=3000)
    except Exception:
        return
    if pg.locator("#admin-new").count():
        pg.fill("#admin-new", password)
        pg.fill("#admin-confirm", password)
    else:
        pg.fill("#admin-current", password)
    pg.click("#admin-body button[type=submit]")
    pg.wait_for_selector("#admin-overlay", state="hidden")


def test_list_and_a_recipe_without_a_photo(server, api, page):
    """0082: "null" showed above a recipe without a photo (picker); the
    main recipe view must not either. 0064: no sideways scroll on a phone."""
    r = add_recipe(api, f"Browser soup {uuid.uuid4().hex[:6]}")
    p = page()
    p.page.goto(server["url"])
    p.page.wait_for_selector(f"text={r['title']}")
    assert p.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    p.page.click(f"text={r['title']}")
    p.page.wait_for_selector("#recipe-detail-heading")
    body = p.page.inner_text("#recipe-detail-body")
    assert "null" not in body and "undefined" not in body
    # Scaling (0087): 2x doubles the leading amounts.
    p.page.click(".scale-button[aria-label='Double the quantities']")
    lines = p.page.inner_text(".recipe-ingredients .ingredients-list, .recipe-ingredients ul")
    assert re.search(r"^2 cups flour", lines, re.M) and re.search(r"^4 eggs", lines, re.M)


def test_largest_text_has_no_sideways_scroll(server, api, page):
    """0064: at the largest text size the list scrolled sideways."""
    add_recipe(api, "A rather long recipe title that wraps on a narrow phone screen")
    p = page(width=320)
    p.page.goto(server["url"])
    p.page.wait_for_selector(".recipe-card")
    # The largest step (26px). This set 'recipe-app-text-size', a key the
    # app never reads, so it ran at the default size (fixed in 0112).
    p.page.evaluate("localStorage.setItem('recipe-app-font-size-idx', '6')")
    p.page.reload()
    p.page.wait_for_selector(".recipe-card")
    assert p.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--base-font-size').trim()") == "26px"
    assert p.page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    # The open recipe too: its header wraps (Share goes below the title)
    # rather than pushing the dialog wider than the phone.
    p.page.click("text=A rather long recipe title that wraps on a narrow phone screen >> nth=0")
    p.page.wait_for_selector("#recipe-detail-heading")
    assert p.page.evaluate("(() => { const m = document.getElementById('recipe-detail-modal');"
                           " return m.scrollWidth <= m.clientWidth + 1 && m.getBoundingClientRect().right <= innerWidth + 1; })()")


def test_picker_reader_without_a_photo(server, api, page):
    """0082: the What to eat? reader showed "null" above such a recipe."""
    r = add_recipe(api, f"Picker plain {uuid.uuid4().hex[:6]}", tags=[{"name": "Dinner", "category": "meal_type"}])
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        p.page.goto(f"{server['picker_url']}/#recipe-{r['id']}")
        p.page.wait_for_selector("#reader-overlay:not([hidden]) #reader-body h2, #reader-overlay:not([hidden]) #reader-title")
        text = p.page.inner_text("#reader")
        assert r["title"] in text and "null" not in text and "undefined" not in text
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_settings_groups_and_hidden_buttons(server, page):
    """0098: "Lock now" / "Change password" showed before any settings
    password existed (a class's display beat the hidden attribute)."""
    p = page()
    _open_settings(p, server["url"])
    titles = p.page.locator("#settings-modal .settings-group-title").all_inner_texts()
    assert titles == ["This device", "Recipes", "Server"]
    # 2026-11-26 regrouping (owner): each group's sections, in order.
    sections = p.page.evaluate(
        "[...document.querySelectorAll('#settings-modal .settings-group')].map(g => [...g.querySelectorAll("
        "':scope > .filter-section > .filter-section-title')].map(t => t.textContent.trim()))")
    assert sections == [
        ["Language", "Theme", "Text size", "Recipe list", "Recipe view", "Quick reference", "In season (Quebec)"],
        ["Tags", "Library check", "Learning", "Staples (What can I make with…)", "Backup, restore and import"],
        ["Settings password", "Email ingest", "HTTPS", "What to eat?", "Logs"],
    ]
    # Keep screen awake is part of Recipe view (shown only where it works).
    assert p.page.locator(".filter-section:has(#checkboxes-setting) #wakelock-default").count() == 1
    if "Not set yet" in p.page.inner_text("#admin-lock-status"):
        assert not p.page.is_visible("#admin-change-toggle") and not p.page.is_visible("#admin-lock-now")
    hidden_but_shown = p.page.evaluate(
        "[...document.querySelectorAll('[hidden]')].filter(e => getComputedStyle(e).display !== 'none').map(e => e.id || e.className)")
    assert hidden_but_shown == []


def test_french(server, page):
    p = page(locale="fr")
    _open_settings(p, server["url"])
    assert p.page.locator("#settings-modal .settings-group-title").all_inner_texts() == ["Cet appareil", "Recettes", "Serveur"]
    assert p.page.inner_text("#settings-heading") == "Paramètres"


def test_duplicate_warning_checks_a_title_changed_during_the_check(server, api, page):
    """0094: a title edited while Save's duplicate check ran was saved
    without being checked."""
    existing = add_recipe(api, f"Taken title {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector(".recipe-card")
    pg.click("#add-recipe-fab")
    pg.locator("#add-recipe-body button", has_text="Manual").click()
    pg.fill("#manual-title", f"Unique {uuid.uuid4().hex[:6]}")
    pg.fill("#manual-ingredients", "1 egg")
    pg.fill("#manual-steps", "Boil.")
    pg.locator("#manual-steps").blur()
    pg.wait_for_timeout(500)

    # Each duplicate lookup answers 1.2 s late (done in the page: a route
    # handler that sleeps would block this test too).
    pg.evaluate("""() => { const real = window.fetch; window.fetch = (u, o) => String(u).includes('/api/recipes/duplicates')
        ? new Promise((ok) => setTimeout(() => ok(real(u, o)), 1200)) : real(u, o); }""")
    before = len(api.get("/api/recipes").json())
    pg.locator("#add-recipe-body form button[type=submit]").click()
    pg.wait_for_timeout(300)
    pg.evaluate(f"document.querySelector('#manual-title').value = {existing['title']!r}")
    pg.wait_for_selector(".dup-warning:not([hidden])", timeout=10000)
    assert len(api.get("/api/recipes").json()) == before                       # not saved unchecked
    pg.locator("#add-recipe-body form button[type=submit]").click()            # warned once: a second Save adds it
    pg.wait_for_timeout(3000)
    assert len(api.get("/api/recipes").json()) == before + 1


def test_shared_link_fills_in_but_doesnt_import(server, page):
    """0088: /?share_url= used to submit Add from URL by itself."""
    p = page()
    imports = []
    p.page.on("request", lambda r: imports.append(r.url) if "/api/ingest/url" in r.url else None)
    p.page.goto(server["url"] + "/?share_url=" + "https%3A%2F%2Fexample.com%2Frecipe")
    p.page.wait_for_selector("#url-input")
    assert p.page.input_value("#url-input") == "https://example.com/recipe"
    p.page.wait_for_timeout(800)
    assert imports == []


def test_review_banner_and_looks_right(server, api, page):
    """0092: a recipe saved without review shows the note; Looks right clears it."""
    r = add_recipe(api, f"Unreviewed {uuid.uuid4().hex[:6]}")
    import sqlite3, os
    con = sqlite3.connect(os.path.join(server["data"], "recipes.db"))
    con.execute("UPDATE recipes SET needs_review = 1 WHERE id = ?", (r["id"],))
    con.commit()
    con.close()
    p = page()
    p.page.goto(server["url"] + f"/#recipe-{r['id']}")
    p.page.wait_for_selector(".review-banner")
    p.page.locator(".review-banner button", has_text="Looks right").click()
    p.page.wait_for_selector(".review-banner", state="detached")
    assert api.get(f"/api/recipes/{r['id']}").json()["needs_review"] is False


def test_duplicate_opens_the_copy_in_edit(server, api, page):
    """0095."""
    r = add_recipe(api, f"Original {uuid.uuid4().hex[:6]}")
    p = page()
    p.page.goto(server["url"] + f"/#recipe-{r['id']}")
    p.page.wait_for_selector(".recipe-record-actions")
    p.page.locator(".recipe-record-actions button", has_text="Duplicate").click()
    p.page.wait_for_selector("#edit-title")
    assert p.page.input_value("#edit-title") == f"{r['title']} (copy)"


def test_restore_asks_for_the_password_at_the_check(server, api, page):
    """0099: checking a full backup needs the settings password; an import file doesn't."""
    add_recipe(api, f"Before restore {uuid.uuid4().hex[:6]}")
    backup = api.get("/api/backup/database.zip").content
    p = page()
    pg = p.page
    _open_settings(p, server["url"])
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("recipes/a.json", '{"@type": "Recipe", "name": "Imported in a browser test", '
                                       '"recipeIngredient": ["1 egg"], "recipeInstructions": ["Boil."]}')
    pg.set_input_files("#import-file", files=[{"name": "r.zip", "mimeType": "application/zip", "buffer": out.getvalue()}])
    pg.click("#import-btn")
    pg.wait_for_selector("#import-results li")
    assert pg.is_hidden("#admin-overlay")
    checks = []
    pg.on("request", lambda req: checks.append(req.url) if "/api/backup/restore/check" in req.url else None)
    pg.set_input_files("#import-file", files=[{"name": "b.zip", "mimeType": "application/zip", "buffer": backup}])
    pg.click("#import-btn")
    # DeepSeek review of 0143: the password is asked for before the backup
    # is sent (its list of files names recipes.db), so it's sent once.
    pg.wait_for_selector("#admin-overlay:not([hidden])")
    assert checks == []
    _password_if_asked(p)
    pg.wait_for_selector("#restore-confirm:not([hidden])")
    assert "full backup" in pg.inner_text("#restore-summary")
    assert len(checks) == 1
    pg.click("#restore-cancel")


def test_automatic_backups_switch(server, page):
    """0101: switching on asks for the password, Back up now makes one."""
    p = page()
    pg = p.page
    _open_settings(p, server["url"])
    pg.locator("#auto-backup-box").scroll_into_view_if_needed()
    if not pg.is_checked("#auto-backup-enabled"):
        pg.click("label[for=auto-backup-enabled]")
        _password_if_asked(p)
    wait_until(pg, "document.querySelector('#auto-backup-enabled').checked")
    pg.click("#auto-backup-run")
    wait_until(pg, "document.querySelector('#auto-backup-status').textContent.includes('Last:')", timeout=20)


def test_tag_the_selected_recipes(server, api, page):
    """0108: Select mode -> Tags adds one tag to every selected recipe and
    removes it again; the batch bar fits a 320 px phone."""
    suffix = uuid.uuid4().hex[:6]
    tagged = add_recipe(api, f"Batch tagged {suffix}", tags=[{"name": f"Weeknight{suffix}", "category": "custom"}])
    plain = add_recipe(api, f"Batch plain {suffix}")
    p = page(width=320)
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={plain['title']}")
    pg.click("#select-mode-toggle")
    pg.click(f".recipe-card:has-text('{tagged['title']}')")
    pg.click(f".recipe-card:has-text('{plain['title']}')")
    pg.wait_for_selector("#batch-bar:not([hidden])")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    outside = pg.evaluate("""[...document.querySelectorAll('#batch-bar > *')].filter((n) => {
      const r = n.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth; }).map((n) => n.id)""")
    assert outside == []
    pg.click("#batch-tags-btn")
    pg.wait_for_selector("#batch-tags-overlay:not([hidden])")
    assert pg.inner_text("#batch-tags-count") == "2 recipes selected"
    pg.select_option("#batch-tags-select", label=f"Weeknight{suffix}")
    pg.click("#batch-tags-add")
    wait_until(pg, "document.querySelector('#batch-tags-status').textContent.includes('added to 1 recipe')")
    assert "1 recipe already had it." in pg.inner_text("#batch-tags-status")
    assert [t["name"] for t in api.get(f"/api/recipes/{plain['id']}").json()["tags"]] == [f"Weeknight{suffix}"]
    pg.click("#batch-tags-remove")
    wait_until(pg, "document.querySelector('#batch-tags-status').textContent.includes('removed from 2 recipes')")
    assert api.get(f"/api/recipes/{tagged['id']}").json()["tags"] == []


def test_delete_and_put_back(server, api, page):
    """0109: a deleted recipe waits in Recently deleted (side menu) and can
    be put back from there."""
    r = add_recipe(api, f"Bin browser {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click("#recipe-detail-body button.btn-danger:has-text('Delete recipe')")
    pg.wait_for_selector("#recipe-detail-overlay", state="hidden")
    wait_until(pg, f"!document.body.innerText.includes({r['title']!r}) || !!document.querySelector('.review-filter[aria-controls=bin-overlay]')")
    assert api.get(f"/api/recipes/{r['id']}").status_code == 404
    pg.click("#sidebar-toggle")
    pg.click(".review-filter[aria-controls=bin-overlay]")
    pg.wait_for_selector("#bin-overlay:not([hidden])")
    item = pg.locator(".bin-item", has_text=r["title"])
    assert "gone in 30 days" in item.inner_text()
    item.locator("button", has_text="Put back").click()
    wait_until(pg, "document.querySelector('#bin-status').textContent.startsWith('Put back:')")
    assert api.get(f"/api/recipes/{r['id']}").status_code == 200
    pg.click("#bin-close")
    pg.wait_for_selector(f".recipe-card:has-text('{r['title']}')")


def test_merge_two_recipes(server, api, page):
    """0110: Merge… shows only with two selected; the parts chosen end up
    in one recipe and the other goes to Recently deleted."""
    sfx = uuid.uuid4().hex[:6]
    small = add_recipe(api, f"Merge small {sfx}", servings="2")
    big = add_recipe(api, f"Merge big {sfx}", ingredients=[{"raw_line": "1 cup rice"}, {"raw_line": "2 cups water"},
                                                          {"raw_line": "1 pinch salt"}])
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={big['title']}")
    pg.click("#select-mode-toggle")
    pg.click(f".recipe-card:has-text('{small['title']}')")
    assert pg.is_hidden("#batch-merge-btn")
    pg.click(f".recipe-card:has-text('{big['title']}')")
    pg.click("#batch-merge-btn")
    pg.wait_for_selector("#merge-overlay:not([hidden])")
    # The bigger recipe's ingredients are the default; take the small one's title.
    assert pg.is_checked("input[name=merge-content][value='2']")
    pg.check("input[name=merge-title][value='1']")
    pg.check("input[name=merge-details][value='1']")
    pg.click("#merge-submit")
    pg.wait_for_selector("#merge-overlay", state="hidden")
    merged = api.get(f"/api/recipes/{big['id']}").json()
    assert merged["title"] == small["title"] and merged["servings"] == "2" and len(merged["ingredients"]) == 3
    assert api.get(f"/api/recipes/{small['id']}").status_code == 404
    assert pg.is_hidden("#batch-bar")


def test_library_check(server, api, page):
    """0111: Settings -> Library check lists recipes missing something and
    look-alikes; a title opens the recipe."""
    sfx = uuid.uuid4().hex[:6]
    bare = add_recipe(api, f"Check bare {sfx}", ingredients=[], steps=[])
    add_recipe(api, f"Check twin {sfx}")
    add_recipe(api, f"CHECK TWIN {sfx}")
    p = page()
    pg = p.page
    _open_settings(p, server["url"])
    pg.click("#library-check-btn")
    wait_until(pg, "document.querySelector('#library-check-result').textContent.includes('recipes checked')")
    result = pg.locator("#library-check-result")
    group = result.locator("details", has_text="Without ingredients")
    group.locator("summary").click()
    group.locator("button", has_text=bare["title"]).click()
    pg.wait_for_selector("#settings-overlay", state="hidden")
    wait_until(pg, f"document.querySelector('#recipe-detail-heading')?.textContent === {bare['title']!r}")
    pg.click("#recipe-detail-close")
    pg.click("#settings-toggle")
    dup = pg.locator("#library-check-result details", has_text="Look like the same recipe")
    dup.locator("summary").click()
    assert f"Check twin {sfx}" in dup.inner_text() and f"CHECK TWIN {sfx}" in dup.inner_text()


def test_share_as_image(server, api, page, tmp_path):
    """0113: Share -> Image (JPG) draws the recipe in the page; Download
    saves a 1080 px wide JPEG."""
    from PIL import Image
    r = add_recipe(api, f"Image soup {uuid.uuid4().hex[:6]}", servings="4",
                   steps=["Mix everything in a large bowl until smooth and glossy, about two minutes.", "Bake 20 minutes."])
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click(".share-toggle")
    pg.click("#share-menu button:has-text('Image (JPG)')")
    pg.wait_for_selector("#image-sheet-preview img")
    wait_until(pg, "document.querySelector('#image-sheet-preview img').naturalWidth > 0")
    with pg.expect_download() as dl:
        pg.click("#image-sheet-download")
    path = tmp_path / dl.value.suggested_filename
    dl.value.save_as(path)
    assert path.name.endswith(".jpg")
    with Image.open(path) as im:
        assert im.format == "JPEG" and im.width == 1080 and 600 < im.height < 3000
    # From a card in the list too (its recipe has no ingredients loaded).
    pg.click("#image-sheet-close")
    pg.click("#recipe-detail-close")
    pg.click(f".recipe-card:has-text('{r['title']}') .card-share-btn")
    pg.click("#share-sheet-actions button:has-text('Image (JPG)')")
    wait_until(pg, "document.querySelector('#image-sheet-preview img')?.naturalWidth === 1080")


def test_share_as_image_with_notes(server, api, page, tmp_path):
    """0114: "Include my notes" (off by default) adds the notes to the
    image; it shows only for a recipe that has notes."""
    from PIL import Image
    plain = add_recipe(api, f"Image plain {uuid.uuid4().hex[:6]}")
    r = add_recipe(api, f"Image notes {uuid.uuid4().hex[:6]}")
    api.patch(f"/api/recipes/{r['id']}/notes", json={"notes": "Double the garlic.\nFreezes well for a month."})
    p = page()
    pg = p.page
    pg.goto(server["url"])

    def open_image(title):
        pg.click(f".recipe-card:has-text('{title}') .card-share-btn")
        pg.click("#share-sheet-actions button:has-text('Image (JPG)')")
        wait_until(pg, "document.querySelector('#image-sheet-preview img')?.naturalWidth > 0")
        return pg.evaluate("document.querySelector('#image-sheet-preview img').naturalHeight")

    open_image(plain["title"])
    assert pg.is_hidden(".image-sheet-notes")
    pg.click("#image-sheet-close")
    without = open_image(r["title"])
    assert pg.is_visible(".image-sheet-notes") and not pg.is_checked("#image-sheet-notes")
    pg.check("#image-sheet-notes")
    wait_until(pg, f"document.querySelector('#image-sheet-preview img')?.naturalHeight > {without}")
    with pg.expect_download() as dl:
        pg.click("#image-sheet-download")
    path = tmp_path / "with-notes.jpg"
    dl.value.save_as(path)
    with Image.open(path) as im:
        assert im.height > without


def test_search_with_a_typo(server, api, page):
    """0117: a misspelt word finds the recipe, the page says what it
    searched for, best match comes first, and an ingredient match shows
    where it was."""
    sfx = uuid.uuid4().hex[:4]
    add_recipe(api, f"Plain loaf {sfx}", ingredients=[{"raw_line": "2 cups quorkleberries"}])
    best = add_recipe(api, f"Quorkleberry crumble {sfx}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector(".recipe-card")
    assert pg.input_value("#sort-select") == "created|desc"
    pg.fill("#search-input", "quorkelbery")
    pg.press("#search-input", "Enter")
    wait_until(pg, "!document.querySelector('#search-note').hidden")
    assert "Showing results for" in pg.inner_text("#search-note") and "quorkelbery" in pg.inner_text("#search-note")
    assert pg.input_value("#sort-select") == "relevance|desc"
    titles = pg.locator(".recipe-card-title").all_inner_texts()
    assert titles[0].startswith(best["title"]) and len(titles) == 2
    assert pg.locator(".card-snippet mark").first.inner_text().lower().startswith("quorkleberr")
    pg.click("#search-clear")
    wait_until(pg, "document.querySelector('#search-note').hidden")
    assert pg.input_value("#sort-select") == "created|desc"
    assert pg.locator("#sort-select option[value='relevance|desc']").count() == 0


_FR = {"ingredients": [{"raw_line": "1 tasse de farine"}, {"raw_line": "2 cuillères de beurre"}],
       "steps": ["Faire fondre le beurre dans une poêle.", "Ajouter la farine et cuire 10 minutes environ."]}


def test_edit_recipe_language(server, api, page):
    """0125: Language in Edit recipe shows the guess, and a choice is saved."""
    r = add_recipe(api, f"Crêpes {uuid.uuid4().hex[:6]}", **_FR)
    p = page()
    p.page.goto(server["url"] + f"/#recipe-{r['id']}")
    p.page.locator(".recipe-record-actions button", has_text="Edit recipe").click()
    p.page.wait_for_selector("#edit-language")
    assert p.page.input_value("#edit-language") == ""
    assert p.page.locator("#edit-language option").all_inner_texts() == ["Automatic (Français)", "English", "Français"]
    p.page.select_option("#edit-language", "en")
    p.page.locator("button", has_text="Save changes").click()
    p.page.wait_for_selector("#edit-language", state="detached")
    assert api.get(f"/api/recipes/{r['id']}").json()["language"] == "en"


def test_picker_language_choice(server, api, page):
    """0125: the Language group appears with both languages in the library
    and narrows the pick."""
    sfx = uuid.uuid4().hex[:6]
    tag = {"name": f"Lang{sfx}", "category": "main_ingredient"}
    fr = add_recipe(api, f"Crêpes {sfx}", tags=[tag], **_FR)
    add_recipe(api, f"Pancakes {sfx}", tags=[tag])
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        p.page.goto(server["picker_url"])
        p.page.wait_for_selector("#choices .chip")
        groups = p.page.locator(".chip-group-label").all_inner_texts()
        assert groups[-1] == "Language"
        p.page.locator(".chip", has_text=tag["name"]).click()
        p.page.locator(".chip[lang=fr]", has_text="Français").click()
        for _ in range(3):
            p.page.click("#pick-button")
            p.page.wait_for_selector(".stage-card--result")
            assert fr["title"] in p.page.inner_text("#result-card-slot")
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_print_gives_only_the_chosen_recipe(server, api, page):
    """Claude review of 0138: Print put the whole list before the recipe,
    and from a card printed the recipe last viewed (or only the list)."""
    a = add_recipe(api, f"Print apple {uuid.uuid4().hex[:6]}")
    z = add_recipe(api, f"Print zebra {uuid.uuid4().hex[:6]}")
    pg = page().page
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={a['title']}")
    # Ends in null: an expression that evaluates to a function is called by
    # Playwright's evaluate.
    pg.evaluate("window.__printed = []; window.print = () => window.__printed.push("
                "document.querySelector('#recipe-detail-heading')?.textContent || null); null")
    # View zebra, close it, then Print from apple's card.
    pg.click(f"text={z['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click("#recipe-detail-close")
    pg.wait_for_selector("#recipe-detail-overlay", state="hidden")
    pg.click(f".recipe-card:has-text('{a['title']}') .card-share-btn")
    pg.click("#share-sheet-actions button:has-text('Print')")
    wait_until(pg, "window.__printed.length === 1")
    assert pg.evaluate("window.__printed") == [a["title"]]
    # What the print styles show: the recipe, no list, no controls.
    pg.emulate_media(media="print")
    assert not pg.is_visible("#recipe-list-region") and pg.is_visible("#recipe-detail-heading")
    for sel in ("#recipe-detail-body .card-quick-controls", ".recipe-record-actions", ".photo-controls",
                ".scale-buttons", ".units-disclaimer"):
        assert pg.locator(sel).count() and not pg.is_visible(sel), sel
    # No recipe open: the list prints, the closed dialog's last recipe doesn't.
    pg.emulate_media(media="screen")
    pg.click("#recipe-detail-close")
    pg.emulate_media(media="print")
    assert pg.is_visible("#recipe-list-region") and not pg.is_visible("#recipe-detail-heading")


def test_units_as_written_weights_volumes(server, api, page):
    """0150: Weights shows volumes as grams after scaling and marks a volume
    it has no weight for. 0154: one of As written / Weights / Volumes at a
    time; Volumes shows weights as cups/spoons; kept on this device (0150's
    setting carried over); a small note says conversions are approximate."""
    r = add_recipe(api, f"Browser units {uuid.uuid4().hex[:6]}",
                   ingredients=[{"raw_line": "1 cup flour"}, {"raw_line": "100 g sugar"},
                                {"raw_line": "1 tbsp harissa"}, {"raw_line": "2 eggs"}])
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.evaluate("localStorage.removeItem('recipe-app-units'); localStorage.setItem('recipe-app-weights', '1'); null")
    pg.reload()
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    lines = ".recipe-ingredients .ingredients-list"
    pressed = lambda: [b for b in ("written", "weights", "volumes")
                       if pg.get_attribute(f".units-{b}", "aria-pressed") == "true"]
    assert "approximate" in pg.inner_text(".units-disclaimer")
    # 0150's Weights setting is carried over.
    wait_until(pg, "/^120 g flour/m.test(document.querySelector('.recipe-ingredients .ingredients-list').innerText)")
    assert pressed() == ["weights"]
    text = pg.inner_text(lines)
    assert re.search(r"^100 g sugar$", text, re.M) and re.search(r"^1 tbsp harissa\s*\(as written\)", text, re.M), text
    pg.click(".scale-button[aria-label='Double the quantities']")
    assert re.search(r"^240 g flour", pg.inner_text(lines), re.M)
    pg.click(".scale-button[aria-label='Quantities as written']")
    # Volumes: the weight becomes a volume, the volume stays.
    pg.click(".units-volumes")
    assert pressed() == ["volumes"]
    text = pg.inner_text(lines)
    assert re.search(r"^1/2 cup sugar$", text, re.M) and re.search(r"^1 cup flour$", text, re.M), text
    assert re.search(r"^2 eggs$", text, re.M) and "as written" not in text, text
    pg.reload()
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    wait_until(pg, "/^1\\/2 cup sugar/m.test(document.querySelector('.recipe-ingredients .ingredients-list').innerText)")
    pg.click(".units-written")
    assert pressed() == ["written"]
    text = pg.inner_text(lines)
    assert re.search(r"^1 cup flour", text, re.M) and re.search(r"^100 g sugar", text, re.M) and "as written" not in text


def test_picker_reader_scaling_weights_volumes(server, api, page):
    """0155: What to eat?'s reader has the recipe view's ½ / 1× / 2× and As
    written / Weights / Volumes (amounts.js); Volumes follows the recipe's
    language; the controls aren't printed."""
    r = add_recipe(api, f"Picker units {uuid.uuid4().hex[:6]}", tags=[{"name": "Dinner", "category": "meal_type"}],
                   ingredients=[{"raw_line": "1 cup flour"}, {"raw_line": "100 g sugar"}, {"raw_line": "2 eggs"}],
                   servings="4")
    fr = add_recipe(api, f"Gâteau {uuid.uuid4().hex[:6]}", tags=[{"name": "Dinner", "category": "meal_type"}],
                    ingredients=[{"raw_line": "30 g de beurre"}], language="fr")
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        pg = p.page
        pg.goto(f"{server['picker_url']}/#recipe-{r['id']}")
        pg.wait_for_selector("#reader-overlay:not([hidden]) .units-volumes")
        lines = "#reader .reader-ingredient-list"
        assert "approximate" in pg.inner_text("#reader .units-disclaimer")
        pg.click("#reader .scale-button[aria-label='Double the quantities']")
        text = pg.inner_text(lines)
        assert re.search(r"^2 cups flour", text, re.M) and re.search(r"^4 eggs", text, re.M), text
        assert "8" in pg.inner_text("#reader .scale-note")          # servings 4 -> 8
        pg.click("#reader .units-weights")
        assert re.search(r"^240 g flour", pg.inner_text(lines), re.M)
        pg.click("#reader .scale-button[aria-label='Quantities as written']")
        pg.click("#reader .units-volumes")
        text = pg.inner_text(lines)
        assert re.search(r"^1/2 cup sugar$", text, re.M) and re.search(r"^1 cup flour$", text, re.M), text
        pg.emulate_media(media="print")
        assert not pg.is_visible("#reader .units-buttons") and not pg.is_visible("#reader .units-disclaimer")
        pg.emulate_media(media="screen")
        # The French recipe: tasses and cuillères; the choice was kept.
        pg.goto(f"{server['picker_url']}/#recipe-{fr['id']}")
        pg.reload()
        pg.wait_for_selector("#reader-overlay:not([hidden]) .units-volumes[aria-pressed='true']")
        assert re.search(r"^2 c\. à soupe de beurre$", pg.inner_text(lines), re.M)
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_a_damaged_password_file_is_shown(server, page):
    """DeepSeek review of 0159: a damaged admin-password.json refuses both
    unlock and create (0159); Settings now says so, and how to reset,
    instead of offering a password box that would only refuse."""
    import json as _json
    import os
    import urllib.error
    import urllib.request as _req
    path = os.path.join(server["data"], "admin-password.json")
    kept = path + ".kept-by-test"
    if os.path.exists(path):
        os.replace(path, kept)
    open(path, "w").close()
    try:
        p = page()
        _open_settings(p, server["url"])
        wait_until(p.page, "document.querySelector('#admin-lock-status').innerText.includes('damaged')")
        assert not p.page.is_visible("#admin-lock-actions")
        try:
            _req.urlopen(server["url"] + "/api/logs")
            raise AssertionError("the logs opened")
        except urllib.error.HTTPError as err:
            code, body = err.code, _json.loads(err.read())
        assert code in (401, 403) and (code == 403 or body["damaged"] is True), body
    finally:
        os.remove(path)
        if os.path.exists(kept):
            os.replace(kept, path)


def test_file_inputs_match_the_buttons_and_hints(server, page):
    """0164: the iOS 16px text-field rule also caught file inputs, so "no
    file selected" was the largest text in Restore or import while the
    native button and the hint stayed small. The file name is hint-sized
    and the button is drawn like the Continue button beside it."""
    p = page()
    _open_settings(p, server["url"])
    got = p.page.evaluate("""() => {
      const f = document.getElementById('import-file');
      const px = (el, pseudo) => parseFloat(getComputedStyle(el, pseudo || null).fontSize);
      const btn = getComputedStyle(f, '::file-selector-button');
      const cont = getComputedStyle(document.getElementById('import-btn'));
      const hint = document.querySelector('#import-box .field-hint');
      return {name: px(f), hint: px(hint), button: px(f, '::file-selector-button'),
              cont: px(document.getElementById('import-btn')),
              radius: btn.borderTopLeftRadius === cont.borderTopLeftRadius,
              padding: btn.paddingLeft === cont.paddingLeft};
    }""")
    assert got["name"] <= got["hint"], got
    assert got["button"] == got["cont"] and got["radius"] and got["padding"], got


def test_checkboxes_to_tick_off_a_recipe(server, api, page):
    """Owner's request (0177): Settings -> Recipe view turns checkboxes on
    beside ingredients and steps, to keep track while cooking. Off by
    default. A tick crosses the line out, survives scaling and reopening,
    and "Clear checkboxes" at the bottom of the recipe clears them all."""
    r = add_recipe(api, f"Browser ticks {uuid.uuid4().hex[:6]}",
                   ingredients=[{"raw_line": "1 cup flour"}, {"raw_line": "Sauce:"}, {"raw_line": "2 eggs"}],
                   steps=["Dough:", "Mix.", "Bake 20 minutes."])
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.evaluate("localStorage.clear(); null")
    pg.reload()

    def open_recipe():
        pg.wait_for_selector(f"text={r['title']}")
        pg.click(f"text={r['title']}")
        pg.wait_for_selector("#recipe-detail-heading")

    open_recipe()
    assert pg.locator("#recipe-detail-body .tick-box").count() == 0
    assert pg.locator("#recipe-detail-body .clear-ticks-row").count() == 0
    pg.click("#recipe-detail-close")
    _open_settings(p, server["url"])
    assert not pg.is_checked("#checkboxes-setting")
    pg.click("label[for=checkboxes-setting]")
    pg.click("#settings-close")
    open_recipe()
    boxes = "#recipe-detail-body .tick-box"
    # Two ingredients (not the part name) and two steps.
    assert pg.locator(f".recipe-ingredients {boxes.split()[-1]}").count() == 2
    assert pg.locator(f".recipe-steps {boxes.split()[-1]}").count() == 2
    # 0179: Safari drew the list's own numbers over the boxes until the page
    # was laid out again. The numbers are drawn after the box instead, the
    # box at the same left edge as the ingredients'.
    assert pg.evaluate("getComputedStyle(document.querySelector('.recipe-steps ol')).listStyleType") == "none"
    assert pg.locator(".recipe-steps .step-number").all_inner_texts() == ["1.", "2."]
    edges = pg.evaluate("""(() => {
      const r = (s) => document.querySelector(s).getBoundingClientRect();
      return [r('.recipe-steps .tick-box').right, r('.recipe-steps .step-number').left,
              r('.recipe-steps .step-number').right, r('.recipe-steps .tick-text').left,
              r('.recipe-steps .tick-box').left, r('.recipe-ingredients .tick-box').left];
    })()""")
    assert edges[0] <= edges[1] and edges[2] <= edges[3] and abs(edges[4] - edges[5]) < 1, edges
    # Review of 0179: the steps' part names kept the negative margin that
    # pulled them over the list's indent, and stuck out 19 px; and the list
    # keeps its list role for VoiceOver once its numbering is off.
    part_left = pg.evaluate("document.querySelector('.recipe-steps li.list-part').getBoundingClientRect().left")
    assert abs(part_left - edges[4]) < 1, (part_left, edges[4])
    assert pg.get_attribute(".recipe-steps ol", "role") == "list"
    pg.click(".recipe-ingredients li:has-text('1 cup flour') .tick-row")
    pg.click(".recipe-steps li:has-text('Mix.') .tick-row")
    assert pg.locator("li.is-ticked").count() == 2
    pg.click(".scale-button[aria-label='Double the quantities']")
    assert pg.is_checked(".recipe-ingredients li:has-text('2 cups flour') .tick-box")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pg.reload()
    open_recipe()
    assert pg.locator("li.is-ticked").count() == 2
    pg.click(".clear-ticks-row button")
    assert pg.locator("li.is-ticked").count() == 0
    assert pg.locator(f"{boxes}:checked").count() == 0
    assert pg.evaluate(f"localStorage.getItem('recipe-app-ticks-{r['id']}')") is None
    # Review of 0177: in dark mode the unticked boxes were white squares
    # (no dark color-scheme declared).
    pg.emulate_media(color_scheme="dark")
    assert pg.evaluate(f"getComputedStyle(document.querySelector('{boxes}')).colorScheme") == "dark"
    pg.emulate_media(color_scheme="light")
    # Turned off: no boxes, no button.
    pg.click("#recipe-detail-close")
    _open_settings(p, server["url"])
    pg.click("label[for=checkboxes-setting]")
    pg.click("#settings-close")
    open_recipe()
    assert pg.locator(boxes).count() == 0 and pg.locator(".clear-ticks-row").count() == 0


def test_a_deleted_recipe_takes_its_ticks_with_it(server, api, page):
    """Review of 0177: a deleted recipe's ticks stayed in the browser's
    storage for good."""
    r = add_recipe(api, f"Browser tick bin {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.evaluate("localStorage.setItem('recipe-app-checkboxes', 'true'); null")
    pg.reload()
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click(".recipe-steps li:has-text('Mix.') .tick-row")
    key = f"recipe-app-ticks-{r['id']}"
    assert pg.evaluate(f"localStorage.getItem('{key}')") is not None
    pg.click("#recipe-detail-body button.btn-danger:has-text('Delete recipe')")
    pg.wait_for_selector("#recipe-detail-overlay", state="hidden")
    assert pg.evaluate(f"localStorage.getItem('{key}')") is None


def test_a_failed_batch_delete_keeps_that_recipes_ticks(server, api, page):
    """Review of 0179: a batch delete forgot the ticks of every selected
    recipe, even one the server reported as failed."""
    sfx = uuid.uuid4().hex[:6]
    a, b = add_recipe(api, f"Tick batch A {sfx}"), add_recipe(api, f"Tick batch B {sfx}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.evaluate(f"""localStorage.setItem('recipe-app-ticks-{a["id"]}', '{{"i":[],"s":["0\\u0000Mix."]}}');
                    localStorage.setItem('recipe-app-ticks-{b["id"]}', '{{"i":[],"s":["0\\u0000Mix."]}}'); null""")
    pg.route("**/api/recipes/batch-delete", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"deleted": [a["id"]], "missing": [], "failed": [{"id": b["id"], "error": "x"}], "days": 30})))
    pg.wait_for_selector(f"text={b['title']}")
    pg.click("#select-mode-toggle")
    pg.click(f".recipe-card:has-text('{a['title']}')")
    pg.click(f".recipe-card:has-text('{b['title']}')")
    pg.click("#batch-delete-btn")
    wait_until(pg, f"localStorage.getItem('recipe-app-ticks-{a['id']}') === null")
    assert pg.evaluate(f"localStorage.getItem('recipe-app-ticks-{b['id']}')") is not None


def test_replace_my_library_is_readable_in_dark_mode(server, page):
    """Review of 0179: the restore button had only btn-danger, never the
    app's button style; with 0178's dark color-scheme its background went
    mid-grey, red on grey at 1.7:1."""
    p = page()
    pg = p.page
    pg.emulate_media(color_scheme="dark")
    pg.goto(server["url"])
    ratio = pg.evaluate("""(() => {
      const b = document.querySelector('#restore-go'), cs = getComputedStyle(b);
      const rgb = (c) => c.match(/[\\d.]+/g).slice(0, 3).map(Number);
      const lum = ([r, g, bl]) => [r, g, bl].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
        .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
      let bg = rgb(cs.backgroundColor);
      if (cs.backgroundColor === 'rgba(0, 0, 0, 0)') bg = rgb(getComputedStyle(document.body).backgroundColor);
      const [l1, l2] = [lum(rgb(cs.color)), lum(bg)].sort((x, y) => y - x);
      return (l1 + 0.05) / (l2 + 0.05);
    })()""")
    assert ratio >= 3, ratio


def test_saved_notes_show_on_the_card_without_a_reload(server, api, page):
    """DeepSeek review of 0180: the list draws the notes icon from has_notes,
    and saving notes only updated `notes`, so the icon showed after a
    reload."""
    r = add_recipe(api, f"Browser notes icon {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    card = f".recipe-card:has-text('{r['title']}')"
    pg.wait_for_selector(card)
    assert pg.locator(f"{card} .card-notes-icon").count() == 0
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click(".notes-toggle-btn")
    pg.fill(f"#notes-textarea-{r['id']}", "More garlic.")
    with pg.expect_response(lambda resp: resp.url.endswith(f"/api/recipes/{r['id']}/notes")):
        pg.click("button:has-text('Save notes')")
    pg.click("#recipe-detail-close")
    pg.wait_for_selector(f"{card} .card-notes-icon")


def test_saved_notes_are_shown_as_text_and_edited_only_on_request(server, api, page):
    """Owner, 2026-11-21: saved notes can be read without an editor open;
    Edit opens it, and saving shows the new text."""
    r = add_recipe(api, f"Browser notes view {uuid.uuid4().hex[:6]}")
    api.patch(f"/api/recipes/{r['id']}/notes", json={"notes": "Less salt.\nBake 5 min longer."})
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    toggle, view, editor = ".notes-toggle-btn", f"#notes-view-{r['id']}", f"#notes-editor-{r['id']}"
    assert pg.get_attribute(toggle, "aria-label") == "Show notes"
    pg.click(toggle)
    assert pg.is_visible(view) and pg.is_hidden(editor)
    assert pg.inner_text(f"{view} .notes-view-text") == "Less salt.\nBake 5 min longer."
    assert pg.locator(f"{view} textarea, {view} [contenteditable]").count() == 0
    assert pg.get_attribute(toggle, "aria-expanded") == "true"
    pg.click(toggle)                                        # closes
    assert pg.is_hidden(view) and pg.get_attribute(toggle, "aria-expanded") == "false"
    pg.click(toggle)
    pg.click(f"{view} .notes-edit-btn")
    assert pg.is_hidden(view) and pg.is_visible(editor)
    assert pg.input_value(f"#notes-textarea-{r['id']}") == "Less salt.\nBake 5 min longer."
    pg.click(f"{editor} button:has-text('Cancel')")          # back to the text, unchanged
    assert pg.is_visible(view) and pg.is_hidden(editor)
    assert pg.evaluate("document.activeElement.classList.contains('notes-edit-btn')")   # focus kept
    pg.click(f"{view} .notes-edit-btn")
    pg.fill(f"#notes-textarea-{r['id']}", "Less salt.")
    with pg.expect_response(lambda resp: resp.url.endswith(f"/api/recipes/{r['id']}/notes")):
        pg.click(f"{editor} button:has-text('Save notes')")
    wait_until(pg, f"document.querySelector('{view} .notes-view-text').textContent === 'Less salt.'")
    assert pg.is_visible(view) and pg.is_hidden(editor)
    assert pg.evaluate("document.activeElement.classList.contains('notes-edit-btn')")


def test_add_notes_opens_the_editor_directly(server, api, page):
    r = add_recipe(api, f"Browser notes add {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    assert pg.get_attribute(".notes-toggle-btn", "aria-label") == "Add notes"
    pg.click(".notes-toggle-btn")
    assert pg.is_visible(f"#notes-textarea-{r['id']}") and pg.is_hidden(f"#notes-view-{r['id']}")


def test_a_rating_can_be_cleared_from_the_recipe_view(server, api, page):
    """DeepSeek review of 0180: the recipe view's rating popover could change
    a rating but not take it off; only a card's sheet had "Clear rating"."""
    r = add_recipe(api, f"Browser clear rating {uuid.uuid4().hex[:6]}")
    api.patch(f"/api/recipes/{r['id']}/rating", json={"difficulty_rating": "hard"})
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click("#recipe-detail-body button[aria-label='Set difficulty']")
    pg.click("#recipe-detail-body .rating-popover:not([hidden]) .rating-clear")
    rating_btn = "#recipe-detail-body button[aria-label='Set difficulty']"
    wait_until(pg, f"document.querySelector(\"{rating_btn}\").dataset.hasValue === 'false'")
    assert api.get(f"/api/recipes/{r['id']}").json()["difficulty_rating"] is None
    # Shown only while there is a rating.
    pg.click("#recipe-detail-body button[aria-label='Set difficulty']")
    assert pg.is_hidden("#recipe-detail-body .rating-popover:not([hidden]) .rating-clear")


def test_the_rating_popover_marks_the_new_rating_as_pressed(server, api, page):
    """DeepSeek review of 0181: the options' aria-pressed (what a screen
    reader announces) was set once when the popover was built, so after a
    pick it still named the old rating."""
    r = add_recipe(api, f"Browser pressed rating {uuid.uuid4().hex[:6]}")
    api.patch(f"/api/recipes/{r['id']}/rating", json={"difficulty_rating": "hard"})
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    rating_btn = "#recipe-detail-body button[aria-label='Set difficulty']"
    pg.click(rating_btn)
    pg.click("#recipe-detail-body .rating-popover:not([hidden]) button[data-option='easy']")
    wait_until(pg, f"document.querySelector(\"{rating_btn}\").textContent.includes('Easy')")
    pressed = pg.evaluate("""[...document.querySelectorAll('#recipe-detail-body .rating-popover button[data-option]')]
      .filter((b) => b.closest('.rating-control').querySelector("button[aria-label='Set difficulty']"))
      .map((b) => [b.dataset.option, b.getAttribute('aria-pressed')])""")
    assert dict(pressed) == {"easy": "true", "medium": "false", "hard": "false"}, pressed


def test_check_email_inbox_from_the_add_dialog(server, page):
    """Review of 0185-0189: the + menu's "Check email inbox" called
    runInboxScan, which 0189 left unimported in add_recipe.js, so the click
    threw a ReferenceError. Email import is faked on here, and the scan."""
    p = page()
    pg = p.page
    pg.route("**/api/email-status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"enabled": True})))
    pg.route("**/api/email-settings/scan", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"scanned": 1, "succeeded": 0, "failed": 1, "messages": ["FAILED: test"], "saved": []})))
    pg.goto(server["url"])
    pg.click("#add-recipe-fab")
    pg.click("#add-recipe-body button:has-text('Check email inbox')")
    pg.wait_for_selector("#add-recipe-body .scan-status:has-text('Scanned 1: 0 ingested, 1 failed.')")


def test_the_draft_says_when_only_the_start_was_read(server, page):
    """Reviews of 0174 and 0190: the warning that a very long text was only
    read from its start shows on the draft, before saving."""
    p = page()
    pg = p.page
    draft = {"incomplete": None, "title": "Long", "source_type": "pdf", "servings": None, "raw_text": "x",
             "text_cut": True, "image_path": None, "ingredients": [{"raw_line": "1 egg", "name": "egg"}],
             "steps": [{"text": "Cook."}], "suggested_tags": [], "ocr_used_on_pages": [], "ocr_confidence": None,
             "stored_file": None}
    pg.route("**/api/ingest/pdf", lambda route: route.fulfill(status=200, content_type="application/json",
                                                               body=json.dumps(draft)))
    pg.goto(server["url"])
    pg.click("#add-recipe-fab")
    pg.click("#add-recipe-body button.source-document")
    pg.set_input_files("#pdf-input", files=[{"name": "a.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4"}])
    pg.click("#add-recipe-body button:has-text('Read document')")
    pg.wait_for_selector("#add-recipe-body [role=note]:has-text('Only the start of the text was read')")


def test_a_refused_batch_says_why(server, page):
    """Review of 0199: a batch the server refuses for its shape (one link
    over 2,000 characters) has a list as its detail, and the page showed
    "[object Object]"."""
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click("#add-recipe-fab")
    pg.click("#add-recipe-body button:has-text('URL')")
    pg.click("#add-recipe-body .mode-switch button:has-text('Batch')")
    pg.fill("#url-batch-input", "https://example.com/" + "a" * 2100)
    pg.click("#add-recipe-body button:has-text('Import all')")
    # The results box is the form's last div; reading it would throw while
    # the form had none, so the wait checks for one first.
    last = "[...document.querySelectorAll('#add-recipe-body form > div')].pop()"
    wait_until(pg, f"(({last}) || {{}}).textContent")
    text = pg.evaluate(f"{last}.textContent")
    assert "[object Object]" not in text and "2000" in text.replace(",", ""), text


def _photo_recipe(api, title, colour):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (900, 600), colour).save(buf, "JPEG")
    up = api.post("/api/upload-image", files={"file": ("p.jpg", buf.getvalue(), "image/jpeg")})
    assert up.status_code == 200, up.text
    return add_recipe(api, title, image_path=up.json()["stored_file"])


def test_tiles(server, api, page):
    """Owner, 2026-11-18: a tile view beside titles and photos. Two square
    tiles a row on a phone, the title over the photo, no buttons on a tile
    (a tap opens the recipe), a plain tile for a recipe without a photo,
    and one tile a row at a large text size."""
    sfx = uuid.uuid4().hex[:6]
    _photo_recipe(api, f"Tile soup {sfx}", "#8a5")
    _photo_recipe(api, f"Tile stew with a long title that has to wrap on a tile {sfx}", "#a65")
    add_recipe(api, f"Tile bread {sfx}")
    p = page(width=390)
    _open_settings(p, server["url"])
    p.page.click("#list-style-switch button[data-list-style='tiles']")
    assert p.page.get_attribute("#list-style-switch button[data-list-style='tiles']", "aria-pressed") == "true"
    p.page.click("#settings-close")
    p.page.fill("#search-input", sfx)
    p.page.press("#search-input", "Enter")
    wait_until(p.page, "document.querySelectorAll('.recipe-grid[data-list-style=tiles] .recipe-card').length === 3")
    boxes = p.page.evaluate("""[...document.querySelectorAll('.recipe-card')].map((c) => {
        const r = c.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; })""")
    assert len({b[1] for b in boxes[:2]}) == 1 and boxes[0][0] != boxes[1][0], boxes   # two a row
    assert all(abs(b[2] - b[3]) <= 1 for b in boxes), boxes                           # square
    assert p.page.evaluate("document.querySelectorAll('.recipe-grid .card-quick-controls').length") == 0
    assert p.page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    p.page.click("text=Select")                    # the checkbox in each tile's corner
    corners = p.page.evaluate("""[...document.querySelectorAll('.recipe-card')].map((c) => {
        const b = c.querySelector('.card-select-box').getBoundingClientRect(), r = c.getBoundingClientRect();
        return [Math.round(b.left - r.left), Math.round(b.top - r.top)]; })""")
    assert all(x < 20 and y < 20 for x, y in corners), corners
    p.page.click("text=Select")
    p.page.click(f"text=Tile soup {sfx}")
    p.page.wait_for_selector("#recipe-detail-heading")
    # Kept on reload, and one a row at a large text size.
    p.page.evaluate("localStorage.setItem('recipe-app-font-size-idx', '6')")
    p.page.goto(server["url"])
    p.page.fill("#search-input", sfx)
    p.page.press("#search-input", "Enter")
    wait_until(p.page, "document.querySelectorAll('.recipe-grid[data-list-style=tiles] .recipe-card').length === 3")
    lefts = p.page.evaluate("[...document.querySelectorAll('.recipe-card')].map((c) => Math.round(c.getBoundingClientRect().left))")
    assert len(set(lefts)) == 1, lefts
    p.page.evaluate("localStorage.removeItem('recipe-app-font-size-idx'); localStorage.removeItem('recipe-app-list-style')")


def test_the_old_photos_switch_still_counts(server, api, page):
    """Before tiles, "Show photos" was a switch (recipe-app-show-thumbnails);
    its "off" still shows titles only until a style is chosen."""
    add_recipe(api, f"Switch soup {uuid.uuid4().hex[:6]}")
    p = page()
    p.page.goto(server["url"])
    p.page.evaluate("localStorage.setItem('recipe-app-show-thumbnails', 'false')")
    p.page.reload()
    p.page.wait_for_selector(".recipe-grid")
    assert p.page.get_attribute(".recipe-grid", "data-list-style") == "titles"
    p.page.evaluate("localStorage.removeItem('recipe-app-show-thumbnails')")


def test_a_markdown_file_from_the_document_button(server, page):
    """Owner, 2026-11-18: the PDF button is now Document, with the file
    types under its name, and takes Word, text and Markdown files."""
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click("#add-recipe-fab")
    button = "#add-recipe-body button.source-document"
    assert pg.inner_text(f"{button} .source-type-note") == "PDF / Word / TXT / MD"
    pg.click(button)
    accept = pg.get_attribute("#pdf-input", "accept")
    assert all(t in accept for t in (".pdf", ".docx", ".txt", ".md"))
    md = "# Pantry test pancakes\n\n## Ingredients\n\n- 1 cup flour\n- 2 eggs\n\n## Steps\n\n1. Mix.\n2. Cook.\n"
    pg.set_input_files("#pdf-input", files=[{"name": "p.md", "mimeType": "text/markdown", "buffer": md.encode()}])
    pg.click("#add-recipe-body button:has-text('Read document')")
    pg.wait_for_selector("#add-recipe-body input[value='Pantry test pancakes'], #add-recipe-body :text('Pantry test pancakes')")


def test_a_documents_file_is_kept_and_offered_on_its_recipe(server, api, page):
    """Owner, 2026-12-17: the file a recipe was read from is kept with it
    (originals.py) and offered beside its badges; a document downloads
    under its own name, and a draft not saved leaves nothing."""
    sfx = uuid.uuid4().hex[:6]
    text = f"Kept file pancakes {sfx}\nIngredients\n1 cup flour\n2 eggs\nSteps\nMix everything.\nCook until golden.\n"
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click("#add-recipe-fab")
    pg.click("#add-recipe-body button.source-document")
    pg.set_input_files("#pdf-input", files=[{"name": "card.txt", "mimeType": "text/plain", "buffer": text.encode()}])
    pg.click("#add-recipe-body button:has-text('Read document')")
    pg.click("#add-recipe-body button:has-text('Save recipe')")
    wait_until(pg, "document.querySelector('#add-recipe-overlay').hidden")
    rid = next(r["id"] for r in api.get("/api/recipes", params={"q": sfx}).json())
    try:
        pg.goto(server["url"] + f"/#recipe-{rid}")
        link = ".recipe-detail-badges a.badge-original"
        pg.wait_for_selector(link)
        assert pg.inner_text(link).startswith("Original text file")
        assert pg.get_attribute(link, "title") == "card.txt" and pg.get_attribute(link, "target") is None
        with pg.expect_download() as got:
            pg.click(link)
        assert got.value.suggested_filename == "card.txt"
        assert open(got.value.path(), encoding="utf-8").read() == text
    finally:
        api.delete(f"/api/recipes/{rid}")
        api.delete(f"/api/recently-deleted/{rid}")


def test_a_tag_tapped_twice_leaves_its_recipes_out(server, api, page):
    """Owner, 2026-11-18: any filter can show only its recipes or leave
    them out. A tag goes off → in → out → off; "out" is marked and named
    as such, and the list loses that tag's recipes."""
    sfx = uuid.uuid4().hex[:6]
    tag = f"Leftout{sfx}"
    add_recipe(api, f"Kept soup {sfx}")
    add_recipe(api, f"Dropped soup {sfx}", tags=[{"name": tag, "category": "custom"}])
    p = page()
    p.page.goto(server["url"])
    p.page.fill("#search-input", sfx)
    p.page.press("#search-input", "Enter")
    wait_until(p.page, "document.querySelectorAll('.recipe-card').length === 2")
    button = f"button.tag-node:has-text('{tag}')"
    # The side menu is a drawer at this width; the button is pressed as a tap would.
    tap = lambda: p.page.eval_on_selector(button, "b => b.click()")
    tap()
    wait_until(p.page, "document.querySelectorAll('.recipe-card').length === 1")
    assert p.page.get_attribute(button, "data-filter") == "in"
    assert "Dropped soup" in p.page.inner_text(".recipe-card")
    tap()
    wait_until(p.page, "document.querySelectorAll('.recipe-card').length === 1"
                       " && document.querySelector('.recipe-card').textContent.includes('Kept soup')")
    assert p.page.get_attribute(button, "data-filter") == "out"
    assert p.page.get_attribute(button, "aria-label") == f"{tag}: left out"
    assert p.page.get_attribute(button, "aria-pressed") == "true"
    assert "line-through" in p.page.eval_on_selector(button, "b => getComputedStyle(b).textDecorationLine")
    tap()
    wait_until(p.page, "document.querySelectorAll('.recipe-card').length === 2")
    assert p.page.get_attribute(button, "data-filter") == "off"


def test_search_tips_beside_the_search_box(server, page):
    """Owner, 2026-11-18: an (i) by the search box explains what it
    understands; hover with a mouse, tap on a phone; Escape and a tap
    elsewhere close it."""
    p = page()
    p.page.goto(server["url"])
    toggle, box = "#search-help-toggle", "#search-help"
    t = p.page.locator(toggle).bounding_box()
    s = p.page.locator("#search-input").bounding_box()
    assert s["x"] <= t["x"] and t["x"] + t["width"] <= s["x"] + s["width"] + 1    # inside the box
    assert p.page.is_hidden(box)
    p.page.hover(toggle)
    assert p.page.is_visible(box)
    text = p.page.inner_text(box)
    assert "-word" in text and "chick" in text and "twice" in text
    p.page.mouse.move(0, 0)
    wait_until(p.page, "document.querySelector('#search-help').hidden")
    p.page.click(toggle)                       # a click keeps it open
    p.page.mouse.move(0, 0)
    assert p.page.is_visible(box) and p.page.get_attribute(toggle, "aria-expanded") == "true"
    p.page.keyboard.press("Escape")
    assert p.page.is_hidden(box)
    p.page.click(toggle)
    p.page.click("h1, header", position={"x": 2, "y": 2})
    assert p.page.is_hidden(box)
    # The clear X sits beside it, not under it.
    p.page.fill("#search-input", "soup")
    c = p.page.locator("#search-clear").bounding_box()
    assert c["x"] + c["width"] <= t["x"] + 1
    # In a phone's width the tips stay on screen.
    p.page.set_viewport_size({"width": 360, "height": 740})
    p.page.click(toggle)
    b = p.page.locator(box).bounding_box()
    assert b["x"] >= 0 and b["x"] + b["width"] <= 360


def test_in_season_filter(server, api, page):
    """Owner, 2026-11-18: opt-in (Settings → Filters, per device) and
    named as Quebec's; then Filters → Season (Quebec), tri-state like the
    other filters, sends this device's month."""
    sfx = uuid.uuid4().hex[:6]
    add_recipe(api, f"Squash soup {sfx}", ingredients=[{"raw_line": "1 butternut squash"}, {"raw_line": "1 onion"}])
    add_recipe(api, f"Mushroom toast {sfx}", ingredients=[{"raw_line": "2 cups sliced mushrooms"}])
    p = page()
    p.page.clock.set_fixed_time("2026-10-15T12:00:00")     # squash is in season in October
    chip = "button.season-filter"
    cards = "document.querySelectorAll('.recipe-card')"

    def search():
        p.page.fill("#search-input", sfx)
        p.page.press("#search-input", "Enter")
        wait_until(p.page, f"{cards}.length === 2")

    def toggle_setting():
        p.page.click("#settings-toggle")
        p.page.wait_for_selector("#settings-overlay:not([hidden])")
        p.page.click("label[for='season-setting']")
        p.page.click("#settings-close")

    p.page.goto(server["url"])
    search()
    tap_filters(p.page)
    assert p.page.locator(chip).count() == 0              # off until turned on
    tap_filters(p.page)
    toggle_setting()
    tap_filters(p.page)
    assert p.page.inner_text(chip) == "In season in Quebec in October"
    p.page.click(chip)
    wait_until(p.page, f"{cards}.length === 1 && {cards}[0].textContent.includes('Squash soup')")
    p.page.click(chip)
    wait_until(p.page, f"{cards}.length === 1 && {cards}[0].textContent.includes('Mushroom toast')")
    assert p.page.get_attribute(chip, "data-filter") == "out"
    p.page.click(chip)
    wait_until(p.page, f"{cards}.length === 2")
    # Kept on this device; turning it off drops a filter in use.
    assert p.page.evaluate("localStorage.getItem('recipe-app-season-filter')") == "true"
    p.page.click(chip)
    wait_until(p.page, f"{cards}.length === 1")
    tap_filters(p.page)
    toggle_setting()
    wait_until(p.page, f"{cards}.length === 2")
    assert p.page.evaluate("localStorage.getItem('recipe-app-season-filter')") == "false"


def test_a_time_filter_tapped_twice_leaves_its_recipes_out(server, api, page):
    """DeepSeek review of 0215: the hour chip goes off → in → out → off;
    "out" leaves out exactly the hour shown, even after a finer step was
    picked under it, and the finer steps are offered only for "in"."""
    sfx = uuid.uuid4().hex[:6]
    add_recipe(api, f"Quick eggs {sfx}", actual_cook_time="00:00:15")
    add_recipe(api, f"Slow ribs {sfx}", actual_cook_time="00:03:00")
    add_recipe(api, f"Untimed salad {sfx}")
    p = page()
    p.page.goto(server["url"])
    p.page.fill("#search-input", sfx)
    p.page.press("#search-input", "Enter")
    cards = "document.querySelectorAll('.recipe-card')"
    titles = f"[...{cards}].map((c) => c.querySelector('h2, h3').textContent).join('|')"
    wait_until(p.page, f"{cards}.length === 3")
    tap_filters(p.page)
    hour = ".time-filter-row:not(.sub) button.filter-chip:text-is('≤ 1h')"
    p.page.click(hour)
    wait_until(p.page, f"{cards}.length === 1")
    assert "Quick eggs" in p.page.evaluate(titles)
    p.page.click(".time-filter-row.sub button.filter-chip:text-is('≤ 20m')")    # a finer step
    wait_until(p.page, f"{cards}.length === 1")
    p.page.click(hour)
    wait_until(p.page, f"{cards}.length === 2 && !({titles}).includes('Quick eggs')")
    assert p.page.get_attribute(hour.replace(":text-is('≤ 1h')", "[data-filter='out']"), "aria-label") == "≤ 1h: left out"
    assert p.page.locator(".time-filter-row.sub").count() == 0
    p.page.click(".time-filter-row:not(.sub) button.filter-chip[data-filter='out']")
    wait_until(p.page, f"{cards}.length === 3")


TIME_PHRASES = {
    "chicken under 30 min": [30, "chicken"],
    "less than 1 hour soup": [60, "soup"],
    "in 1h30": [90, ""],
    "45 minutes or less": [45, ""],
    "up to 2 hrs": [120, ""],
    "in 1.5 hours": [90, ""],
    "1 hour and 15 minutes max": [75, ""],
    "moins de 30 min poulet": [30, "poulet"],
    "pâtes en 1 h 15": [75, "pâtes"],
    "20 min ou moins": [20, ""],
    "jusqu'à 40 minutes": [40, ""],
    "≤45min": [45, ""],
    # review-0329: in words, and minutes after a long hour unit need theirs.
    "under an hour": [60, ""],
    "under half an hour": [30, ""],
    "moins d'une heure": [60, ""],
    "moins d'1 heure": [60, ""],
    "en une demi-heure": [30, ""],
    "under 1 hour 2 eggs": [60, "2 eggs"],
    "1 hr 15 max": [75, ""],
    # Not a limit: a title's "5 minute", no unit, a word left out, nothing.
    "5 minute fudge": None,
    "30 mussels": None,
    "under 30": None,
    "soup -under 30 min": None,
    "in 0 min": None,
    "in a pinch": None,
}


def test_a_time_limit_in_the_search_box_sets_the_time_filter(server, api, page):
    """Owner, 2026-12-17: "under 30 min" or « moins de 30 min » sets the
    Cook time filter instead of being searched as words. It counts the time
    you logged (owner's choice), so an untimed recipe is left out, as with
    the filter's own buttons; the limit gets its own chip in the drawer."""
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector("#recipe-list-region")
    got = pg.evaluate("(cases) => Object.fromEntries(cases.map((c) => {"
                      " const r = window.OTP_AMOUNTS.timeLimit(c); return [c, r && [r.minutes, r.rest]]; }))",
                      list(TIME_PHRASES))
    assert got == TIME_PHRASES

    sfx = uuid.uuid4().hex[:6]
    add_recipe(api, f"Quick eggs {sfx}", actual_cook_time="00:00:15")
    add_recipe(api, f"Weeknight pasta {sfx}", actual_cook_time="00:00:40")
    add_recipe(api, f"Untimed salad {sfx}")
    cards = "document.querySelectorAll('.recipe-card')"
    pg.fill("#search-input", f"{sfx} under 30 min")
    pg.press("#search-input", "Enter")
    wait_until(pg, f"{cards}.length === 1 && {cards}[0].textContent.includes('Quick eggs')")
    assert pg.input_value("#search-input") == sfx
    assert pg.inner_text("#clear-filters-btn") == "Clear filters (2)"      # the search and the time
    tap_filters(pg)
    chip = ".time-filter-row.sub button.filter-chip[aria-pressed='true']"
    assert pg.inner_text(chip) == "≤ 30m"
    pg.click(chip)                                     # back to the hour: pasta (40 min) too
    wait_until(pg, f"{cards}.length === 2")


def test_more_like_this_opens_a_similar_recipe(server, api, page):
    """Owner, 2026-12-17: at the foot of a recipe, the recipes most like it
    (similar.py), with what they share; a title opens it in place."""
    sfx = uuid.uuid4().hex[:6]
    spice = f"berbere{sfx}"
    lines = lambda *xs: [{"raw_line": x} for x in xs]                  # noqa: E731
    a = add_recipe(api, f"Misir wat {sfx}", ingredients=lines("2 cups red lentils", f"2 tbsp {spice}", "1 onion"))
    b = add_recipe(api, f"Doro wat {sfx}", ingredients=lines("6 chicken legs", f"3 tbsp {spice}", "2 onions"))
    # Others, as in a library: in one of two recipes, what they share would
    # be common to the whole library, and worth little (similar.py).
    others = [add_recipe(api, f"Other {i} {uuid.uuid4().hex[:6]}") for i in range(4)]
    try:
        p = page()
        pg = p.page
        pg.goto(server["url"] + f"/#recipe-{a['id']}")
        pg.wait_for_selector(".more-like-this li")
        first = ".more-like-this li:first-child"
        assert pg.inner_text(f"{first} a") == b["title"]
        assert pg.inner_text(f"{first} .field-hint") == f"Shares: {spice}, onion"
        pg.click(f"{first} a")
        wait_until(pg, f"document.querySelector('#recipe-detail-heading')?.textContent === {b['title']!r}")
        pg.wait_for_selector(".more-like-this li")
        assert pg.inner_text(".more-like-this li:first-child a") == a["title"]
    finally:
        for r in (a, b, *others):
            api.delete(f"/api/recipes/{r['id']}")


def test_unsaved_notes_survive_closing_with_the_notes_button(server, api, page):
    """Claude review of 0228: since 0227, closing the editor with the Notes
    button threw away what was typed. It stays, and the editor reopens with
    it; Cancel is what puts the saved notes back."""
    r = add_recipe(api, f"Browser notes draft {uuid.uuid4().hex[:6]}")
    api.patch(f"/api/recipes/{r['id']}/notes", json={"notes": "Saved."})
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    toggle, view, editor = ".notes-toggle-btn", f"#notes-view-{r['id']}", f"#notes-editor-{r['id']}"
    textarea = f"#notes-textarea-{r['id']}"
    pg.click(toggle)
    pg.click(f"{view} .notes-edit-btn")
    pg.fill(textarea, "Saved. Plus a draft.")
    pg.click(toggle)                                    # closes, not saved
    assert pg.is_hidden(editor) and pg.is_hidden(view)
    pg.click(toggle)                                    # back in the editor, draft kept
    assert pg.is_visible(editor) and pg.input_value(textarea) == "Saved. Plus a draft."
    pg.click(f"{editor} button:has-text('Cancel')")
    assert pg.inner_text(f"{view} .notes-view-text") == "Saved."
    pg.click(f"{view} .notes-edit-btn")
    assert pg.input_value(textarea) == "Saved."


# The open chart's shown text: without the hidden other unit (.ref-alt,
# there for the search: review-0248 #5).
_SHOWN = ("(() => { const c = document.querySelector('#reference-body').cloneNode(true);"
          " c.querySelectorAll('.ref-alt').forEach((n) => n.remove()); return c.textContent; })()")


def _body_text(pg):
    """The open chart's shown text, with the no-break spaces as plain spaces."""
    return pg.evaluate(_SHOWN).replace("\xa0", " ")


def _open_chart(pg, chart, toggle="#topbar-ref-toggle", menu="#topbar-ref-menu"):
    pg.click(toggle)
    pg.click(f"{menu} button[data-chart={chart}]")
    pg.wait_for_selector("#reference-overlay:not([hidden]) .ref-sources")


def test_quick_reference_from_the_top_bar_and_a_recipe(server, api, page):
    """0233: three charts in a dialog, from the top bar and from a recipe,
    with roasting times in lb and kg and temperatures in °F unless °C is
    chosen (owner, 2026-11-23). Escape closes the menu or the dialog, never
    the recipe under them."""
    r = add_recipe(api, f"Browser roast {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector("#topbar-ref-toggle")
    # A phone: the ⋮ menu, with Feeds in it (0256).
    assert pg.get_attribute("#topbar-ref-toggle", "aria-label") == "More options"
    pg.click("#topbar-ref-toggle")
    assert pg.locator("#topbar-ref-menu button").all_inner_texts() == [
        "Baking substitutions", "Cooking substitutions", "Meat cooking times"]
    assert pg.is_hidden("#topbar-menu-picker")                 # What to eat? is off
    assert pg.is_visible("#topbar-menu-feeds") and pg.is_visible("#topbar-menu-head")
    pg.click("#topbar-ref-menu button[data-chart=meat]")
    pg.wait_for_selector("#reference-overlay:not([hidden]) .ref-sources")
    assert pg.inner_text("#reference-heading") == "Meat cooking times"
    text = _body_text(pg)
    for shown in ("4–6 lb (1.8–2.7 kg)", "23–25 min/lb (51–55 min/kg)", "145°F medium-rare", "160°F medium",
                  "1¼–1½ h", "½–1½ lb (230–680 g)", "18–24 oz (510–680 g)", "425–450°F",
                  "Already fully cooked", "Health Canada", "FoodSafety.gov"):
        assert shown in text, shown
    assert not re.search(r"\d ?°C", text)
    # Health Canada's own table, group by group.
    assert pg.locator(".ref-table-2 tr", has_text="Fish").first.inner_text().replace("\xa0", " ").endswith("158°F")
    assert "180°F" in pg.locator(".ref-table-2 tr", has_text="Whole bird").first.inner_text()
    assert pg.evaluate("(() => { const m = document.querySelector('#reference-modal'); return m.scrollWidth <= m.clientWidth; })()")
    pg.click(".ref-units button[data-unit=C]")                 # °C, remembered on this device
    wait_until(pg, _SHOWN + ".includes('63°C')")
    text = _body_text(pg)
    assert "63°C medium-rare" in text and "218–232°C" in text and not re.search(r"\d ?°F", text)
    assert pg.evaluate("localStorage.getItem('recipe-app-reference-temperature')") == "C"
    pg.click(".ref-switch button[data-chart=cooking]")
    wait_until(pg, "document.querySelector('#reference-heading').textContent === 'Cooking substitutions'")
    wait_until(pg, "!!document.querySelector('#reference-body .ref-subs')")
    text = _body_text(pg)
    assert "cook it to 74°C; ground beef to 71°C" in text and "Saskatchewan Health Authority" in text
    pg.click(".ref-units button[data-unit=F]")
    wait_until(pg, _SHOWN + ".includes('165°F')")
    pg.keyboard.press("Escape")
    assert pg.is_hidden("#reference-overlay")
    assert pg.evaluate("document.activeElement.id") == "topbar-ref-toggle"

    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click(".recipe-aids .ref-toggle")
    pg.keyboard.press("Escape")                                 # the menu, not the recipe
    assert pg.is_hidden(".ref-menu") and pg.is_visible("#recipe-detail-heading")
    _open_chart(pg, "baking", ".recipe-aids .ref-toggle", ".recipe-aids .ref-menu")
    assert "¼ tsp (1 mL) baking soda + ½ tsp (2 mL) cream of tartar" in _body_text(pg)
    pg.keyboard.press("Escape")                                 # the dialog, not the recipe
    assert pg.is_hidden("#reference-overlay") and pg.is_visible("#recipe-detail-heading")


def test_quick_reference_turned_off_in_settings(server, api, page):
    """0233: on by default; Settings -> This device turns it off on this device,
    in the top bar and in recipes."""
    r = add_recipe(api, f"Browser no charts {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page

    def flip():
        _open_settings(p, server["url"])
        pg.click("label[for='quick-reference-setting']")
        pg.click("#settings-close")

    _open_settings(p, server["url"])
    assert pg.is_checked("#quick-reference-setting")
    pg.click("#settings-close")
    flip()
    # On a phone the ⋮ menu stays for Feeds (0256), without the charts.
    pg.click("#topbar-ref-toggle")
    assert pg.is_visible("#topbar-menu-feeds")
    assert pg.is_hidden("#topbar-menu-head") and pg.locator("#topbar-ref-menu button:visible").count() == 0
    pg.keyboard.press("Escape")
    assert pg.evaluate("localStorage.getItem('recipe-app-quick-reference')") == "false"
    wide = page(width=1280).page                                # from 48rem: no button at all
    wide.goto(server["url"])
    wide.evaluate("localStorage.setItem('recipe-app-quick-reference', 'false')")   # its own context
    wide.reload()
    wide.wait_for_selector("#feeds-link")
    wait_until(wide, "!!document.querySelector('#topbar-ref')")
    assert wide.is_hidden("#topbar-ref") and wide.is_visible("#feeds-link")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    assert pg.is_hidden(".recipe-aids .ref-wrap")
    pg.click("#recipe-detail-close")
    flip()
    assert pg.is_visible("#topbar-ref-toggle")


def test_quick_reference_shares_its_menu_with_what_to_eat_on_a_phone(server, api, page):
    """0233 (owner, 2026-11-23, Option B): a button each left the search box
    88 px wide at 320 px and crushed the search button, so on a phone What
    to eat? moves into the charts' menu under ⋮. From 48rem both stay
    labelled buttons."""
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page(width=320)
        pg = p.page
        pg.goto(server["url"])
        wait_until(pg, "document.querySelector('#topbar-ref')?.classList.contains('is-merged')")
        assert pg.is_hidden("#picker-link") and pg.is_hidden("#feeds-link")
        assert pg.get_attribute("#topbar-ref-toggle", "aria-label") == "More options"
        assert pg.evaluate("document.querySelector('#search-input').getBoundingClientRect().width") >= 100
        assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
        pg.click("#topbar-ref-toggle")
        assert pg.is_visible("#topbar-menu-picker") and pg.is_visible("#topbar-menu-head")
        # Feeds under What to eat?, then the charts.
        order = pg.evaluate("[...document.querySelectorAll('#topbar-ref-menu > *')].filter((n) => n.offsetParent)"
                            ".map((n) => n.id || n.dataset.chart)")
        assert order == ["topbar-menu-picker", "topbar-menu-feeds", "topbar-menu-head", "baking", "cooking", "meat"]
        assert pg.inner_text("#topbar-menu-picker .menu-sub") == "Picks a random recipe"
        assert pg.get_attribute("#topbar-menu-picker", "href").startswith(server["picker_url"])

        wide = page(width=1280)
        wpg = wide.page
        wpg.goto(server["url"])
        wpg.wait_for_selector("#picker-link")
        wait_until(wpg, "!!document.querySelector('#topbar-ref-toggle')")
        assert wpg.is_visible("#picker-link") and wpg.is_visible("#feeds-link")
        assert not wpg.evaluate("document.querySelector('#topbar-ref').classList.contains('is-merged')")
        assert wpg.inner_text("#topbar-ref-toggle") == "Quick reference"
        wpg.click("#topbar-ref-toggle")
        assert wpg.is_hidden("#topbar-menu-picker")
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_quick_reference_in_french(server, page):
    """0233: the charts in Quebec French, decimals with a comma and the
    hours written "1 h 15"."""
    p = page(locale="fr")
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector("#topbar-ref-toggle")
    assert pg.get_attribute("#topbar-ref-toggle", "aria-label") == "Plus d'options"
    assert pg.text_content("#topbar-menu-head") == "Aide-mémoire"
    _open_chart(pg, "meat")
    assert pg.inner_text("#reference-heading") == "Temps de cuisson des viandes"
    text = _body_text(pg)
    for shown in ("4 à 6 lb (1,8 à 2,7 kg)", "1 h 15 à 1 h 30", "145 °F mi-saignant", "Santé Canada",
                  "Températures de cuisson sécuritaires"):
        assert shown in text, shown
    pg.click(".ref-switch button[data-chart=baking]")
    wait_until(pg, "!!document.querySelector('#reference-body .ref-subs')")
    assert "¼ c. à thé (1 mL) de bicarbonate de soude" in _body_text(pg)


def test_quick_reference_search(server, page):
    """0235 (owner): a search box above the charts. Every word must be in an
    entry or a title above it, accents and case aside; parts with nothing
    left are hidden; with nothing in the open chart, the charts that have
    something are offered."""
    p = page()
    pg = p.page
    pg.goto(server["url"])
    _open_chart(pg, "meat")

    def visible(selector):
        return pg.evaluate(f"[...document.querySelectorAll('{selector}')].filter((n) => n.offsetParent).length")

    total = visible("#reference-body .ref-entry")
    # A title: the lamb section's 4 rows, and Health Canada's 3 under "Beef, veal and lamb".
    pg.fill("#reference-search", "LAMB")
    wait_until(pg, "document.querySelector('#reference-found').textContent === '7 matches'")
    assert visible("#reference-body .ref-entry") == 7
    assert pg.is_hidden("#reference-body .ref-block[data-title='Beef']")
    assert pg.is_visible("#reference-body .ref-block[data-title='Beef, veal and lamb']")
    assert pg.is_visible("#reference-body .ref-sources")      # sources and notes stay
    pg.fill("#reference-search", "fish")                     # Health Canada's table
    wait_until(pg, "document.querySelector('#reference-found').textContent === '2 matches'")   # fish, shellfish
    pg.fill("#reference-search", "whole bird")
    wait_until(pg, "document.querySelector('#reference-found').textContent === '2 matches'")
    pg.fill("#reference-search", "160 °F")                   # a temperature, spaced or not (°F by default)
    wait_until(pg, "/matches/.test(document.querySelector('#reference-found').textContent)")
    assert pg.is_visible("#reference-body .ref-block[data-title='Pork']")      # 71°C
    assert pg.is_hidden("#reference-body .ref-block[data-title='Poultry']")   # 74°C and 82°C
    # review-0248 #5: the unit not shown is found too, and the intro folds
    # away while searching, so the matches come right under the box.
    pg.fill("#reference-search", "74°C")
    wait_until(pg, "/matches?/.test(document.querySelector('#reference-found').textContent)")
    assert pg.is_visible("#reference-body .ref-block[data-title='Poultry']")
    assert pg.is_hidden("#reference-body .ref-block[data-title='Pork']")
    assert visible("#reference-body .ref-intro") == 0
    pg.fill("#reference-search", "")
    wait_until(pg, "document.querySelector('#reference-found').textContent === ''")
    assert visible("#reference-body .ref-intro") > 0
    pg.fill("#reference-search", "")
    wait_until(pg, "document.querySelector('#reference-found').textContent === ''")
    assert visible("#reference-body .ref-entry") == total
    pg.fill("#reference-search", "lamb")                     # the search follows a switch
    pg.click(".ref-switch button[data-chart=cooking]")
    wait_until(pg, "document.querySelector('#reference-heading').textContent === 'Cooking substitutions'")
    wait_until(pg, "document.querySelector('#reference-found').textContent.startsWith('Nothing in this chart matches.')")
    assert pg.locator(".ref-elsewhere").all_inner_texts() == ["Meat cooking times (7)"]
    pg.click(".ref-switch button[data-chart=meat]")
    wait_until(pg, "document.querySelector('#reference-heading').textContent === 'Meat cooking times'")

    pg.fill("#reference-search", "tamari")                   # not about meat
    wait_until(pg, "!!document.querySelector('.ref-elsewhere')")
    assert pg.inner_text("#reference-found").startswith("Nothing in this chart matches.")
    assert pg.locator(".ref-elsewhere").all_inner_texts() == ["Cooking substitutions (1)"]
    pg.click(".ref-elsewhere")
    wait_until(pg, "document.querySelector('#reference-heading').textContent === 'Cooking substitutions'")
    wait_until(pg, "document.querySelector('#reference-found').textContent === '1 match'")
    assert pg.evaluate("document.activeElement.id") == "reference-search"   # review-0248 #5
    assert "Soy sauce" in pg.locator("#reference-body .ref-entry:not([hidden])").inner_text()
    pg.click(".ref-switch button[data-chart=baking]")         # the search follows to another chart
    wait_until(pg, "document.querySelector('#reference-heading').textContent === 'Baking substitutions'")
    pg.fill("#reference-search", "buttermilk")
    wait_until(pg, "document.querySelector('#reference-found').textContent === '2 matches'")   # buttermilk, yogurt
    pg.keyboard.press("Escape")
    _open_chart(pg, "baking")
    assert pg.input_value("#reference-search") == ""           # cleared for the next look
    assert visible("#reference-body .ref-entry") == 21

    fr = page(locale="fr").page
    fr.goto(server["url"])
    _open_chart(fr, "baking")
    fr.fill("#reference-search", "creme sure")               # Crème sure, without its accent
    wait_until(fr, "/résultat/.test(document.querySelector('#reference-found').textContent)")
    assert "Crème sure" in fr.locator("#reference-body .ref-entry:not([hidden])").first.inner_text()
    # "160°F" typed without a space finds the French "160 °F" (DeepSeek review of 0235).
    fr.click(".ref-switch button[data-chart=meat]")
    fr.fill("#reference-search", "160°F")
    wait_until(fr, "/résultats/.test(document.querySelector('#reference-found').textContent)")
    assert fr.is_visible("#reference-body .ref-block[data-title='Porc']")


def test_picker_share_menu(server, api, page):
    """Owner, 2026-11-28: What to eat?'s recipe view has the main app's share
    options (Print, Download PDF/HTML/JSON, Image (JPG), Copy as text), not
    Email PDF. Over plain http, Copy as text uses the copy command."""
    r = add_recipe(api, f"Picker share {uuid.uuid4().hex[:6]}", tags=[{"name": "Dinner", "category": "meal_type"}])
    api.patch(f"/api/recipes/{r['id']}/notes", json={"notes": "A share note"})
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        pg = p.page
        # As over plain http on the network (localhost counts as secure):
        # no clipboard API; the copied text is kept.
        p.context.add_init_script(
            "Object.defineProperty(window, 'isSecureContext', { value: false });"
            "window.__copied = [];"
            "document.execCommand = (cmd) => { if (cmd === 'copy') window.__copied.push(document.activeElement.value);"
            " return true; };")
        pg.goto(f"{server['picker_url']}/#recipe-{r['id']}")
        pg.wait_for_selector("#reader-overlay:not([hidden]) #reader-share")
        pg.click("#reader-share")
        items = pg.locator("#reader-share-menu button").all_inner_texts()
        assert items == ["Print", "Download PDF", "Download HTML", "Download JSON (schema.org)",
                         "Image (JPG)", "Copy as text"]
        assert pg.evaluate("document.activeElement.textContent") == "Print"
        pg.keyboard.press("Escape")                            # the menu closes, the recipe stays
        assert pg.is_hidden("#reader-share-menu") and pg.is_visible("#reader")
        # Download PDF (notes asked; the dialog is accepted): a .pdf, the page stays.
        pg.click("#reader-share")
        with pg.expect_download() as dl:
            pg.click("#reader-share-menu button:has-text('Download PDF')")
        assert dl.value.suggested_filename.endswith(".pdf")
        # Copy as text
        pg.click("#reader-share")
        pg.click("#reader-share-menu button:has-text('Copy as text')")
        assert pg.evaluate("document.activeElement.id") == "reader-share"   # GPT review of 0244
        wait_until(pg, "window.__copied.length === 1")
        copied = pg.evaluate("window.__copied[0]")
        assert copied.startswith(r["title"]) and "- 1 cup flour" in copied and "2. Bake 20 minutes." in copied
        # Image (JPG): drawn, Download ready, notes offered; Escape closes it back to Share.
        pg.click("#reader-share")
        pg.click("#reader-share-menu button:has-text('Image (JPG)')")
        pg.wait_for_selector("#image-sheet-preview img")
        assert pg.is_enabled("#image-sheet-download") and pg.is_visible(".image-sheet-notes")
        pg.keyboard.press("Escape")
        assert pg.is_hidden("#image-sheet-overlay") and pg.is_visible("#reader")
        assert pg.evaluate("document.activeElement.id") == "reader-share"
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_no_print_in_an_ios_home_screen_app(server, api, page):
    """Owner, 2026-11-28: window.print() does nothing in a Home Screen web
    app on iOS (navigator.standalone), so neither app offers Print there."""
    r = add_recipe(api, f"No print {uuid.uuid4().hex[:6]}", tags=[{"name": "Dinner", "category": "meal_type"}])
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        pg = p.page
        p.context.add_init_script("Object.defineProperty(navigator, 'standalone', { value: true });")
        pg.goto(f"{server['picker_url']}/#recipe-{r['id']}")
        pg.wait_for_selector("#reader-overlay:not([hidden]) #reader-share")
        pg.click("#reader-share")
        items = pg.locator("#reader-share-menu button").all_inner_texts()
        assert "Print" not in items and "Download PDF" in items
        pg.goto(server["url"])
        pg.wait_for_selector(f"text={r['title']}")
        pg.click(f".recipe-card:has-text('{r['title']}') .card-share-btn")
        items = pg.locator("#share-sheet-actions button").all_inner_texts()
        assert "Print" not in items and "Download PDF" in items
        # An iPad asking for desktop sites (iPadOS 13+): a Mac with a touch
        # screen in a standalone window; a Mac's own web app still prints.
        # DeepSeek review of 0244.
        for touch, has_print in ((5, False), (0, True)):
            q = page()
            q.context.add_init_script(
                "Object.defineProperty(navigator, 'platform', { value: 'MacIntel' });"
                f"Object.defineProperty(navigator, 'maxTouchPoints', {{ value: {touch} }});"
                "const mm = window.matchMedia.bind(window);"
                "window.matchMedia = (q) => q === '(display-mode: standalone)'"
                " ? { matches: true, media: q, addEventListener() {}, removeEventListener() {} } : mm(q);")
            q.page.goto(f"{server['picker_url']}/#recipe-{r['id']}")
            q.page.wait_for_selector("#reader-overlay:not([hidden]) #reader-share")
            q.page.click("#reader-share")
            assert ("Print" in q.page.locator("#reader-share-menu button").all_inner_texts()) is has_print, touch
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_a_card_shares_the_whole_recipe(server, api, page):
    """GPT review of 0244: a card holds the list's short form of a recipe.
    Copy as text fetches the whole recipe; Download PDF and Email PDF offer
    the notes (has_notes) as the recipe page does. Focus goes back to the
    recipe page's Share button after an item."""
    r = add_recipe(api, f"Card share {uuid.uuid4().hex[:6]}")
    api.patch(f"/api/recipes/{r['id']}/notes", json={"notes": "A card note"})
    p = page()
    pg = p.page
    p.context.add_init_script(
        "Object.defineProperty(window, 'isSecureContext', { value: false });"
        "window.__copied = [];"
        "document.execCommand = (cmd) => { if (cmd === 'copy') window.__copied.push(document.activeElement.value);"
        " return true; };")
    asked = []
    pg.on("dialog", lambda d: asked.append(d.message))
    pg.goto(server["url"])
    card = f".recipe-card:has-text('{r['title']}')"
    pg.wait_for_selector(card)
    pg.click(f"{card} .card-share-btn")
    pg.click("#share-sheet-actions button:has-text('Copy as text')")
    wait_until(pg, "window.__copied.length === 1")
    copied = pg.evaluate("window.__copied[0]")
    assert "- 1 cup flour" in copied and "2. Bake 20 minutes." in copied
    pg.click(f"{card} .card-share-btn")
    with pg.expect_download():
        pg.click("#share-sheet-actions button:has-text('Download PDF')")
    assert any("notes" in m for m in asked), asked
    # The recipe page's Share menu: focus back on its button.
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click(".share-toggle")
    with pg.expect_download():
        pg.click("#share-menu button:has-text('Download HTML')")
    assert pg.evaluate("document.activeElement.classList.contains('share-toggle')")


def test_the_page_stays_put_behind_a_dialog(server, api, page):
    """Owner, 2026-11-28: on an iPhone the text cursor was drawn below the
    field being edited in a dialog. While a dialog is open the page behind
    it is pinned (fixed at its scroll position); closing the last one puts
    it back where it was."""
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector("#add-recipe-fab")
    pg.evaluate("document.body.appendChild(Object.assign(document.createElement('div'), "
                "{ style: 'height: 3000px' })); window.scrollTo(0, 600); null")
    assert pg.evaluate("window.scrollY") == 600
    pg.click("#add-recipe-fab")
    pg.wait_for_selector("#add-recipe-modal:not([hidden])")
    assert pg.evaluate("getComputedStyle(document.body).position") == "fixed"
    assert pg.evaluate("document.body.style.top") == "-600px"
    assert pg.evaluate("window.scrollY") == 0                    # nothing behind to scroll
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#add-recipe-modal", state="hidden")
    assert pg.evaluate("getComputedStyle(document.body).position") == "static"
    assert pg.evaluate("window.scrollY") == 600
    # Classic scrollbars (DeepSeek review of 0245): padding takes the
    # scrollbar's place so the page doesn't shift sideways. Headless
    # Chromium's scrollbars take no room, so one 17px wide is simulated.
    pg.evaluate("Object.defineProperty(document.documentElement, 'clientWidth',"
                " { configurable: true, get: () => window.innerWidth - 17 }); null")
    pg.click("#add-recipe-fab")
    pg.wait_for_selector("#add-recipe-modal:not([hidden])")
    assert pg.evaluate("document.body.style.paddingRight") == "17px"
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#add-recipe-modal", state="hidden")
    assert pg.evaluate("document.body.style.paddingRight") == ""


def test_a_card_copies_in_the_tap_on_a_secure_page(server, api, page):
    """GPT review of 0246: Safari lets a page write to the clipboard only
    during the tap. A card's Copy as text on a secure page starts the write
    in the tap, with the text to come, even while the recipe still loads."""
    r = add_recipe(api, f"Tap copy {uuid.uuid4().hex[:6]}")
    p = page()
    pg = p.page
    p.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=server["url"])
    # The whole recipe takes 1.5 s to arrive; the order of the clipboard
    # write and its arrival is logged.
    p.context.add_init_script(
        "window.__log = [];"
        "const w = navigator.clipboard.write.bind(navigator.clipboard);"
        "navigator.clipboard.write = (items) => { window.__log.push('write'); return w(items); };"
        "const f = window.fetch;"
        "window.fetch = async (...a) => { const one = /\\/api\\/recipes\\/\\d+$/.test(String(a[0]));"
        " if (one) await new Promise((ok) => setTimeout(ok, 1500));"
        " const res = await f(...a); if (one) window.__log.push('loaded'); return res; };")
    pg.goto(server["url"])
    card = f".recipe-card:has-text('{r['title']}')"
    pg.wait_for_selector(card)
    pg.click(f"{card} .card-share-btn")
    pg.click("#share-sheet-actions button:has-text('Copy as text')")
    wait_until(pg, "window.__log.includes('loaded') && window.__log.includes('write')")
    assert pg.evaluate("window.__log.indexOf('write') < window.__log.indexOf('loaded')")
    wait_until(pg, "[...document.querySelectorAll('[aria-live]')].some((n) => n.textContent.includes('copied'))")
    copied = pg.evaluate("navigator.clipboard.readText()")
    assert copied.startswith(r["title"]) and "- 1 cup flour" in copied and "2. Bake 20 minutes." in copied
    # The recipe page has the whole recipe: its text is written at once,
    # in the tap (DeepSeek review of 0247).
    pg.evaluate("navigator.clipboard.writeText(''); window.__log = []; null")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    pg.click(".share-toggle")
    pg.click("#share-menu button:has-text('Copy as text')")
    wait_until(pg, "[...document.querySelectorAll('[aria-live]')].some((n) => n.textContent.includes('copied'))")
    copied = pg.evaluate("navigator.clipboard.readText()")
    assert copied.startswith(r["title"]) and "- 1 cup flour" in copied and "2. Bake 20 minutes." in copied
    assert "write" not in pg.evaluate("window.__log")    # writeText, not the deferred write


def test_a_printed_recipe_runs_onto_more_pages(server, api, page):
    """GPT review of 0246: a recipe is printed with its dialog open, and the
    page behind a dialog is pinned; on paper it flows as usual, so a long
    recipe takes several pages."""
    r = add_recipe(api, f"Long print {uuid.uuid4().hex[:6]}",
                   steps=[f"Step number {i}: stir the pot slowly and taste it again." for i in range(1, 121)])
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    assert pg.evaluate("document.documentElement.classList.contains('modal-open')")
    pdf = pg.pdf()
    from pypdf import PdfReader
    pages = PdfReader(io.BytesIO(pdf)).pages
    assert len(pages) >= 3
    # Page 1 starts with the recipe, not an empty page (review-0248 #1);
    # its first line, so a title wrapped onto two lines still counts
    # (DeepSeek review of 0249).
    first = pages[0].extract_text().strip().split("\n")[0].strip()
    assert first and r["title"].startswith(first), first



def test_review_0248_recipe_view(server, api, page):
    """review-0248: Escape closes an open menu, not the recipe (#3); Edit
    opens at the top of its form with focus on its heading (#6); "Recipe
    updated." isn't replaced by "N recipes found" (#2); an empty search
    has its own message (N5)."""
    r = add_recipe(api, f"Review view {uuid.uuid4().hex[:6]}",
                   steps=[f"Step {i}: a long line to make the recipe scroll a good way down." for i in range(1, 40)])
    p = page()
    pg = p.page
    pg.set_viewport_size({"width": 390, "height": 844})
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    for opener, menu in ((".share-toggle", "#share-menu"),
                         ("#recipe-detail-body .rating-control button[aria-expanded]", "#recipe-detail-body .rating-popover")):
        pg.click(opener)
        assert pg.is_visible(menu)
        pg.keyboard.press("Escape")
        assert pg.is_hidden(menu) and pg.is_visible("#recipe-detail-heading"), menu
        assert pg.evaluate("document.activeElement.getAttribute('aria-expanded')") == "false", menu
    # Edit from the foot of the recipe.
    pg.evaluate("document.querySelector('#recipe-detail-modal').scrollTop = 100000; null")
    pg.click("button:has-text('Edit recipe')")
    pg.wait_for_selector("#edit-title")
    assert pg.evaluate("document.querySelector('#recipe-detail-modal').scrollTop") == 0
    assert pg.evaluate("document.activeElement.id") == "recipe-detail-heading"
    # Save: the announcement stays.
    pg.evaluate("window.__said = []; new MutationObserver(() => window.__said.push("
                "document.querySelector('#status-region').textContent)).observe("
                "document.querySelector('#status-region'), { childList: true, characterData: true, subtree: true }); null")
    pg.click("#recipe-detail-body button:has-text('Save')")
    wait_until(pg, "window.__said.includes('Recipe updated.')")
    pg.wait_for_timeout(600)
    assert pg.evaluate("document.querySelector('#status-region').textContent") == "Recipe updated."
    # Delete: "Moved to Recently deleted…" stays too (DeepSeek review of 0249).
    pg.evaluate("window.__said = []; null")
    pg.click("#recipe-detail-body button:has-text('Delete')")
    wait_until(pg, "window.__said.some((t) => t.startsWith('Moved to Recently deleted'))")
    pg.wait_for_timeout(600)
    assert pg.evaluate("document.querySelector('#status-region').textContent").startswith("Moved to Recently deleted")
    pg.fill("#search-input", "zzzqqqnothing")
    pg.press("#search-input", "Enter")
    wait_until(pg, "!!document.querySelector('.empty-state')")
    assert pg.inner_text(".empty-state") == "No recipes match. Change the search or the filters."


_EMOJI = re.compile("[\U0001F000-\U0001FFFF⌀-⏿☀-➿⭐]")


def test_line_icons_and_a_scan_behind_a_proxy(server, api, page):
    """Owner, 2026-11-28: line icons in place of emoji (review-0248 N4), and
    the light version of #8: Check email inbox says up front that a batch
    email takes minutes, and an answer that isn't the app's (a proxy giving
    up) says the scan may still be running."""
    r = add_recipe(api, f"Icons {uuid.uuid4().hex[:6]}")
    api.patch(f"/api/recipes/{r['id']}/notes", json={"notes": "A note"})   # the card's notes icon
    p = page()
    pg = p.page
    pg.route("**/api/email-status", lambda route: route.fulfill(json={"enabled": True}))
    pg.route("**/api/email-settings/scan", lambda route: route.fulfill(
        status=504, content_type="text/html", body="<html><body>Gateway Timeout</body></html>"))
    pg.goto(server["url"])
    pg.wait_for_selector(f"text={r['title']}")
    assert not _EMOJI.search(pg.inner_text("#search-form, .recipe-card"))
    assert pg.locator("#search-form button[type=submit] svg.line-icon").count() == 1
    assert pg.locator(f".recipe-card:has-text('{r['title']}') .card-notes-icon svg").count() == 1
    # The recipe's rating, time, difficulty and notes buttons.
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")
    controls = pg.inner_text("#recipe-detail-body .rating-controls, #recipe-detail-body .notes-toggle-btn")
    assert not _EMOJI.search(controls), controls
    for name in ("star", "clock", "gauge", "note"):
        assert pg.locator(f"#recipe-detail-body svg.icon-{name}").count() >= 1, name
    pg.keyboard.press("Escape")
    # The Add dialog's sources, and the scan.
    pg.click("#add-recipe-fab")
    pg.wait_for_selector(".source-type-picker button:has-text('Check email inbox')")
    assert not _EMOJI.search(pg.inner_text(".source-type-picker"))
    for name in ("link", "document", "camera", "pen", "inbox"):
        assert pg.locator(f".source-type-picker svg.icon-{name}").count() == 1, name
    pg.click(".source-type-picker button:has-text('Check email inbox')")
    wait_until(pg, "document.querySelector('.scan-status').textContent.includes('may still be running')")


def test_grouping_and_filters_are_in_the_drawer(server, page):
    """Owner, 2026-12-04: above the list only sort and Select (and Clear
    filters while filtering); grouping and Filters in the ☰ drawer. On a
    phone, Filters closes the drawer to show the panel, and closing the
    panel puts the focus on ☰."""
    p = page()
    pg = p.page
    pg.set_viewport_size({"width": 390, "height": 844})
    pg.goto(server["url"])
    pg.wait_for_selector("#recipe-list-region")
    assert pg.evaluate("!!document.querySelector('#sidebar .grouping-toggle')"
                       " && !!document.querySelector('#sidebar #filters-toggle')")
    shown = pg.evaluate("[...document.querySelectorAll('.toolbar-row button, .toolbar-row select')]"
                        ".filter((e) => e.offsetParent).map((e) => e.id)")
    assert shown == ["sort-select", "select-mode-toggle"]
    tap_filters(pg)
    pg.wait_for_selector("#filter-panel:not([hidden])")
    assert pg.get_attribute("#sidebar", "data-collapsed") == "true"
    assert pg.evaluate("document.activeElement.id") == "filter-panel-title"
    pg.click(".filter-panel-close")
    pg.wait_for_selector("#filter-panel", state="hidden")
    assert pg.evaluate("document.activeElement.id") == "sidebar-toggle"
    # Closed, the drawer is out of the tab order (review-0278 #4).
    assert pg.evaluate("document.querySelector('#sidebar').inert") is True
    reached = []
    for _ in range(25):
        pg.keyboard.press("Tab")
        reached.append(pg.evaluate("document.activeElement.closest('#sidebar') ? 'drawer' : ''"))
    assert "drawer" not in reached
    pg.click("#sidebar-toggle")
    assert pg.evaluate("document.querySelector('#sidebar').inert") is False


TIME_CASES = {"5": "5 min", "25": "25 min", "60": "1 h", "85": "1 h 25 min", "PT20M": "20 min",
              "pt1h15m": "1 h 15 min", "PT2H": "2 h", "P1DT2H": "26 h", "PT90S": "2 min",
              "1 hr 20 min": "1 hr 20 min", "overnight": "overnight", "PT": "PT", "0": "0", " 30 ": "30 min",
              # Half minutes up, in both (GPT review of 0271: Python's round() went to even).
              "PT30S": "1 min", "PT150S": "3 min", "PT1M30S": "2 min"}


def test_times_are_shown_with_their_unit(server, page, api):
    """Owner, 2026-12-04: "Prep: 5" had no unit. A bare number of minutes
    or an ISO 8601 time reads "5 min", "1 h 15 min", in the recipe view (and
    the feed preview, share image, export: the same rule, amounts.js and
    export.py); text typed by hand stays as typed."""
    from app.export import readable_time
    assert {k: readable_time(k) for k in TIME_CASES} == TIME_CASES
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector("#recipe-list-region")
    got = pg.evaluate("(cases) => Object.fromEntries(cases.map((c) => [c, window.OTP_AMOUNTS.readableTime(c)]))",
                      list(TIME_CASES))
    assert got == TIME_CASES
    r = add_recipe(api, f"Timed stew {uuid.uuid4().hex[:6]}", prep_time="5", cook_time="PT1H15M", total_time="about 2 hours")
    try:
        pg.goto(server["url"] + f"/#recipe-{r['id']}")
        pg.wait_for_selector("#recipe-detail-heading")
        meta = pg.inner_text("#recipe-detail-body .recipe-meta")
        assert "Prep: 5 min" in meta and "Cook: 1 h 15 min" in meta and "Total: about 2 hours" in meta
    finally:
        api.delete(f"/api/recipes/{r['id']}")


def test_the_title_has_the_width_on_a_phone(server, page, api):
    """On a phone the recipe's title is below Share and ×, as wide as the
    dialog, not a narrow column beside them (owner, 2026-12-04)."""
    r = add_recipe(api, f"French Onion Eggs (Egg and Onion Skillet) {uuid.uuid4().hex[:6]}")
    try:
        p = page()
        pg = p.page
        pg.set_viewport_size({"width": 390, "height": 844})
        pg.goto(server["url"] + f"/#recipe-{r['id']}")
        pg.wait_for_selector("#recipe-detail-heading")
        title = pg.evaluate("(() => { const b = document.querySelector('#recipe-detail-heading').getBoundingClientRect();"
                            " return [b.top, b.width]; })()")
        share = pg.evaluate("document.querySelector('#recipe-detail-body .share-menu-wrap').getBoundingClientRect().bottom")
        body = pg.evaluate("document.querySelector('#recipe-detail-body .recipe-detail').getBoundingClientRect().width")
        # All the width but the × column (the header sits beside its float).
        assert title[0] >= share and title[1] >= body - 40
    finally:
        api.delete(f"/api/recipes/{r['id']}")


def test_what_can_i_make_with(server, api, page):
    """What can I make with… (0278): from the ☰ drawer, chips typed or
    picked from the library's own names; the list ranked by how many of
    them each recipe uses, each card saying which; the sort menu says so;
    kept on this device; Clear."""
    sfx = uuid.uuid4().hex[:6]
    add_recipe(api, f"Garlic lime chicken {sfx}", ingredients=[
        {"raw_line": "4 vrombat thighs"}, {"raw_line": "1 cup qwilla rice"}, {"raw_line": "2 limes"},
        {"raw_line": "1 tbsp honey"}, {"raw_line": "Salt, to taste"}])
    add_recipe(api, f"Plain qwilla {sfx}", ingredients=[{"raw_line": "1 cup qwilla rice"}, {"raw_line": "2 cups water"}])
    add_recipe(api, f"Toast {sfx}", ingredients=[{"raw_line": "2 slices bread"}])
    p = page()
    pg = p.page
    cards = "document.querySelectorAll('.recipe-card')"
    pg.goto(server["url"])
    pg.fill("#search-input", sfx)
    pg.press("#search-input", "Enter")
    wait_until(pg, f"{cards}.length === 3")
    if pg.evaluate("document.querySelector('#sidebar').getAttribute('data-collapsed') === 'true'"):
        pg.click("#sidebar-toggle")
        wait_until(pg, "document.querySelector('#sidebar').getBoundingClientRect().left >= 0")
    pg.click("#have-toggle")
    pg.wait_for_selector("#have-panel:not([hidden])")
    assert pg.get_attribute("#sidebar", "data-collapsed") == "true"
    assert pg.evaluate("document.activeElement.id") == "have-input"
    # A suggestion from the library's own names, picked with the keyboard.
    pg.type("#have-input", "qwi")
    pg.wait_for_selector("#have-suggestions:not([hidden]) li")
    assert pg.inner_text("#have-suggestions li") == "qwilla rice"
    pg.keyboard.press("ArrowDown")
    assert pg.get_attribute("#have-input", "aria-activedescendant") == "have-suggestion-0"
    pg.keyboard.press("Enter")
    wait_until(pg, f"{cards}.length === 2")
    # Nothing to match: not a chip (review-0278 #6).
    pg.type("#have-input", "&,")
    assert pg.locator(".have-chip").count() == 1
    assert pg.input_value("#have-input") == ""
    # Typed, with a comma.
    pg.type("#have-input", "lime,")
    wait_until(pg, f"{cards}.length === 2 && {cards}[0].textContent.includes('Garlic lime chicken')")
    assert pg.locator(".have-chip").all_inner_texts() == ["qwilla rice", "lime"]
    first = pg.inner_text(".recipe-card .card-have")
    assert first == "Uses 2 of your 2: qwilla rice, lime · 50% of the recipe · 2 other ingredients"
    assert pg.inner_text(".recipe-card:nth-child(2) .card-have") == "Uses 1 of your 2: qwilla rice · 100% of the recipe · nothing else"
    assert pg.input_value("#sort-select") == "have" and pg.is_disabled("#sort-select")
    assert "Clear filters (2)" in pg.inner_text("#clear-filters-btn")
    # Kept on this device.
    pg.reload()
    pg.wait_for_selector("#have-panel:not([hidden]) .have-chip")
    assert pg.locator(".have-chip").count() == 2
    # A chip removed, then Clear.
    pg.click(".have-chip-remove[aria-label='Remove lime']")
    wait_until(pg, "document.querySelectorAll('.have-chip').length === 1")
    pg.click("#have-clear")
    pg.wait_for_selector("#have-panel", state="hidden")
    wait_until(pg, f"!document.querySelector('.card-have') && !document.querySelector('#sort-select').disabled")
    assert pg.evaluate("localStorage.getItem('recipe-app-have')") == "[]"
    p.check_clean()


def test_staples_in_settings(server, api, page):
    """Settings → Recipes → Staples: the switch for them all (0278); since
    0310 (owner) a box and a closed "Your staples (n)" of rows, each with a
    switch and an ×, as the feed rules; the default list back."""
    p = page()
    pg = p.page
    status = "document.querySelector('#staples-editor .toggle-list-status').textContent"
    texts = "#staples-editor .toggle-list-text"
    try:
        api.put("/api/staples", json={"items": ["salt", "butter"], "enabled": True})
        pg.goto(server["url"])
        pg.click("#settings-toggle")
        pg.wait_for_selector("#settings-overlay:not([hidden])")
        pg.wait_for_selector("#staples-editor .toggle-list-details:not([hidden])")
        assert pg.is_checked("#staples-enabled")
        assert pg.inner_text("#staples-editor .toggle-list-details > summary") == "Your staples (2)"
        assert not pg.is_visible("#staples-editor .toggle-list")
        pg.fill("#staples-input", "ghee, Salt")
        pg.press("#staples-input", "Enter")
        wait_until(pg, f"{status} === 'Staple saved.'")
        pg.click("#staples-editor .toggle-list-details > summary")
        assert pg.locator(texts).all_inner_texts() == ["salt", "butter", "ghee"]
        # One off: kept, not counted as on hand (the server's list says so).
        pg.click("#staples-editor .toggle-list-switch[aria-label='Count butter as on hand']")
        wait_until(pg, f"{status} === 'butter counts like any ingredient.'")
        assert api.get("/api/staples").json()["off"] == ["butter"]
        pg.click("#staples-editor .toggle-list-remove[aria-label='Delete the staple ghee']")
        wait_until(pg, f"{status} === 'Deleted the staple ghee.'")
        assert pg.locator(texts).all_inner_texts() == ["salt", "butter"]
        # The switch for them all, as before.
        pg.click("label[for='staples-enabled']")
        wait_until(pg, f"{status} === 'Staples count like any ingredient.'")
        pg.click("#staples-reset")
        wait_until(pg, f"{status} === 'The default staples are back.'")
        assert "butter" in pg.locator(texts).all_inner_texts()
        assert pg.locator("#staples-editor .toggle-list-off").count() == 0
        p.check_clean()
    finally:
        api.put("/api/staples", json={"reset": True, "enabled": True})


def test_picker_leave_out_season_and_not_this_one(server, api, page):
    """0282 (owner): a chip tapped twice leaves its recipes out; In season
    (the device's month); Not this one hides a recipe on this device, the
    Hidden list brings it back; the French Home Screen name."""
    sfx = uuid.uuid4().hex[:6]
    tag = {"name": f"Pick{sfx}", "category": "main_ingredient"}
    fish = {"name": "Fish", "category": "main_ingredient"}
    keep = add_recipe(api, f"Strawberry tart {sfx}", tags=[tag], ingredients=[{"raw_line": "2 cups strawberries"}])
    add_recipe(api, f"Cod bake {sfx}", tags=[tag, fish], ingredients=[{"raw_line": "1 lb cod"}])
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        pg = p.page
        from datetime import datetime
        pg.clock.set_fixed_time(datetime(2026, 7, 15, 12, 0))
        pg.goto(server["picker_url"])
        pg.wait_for_selector("#choices .chip")
        # Two quick taps on a chip don't zoom the page (owner's recording).
        assert pg.evaluate("getComputedStyle(document.documentElement).touchAction") == "manipulation"
        pg.locator(".chip", has_text=tag["name"]).click()
        fish_chip = pg.locator("#choices .chip", has_text="Fish")
        fish_chip.click()
        fish_chip.click()                                   # off → only → left out
        assert fish_chip.get_attribute("data-filter") == "out"
        assert fish_chip.get_attribute("aria-label") == "Fish: left out"
        for _ in range(3):
            pg.click("#pick-button")
            pg.wait_for_selector(".stage-card--result")
            assert keep["title"] in pg.inner_text("#result-card-slot")
        # In season: July, strawberries.
        season = pg.locator("#choices .chip", has_text="In season in Quebec in July")
        season.click()
        pg.click("#pick-button")
        wait_until(pg, f"document.querySelector('#result-card-slot').textContent.includes({keep['title']!r})")
        # Not this one: nothing else matches, so nothing is picked; the Hidden list has it.
        pg.click("#hide-button")
        pg.wait_for_selector("#hidden-list:not([hidden])")
        assert pg.inner_text("#hidden-summary") == "Hidden (1)"
        wait_until(pg, "document.querySelector('#result-card-slot').textContent.includes('Nothing matches')")
        pg.reload()
        pg.wait_for_selector("#hidden-list:not([hidden])")
        assert pg.locator("#choices .chip[data-filter=out]").count() == 1        # kept on this device
        pg.click("#hidden-list summary")
        pg.click(f"#hidden-items button[aria-label='Show {keep['title']} again']")
        pg.wait_for_selector("#hidden-list", state="hidden")
        pg.click("#pick-button")
        pg.wait_for_selector(".stage-card--result")
        assert keep["title"] in pg.inner_text("#result-card-slot")
        # French: the Home Screen name.
        pg.click("[data-lang-choice=fr]")
        pg.wait_for_selector("#choices .chip")
        assert pg.get_attribute('link[rel="manifest"]', "href") == "/picker-static/manifest.fr.json"
        assert pg.get_attribute('meta[name="apple-mobile-web-app-title"]', "content") == "On mange quoi?"
        p.check_clean()
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_picker_address_stays_under_the_proxy_limit(server, api, page):
    """Qwen review of 0282: with many recipes hidden on this device, a pick's
    address stays under 7,000 characters (nginx and Apache refuse request
    lines over 8 KB by default); every hidden id is sent, and the oldest
    shown ones are left out first."""
    for i in range(3):
        add_recipe(api, f"Long address {uuid.uuid4().hex[:6]} {i}")
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        pg = p.page
        pg.goto(server["picker_url"])
        hidden = [{"id": 10**15 + i, "title": f"Hidden {i}"} for i in range(290)]
        pg.evaluate("(h) => localStorage.setItem('otp-picker-hidden', JSON.stringify(h))", hidden)
        pg.reload()
        pg.wait_for_selector("#hidden-list:not([hidden])")
        urls = []
        pg.on("request", lambda r: urls.append(r.url) if "/api/picker/random" in r.url else None)
        for _ in range(4):
            before = len(urls)
            pg.click("#pick-button")
            wait_until(pg, "!document.querySelector('#pick-button').hasAttribute('aria-busy')")
            assert len(urls) > before
        from urllib.parse import urlsplit, parse_qs
        for url in urls:
            path = url[len(url.split("/api/")[0]):]
            assert len(path) <= 7000, len(path)
            assert len(parse_qs(urlsplit(url).query)["hidden"]) == 290
        assert len(parse_qs(urlsplit(urls[-1]).query).get("exclude", [])) < 3     # 3 shown, the oldest left out
        p.check_clean()
    finally:
        api.put("/api/picker/settings", json={"enabled": False})
