"""Cooking mode (0313; specs/cooking-mode-spec.md), in headless Chromium.

Landscape is a phone on its side (844 x 390), portrait the same phone
upright. Gestures by mouse where the pointer type doesn't matter, and by
touch (Chrome DevTools touch events) where it does: the grip's hold, a
second finger."""
import uuid

import pytest

from .conftest import _WATCH, add_recipe, wait_until

LANDSCAPE = {"width": 844, "height": 390}
PORTRAIT = {"width": 390, "height": 844}

# A wake lock that always works, so its state can be read (headless
# Chromium refuses the real one). __wakeLocks: locks held now;
# __wakeRequests: requests made. With __holdWakeLock set, answers wait for
# __answerWakeLock() (a slow browser, 0314); with __holdRelease set,
# releases wait for __finishRelease() (GPT review of 0322).
FAKE_WAKE_LOCK = """(() => {
  window.__wakeLocks = 0;
  window.__wakeRequests = 0;
  window.__holdWakeLock = false;
  window.__holdRelease = false;
  const waiting = [], releasing = [];
  window.__answerWakeLock = () => waiting.splice(0).forEach((go) => go());
  window.__finishRelease = () => releasing.splice(0).forEach((go) => go());
  const sentinel = () => {
    window.__wakeLocks += 1;
    const handlers = [];
    const done = (self) => { if (!self.released) { self.released = true; window.__wakeLocks -= 1; handlers.forEach((h) => h()); } };
    return { released: false, addEventListener: (t, fn) => handlers.push(fn),
             release: function () {
               if (!window.__holdRelease) { done(this); return Promise.resolve(); }
               return new Promise((resolve) => releasing.push(() => { done(this); resolve(); }));
             } };
  };
  const fake = { request: () => {
    window.__wakeRequests += 1;
    if (!window.__holdWakeLock) return Promise.resolve(sentinel());
    return new Promise((resolve) => waiting.push(() => resolve(sentinel())));
  } };
  Object.defineProperty(navigator, 'wakeLock', { value: fake, configurable: true });
})();"""

# Fullscreen and the orientation lock refused, as most browsers do outside
# an installed app.
REFUSING = """(() => {
  Element.prototype.requestFullscreen = function () { window.__fsAsked = (window.__fsAsked || 0) + 1; return Promise.reject(new TypeError('refused')); };
  if (screen.orientation) screen.orientation.lock = () => Promise.reject(new DOMException('refused', 'NotSupportedError'));
})();"""


class CookPage:
    def __init__(self, browser, locale="en", touch=False, refuse=False):
        self.context = browser.new_context(viewport=LANDSCAPE, locale=locale, has_touch=touch, service_workers="block")
        self.context.add_init_script(_WATCH)
        self.context.add_init_script(FAKE_WAKE_LOCK)
        if refuse:
            self.context.add_init_script(REFUSING)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.cdp = self.context.new_cdp_session(self.page) if touch else None

    def touch(self, kind, *points):
        self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y} for x, y in points]})

    def check_clean(self):
        assert self.errors == [], f"JavaScript errors: {self.errors}"
        assert self.page.evaluate("window.__cspViolations || []") == []


@pytest.fixture
def cook(browser):
    made = []

    def make(**kw):
        c = CookPage(browser, **kw)
        made.append(c)
        return c
    yield make
    try:
        for c in made:
            c.check_clean()
    finally:
        for c in made:
            c.context.close()


def _with_notes(api, r, notes):
    assert api.patch(f"/api/recipes/{r['id']}/notes", json={"notes": notes}).status_code == 200
    return r


def _recipe(api, **extra):
    steps = ["Dough:"] + [f"Step number {k} of a long recipe, with enough words to take two lines." for k in range(1, 31)]
    return _with_notes(api, add_recipe(api, f"Cook {uuid.uuid4().hex[:6]}",
                       ingredients=[{"raw_line": "1 cup flour"}, {"raw_line": "Sauce:"}, {"raw_line": "2 eggs"}]
                       + [{"raw_line": f"{k} g spice number {k}"} for k in range(1, 26)],
                       steps=steps, **extra), "Rest the dough overnight.")


def _start(c, server, checkboxes=True, split=None):
    pg = c.page
    pg.goto(server["url"])
    pg.evaluate(f"""localStorage.clear(); localStorage.setItem('recipe-app-checkboxes', '{str(checkboxes).lower()}');
                   localStorage.setItem('recipe-app-wakelock-default', 'false'); null""")
    if split is not None:
        pg.evaluate(f"localStorage.setItem('recipe-app-cook-split', {split!r}); null")
    pg.reload()
    return pg


def _open(pg, r):
    pg.wait_for_selector(f"text={r['title']}")
    pg.click(f"text={r['title']}")
    pg.wait_for_selector("#recipe-detail-heading")


def _enter(pg):
    pg.click("#cook-mode-enter")
    pg.wait_for_selector("#cook-mode .cook-ingredients .cook-row")


def _in_cook(pg):
    return pg.evaluate("!!document.querySelector('#cook-mode')")


def _row(pg, col, text):
    return pg.locator(f"#cook-mode .{col} li.cook-row:has-text('{text}')").first


def _center(loc):
    b = loc.bounding_box()
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


def _long_press(pg, loc, ms=650):
    x, y = _center(loc)
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.wait_for_timeout(ms)
    pg.mouse.up()


def test_only_the_lists_two_columns_scale_and_the_address(server, api, cook):
    r = _recipe(api)
    c = cook()
    pg = _start(c, server)
    _open(pg, r)
    # The recipe view's scale is where cooking mode starts.
    pg.click(".scale-button[aria-label='Double the quantities']")
    _enter(pg)
    assert pg.evaluate("location.hash") == f"#recipe-{r['id']}/cook"
    visible = pg.evaluate("""(() => {
      const shown = (s) => [...document.querySelectorAll(s)].some((n) => n.getClientRects().length && getComputedStyle(n).visibility !== 'hidden');
      const cover = document.querySelector('#cook-mode').getBoundingClientRect();
      return { title: document.querySelector('#cook-mode').innerText.includes(%r),
               ingredients: shown('#cook-mode .cook-ingredients li'), steps: shown('#cook-mode .cook-steps li'),
               notes: document.querySelector('#cook-mode .cook-notes').innerText,
               scale: document.querySelector('.cook-scale-toggle').textContent,
               exit: shown('#cook-mode .cook-steps .cook-exit'),
               covers: cover.width === innerWidth && cover.height === innerHeight,
               photo: shown('#cook-mode img'), share: shown('#cook-mode .share-toggle') };
    })()""" % r["title"])
    assert visible == {"title": False, "ingredients": True, "steps": True, "notes": "Notes\nRest the dough overnight.",
                       "scale": "×2 ▾", "exit": True, "covers": True, "photo": False, "share": False}, visible
    assert pg.locator("#cook-mode li:has-text('2 cups flour')").count() == 1
    # Two columns, ingredients about 35 %, side by side.
    cols = pg.evaluate("""[...document.querySelectorAll('#cook-mode .cook-col')].map((n) => {
      const b = n.getBoundingClientRect(); return [b.left, b.width, b.height]; })""")
    assert cols[0][0] < cols[1][0] and abs(cols[0][1] / 844 - 0.35) < 0.02, cols
    # Each column scrolls on its own; the page doesn't.
    scrolled = pg.evaluate("""(() => {
      const [a, b] = document.querySelectorAll('#cook-mode .cook-col');
      b.scrollTop = 300;
      return [a.scrollTop, b.scrollTop, a.scrollHeight > a.clientHeight, b.scrollHeight > b.clientHeight,
              document.scrollingElement.scrollHeight <= innerHeight || getComputedStyle(document.body).position === 'fixed'];
    })()""")
    assert scrolled == [0, 300, True, True, True], scrolled
    # The heading stays in view.
    assert pg.evaluate("document.querySelector('.cook-steps .cook-col-head').getBoundingClientRect().top") == 0
    # A scale change in cooking mode carries back.
    pg.click(".cook-scale-toggle")
    pg.click("#cook-scale-menu .scale-button[aria-label='Half the quantities']")
    assert pg.locator("#cook-mode li:has-text('1/2 cup flour')").count() == 1
    assert pg.text_content(".cook-scale-toggle") == "×½ ▾"
    # Back leaves cooking mode, not the recipe.
    pg.go_back()
    wait_until(pg, "!document.querySelector('#cook-mode')")
    assert pg.is_visible("#recipe-detail-heading")
    assert pg.get_attribute(".recipe-ingredients .scale-button[aria-label='Half the quantities']", "aria-pressed") == "true"
    assert pg.locator(".recipe-ingredients li:has-text('1/2 cup flour')").count() == 1
    # Forward comes back to it.
    pg.go_forward()
    pg.wait_for_selector("#cook-mode .cook-row")
    # Exit leaves it too, through the same history entry.
    pg.click("#cook-mode .cook-steps .cook-exit")
    wait_until(pg, "!document.querySelector('#cook-mode')")
    assert pg.evaluate("location.hash") == ""
    assert pg.is_visible("#recipe-detail-heading")
    # A reload at #recipe-<id>/cook stays in cooking mode, and Back then
    # leaves it, still on the recipe.
    _enter(pg)
    pg.reload()
    pg.wait_for_selector("#cook-mode .cook-row")
    pg.go_back()
    wait_until(pg, "!document.querySelector('#cook-mode')")
    assert pg.is_visible("#recipe-detail-heading")
    assert pg.evaluate("location.hash") == f"#recipe-{r['id']}"


def test_portrait_shows_only_the_message(server, api, cook):
    r = _recipe(api)
    c = cook()
    pg = _start(c, server)
    _open(pg, r)
    _enter(pg)
    pg.evaluate("document.querySelectorAll('#cook-mode .cook-col')[0].scrollTop = 120; document.querySelectorAll('#cook-mode .cook-col')[1].scrollTop = 400; null")
    pg.wait_for_timeout(100)
    pg.set_viewport_size(PORTRAIT)
    pg.wait_for_timeout(100)
    shown = pg.evaluate("""(() => {
      const b = document.querySelector('#cook-mode .cook-turn button').getBoundingClientRect();
      return [document.querySelector('#cook-mode .cook-turn').innerText.trim(), b.height >= 44 && b.width >= 44,
              document.querySelector('.cook-main').getClientRects().length];
    })()""")
    assert shown == ["Turn your device sideways to cook.\n\nExit", True, 0], shown
    pg.set_viewport_size(LANDSCAPE)
    wait_until(pg, "document.querySelectorAll('#cook-mode .cook-col')[1].scrollTop === 400")
    assert pg.evaluate("document.querySelectorAll('#cook-mode .cook-col')[0].scrollTop") == 120
    # Turned with a row shown large (0314): only the message and Exit, focus
    # on Exit; the row isn't shown large again on the way back.
    row = _row(pg, "cook-steps", "Step number 2 of")
    row.scroll_into_view_if_needed()
    _long_press(pg, row)
    pg.wait_for_selector(".cook-zoom")
    pg.set_viewport_size(PORTRAIT)
    wait_until(pg, "!document.querySelector('.cook-zoom')")
    shown = pg.evaluate("""[[...document.querySelectorAll('#cook-mode > *:not(.visually-hidden)')].filter((n) => n.getClientRects().length).map((n) => n.className),
      document.activeElement.matches('.cook-turn button')]""")
    assert shown == [["cook-turn"], True], shown
    pg.set_viewport_size(LANDSCAPE)
    pg.wait_for_timeout(100)
    assert pg.locator(".cook-zoom").count() == 0 and not pg.evaluate("document.querySelector('.cook-main').inert")
    # Exit from portrait works too.
    pg.set_viewport_size(PORTRAIT)
    pg.click("#cook-mode .cook-turn button")
    wait_until(pg, "!document.querySelector('#cook-mode')")


def test_taps_tick_rows_and_the_ticks_are_the_recipe_views(server, api, cook):
    r = _recipe(api)
    c = cook()
    pg = _start(c, server)
    _open(pg, r)
    pg.click(".recipe-ingredients li:has-text('2 eggs') .tick-row")   # ticked in the recipe view
    _enter(pg)
    assert _row(pg, "cook-ingredients", "2 eggs").evaluate("li => li.classList.contains('is-ticked')")
    # A tap anywhere on the row: an ingredient, a step, the box itself.
    _row(pg, "cook-ingredients", "1 cup flour").click(position={"x": 200, "y": 5})
    _row(pg, "cook-steps", "Step number 1 of").click()
    _row(pg, "cook-ingredients", "2 eggs").locator(".tick-box").click()
    ticked = lambda: pg.evaluate("[...document.querySelectorAll('#cook-mode li.is-ticked')].map((l) => l.innerText.trim())")  # noqa: E731
    assert ticked() == ["1 cup flour", "1.\nStep number 1 of a long recipe, with enough words to take two lines."], ticked()
    assert pg.evaluate("[...document.querySelectorAll('#cook-mode li.is-ticked .tick-box')].every((b) => b.checked)")
    # Kept: leaving and coming back, a reload, leaving the recipe.
    pg.keyboard.press("Escape")
    wait_until(pg, "!document.querySelector('#cook-mode')")
    assert pg.locator("#recipe-detail-body li.is-ticked").count() == 2
    _enter(pg)
    assert pg.locator("#cook-mode li.is-ticked").count() == 2
    pg.reload()
    pg.wait_for_selector("#cook-mode .cook-row")
    assert pg.locator("#cook-mode li.is-ticked").count() == 2
    pg.go_back()
    pg.click("#recipe-detail-close")
    _open(pg, r)
    _enter(pg)
    assert pg.locator("#cook-mode li.is-ticked").count() == 2

    # Checkboxes off: a tap does nothing, and there are no boxes.
    c2 = cook()
    pg2 = _start(c2, server, checkboxes=False)
    _open(pg2, r)
    _enter(pg2)
    assert pg2.locator("#cook-mode .tick-box").count() == 0
    _row(pg2, "cook-steps", "Step number 2 of").click()
    _row(pg2, "cook-ingredients", "1 cup flour").click()
    assert pg2.locator("#cook-mode li.is-ticked").count() == 0
    assert pg2.locator("#cook-mode .cook-steps li[data-number='2']").count() == 1


def test_long_press_shows_a_row_large(server, api, cook):
    r = _recipe(api)
    c = cook(touch=True)
    pg = _start(c, server)
    _open(pg, r)
    _enter(pg)
    step = _row(pg, "cook-steps", "Step number 3 of")
    _long_press(pg, step)
    pg.wait_for_selector("#cook-mode .cook-zoom")
    zoom = pg.evaluate("""(() => {
      const z = document.querySelector('.cook-zoom'), t = z.querySelector('.cook-zoom-text');
      return [t.innerText, parseFloat(getComputedStyle(t).fontSize) / parseFloat(getComputedStyle(document.querySelector('#cook-mode')).fontSize),
              document.activeElement.classList.contains('cook-zoom-close'), String(getSelection()).length];
    })()""")
    assert zoom[0].startswith("3.") and "Step number 3 of" in zoom[0], zoom
    assert 1.5 <= zoom[1] <= 2.01 and zoom[2] and zoom[3] == 0, zoom
    assert not step.evaluate("li => li.classList.contains('is-ticked')")   # the press didn't tick it
    # A tap closes it, without ticking the row beneath; focus back on the row.
    pg.mouse.click(400, 300)
    wait_until(pg, "!document.querySelector('.cook-zoom')")
    assert not step.evaluate("li => li.classList.contains('is-ticked')")
    assert step.evaluate("li => document.activeElement === li")
    # An ingredient, at the current scale; closed with ×, then with Escape
    # (Escape leaves cooking mode on).
    flour = _row(pg, "cook-ingredients", "1 cup flour")
    _long_press(pg, flour)
    pg.wait_for_selector(".cook-zoom")
    assert pg.inner_text(".cook-zoom-text") == "1 cup flour"
    pg.click(".cook-zoom-close")
    wait_until(pg, "!document.querySelector('.cook-zoom')")
    _long_press(pg, flour)
    pg.wait_for_selector(".cook-zoom")
    pg.keyboard.press("Escape")
    wait_until(pg, "!document.querySelector('.cook-zoom')")
    assert _in_cook(pg) and not flour.evaluate("li => li.classList.contains('is-ticked')")
    # Back with it open closes only it.
    _long_press(pg, flour)
    pg.wait_for_selector(".cook-zoom")
    pg.go_back()
    wait_until(pg, "!document.querySelector('.cook-zoom')")
    assert _in_cook(pg) and pg.evaluate("location.hash") == f"#recipe-{r['id']}/cook"
    # A press that moves (a scroll) opens nothing; neither does one released
    # outside the row.
    x, y = _center(flour)
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.move(x, y + 30, steps=4)
    pg.wait_for_timeout(650)
    pg.mouse.up()
    assert pg.locator(".cook-zoom").count() == 0
    assert not flour.evaluate("li => li.classList.contains('is-ticked')")
    # A second finger cancels it (touch).
    x, y = _center(step)
    c.touch("touchStart", (x, y))
    pg.wait_for_timeout(100)
    c.touch("touchStart", (x, y), (x + 200, y))
    pg.wait_for_timeout(600)
    c.touch("touchEnd")
    pg.wait_for_timeout(50)
    assert pg.locator(".cook-zoom").count() == 0
    # A touch long press opens it, with no context menu or selection.
    c.touch("touchStart", (x, y))
    pg.wait_for_timeout(650)
    c.touch("touchEnd")
    pg.wait_for_selector(".cook-zoom")
    assert pg.evaluate("String(getSelection())") == ""
    assert not step.evaluate("li => li.classList.contains('is-ticked')")
    pg.click(".cook-zoom-close")
    # The row's context menu is cancelled in cooking mode.
    cancelled = pg.evaluate("""(() => {
      const li = document.querySelector('#cook-mode .cook-row');
      const e = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
      li.dispatchEvent(e); return e.defaultPrevented;
    })()""")
    assert cancelled


def test_keyboard(server, api, cook):
    r = _recipe(api)
    c = cook()
    pg = _start(c, server)
    _open(pg, r)
    _enter(pg)
    # First focus: the first ingredient row; the box is out of the tab order.
    assert pg.evaluate("document.activeElement.matches('.cook-ingredients .cook-row')")
    assert pg.evaluate("document.activeElement.getAttribute('aria-describedby')") == "cook-row-hint"
    assert pg.inner_text("#cook-row-hint") == "Press and hold, or press Enter, to show this large."
    pg.keyboard.press("Space")
    assert pg.evaluate("document.activeElement.classList.contains('is-ticked')")
    pg.keyboard.press("Space")
    assert not pg.evaluate("document.activeElement.classList.contains('is-ticked')")
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".cook-zoom")
    assert pg.evaluate("document.activeElement.classList.contains('cook-zoom-close')")
    pg.keyboard.press("Tab")                                     # kept inside the large view
    assert pg.evaluate("document.activeElement.classList.contains('cook-zoom-close')")
    pg.keyboard.press("Enter")                                   # × from the keyboard
    wait_until(pg, "!document.querySelector('.cook-zoom')")
    assert pg.evaluate("document.activeElement.matches('.cook-ingredients .cook-row')")
    # Tab order: scale, rows, the separator, Exit, the steps; and it wraps
    # inside cooking mode.
    seen = []
    for _ in range(140):
        pg.keyboard.press("Tab")
        seen.append(pg.evaluate("""(() => { const a = document.activeElement;
          return !a.closest('#cook-mode') ? 'OUTSIDE' : a.classList.contains('cook-exit') ? 'cook-exit' : (a.className.split(' ')[0] || a.tagName); })()"""))
    assert "OUTSIDE" not in seen and "cook-grip" in seen and "cook-exit" in seen and "cook-scale-toggle" in seen, seen
    i_grip, i_exit = seen.index("cook-grip"), seen.index("cook-exit")
    assert i_grip < i_exit


def test_the_split(server, api, cook):
    r = _recipe(api)
    c = cook(touch=True)
    pg = _start(c, server)
    _open(pg, r)
    _enter(pg)
    grip = pg.locator(".cook-grip")
    attrs = pg.evaluate("""(() => { const g = document.querySelector('.cook-grip');
      return ['role', 'aria-orientation', 'aria-valuemin', 'aria-valuemax', 'aria-valuenow', 'aria-valuetext', 'aria-label']
        .map((a) => g.getAttribute(a)).concat([g.getBoundingClientRect().width]); })()""")
    assert attrs == ["separator", "vertical", "25", "75", "35", "Ingredients 35%", "Resize columns", 44], attrs
    split = lambda: int(grip.get_attribute("aria-valuenow"))  # noqa: E731
    width = lambda: pg.evaluate("document.querySelector('.cook-ingredients').getBoundingClientRect().width")  # noqa: E731
    # Each column's share of the width beside the grip (0314: 75 % left the
    # Steps 19.8 % of the screen).
    shares = lambda: pg.evaluate("""(() => {
      const w = (s) => document.querySelector(s).getBoundingClientRect().width;
      const room = w('.cook-main') - w('.cook-grip');
      return [Math.round(w('.cook-ingredients') / room * 100), Math.round(w('.cook-steps') / room * 100)]; })()""")  # noqa: E731
    x, y = _center(grip)
    # A quick swipe across it moves nothing (and scrolls nothing).
    c.touch("touchStart", (x, y))
    for k in range(1, 6):
        c.touch("touchMove", (x + k * 30, y))
    c.touch("touchEnd")
    assert split() == 35
    # Held, then dragged: it moves; not past 75 %.
    c.touch("touchStart", (x, y))
    pg.wait_for_timeout(400)
    assert pg.evaluate("document.querySelector('.cook-grip').classList.contains('is-grabbed')")
    for k in range(1, 8):
        c.touch("touchMove", (x + k * 15, y))
    c.touch("touchEnd")
    assert 45 <= split() <= 50, split()
    assert abs(width() / (844 - 44) * 100 - split()) < 1.5
    c.touch("touchStart", (x + 100, y))
    pg.wait_for_timeout(400)
    for k in range(1, 12):
        c.touch("touchMove", (x + 100 + k * 60, y))
    c.touch("touchEnd")
    assert split() == 75
    assert shares() == [75, 25], shares()
    # With a mouse it moves at once; not under 25 %.
    gx, gy = _center(grip)
    pg.mouse.move(gx, gy)
    pg.mouse.down()
    pg.mouse.move(20, gy, steps=5)
    pg.mouse.up()
    assert split() == 25
    assert shares() == [25, 75], shares()
    # Double tap: back to 35.
    gx, gy = _center(grip)
    for _ in range(2):
        c.touch("touchStart", (gx, gy))
        c.touch("touchEnd")
        pg.wait_for_timeout(80)
    assert split() == 35
    # Arrows move it 5 %, announced through its value.
    grip.focus()
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowRight")
    assert split() == 45 and grip.get_attribute("aria-valuetext") == "Ingredients 45%"
    # Remembered after a reload.
    assert pg.evaluate("localStorage.getItem('recipe-app-cook-split')") == "45"
    pg.reload()
    pg.wait_for_selector("#cook-mode .cook-grip")
    assert split() == 45
    # A resize keeps it valid and each column where it was: the step that
    # was at the top is still in view (the text reflows, so not the same
    # number of pixels).
    top_row = """(() => { const col = document.querySelectorAll('#cook-mode .cook-col')[1];
      const head = col.querySelector('.cook-col-head').getBoundingClientRect().bottom;
      return [...col.querySelectorAll('li[data-number]')].find((li) => li.getBoundingClientRect().bottom > head + 1).dataset.number; })()"""
    pg.evaluate("document.querySelectorAll('#cook-mode .cook-col')[1].scrollTop = 600; null")
    pg.wait_for_timeout(50)
    before = pg.evaluate(top_row)
    assert before != "1"
    pg.set_viewport_size({"width": 700, "height": 360})
    pg.wait_for_timeout(100)
    in_view = pg.evaluate("""(n) => { const col = document.querySelectorAll('#cook-mode .cook-col')[1];
      const c = col.getBoundingClientRect(), r = col.querySelector(`li[data-number="${n}"]`).getBoundingClientRect();
      return r.bottom > c.top && r.top < c.bottom; }""", before)
    assert split() == 45 and in_view and pg.evaluate("document.querySelectorAll('#cook-mode .cook-col')[1].scrollTop") > 0


@pytest.mark.parametrize("stored,expected", [(None, 35), ("abc", 35), ("10", 35), ("90", 35), ("60", 60)])
def test_a_stored_split_that_isnt_valid(server, api, cook, stored, expected):
    r = add_recipe(api, f"Cook split {uuid.uuid4().hex[:6]}")
    c = cook()
    pg = _start(c, server, split=stored)
    _open(pg, r)
    _enter(pg)
    assert pg.get_attribute(".cook-grip", "aria-valuenow") == str(expected)


def test_wake_lock_and_refused_fullscreen(server, api, cook):
    r = add_recipe(api, f"Cook lock {uuid.uuid4().hex[:6]}")
    c = cook(refuse=True)
    pg = _start(c, server)
    _open(pg, r)
    assert not pg.is_checked("#wakelock-recipe")
    _enter(pg)
    wait_until(pg, "window.__wakeLocks === 1")
    assert pg.evaluate("window.__fsAsked") == 1              # asked, refused, ignored
    pg.click("#cook-mode .cook-steps .cook-exit")
    wait_until(pg, "!document.querySelector('#cook-mode') && window.__wakeLocks === 0")
    assert not pg.is_checked("#wakelock-recipe")
    # Turned on before: still on after.
    pg.click("label[for=wakelock-recipe]")
    wait_until(pg, "window.__wakeLocks === 1")
    _enter(pg)
    pg.go_back()
    wait_until(pg, "!document.querySelector('#cook-mode')")
    assert pg.evaluate("window.__wakeLocks") == 1 and pg.is_checked("#wakelock-recipe")
    # Closing the recipe releases it, as before.
    pg.click("#recipe-detail-close")
    wait_until(pg, "window.__wakeLocks === 0")


def test_a_late_wake_lock_answer(server, api, cook):
    """GPT review of 0313: leaving cooking mode while the browser is still
    answering the wake lock request kept a lock nobody wanted; overlapping
    requests made a second lock and lost the first."""
    r = add_recipe(api, f"Cook late {uuid.uuid4().hex[:6]}")
    c = cook()
    pg = _start(c, server)
    _open(pg, r)
    pg.evaluate("window.__holdWakeLock = true; null")
    _enter(pg)
    wait_until(pg, "window.__wakeRequests === 1")
    pg.click("#cook-mode .cook-steps .cook-exit")
    wait_until(pg, "!document.querySelector('#cook-mode')")
    pg.evaluate("window.__answerWakeLock(); null")
    pg.wait_for_timeout(100)
    assert pg.evaluate("window.__wakeLocks") == 0 and not pg.is_checked("#wakelock-recipe")
    # Two asks while one is pending: one request, one lock.
    pg.evaluate("window.__wakeRequests = 0; null")
    _enter(pg)
    pg.go_back()
    wait_until(pg, "!document.querySelector('#cook-mode')")
    pg.click("label[for=wakelock-recipe]")
    pg.wait_for_timeout(100)
    pg.evaluate("window.__answerWakeLock(); null")
    wait_until(pg, "window.__wakeLocks === 1")
    pg.wait_for_timeout(100)
    assert pg.evaluate("[window.__wakeRequests, window.__wakeLocks]") == [1, 1]
    assert pg.is_checked("#wakelock-recipe")
    # Closing the recipe while asking: nothing kept.
    pg.click("label[for=wakelock-recipe]")
    wait_until(pg, "window.__wakeLocks === 0")
    pg.click("label[for=wakelock-recipe]")
    pg.click("#recipe-detail-close")
    pg.evaluate("window.__answerWakeLock(); null")
    pg.wait_for_timeout(100)
    assert pg.evaluate("window.__wakeLocks") == 0


def test_keep_screen_on_turned_back_on_while_letting_go(server, api, cook):
    """GPT review of 0322: Keep screen on turned off and back on before the
    browser had let the lock go showed the switch on with no lock held,
    whether the lock was held or a late answer was being let go."""
    r = add_recipe(api, f"Cook relock {uuid.uuid4().hex[:6]}")
    c = cook()
    pg = _start(c, server)
    _open(pg, r)
    switch = "label[for=wakelock-recipe]"
    if not pg.is_checked("#wakelock-recipe"):
        pg.click(switch)
    wait_until(pg, "window.__wakeLocks === 1")
    # A held lock: off (its release waits), on again, then the release ends.
    pg.evaluate("window.__holdRelease = true; window.__wakeRequests = 0; null")
    pg.click(switch)
    pg.click(switch)
    wait_until(pg, "window.__wakeRequests === 1")
    pg.evaluate("window.__finishRelease(); null")
    wait_until(pg, "window.__wakeLocks === 1")
    pg.wait_for_timeout(100)
    assert pg.evaluate("window.__wakeLocks") == 1 and pg.is_checked("#wakelock-recipe")
    # A late answer being let go: on, off before the answer, on again while
    # that lock's release waits; it asks again once the release ends.
    pg.click(switch)
    pg.evaluate("window.__finishRelease(); null")
    wait_until(pg, "window.__wakeLocks === 0")
    pg.evaluate("window.__holdWakeLock = true; window.__wakeRequests = 0; null")
    pg.click(switch)
    wait_until(pg, "window.__wakeRequests === 1")
    pg.click(switch)
    pg.evaluate("window.__answerWakeLock(); null")
    pg.wait_for_timeout(50)
    pg.evaluate("window.__holdWakeLock = false; null")
    pg.click(switch)
    pg.evaluate("window.__finishRelease(); null")
    wait_until(pg, "window.__wakeLocks === 1")
    pg.wait_for_timeout(100)
    assert pg.evaluate("[window.__wakeRequests, window.__wakeLocks]") == [2, 1]
    assert pg.is_checked("#wakelock-recipe")
    pg.evaluate("window.__holdRelease = false; null")
    pg.click("#recipe-detail-close")
    wait_until(pg, "window.__wakeLocks === 0")


def test_french(server, api, cook):
    r = _with_notes(api, add_recipe(api, f"Cuisine {uuid.uuid4().hex[:6]}"), "Une note.")
    c = cook(locale="fr")
    pg = _start(c, server)
    _open(pg, r)
    assert pg.inner_text("#cook-mode-enter") == "Mode cuisine"
    _enter(pg)
    texts = pg.evaluate("""[...document.querySelectorAll('#cook-mode h2, #cook-mode .cook-steps .cook-exit')].map((n) => n.textContent)
      .concat([document.querySelector('#cook-row-hint').textContent, document.querySelector('.cook-grip').getAttribute('aria-label')])""")
    assert texts == ["Ingrédients", "Étapes", "Quitter", "Notes",
                     "Maintenez le doigt appuyé, ou appuyez sur Entrée, pour afficher en grand.",
                     "Redimensionner les colonnes"], texts
    pg.set_viewport_size(PORTRAIT)
    assert pg.inner_text("#cook-mode .cook-turn p") == "Tournez l'appareil à l'horizontale pour cuisiner."
