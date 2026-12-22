"""The Feeds page in the browser (0256): navigation (phone and wide, the ⋮
menu, the back arrow and the browser's Back), the + dialog's Browse feeds,
tabs and arrow keys, item actions and their announcements, Show more,
thumbnails (attributes, a failed load, none with the Titles list style),
the preview in the recipe dialog, and feed settings.

Feeds and items are written into the server's database directly: the page
only ever fetches through the server, and the server only from public
addresses, which a test has none of. The feeds here point at 127.0.0.1, so
the refresh each page opening starts fails at once (refused as a private
address) and leaves the seeded items alone. A preview's answer is supplied
by intercepting its request (Playwright's route), the same for Add."""
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from .conftest import add_recipe, wait_until

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
    "53de0000000c4944415478da6360000002000155075ce9c30000000049454e44ae426082")


def _db(server):
    con = sqlite3.connect(Path(server["data"]) / "recipes.db", timeout=30)
    con.execute("PRAGMA foreign_keys=ON")
    return con


def _when(hours_ago=1):
    return (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S.%f")


@pytest.fixture
def feeds(server):
    """Seeds feeds and items: feeds.add(name) -> id; feeds.item(feed_id, title,
    **columns) -> id. Every feed and item is gone before and after."""
    class Seed:
        def __init__(self):
            self.con = _db(server)
            self.wipe()

        def wipe(self):
            self.con.execute("DELETE FROM feed_items")
            self.con.execute("DELETE FROM feeds")
            self.con.commit()

        def add(self, name="Test Kitchen", url=None):
            cur = self.con.execute(
                "INSERT INTO feeds (url, name, created_at, last_new, trimmed) VALUES (?, ?, ?, 0, 0)",
                (url or f"http://127.0.0.1:9/{uuid.uuid4().hex}", name, _when()))
            self.con.commit()
            return cur.lastrowid

        def item(self, feed_id, title, hours_ago=1, state="new", **cols):
            values = {"feed_id": feed_id, "identifier": uuid.uuid4().hex, "title": title,
                      "summary": cols.pop("summary", f"About {title}."),
                      "link": cols.pop("link", f"https://blog.example/{uuid.uuid4().hex}"),
                      "first_seen_at": _when(hours_ago), "effective_at": _when(hours_ago), "state": state, **cols}
            cur = self.con.execute(f"INSERT INTO feed_items ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                                   list(values.values()))
            self.con.commit()
            return cur.lastrowid

    seed = Seed()
    yield seed
    seed.wipe()
    seed.con.close()


def _open(pg, url):
    """The Feeds page, once its refresh is over (or there's nothing to refresh)."""
    pg.goto(url + "/#feeds")
    pg.wait_for_selector("#feeds-page:not([hidden])")
    wait_until(pg, "!document.querySelector('#feeds-refresh').hasAttribute('aria-busy') && "
                   "!!document.querySelector('.feed-item, .feeds-empty, .feeds-none') && "
                   "!document.querySelector('.feeds-loading')", timeout=20)


def _status(pg):
    return pg.text_content("#status-region") or ""


def test_empty_page_and_navigation_on_a_phone(server, page, feeds):
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.wait_for_selector("#topbar-ref-toggle")
    assert pg.is_hidden("#feeds-link")                         # on a phone: in the ⋮ menu
    pg.click("#topbar-ref-toggle")
    pg.click("#topbar-menu-feeds")
    pg.wait_for_selector("#feeds-page:not([hidden])")
    assert pg.evaluate("location.hash") == "#feeds"
    # Covered and inert, never hidden (0263's recording: shown again after
    # display:none, the library was laid out as if wide for a moment).
    assert pg.evaluate("['.topbar', '.app-shell', '#add-recipe-fab'].every("
                       "(s) => document.querySelector(s).inert && !document.querySelector(s).hidden)")
    assert pg.evaluate("document.activeElement.id") == "feeds-heading"
    for button in ("#feeds-back", "#feeds-refresh", "#feeds-settings"):
        assert pg.get_attribute(button, "aria-label")
    pg.wait_for_selector(".feeds-empty")
    assert "Add your first feed" in pg.inner_text(".feeds-empty")
    pg.click("#feeds-first")
    pg.wait_for_selector("#feed-settings-overlay:not([hidden])")
    assert pg.evaluate("document.activeElement.id") == "feed-add-url"
    pg.keyboard.press("Escape")
    assert pg.is_hidden("#feed-settings-overlay")
    # The back arrow: the library, as a new history entry...
    pg.click("#feeds-back")
    pg.wait_for_selector("#feeds-page", state="hidden")
    assert pg.is_visible(".topbar") and pg.is_visible("#add-recipe-fab")
    assert not pg.evaluate("document.querySelector('.app-shell').inert")
    assert pg.evaluate("location.hash") in ("", "#")
    # ...so the browser's Back comes back to the feeds.
    pg.go_back()
    pg.wait_for_selector("#feeds-page:not([hidden])")
    pg.go_back()
    pg.wait_for_selector("#feeds-page", state="hidden")


def test_browse_feeds_from_the_add_dialog(server, page, feeds):
    p = page()
    pg = p.page
    pg.goto(server["url"])
    pg.click("#add-recipe-fab")
    pg.wait_for_selector(".source-type-picker")
    pg.click("text=Browse feeds")                               # always offered
    pg.wait_for_selector("#feeds-page:not([hidden])")
    assert pg.is_hidden("#add-recipe-overlay")


def test_wide_layout_and_768px_with_everything_on(server, api, page, feeds):
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        for lang in ("en", "fr"):
            p = page(width=768, locale=lang)
            pg = p.page
            pg.goto(server["url"])
            pg.wait_for_selector("#picker-link")
            wait_until(pg, "!!document.querySelector('#topbar-ref-toggle')")
            for sel in ("#picker-link", "#feeds-link", "#topbar-ref-toggle"):
                assert pg.is_visible(sel), (lang, sel)
            assert pg.is_visible("#feeds-link .topbar-link-label")
            assert not pg.evaluate("document.querySelector('#topbar-ref').classList.contains('is-merged')")
            # Order: Quick reference, What to eat?, Feeds, Settings.
            order = pg.evaluate("[...document.querySelector('.topbar').children].filter((n) => n.offsetParent)"
                                ".map((n) => n.id || n.className)")
            assert order[-4:] == ["topbar-ref", "picker-link", "feeds-link", "settings-toggle"], order
            # Not crowded: nothing past the edge, every label on one line,
            # and the search box still a usable width.
            assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), lang
            assert pg.evaluate("document.querySelector('#search-input').getBoundingClientRect().width") >= 150, lang
            heights = pg.evaluate("[...document.querySelectorAll('.topbar .topbar-link')].filter((n) => n.offsetParent)"
                                  ".map((n) => n.getBoundingClientRect().height)")
            assert max(heights) <= 40, heights
            pg.click("#feeds-link")
            pg.wait_for_selector("#feeds-page:not([hidden])")
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_the_menu_holds_feeds_alone(server, page, feeds):
    """Phone, What to eat? off, Quick reference off: the ⋮ menu is still
    shown, with Feeds in it."""
    p = page(width=320)
    pg = p.page
    pg.goto(server["url"])
    pg.evaluate("localStorage.setItem('recipe-app-quick-reference', 'false')")
    pg.reload()
    pg.wait_for_selector("#topbar-ref-toggle")
    assert pg.is_visible("#topbar-ref-toggle") and pg.is_hidden("#feeds-link")
    pg.click("#topbar-ref-toggle")
    assert pg.locator("#topbar-ref-menu > :visible").count() == 1 and pg.is_visible("#topbar-menu-feeds")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_items_tabs_and_actions(server, api, page, feeds):
    sfx = uuid.uuid4().hex[:6]
    f = feeds.add("Smitten Test")
    a = feeds.item(f, f"Apple cake {sfx}", 1)
    b = feeds.item(f, f"Bean soup {sfx}", 2)
    c = feeds.item(f, f"Carrot salad {sfx}", 3, state="seen")
    feeds.item(f, f"Date bars {sfx}", 4, state="dismissed")
    p = page(width=1024)
    pg = p.page
    _open(pg, server["url"])
    titles = pg.locator("#feeds-panel-feed .feed-item-open").all_inner_texts()
    assert titles == [f"Apple cake {sfx}", f"Bean soup {sfx}", f"Carrot salad {sfx}"]
    assert pg.locator("#feeds-panel-feed .badge-new").count() == 2
    assert "Smitten Test" in pg.inner_text(f".feed-item[data-id='{a}'] .feed-item-meta")
    assert pg.inner_text("#feeds-tab-dismissed") == "Dismissed (1)"
    # The refresh's result, feed by feed: this one failed (a private address).
    assert pg.is_visible(".feeds-status[open]") and "Failed" in pg.inner_text(".feeds-status-list")

    # Tabs: roles, and the arrow keys.
    assert pg.get_attribute(".feeds-tabs", "role") == "tablist"
    assert pg.get_attribute("#feeds-tab-feed", "aria-selected") == "true"
    assert pg.get_attribute("#feeds-panel-feed", "role") == "tabpanel"
    pg.focus("#feeds-tab-feed")
    pg.keyboard.press("ArrowRight")
    wait_until(pg, "document.activeElement.id === 'feeds-tab-dismissed'")
    pg.wait_for_selector("#feeds-panel-dismissed .feed-item")
    assert pg.get_attribute("#feeds-tab-dismissed", "aria-selected") == "true"
    assert pg.is_hidden("#feeds-panel-feed") and pg.get_attribute("#feeds-tab-feed", "tabindex") == "-1"
    assert pg.locator("#feeds-panel-dismissed .feed-item-open").all_inner_texts() == [f"Date bars {sfx}"]
    pg.keyboard.press("ArrowLeft")
    wait_until(pg, "document.activeElement.id === 'feeds-tab-feed'")
    assert pg.is_visible("#feeds-panel-feed")

    # Dismiss: announced, counted, focus on to the next item.
    pg.click(f".feed-item[data-id='{a}'] .feed-item-dismiss")
    wait_until(pg, f"!document.querySelector(\".feed-item[data-id='{a}']\")")
    assert _status(pg) == "Dismissed"
    assert pg.inner_text("#feeds-tab-dismissed") == "Dismissed (2)"
    assert pg.evaluate("document.activeElement.closest('.feed-item')?.dataset.id") == str(b)
    # Mark all seen: only the new ones.
    pg.click("#feeds-mark-seen")
    wait_until(pg, "document.querySelector('#status-region').textContent.startsWith('Marked')")
    assert _status(pg) == "Marked 1 item as seen"
    assert pg.locator("#feeds-panel-feed .badge-new").count() == 0
    assert pg.is_disabled("#feeds-mark-seen")
    # Restore, in the Dismissed tab.
    pg.click("#feeds-tab-dismissed")
    pg.wait_for_selector(f"#feeds-panel-dismissed .feed-item[data-id='{a}']")
    pg.click(f".feed-item[data-id='{a}'] .feed-item-restore")
    wait_until(pg, "document.querySelector('#status-region').textContent === 'Restored'")
    assert pg.inner_text("#feeds-tab-dismissed") == "Dismissed (1)"
    pg.click("#feeds-tab-feed")
    pg.wait_for_selector(f"#feeds-panel-feed .feed-item[data-id='{a}']")
    assert not pg.locator(f".feed-item[data-id='{a}'] .badge-new").count()    # restored as seen
    assert c


def test_added_and_in_library_states(server, api, page, feeds):
    sfx = uuid.uuid4().hex[:6]
    kept = add_recipe(api, f"Kept pie {sfx}", source_type="feed", source_url=f"https://blog.example/kept-{sfx}")
    binned = add_recipe(api, f"Binned tart {sfx}")
    api.delete(f"/api/recipes/{binned['id']}")
    live = add_recipe(api, f"Library stew {sfx}")
    gone = add_recipe(api, f"Gone soup {sfx}", source_type="url", source_url=f"https://blog.example/gone-{sfx}")
    api.delete(f"/api/recipes/{gone['id']}")
    f = feeds.add()
    feeds.item(f, f"Kept pie {sfx}", 1, state="added", recipe_id=kept["id"])
    feeds.item(f, f"Binned tart {sfx}", 2, state="added", recipe_id=binned["id"])
    feeds.item(f, f"Library Stew! {sfx}", 3)
    feeds.item(f, f"Gone soup {sfx}", 4, link=f"https://blog.example/gone-{sfx}")
    try:
        p = page()
        pg = p.page
        _open(pg, server["url"])
        states = pg.locator("#feeds-panel-feed .feed-item-state").all_inner_texts()
        # A title alone is a note beside Add (review-0258 #1); a link is "In library".
        assert states == ["Added", "Added (in Recently deleted)", "Same title in your library",
                          "In library (in Recently deleted)"]
        assert pg.locator("#feeds-panel-feed .feed-item-add").all_inner_texts() == ["Add"]
        # Added items too (owner, 2026-12-04).
        assert pg.locator("#feeds-panel-feed .feed-item-dismiss").count() == 4
        # "Added" opens the recipe; closing it reads the list again.
        pg.click("#feeds-panel-feed button.feed-item-state >> nth=0")
        pg.wait_for_selector("#recipe-detail-heading")
        assert pg.inner_text("#recipe-detail-heading") == kept["title"]
        assert pg.inner_text(".badge-source-feed") == "Feed"
        assert pg.get_attribute(".recipe-detail-badges .badge-link", "href") == kept["source_url"]
        pg.click("#recipe-detail-close")
        pg.wait_for_selector("#recipe-detail-overlay", state="hidden")
    finally:
        for r in (kept, binned, live, gone):
            api.delete(f"/api/recipes/{r['id']}")
            api.delete(f"/api/recently-deleted/{r['id']}")


def test_show_more(server, page, feeds):
    for n in range(3):
        f = feeds.add(f"Feed {n}")
        for k in range(35):
            feeds.item(f, f"Post {n}-{k:02d}", hours_ago=1 + n * 35 + k)
    p = page()
    pg = p.page
    _open(pg, server["url"])
    assert pg.locator("#feeds-panel-feed .feed-item").count() == 100
    pg.click("#feeds-panel-feed .feeds-more")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 105")
    assert pg.is_hidden("#feeds-panel-feed .feeds-more") or not pg.locator("#feeds-panel-feed .feeds-more").count()
    assert pg.evaluate("document.activeElement.closest('.feed-item') === "
                       "document.querySelectorAll('#feeds-panel-feed .feed-item')[100]")


def test_thumbnails(server, page, feeds):
    f = feeds.add()
    shown = feeds.item(f, "With a photo", 1, thumbnail_url="https://img.example/ok.png")
    broken = feeds.item(f, "Broken photo", 2, thumbnail_url="https://img.example/broken.png")
    feeds.item(f, "No photo", 3)
    p = page()
    pg = p.page
    seen = []

    def serve(route):
        seen.append((route.request.url, route.request.headers.get("referer")))
        if "broken" in route.request.url:
            route.abort()
        else:
            route.fulfill(status=200, content_type="image/png", body=PNG)
    pg.route("https://img.example/**", serve)
    _open(pg, server["url"])
    img = f".feed-item[data-id='{shown}'] img.feed-thumb"
    pg.wait_for_selector(img)
    attrs = pg.evaluate(f"(() => {{ const i = document.querySelector(\"{img}\"); return [i.getAttribute('loading'), "
                        "i.getAttribute('referrerpolicy'), i.getAttribute('decoding'), i.getAttribute('alt')]; })()")
    assert attrs == ["lazy", "no-referrer", "async", ""]
    wait_until(pg, f"document.querySelector(\"{img}\").naturalWidth > 0")
    # A failed load leaves no broken box.
    wait_until(pg, f"!document.querySelector(\".feed-item[data-id='{broken}'] img\")")
    assert all(ref is None for _, ref in seen)

    # Titles (no photos in the recipe list): no <img> made at all, so no request.
    p2 = page()
    pg2 = p2.page
    requests = []
    pg2.route("https://img.example/**", lambda route: (requests.append(route.request.url), route.abort()))
    p2.context.add_init_script("localStorage.setItem('recipe-app-list-style', 'titles')")
    _open(pg2, server["url"])
    assert pg2.locator("#feeds-page img").count() == 0
    pg2.wait_for_timeout(300)
    assert requests == []


def test_preview_and_add_from_it(server, page, feeds):
    sfx = uuid.uuid4().hex[:6]
    f = feeds.add("Preview Kitchen")
    item = feeds.item(f, f"Lemon tart {sfx}", 1, link="https://blog.example/lemon")
    p = page()
    pg = p.page
    calls = []

    def preview(route):
        calls.append("preview")
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "item_id": item, "title": f"Lemon tart {sfx}", "servings": "8", "prep_time": "20 min", "cook_time": None,
            "total_time": None, "ingredients": ["Crust:", "1 cup flour", "<b>2 lemons</b>"],
            "steps": ["Bake the crust.", "Fill and chill."], "source_url": "https://blog.example/lemon",
            "state": "seen", "recipe": None, "in_library": None}))

    def add(route):
        calls.append("add")
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "result": "added", "recipe": {"id": 999999, "title": f"Lemon tart {sfx}", "deleted": False},
            "message": "Added to your recipes, from the feed Preview Kitchen."}))
    pg.route(f"**/api/feed-items/{item}/preview", preview)
    pg.route(f"**/api/feed-items/{item}/add", add)
    _open(pg, server["url"])
    pg.click(f".feed-item[data-id='{item}'] .feed-item-open")
    pg.wait_for_selector(".feed-preview #recipe-detail-heading")
    assert pg.inner_text("#recipe-detail-heading") == f"Lemon tart {sfx}"
    assert pg.inner_text(".feed-preview .badge-source-feed") == "Feed"
    assert pg.get_attribute(".feed-preview .badge-link", "href") == "https://blog.example/lemon"
    assert pg.locator(".feed-preview .ingredients-list li").all_inner_texts() == ["Crust:", "1 cup flour", "<b>2 lemons</b>"]
    assert pg.locator(".feed-preview b").count() == 0                  # text, never markup
    assert "Preview Kitchen" in pg.inner_text(".feed-preview-note")
    assert not pg.locator(f".feed-item[data-id='{item}'] .badge-new").count()     # marked seen
    pg.click(".feed-preview-add")
    pg.wait_for_selector(".feed-preview-action .feed-item-state")
    assert pg.inner_text(".feed-preview-action .feed-item-state") == "Added"
    assert _status(pg) == "Added to your recipes, from the feed Preview Kitchen."
    assert calls == ["preview", "add"]
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#recipe-detail-overlay", state="hidden")
    # The dialog gave the focus back to the title; the row says Added.
    assert pg.evaluate("document.activeElement.closest('.feed-item')?.dataset.id") == str(item)
    assert pg.inner_text(f".feed-item[data-id='{item}'] .feed-item-state") == "Added"


def test_a_failed_preview_and_add_show_why(server, page, feeds):
    f = feeds.add()
    item = feeds.item(f, "Unreachable", 1, link="https://127.0.0.1:9/recipe")
    p = page()
    pg = p.page
    _open(pg, server["url"])
    pg.click(f".feed-item[data-id='{item}'] .feed-item-open")
    pg.wait_for_selector(".feed-preview-error")
    assert "private" in pg.inner_text(".feed-preview-error")
    assert pg.get_attribute(".feed-preview .badge-link", "href") == "https://127.0.0.1:9/recipe"
    pg.click("#recipe-detail-close")
    pg.click(f".feed-item[data-id='{item}'] .feed-item-add")
    pg.wait_for_selector(f".feed-item[data-id='{item}'] .feed-item-error:not([hidden])")
    line = f".feed-item[data-id='{item}'] .feed-item-error"
    assert "private" in pg.inner_text(line) and pg.get_attribute(f"{line} a", "href") == "https://127.0.0.1:9/recipe"
    assert pg.is_enabled(f".feed-item[data-id='{item}'] .feed-item-add")         # left to try again


def test_feed_settings(server, page, feeds):
    f = feeds.add("Old name")
    feeds.item(f, "Something", 1)
    p = page()
    pg = p.page
    _open(pg, server["url"])
    pg.click("#feeds-settings")
    pg.wait_for_selector("#feed-settings-overlay:not([hidden])")
    field = f"#feed-name-{f}"
    assert pg.input_value(field) == "Old name"
    pg.fill(field, "New name")
    pg.click(f"#feed-settings-list button:has-text('Rename')")
    wait_until(pg, "document.querySelector('#status-region').textContent === 'Renamed New name.'")
    # A refused add says why, in the dialog.
    pg.fill("#feed-add-url", "ftp://nope.example/feed")
    pg.click("#feed-add-submit")
    wait_until(pg, "document.querySelector('#feed-add-status').textContent.includes('http')")
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#feed-settings-overlay", state="hidden")
    assert pg.evaluate("document.activeElement.id") == "feeds-settings"
    wait_until(pg, "document.querySelector('.feed-item-meta')?.textContent.includes('New name')")
    # Removing asks first ("Its items go too"); the page's dialog handler accepts.
    pg.click("#feeds-settings")
    pg.click(f"#feed-settings-list button:has-text('Remove')")
    wait_until(pg, "document.querySelector('#status-region').textContent === 'Removed New name.'")
    pg.keyboard.press("Escape")
    pg.wait_for_selector(".feeds-empty")


def test_french(server, page, feeds):
    f = feeds.add("Fil test")
    feeds.item(f, "Tarte", 1)
    feeds.item(f, "Soupe", 2, state="dismissed")
    p = page(locale="fr")
    pg = p.page
    _open(pg, server["url"])
    assert pg.inner_text("#feeds-heading") == "Fils"
    assert pg.inner_text("#feeds-tab-feed") == "Fil" and pg.inner_text("#feeds-tab-dismissed") == "Écartés (1)"
    assert pg.inner_text(".feed-item .badge-new") == "Nouveau"
    assert pg.inner_text(".feed-item-dismiss") == "Écarter"


def test_a_recipe_photo_still_loads_under_the_csp(server, api, page):
    up = api.post("/api/upload-image", files={"file": ("p.png", PNG, "image/png")})
    r = add_recipe(api, f"Photo under CSP {uuid.uuid4().hex[:6]}", image_path=up.json()["stored_file"])
    try:
        p = page()
        pg = p.page
        pg.goto(server["url"])
        pg.click(f"text={r['title']}")
        pg.wait_for_selector("#recipe-detail-heading")
        wait_until(pg, "[...document.querySelectorAll('#recipe-detail-body img')].some((i) => i.naturalWidth > 0)")
        csp = pg.evaluate("fetch('/').then((r) => r.headers.get('content-security-policy'))")
        assert "img-src 'self' data: blob: https:" in csp
    finally:
        api.delete(f"/api/recipes/{r['id']}")
        api.delete(f"/api/recently-deleted/{r['id']}")


def test_a_slow_refresh_on_its_own_and_behind_a_proxy(server, page, feeds):
    """Review-0258 #4: the refresh answers "running", then the page asks
    until it is done; a proxy's 504 page says new items show next visit."""
    f = feeds.add()
    feeds.item(f, "Seeded", 1)
    p = page()
    pg = p.page
    asked = []

    def start(route):
        if route.request.method == "POST":
            asked.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "running"}))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"status": "done", "skipped": 0, "feeds": [{"id": f, "name": "Test Kitchen", "status": "refreshed",
                                                             "error": None, "new": 2, "trimmed": False}]}))
    pg.route("**/api/feeds/refresh", start)
    _open(pg, server["url"])
    wait_until(pg, "document.querySelector('#status-region').textContent === 'Feeds refreshed: 2 new items.'",
               timeout=15)
    assert asked == [{"skip_recent": True}]                   # page open; Refresh doesn't skip
    pg.click("#feeds-refresh")
    wait_until(pg, "!document.querySelector('#feeds-refresh').hasAttribute('aria-busy')", timeout=15)
    assert asked[-1] == {"skip_recent": False}
    pg.unroute("**/api/feeds/refresh")
    pg.route("**/api/feeds/refresh", lambda route: route.fulfill(
        status=504, content_type="text/html", body="<html><body>504 Gateway Time-out</body></html>"))
    pg.click("#feeds-refresh")
    wait_until(pg, "!document.querySelector('#feeds-refresh').hasAttribute('aria-busy')", timeout=15)
    assert pg.inner_text("#feeds-progress") == ("Refreshing is taking a while: "
                                                 "new items will show on your next visit.")


def test_add_from_the_dismissed_tab_moves_the_item(server, page, feeds):
    """Added from Dismissed, directly or from its preview: the row leaves
    the Dismissed tab (after the dialog closes, for a preview), the focus
    goes to the next item, and the Feed tab shows it as Added (GPT review
    of 0259)."""
    f = feeds.add()
    direct = feeds.item(f, "Direct pie", 1, state="dismissed")
    viewed = feeds.item(f, "Viewed pie", 2, state="dismissed")
    kept = feeds.item(f, "Kept pie", 3, state="dismissed")
    p = page()
    pg = p.page
    saved = {}

    def add(route):
        item = int(route.request.url.rsplit("/", 2)[-2])
        saved[item] = True
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "result": "added", "recipe": {"id": 999990 + item % 9, "title": "Pie", "deleted": False},
            "message": "Added to your recipes, from the feed Test Kitchen."}))

    def preview(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "item_id": viewed, "title": "Viewed pie", "servings": None, "prep_time": None, "cook_time": None,
            "total_time": None, "ingredients": ["1 crust"], "steps": ["Bake."],
            "source_url": "https://blog.example/viewed", "state": "dismissed", "recipe": None,
            "in_library": None, "same_title": None}))
    pg.route("**/api/feed-items/*/add", add)
    pg.route(f"**/api/feed-items/{viewed}/preview", preview)
    _open(pg, server["url"])
    pg.click("#feeds-tab-dismissed")
    pg.wait_for_selector(f"#feeds-panel-dismissed .feed-item[data-id='{direct}']")
    pg.click(f".feed-item[data-id='{direct}'] .feed-item-add")
    wait_until(pg, f"!document.querySelector(\".feed-item[data-id='{direct}']\")")
    assert pg.inner_text("#feeds-tab-dismissed") == "Dismissed (2)"
    assert pg.evaluate("document.activeElement.closest('.feed-item')?.dataset.id") == str(viewed)
    # From the preview: the row stays while the dialog is open, then goes.
    pg.click(f".feed-item[data-id='{viewed}'] .feed-item-open")
    pg.wait_for_selector(".feed-preview-add")
    pg.click(".feed-preview-add")
    pg.wait_for_selector(".feed-preview-action .feed-item-state")
    assert pg.locator(f".feed-item[data-id='{viewed}']").count() == 1
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#recipe-detail-overlay", state="hidden")
    wait_until(pg, f"!document.querySelector(\".feed-item[data-id='{viewed}']\")")
    assert pg.inner_text("#feeds-tab-dismissed") == "Dismissed (1)"
    assert pg.evaluate("document.activeElement.closest('.feed-item')?.dataset.id") == str(kept)
    assert saved == {direct: True, viewed: True}


def test_the_library_stays_laid_out_under_the_page(server, page, api, feeds):
    """The Feeds page covers the library, never display:none: the owner's
    iPhone laid the library out as if wide for a moment when it was shown
    again (the tag drawer sliding over a blank list). Underneath, its
    scroll position stays."""
    feeds.add()
    sfx = uuid.uuid4().hex[:6]
    for i in range(12):
        add_recipe(api, f"Scroll stew {i} {sfx}")
    p = page()
    pg = p.page
    pg.set_viewport_size({"width": 390, "height": 600})
    pg.goto(server["url"])
    pg.wait_for_selector(".recipe-card")
    pg.evaluate("window.scrollTo(0, 400)")
    y = pg.evaluate("window.scrollY")
    assert y > 0
    pg.evaluate("location.hash = '#feeds'")
    pg.wait_for_selector("#feeds-page:not([hidden])")
    box = pg.evaluate("(() => { const r = document.querySelector('#feeds-page').getBoundingClientRect();"
                      " return [r.top, r.left, r.width, r.height]; })()")
    assert box[:3] == [0, 0, 390] and box[3] >= 600       # the whole screen, at least
    # The document scrolls the page (iOS's status-bar tap scrolls only the
    # document), and the library is out of sight, not display:none.
    assert pg.evaluate("window.scrollY") == 0
    assert pg.evaluate("getComputedStyle(document.querySelector('.app-shell')).visibility") == "hidden"
    assert pg.evaluate("document.querySelector('.app-shell').getBoundingClientRect().height") > 0
    # Its corners too, the + button's included (DeepSeek review of 0265).
    for x, y_ in ((5, 5), (200, 300), (385, 595), (360, 560)):
        assert pg.evaluate(f"document.elementFromPoint({x}, {y_}).closest('#feeds-page') !== null"), (x, y_)
    pg.click("#feeds-back")
    pg.wait_for_selector("#feeds-page", state="hidden")
    assert pg.evaluate("window.scrollY") == y


def test_the_first_paint_on_a_phone_before_the_scripts(server, page):
    """Before app.js runs (the first paint at launch): on a phone the tag
    drawer is closed and the Feeds link out of the bar, as the scripts set
    them; the owner's iPhone drew the drawer open over a blank list, and
    the Feeds link in the bar, at each start."""
    p = page()
    pg = p.page
    pg.set_viewport_size({"width": 390, "height": 844})
    pg.route("**/js/*.js", lambda route: route.abort())
    pg.goto(server["url"])
    pg.wait_for_selector("#sidebar", state="attached")
    assert pg.evaluate("document.querySelector('#sidebar').getBoundingClientRect().right") <= 0
    assert pg.evaluate("getComputedStyle(document.querySelector('#feeds-link')).display") == "none"
    # A wider screen: the list's column beside the drawer, and the link.
    pg.set_viewport_size({"width": 1280, "height": 900})
    pg.wait_for_timeout(400)                       # the drawer's own slide
    assert pg.evaluate("document.querySelector('#sidebar').getBoundingClientRect().right") > 0
    assert pg.evaluate("getComputedStyle(document.querySelector('#feeds-link')).display") != "none"


def test_a_heading_given_the_focus_has_no_ring(server, page, feeds):
    """The Feeds heading takes the focus for screen readers when the page
    opens; it has nothing to press, so no focus ring (Safari drew one after
    a tap). Buttons keep theirs."""
    feeds.add()
    p = page()
    pg = p.page
    pg.goto(server["url"] + "/#feeds")
    pg.wait_for_selector("#feeds-page:not([hidden])")
    pg.keyboard.press("Shift+Tab")
    pg.keyboard.press("Tab")                       # keyboard use: :focus-visible applies
    pg.evaluate("document.querySelector('#feeds-heading').focus()")
    assert pg.evaluate("document.activeElement.id") == "feeds-heading"
    assert pg.evaluate("getComputedStyle(document.querySelector('#feeds-heading')).outlineStyle") == "none"
    pg.focus("#feeds-refresh")
    pg.keyboard.press("Shift+Tab")
    pg.keyboard.press("Tab")
    # Chromium draws the focus ring as a CSS outline; Safari's would read
    # "auto" (the browser tests run in Chromium only).
    assert pg.evaluate("getComputedStyle(document.activeElement).outlineStyle") == "solid"


def test_dismiss_all_and_an_added_item_dismissed(server, page, api, feeds):
    """Dismiss all empties the Feed tab (after a confirm), Added items with
    it; an added item's row in Dismissed keeps "Added" beside Restore
    (owner, 2026-12-04)."""
    sfx = uuid.uuid4().hex[:6]
    kept = add_recipe(api, f"Kept pie {sfx}")
    f = feeds.add()
    feeds.item(f, f"Kept pie {sfx}", 1, state="added", recipe_id=kept["id"])
    feeds.item(f, f"Fresh soup {sfx}", 2)
    feeds.item(f, f"Old stew {sfx}", 3, state="seen")
    p = page()
    pg = p.page
    try:
        _open(pg, server["url"])
        pg.wait_for_selector("#feeds-panel-feed .feed-item")
        pg.once("dialog", lambda d: d.accept())
        pg.click("#feeds-dismiss-all")
        wait_until(pg, "document.querySelector('#status-region').textContent === 'Dismissed 3 items'")
        assert pg.locator("#feeds-panel-feed .feed-item").count() == 0
        assert pg.inner_text("#feeds-tab-dismissed") == "Dismissed (3)"
        pg.click("#feeds-tab-dismissed")
        pg.wait_for_selector("#feeds-panel-dismissed .feed-item")
        row = pg.locator("#feeds-panel-dismissed .feed-item", has_text=f"Kept pie {sfx}")
        assert row.locator(".feed-item-state").inner_text() == "Added"
        assert row.locator(".feed-item-restore").count() == 1 and row.locator(".feed-item-add").count() == 0
    finally:
        api.delete(f"/api/recipes/{kept['id']}")


def test_buttons_line_up_with_and_without_a_photo(server, page, feeds):
    """The photo floats: the text wraps around it and the buttons start at
    the item's left edge, as in an item without a photo (owner's screenshot,
    2026-12-04)."""
    f = feeds.add()
    shown = feeds.item(f, "With photo and a long title, Big, Buttery Crumbs and a Tall Cranberry Coffee Cake", 1,
                       state="seen", thumbnail_url="https://img.example/ok.png")
    feeds.item(f, "Without photo", 2)
    p = page()
    pg = p.page
    pg.set_viewport_size({"width": 390, "height": 844})
    pg.route("https://img.example/**", lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    _open(pg, server["url"])
    pg.wait_for_selector(f".feed-item[data-id='{shown}'] img.feed-thumb")
    lefts = pg.evaluate("""[...document.querySelectorAll('#feeds-panel-feed .feed-item')].map((li) => [
        li.querySelector('.feed-item-actions').getBoundingClientRect().left,
        li.getBoundingClientRect().left])""")
    assert len(lefts) == 2 and all(a == b for a, b in lefts), lefts
    # The title, long as it is, and the source and date stay beside the
    # photo, wrapped there (owner, 2026-12-04).
    for part in (".feed-item-open", ".feed-item-meta"):
        assert pg.evaluate(f"(() => {{ const li = document.querySelector('.feed-item.has-thumb');"
                           f" const r = li.querySelector('{part}').getBoundingClientRect();"
                           f" const t = li.querySelector('.feed-thumb').getBoundingClientRect();"
                           f" return r.left > t.right && r.top < t.bottom; }})()"), part


def test_clear_dismissed_and_the_retention_note(server, page, feeds):
    """The Dismissed tab says how long its items stay, and Clear dismissed
    empties it after a confirm (owner, 2026-12-04)."""
    f = feeds.add()
    feeds.item(f, "Gone pie", 1, state="dismissed")
    feeds.item(f, "Gone soup", 2, state="dismissed")
    p = page()
    pg = p.page
    _open(pg, server["url"])
    pg.click("#feeds-tab-dismissed")
    pg.wait_for_selector("#feeds-panel-dismissed .feed-item")
    assert "30 days" in pg.inner_text("#feeds-panel-dismissed .feeds-retention")
    pg.once("dialog", lambda d: d.accept())
    pg.click("#feeds-clear-dismissed")
    wait_until(pg, "document.querySelector('#status-region').textContent === 'Cleared 2 dismissed items'")
    assert pg.locator("#feeds-panel-dismissed .feed-item").count() == 0
    assert pg.inner_text("#feeds-tab-dismissed") == "Dismissed (0)"
    assert pg.locator("#feeds-clear-dismissed").count() == 0


def test_search_box(server, page, feeds):
    """Search (0274): the open tab's items narrowed as you type, the X and
    Escape bring them all back, the search kept across tabs, gone after
    leaving the page; Dismiss all says it covers the whole tab."""
    f = feeds.add()
    feeds.item(f, "Crème brûlée", 1)
    feeds.item(f, "Lentil soup", 2)
    feeds.item(f, "Lemon tart", 3, state="dismissed")
    p = page()
    pg = p.page
    _open(pg, server["url"])
    pg.fill("#feeds-search-input", "creme")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 1")
    assert "Crème brûlée" in pg.inner_text("#feeds-panel-feed .feed-item")
    assert pg.inner_text("#feeds-panel-feed .feeds-matches") == "1 item matches"
    wait_until(pg, "document.querySelector('#status-region').textContent === '1 item matches'")
    # Kept on the other tab.
    pg.click("#feeds-tab-dismissed")
    pg.wait_for_selector("#feeds-panel-dismissed .feeds-none")
    assert pg.inner_text("#feeds-panel-dismissed .feeds-none") == "No item matches your search."
    pg.click("#feeds-tab-feed")
    # Dismiss all's confirm says it isn't only the matches.
    pg.evaluate("window.__confirm = window.confirm; window.confirm = (m) => { window.__asked = m; return false; }")
    pg.click("#feeds-dismiss-all")
    assert "not only the ones shown" in pg.evaluate("window.__asked")
    pg.evaluate("window.confirm = window.__confirm")
    assert pg.locator("#feeds-panel-feed .feed-item").count() == 1
    # Escape empties the box and shows everything.
    pg.focus("#feeds-search-input")
    pg.keyboard.press("Escape")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 2")
    assert pg.is_hidden(".feeds-search-clear")
    # The X, then leaving the page clears it.
    pg.fill("#feeds-search-input", "lentil")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 1")
    pg.click(".feeds-search-clear")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 2")
    assert pg.evaluate("document.activeElement.id") == "feeds-search-input"
    pg.fill("#feeds-search-input", "lentil")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 1")
    pg.click("#feeds-back")
    pg.wait_for_selector("#feeds-page", state="hidden")
    pg.go_back()
    pg.wait_for_selector("#feeds-page:not([hidden])")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 2", timeout=20)
    assert pg.input_value("#feeds-search-input") == ""


def test_a_late_search_answer_changes_nothing(server, page, feeds):
    """GPT review of 0280: an older search's answer arriving after a newer
    one's is dropped unwritten, so the tab drawn again from what was read
    (here, back from Dismissed) still shows the newer search's items."""
    f = feeds.add()
    feeds.item(f, "Pea soup", 1)
    feeds.item(f, "Bean salad", 2)
    p = page()
    pg = p.page
    _open(pg, server["url"])
    pg.wait_for_selector("#feeds-panel-feed .feed-item")
    # The "soup" answer held back 1.2 s, so it lands after "salad"'s.
    pg.evaluate("""() => {
      const real = window.fetch;
      window.fetch = (url, options) => String(url).includes('q=soup')
        ? new Promise((resolve) => setTimeout(() => resolve(real(url, options)), 1200))
        : real(url, options);
    }""")
    pg.fill("#feeds-search-input", "soup")
    pg.press("#feeds-search-input", "Enter")
    pg.fill("#feeds-search-input", "salad")
    pg.press("#feeds-search-input", "Enter")
    wait_until(pg, "document.querySelector('#feeds-panel-feed .feed-item')?.textContent.includes('Bean salad')")
    pg.wait_for_timeout(1800)   # the held-back answer has landed
    pg.click("#feeds-tab-dismissed")
    pg.click("#feeds-tab-feed")
    assert pg.locator("#feeds-panel-feed .feed-item").count() == 1
    assert "Bean salad" in pg.inner_text("#feeds-panel-feed .feed-item")
    assert pg.inner_text("#feeds-panel-feed .feeds-matches") == "1 item matches"


def test_a_late_answer_to_the_same_search_changes_nothing(server, page, feeds):
    """GPT review of 0283: "soup", "salad", "soup" again: the first answer
    has the same search as the third but was read before an item changed;
    landing last, it's dropped (only a tab's latest request writes)."""
    f = feeds.add()
    feeds.item(f, "Pea soup", 1)
    feeds.item(f, "Bean salad", 2)
    lentil = feeds.item(f, "Lentil soup", 3)
    p = page()
    pg = p.page
    _open(pg, server["url"])
    pg.wait_for_selector("#feeds-panel-feed .feed-item")
    # The first "soup" request is read at once, its answer held back 2 s.
    pg.evaluate("""() => {
      const real = window.fetch;
      let held = false;
      window.fetch = (url, options) => {
        const answer = real(url, options);
        if (held || !String(url).includes('q=soup')) return answer;
        held = true;
        return answer.then((r) => new Promise((resolve) => setTimeout(() => resolve(r), 2000)));
      };
    }""")
    pg.fill("#feeds-search-input", "soup")
    pg.press("#feeds-search-input", "Enter")
    pg.wait_for_timeout(300)                       # read before the change below
    feeds.con.execute("UPDATE feed_items SET state = 'dismissed' WHERE id = ?", (lentil,))
    feeds.con.commit()
    pg.fill("#feeds-search-input", "salad")
    pg.press("#feeds-search-input", "Enter")
    wait_until(pg, "document.querySelector('#feeds-panel-feed .feed-item')?.textContent.includes('Bean salad')")
    pg.fill("#feeds-search-input", "soup")
    pg.press("#feeds-search-input", "Enter")
    wait_until(pg, "document.querySelector('#feeds-panel-feed .feed-item')?.textContent.includes('Pea soup')")
    pg.wait_for_timeout(2200)                      # the held-back answer has landed
    pg.click("#feeds-tab-dismissed")
    pg.click("#feeds-tab-feed")
    assert pg.locator("#feeds-panel-feed .feed-item").count() == 1
    assert "Pea soup" in pg.inner_text("#feeds-panel-feed .feed-item")


def test_keyword_rules(server, page, feeds):
    """Keyword rules (0275): saved in the feed settings, new items with one
    in their title go to Dismissed, which names the rule; a feed's own
    rules fold under it."""
    f = feeds.add("Test Kitchen")
    feeds.item(f, "Friday roundup", 1)
    feeds.item(f, "Lentil soup", 2)
    feeds.item(f, "Big giveaway", 3)
    p = page()
    pg = p.page
    try:
        _open(pg, server["url"])
        pg.click("#feeds-settings")
        pg.wait_for_selector("#feed-settings-overlay:not([hidden])")
        # Four groups, in order: the rules back between adding a feed and
        # the feeds (owner, 2026-12-11).
        titles = pg.locator("#feed-settings-modal .feed-settings-title").all_inner_texts()
        assert titles == ["Add a feed", "Rules", "Your feeds", "Import and export"]
        assert "commas" in pg.inner_text("#feed-rules-all-hint")
        # Rules are typed in a box of their own; each saved rule is a row
        # with a switch and an × (owner, 2026-12-11: 0306, 0308). Commas add
        # several, a repeat is dropped, and each change saves at once.
        rows = "#feed-rules-all-section .toggle-list-row"
        texts = "#feed-rules-all-section .toggle-list-text"
        status = "document.querySelector('#feed-rules-all-section .toggle-list-status').textContent"
        pg.fill("#feed-rules-all", "roundup, sponsored, Roundup ")
        pg.press("#feed-rules-all", "Enter")
        # Several at once say how many went in (review-0329 #1).
        wait_until(pg, "document.querySelector('#status-region').textContent === 'Added 2 of 3. 1 new item dismissed.'")
        # The rows wait in a closed "Your rules (n)" until its arrow opens it
        # (owner, 2026-12-11).
        details = "#feed-rules-all-section .toggle-list-details"
        assert pg.inner_text(f"{details} > summary") == "Your rules (2)"
        assert not pg.is_visible(f"{details} .toggle-list")
        pg.click(f"{details} > summary")
        assert pg.locator(texts).all_inner_texts() == ["roundup", "sponsored"]
        assert pg.input_value("#feed-rules-all") == ""
        pg.fill("#feed-rules-all", "Sponsored")
        pg.click("#feed-rules-all-section .toggle-list-add")
        wait_until(pg, f"{status} === 'Already in your rules.'")
        # Off: kept, struck through, focus stays on the switch; on again.
        switch = "#feed-rules-all-section .toggle-list-switch[aria-label='Use the rule sponsored']"
        assert pg.is_checked(switch)
        pg.click(switch)
        wait_until(pg, f"{status} === 'Rule sponsored off.'")
        assert not pg.is_checked(switch)
        assert pg.locator(f"{rows}.toggle-list-off").count() == 1
        assert pg.evaluate("document.activeElement.getAttribute('aria-label')") == "Use the rule sponsored"
        pg.click(switch)
        wait_until(pg, f"{status} === 'Rule sponsored on.'")
        assert pg.locator(f"{rows}.toggle-list-off").count() == 0
        # The × deletes one, and says so.
        pg.click("#feed-rules-all-section .toggle-list-remove[aria-label='Delete the rule sponsored']")
        wait_until(pg, "document.querySelector('#status-region').textContent === 'Deleted the rule sponsored.'")
        assert pg.locator(texts).all_inner_texts() == ["roundup"]
        assert pg.inner_text(f"{details} > summary") == "Your rules (1)"
        assert pg.evaluate("document.activeElement.id") == "feed-rules-all"
        # This feed's own rules.
        pg.click(f"#feed-settings-list .feed-setting-rules summary")
        pg.fill(f"#feed-rules-{f}", "giveaway")
        pg.click(f"#feed-settings-list .feed-setting-rules .toggle-list-add")
        # Waited on what this save changes: the status region already read
        # the same words after the first save (review-0278 #7).
        wait_until(pg, "document.querySelector('#feed-settings-list .feed-setting-rules summary').textContent"
                       " === 'Rules for this feed (1)'")
        assert pg.inner_text(f"#feed-settings-list .feed-setting-rules .toggle-list-status") == \
            "Rule saved. 1 new item dismissed."
        # A long list pasted is kept whole: the box cut at 500 characters,
        # so 60 rules pasted saved 25 (review-0329 #1).
        pasted = ", ".join(f"pasted rule number {n}" for n in range(60))
        assert len(pasted) > 1000
        pg.focus("#feed-rules-all")
        pg.keyboard.insert_text(pasted)
        pg.press("#feed-rules-all", "Enter")
        wait_until(pg, f"{status}.startsWith('Added 60 of 60.')")
        assert pg.inner_text(f"{details} > summary") == "Your rules (61)"
        # Too long: said in the dialog, nothing sent, the text kept.
        pg.fill("#feed-rules-all", "x" * 61)
        pg.press("#feed-rules-all", "Enter")
        wait_until(pg, "document.querySelector('#feed-rules-all-section .toggle-list-status').textContent"
                       " === 'A rule is at most 60 characters.'")
        assert pg.input_value("#feed-rules-all") == "x" * 61
        assert pg.locator(texts).all_inner_texts() == ["roundup"] + [f"pasted rule number {n}" for n in range(60)]
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#feed-settings-overlay", state="hidden")
        wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 1", timeout=20)
        assert "Lentil soup" in pg.inner_text("#feeds-panel-feed")
        pg.click("#feeds-tab-dismissed")
        pg.wait_for_selector("#feeds-panel-dismissed .feed-item-rule")
        rules = pg.locator("#feeds-panel-dismissed .feed-item-rule").all_inner_texts()
        assert sorted(rules) == ["Dismissed by your rule “giveaway”", "Dismissed by your rule “roundup”"]
        p.check_clean()
    finally:
        con = _db(server)
        con.execute("DELETE FROM feed_settings")
        con.commit()
        con.close()


def test_in_season_badge_and_toggle(server, page, feeds):
    """In season (0276): only while Settings' season filter is on, a badge
    on posts naming produce in season this month, and In season only."""
    f = feeds.add()
    feeds.item(f, "Strawberry tart", 1)
    feeds.item(f, "Plain rice", 2)
    p = page()
    pg = p.page
    # The device's month is what counts: July, strawberries' (the server's
    # own clock is left as it is).
    pg.clock.set_fixed_time(datetime(2026, 7, 15, 12, 0))
    produce = "Strawberry"
    _open(pg, server["url"])
    assert pg.locator(".feed-item-season").count() == 0 and pg.locator("#feeds-season").count() == 0
    pg.evaluate("localStorage.setItem('recipe-app-season-filter', 'true')")
    pg.reload()
    _open(pg, server["url"])
    wait_until(pg, "document.querySelectorAll('.feed-item-season').length === 1")
    assert pg.inner_text(".feed-item-season") == "In season"
    assert f"{produce} tart" in pg.inner_text(".feed-item:has(.feed-item-season)")
    pg.click("#feeds-season")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 1")
    assert pg.get_attribute("#feeds-season", "aria-pressed") == "true"
    assert pg.inner_text("#feeds-panel-feed .feeds-matches") == "1 item matches"
    pg.fill("#feeds-search-input", "rice")
    wait_until(pg, "!!document.querySelector('#feeds-panel-feed .feeds-none')")
    assert pg.inner_text("#feeds-panel-feed .feeds-none") == "No item matches your search."
    pg.click(".feeds-search-clear")
    pg.click("#feeds-season")
    wait_until(pg, "document.querySelectorAll('#feeds-panel-feed .feed-item').length === 2")
    pg.evaluate("localStorage.removeItem('recipe-app-season-filter')")
    p.check_clean()


def test_opml_export_and_import(server, page, feeds, tmp_path):
    """OPML (0277): Export downloads the feeds; Import reads a file, says
    what came in and what was left out, and starts a refresh."""
    f = feeds.add("Test Kitchen", url="https://blog.example/feed")
    feeds.item(f, "Soup", 1)
    p = page()
    pg = p.page
    _open(pg, server["url"])
    pg.click("#feeds-settings")
    pg.wait_for_selector("#feed-settings-overlay:not([hidden])")
    with pg.expect_download() as got:
        pg.click("#feed-opml-export")
    download = got.value
    assert download.suggested_filename == "open-the-pantry-feeds.opml"
    saved = tmp_path / "out.opml"
    download.save_as(saved)
    assert b'xmlUrl="https://blog.example/feed"' in saved.read_bytes()
    assert pg.inner_text("#feed-opml-status") == "Exported 1 feed."
    upload = tmp_path / "in.opml"
    upload.write_text('<?xml version="1.0"?><opml version="2.0"><body>'
                      '<outline text="Same" xmlUrl="https://blog.example/feed"/>'
                      '<outline text="Local" xmlUrl="http://127.0.0.1:9/feed"/></body></opml>')
    pg.set_input_files("#feed-opml-file", str(upload))
    wait_until(pg, "document.querySelector('#feed-opml-status').textContent.startsWith('0 feeds imported, 2 feeds left out.')")
    assert pg.locator("#feed-opml-status li").count() == 2
    assert "Same — Already in your feeds." in pg.inner_text("#feed-opml-status")
    p.check_clean()


def test_what_to_eat_picks_a_feed_post(server, api, page, feeds):
    """Owner, 2026-12-06: What to eat?'s Library / Feeds switch. In Feeds,
    a post not dismissed or added is picked, its blog named under it; only
    In season shows among the choices; tapping it reads the post's recipe
    (here supplied by intercepting the request), with "View original" and
    a link to the Feeds page to add it. The switch is remembered."""
    add_recipe(api, f"Library dish {uuid.uuid4().hex[:6]}")
    f = feeds.add("Picker Kitchen")
    post = feeds.item(f, "Feed-only stew", summary="Slow and warm.")
    feeds.item(f, "Gone post", state="dismissed")
    feeds.item(f, "Added post", state="added")
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        pg = p.page
        pg.route("**/api/picker/feed-items/*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "id": post, "kind": "feed", "title": "Feed-only stew", "image_path": None, "thumbnail_url": None,
                "feed": "Picker Kitchen", "link": "https://blog.example/stew", "tags": [], "servings": "4",
                "ingredients": ["1 kg beef"], "steps": ["Simmer."], "source_url": "https://blog.example/stew"})))
        pg.goto(server["picker_url"])
        pg.wait_for_selector("#source-switch:not([hidden])")
        assert pg.get_attribute("[data-source='library']", "aria-pressed") == "true"
        pg.click("[data-source='feeds']")
        wait_until(pg, "document.querySelector(\"[data-source='feeds']\").getAttribute('aria-pressed') === 'true'"
                       " && !document.querySelector('#feeds-hint').hidden")
        wait_until(pg, "![...document.querySelectorAll('#choices .chip-group-label')]"
                       ".some((n) => /Meal type|Pace/.test(n.textContent))")
        pg.click("#pick-button")
        pg.wait_for_selector(".stage-card--result")
        card = pg.inner_text(".stage-card--result")
        assert "Feed-only stew" in card and "Picker Kitchen" in card
        assert pg.inner_text("#result-count") == "1 match"
        pg.click(".stage-card--result")
        pg.wait_for_selector("#reader-title")
        assert "#post-" in pg.url
        assert pg.inner_text("#reader-title") == "Feed-only stew"
        assert pg.get_attribute(".reader-edit", "href").endswith(f"/#feeds-item-{post}")
        assert pg.get_attribute(".reader-source", "href") == "https://blog.example/stew"
        assert pg.is_hidden("#reader-share-wrap")                    # Share is for the library's recipes
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#reader-overlay", state="hidden")
        pg.reload()
        pg.wait_for_selector("#source-switch:not([hidden])")
        wait_until(pg, "document.querySelector(\"[data-source='feeds']\").getAttribute('aria-pressed') === 'true'")
        p.check_clean()
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_what_to_eat_switching_source_drops_what_was_running(server, api, page, feeds):
    """GPT review of 0296: a Library pick still shuffling when Feeds is
    chosen doesn't land or put the Library card back; and of two quick
    switches, a slow answer for the first doesn't redraw the choices."""
    add_recipe(api, f"Library dish {uuid.uuid4().hex[:6]}", tags=[{"name": "Dinner", "category": "meal_type"}])
    for i in range(4):
        add_recipe(api, f"Shuffle filler {uuid.uuid4().hex[:6]} {i}")
    f = feeds.add("Race Kitchen")
    feeds.item(f, "Race post")
    assert api.put("/api/picker/settings", json={"enabled": True}).status_code == 200
    try:
        p = page()
        pg = p.page
        pg.goto(server["picker_url"])
        pg.wait_for_selector("#source-switch:not([hidden])")
        pg.click("#pick-button")
        wait_until(pg, "!!document.querySelector('.stage-card--shuffling')")          # the reel is playing
        pg.click("[data-source='feeds']")
        pg.wait_for_timeout(1500)                                                   # past the reel's end
        assert pg.locator(".stage-card--result").count() == 0
        assert pg.locator("#result-card-slot .stage-card--idle").count() == 1
        assert pg.is_hidden("#hide-button")
        # Feeds' options held back 1.5 s; Library chosen meanwhile wins.
        pg.click("[data-source='library']")
        pg.wait_for_selector("#choices .chip")
        pg.evaluate("""() => {
          const real = window.fetch;
          window.fetch = (url, options) => String(url).includes('source=feeds')
            ? real(url, options).then((r) => new Promise((ok) => setTimeout(() => ok(r), 1500)))
            : real(url, options);
        }""")
        pg.click("[data-source='feeds']")
        pg.click("[data-source='library']")
        pg.wait_for_timeout(2000)
        assert pg.get_attribute("[data-source='library']", "aria-pressed") == "true"
        assert pg.is_hidden("#feeds-hint")
        assert pg.locator("#choices .chip", has_text="Dinner").count() == 1
        p.check_clean()
    finally:
        api.put("/api/picker/settings", json={"enabled": False})


def test_a_link_to_one_post_opens_its_preview(server, page, feeds):
    """Owner, 2026-12-06: What to eat?'s "Add it from the Feeds page" lands
    on that post: #feeds-item-<id> opens the Feeds page with the post's
    preview, Add included, even when the post isn't in the first page of
    the list; the address becomes #feeds, so Back leaves the page. A post
    that's gone says so."""
    f = feeds.add("Deep Kitchen")
    old = feeds.item(f, "Far down the list", hours_ago=500)
    for i in range(55):
        feeds.item(f, f"Newer post {i}", hours_ago=1 + i)
    p = page()
    pg = p.page
    pg.route("**/api/feed-items/*/preview", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({
            "title": "Far down the list", "ingredients": ["1 cup rice"], "steps": ["Cook."], "state": "seen",
            "source_url": "https://blog.example/far", "in_library": None, "same_title": None})))
    pg.goto(f"{server['url']}/#feeds-item-{old}")
    pg.wait_for_selector("#recipe-detail-overlay:not([hidden]) .feed-preview-add")
    assert pg.inner_text("#recipe-detail-heading") == "Far down the list"
    assert pg.evaluate("location.hash") == "#feeds"
    assert pg.is_visible("#feeds-page")
    pg.keyboard.press("Escape")
    # Gone (an unknown id), or cleared since the link was made (GPT review
    # of 0299): the server says so, no preview opens, the page says so.
    cleared = feeds.item(f, "Cleared since", state="cleared")
    for gone in (999999, cleared):
        pg.goto(server["url"])
        pg.wait_for_selector("#topbar-ref-toggle")
        pg.evaluate("""() => { window.__said = []; const region = document.querySelector('#status-region');
          new MutationObserver(() => window.__said.push(region.textContent))
            .observe(region, { childList: true, characterData: true, subtree: true }); }""")
        with pg.expect_response(lambda r, gone=gone: r.url.endswith(f"/api/feed-items/{gone}")) as answer:
            pg.goto(f"{server['url']}/#feeds-item-{gone}")
        assert answer.value.status == 404
        wait_until(pg, "window.__said.some((t) => t.includes('no longer in your feeds'))")
        assert pg.is_hidden("#recipe-detail-overlay")
    p.check_clean()


def test_a_post_whose_recipe_couldnt_be_read_is_marked(server, page, feeds):
    """0303: a yellow warning sign before the title of a post checked
    unreadable; pressed, it says why under the row. A readable or unchecked
    post has none; a preview that reads it takes the sign away."""
    f = feeds.add()
    bad = feeds.item(f, "Pan review", 1, readable=0, unreadable_reason="No recipe was found on this page.")
    good = feeds.item(f, "Good soup", 2, readable=1)
    fresh = feeds.item(f, "Fresh post", 3)
    p = page()
    pg = p.page
    _open(pg, server["url"])
    mark = f".feed-item[data-id='{bad}'] .feed-item-title .feed-item-unreadable"
    pg.wait_for_selector(mark)
    for other in (good, fresh):
        assert pg.locator(f".feed-item[data-id='{other}'] .feed-item-unreadable").count() == 0
    assert pg.get_attribute(mark, "aria-label") == "Why this post's recipe couldn't be read"
    fill = pg.evaluate(f"getComputedStyle(document.querySelector(\"{mark} path\")).fill")
    assert fill == "rgb(242, 194, 48)"
    box = pg.locator(mark).bounding_box()
    assert 14 <= box["height"] <= 24
    pg.click(mark)
    line = f".feed-item[data-id='{bad}'] .feed-item-error"
    pg.wait_for_selector(f"{line}:not([hidden])")
    assert "No recipe was found on this page." in pg.inner_text(line)
    # Read now: the sign goes.
    pg.route(f"**/api/feed-items/{bad}/preview", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"item_id": bad, "title": "Pan review", "servings": None, "prep_time": None,
                         "cook_time": None, "total_time": None, "ingredients": ["1 pan"], "steps": ["Cook."],
                         "source_url": "https://blog.example/pan", "state": "seen", "recipe": None,
                         "in_library": None, "same_title": None})))
    pg.click(f".feed-item[data-id='{bad}'] .feed-item-open")
    pg.wait_for_selector(".feed-preview-add")
    assert pg.locator(mark).count() == 0
    p.check_clean()
