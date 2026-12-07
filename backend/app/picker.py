"""What to eat? / On mange quoi?: a second, read-only page on its own port.

Choose a meal type, cooking style, main ingredient, pace and/or language
(or none),
press one button, get one random recipe that matches, and read it right
there (read-only; editing stays in the main app). specs/dinner-picker-spec.md has the full design.

What lives here:

* The picker's API: GET /api/picker/options, /random, /recipes/{id} (one
  recipe to read in the picker, read-only) and /status. Mounted on both
  ports (the main app uses /status for its top-bar link).
* The switch, PUT /api/picker/settings, on the main port only. Saved in the
  database (PickerSettings), so a restored backup brings it back; read at
  start-up. Not behind the settings password: the page shows nothing the
  main app doesn't already show without one, and changes nothing.
* The picker port (8091 in the container). A second uvicorn listener in this
  process serves a separate, small app, not the main one, started and
  stopped from Settings without a restart (the same pattern as the HTTPS
  listener in https_setup.py). It mounts no route that changes anything, so
  nothing can be changed through it. The host-name check and the rate limit
  apply as on the main port (main.py passes the same middleware);
  RECIPE_APP_API_KEY does not, since it guards write and admin routes and
  this port has none.

Matching differs from the main list on purpose. Within a category the
choices are alternatives (Dinner or Lunch; quick or moderate); across
categories all must hold. A category with nothing chosen restricts nothing.
Cocktails are never offered and never picked: any recipe tagged with the
Cocktails meal type or a cocktail cooking style is a drink, even if it also
carries a food tag.

Language (0125) is English or French: the Language set in Edit recipe, or
else guessed from the title, ingredients and steps (app/language.py). The
page shows the choice only when the library has recipes in both.
"""
import asyncio
import contextlib
import os
import random
import threading
from datetime import datetime
from collections import Counter
from typing import Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from . import https_setup, models, schemas, seasons
from .database import SessionLocal, UPLOADS_DIR, get_db
from .file_validation import safe_join
from .language import LANGUAGES, recipe_language
from .init_db import SEED_TAGS
from .logging_setup import get_logger
from .routes.common import recipe_export_response

log = get_logger("picker")


def _port(var: str, default: int) -> int:
    raw = os.environ.get(var, "").strip()
    if not raw:
        return default
    try:
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    except ValueError:
        pass
    log.warning("%s=%r isn't a port number (1-65535); using %s", var, raw, default)
    return default


def _web_address(var: str) -> str:
    """An http(s) address from the environment, without a trailing slash, or
    "" if unset or not a web address (logged: it would make a broken link)."""
    raw = os.environ.get(var, "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if parts.scheme.lower() in ("http", "https") and parts.netloc:
        return raw.rstrip("/")
    log.warning("%s=%r isn't an http:// or https:// address; ignored", var, raw)
    return ""


# The port inside the container. The compose files publish 8091:8091.
LISTEN_PORT = _port("RECIPE_APP_PICKER_PORT", 8091)
# The links between the two pages. Needed only when the compose file
# publishes a port under another number, or behind a proxy.
PICKER_PUBLIC_URL = _web_address("RECIPE_APP_PICKER_PUBLIC_URL")
PICKER_PUBLIC_PORT = _port("RECIPE_APP_PICKER_PUBLIC_PORT", LISTEN_PORT)
MAIN_PUBLIC_URL = _web_address("RECIPE_APP_PUBLIC_URL")
MAIN_PUBLIC_PORT = _port("RECIPE_APP_MAIN_PUBLIC_PORT", 8090)

CATEGORIES = ("meal_type", "cooking_style", "main_ingredient")
PACES = ("quick", "moderate", "long")
# Tastiness nudges the odds a little and never rules anything out: 5 stars
# comes up 1.5x as often as 1 star, 1.2x as often as unrated. Favourites,
# pace and difficulty carry no weight (pace is a filter only).
TASTINESS_WEIGHTS = {None: 1.0, 1: 0.8, 2: 0.9, 3: 1.0, 4: 1.1, 5: 1.2}
MAX_EXCLUDE = 500          # recipe ids already shown this round; extra ones ignored
MAX_HIDDEN = 1000          # "Not this one" on this device (0282); extra ones ignored
MAX_IDS_PER_CATEGORY = 500
SHUFFLE_TITLES = 8         # other matching titles for the shuffle effect
IMAGE_EXTENSIONS = (".jpg", ".png", ".gif", ".webp")

# Built-in tags first, in the order they're seeded (Breakfast, Brunch,
# Lunch, Dinner...); tags added later follow alphabetically.
_BUILTIN_ORDER = {(name, category): i for i, (name, category, _sub) in enumerate(SEED_TAGS)}

# Seeded in tests (test_picker.py); otherwise seeded from the system.
_rng = random.Random()


# ---------------------------------------------------------------------------
# Which recipes can be picked
# ---------------------------------------------------------------------------

def _is_cocktail_tag(category: str, name: str, subgroup: Optional[str]) -> bool:
    return ((category == "meal_type" and (name or "").strip().lower() == "cocktails")
            or (category == "cooking_style" and subgroup == "cocktail"))


def _drink_recipe_ids():
    """Recipes with a cocktail tag, as a subquery: never offered, never picked."""
    cocktail_tags = select(models.Tag.id).where(or_(
        and_(models.Tag.category == "meal_type", func.lower(func.trim(models.Tag.name)) == "cocktails"),
        and_(models.Tag.category == "cooking_style", models.Tag.subgroup == "cocktail"),
    ))
    return select(models.recipe_tags.c.recipe_id).where(models.recipe_tags.c.tag_id.in_(cocktail_tags))


def _tag_order(name: str, category: str):
    i = _BUILTIN_ORDER.get((name, category))
    return (0, i, "") if i is not None else (1, 0, name.casefold())


def _safe_image(name: Optional[str]) -> Optional[str]:
    # The name comes from the database, which a restored backup can fill
    # with anything; only a name the app could have stored is sent on.
    return name if name and safe_join(UPLOADS_DIR, name) and name.endswith(IMAGE_EXTENSIONS) else None


# ---------------------------------------------------------------------------
# Addresses for the links between the two pages
# ---------------------------------------------------------------------------

def _request_host(request: Optional[Request]) -> str:
    host = (request.url.hostname if request is not None else None) or "localhost"
    return f"[{host}]" if ":" in host else host     # IPv6 literal


def main_url(request: Optional[Request]) -> str:
    """Where the main app is, for the result card and the header link: the
    configured address, else the secure address while HTTPS is on (the
    Traefik route's, or the app's own while its listener runs), else plain
    http on the name the picker was opened at."""
    if MAIN_PUBLIC_URL:
        return MAIN_PUBLIC_URL
    proxy_https = _web_address("RECIPE_APP_HTTPS_URL")
    if proxy_https:
        return proxy_https
    try:
        st = https_setup.status()
        if st.get("enabled") and st.get("url") and st.get("listening"):
            return st["url"].rstrip("/")
    except Exception:
        log.exception("Couldn't read the HTTPS status for the picker's link")
    return f"http://{_request_host(request)}:{MAIN_PUBLIC_PORT}"


def picker_url(request: Optional[Request]) -> str:
    """Where the picker is, for the main app's top bar and Settings. Always
    plain http:// unless RECIPE_APP_PICKER_PUBLIC_URL says otherwise (the
    picker itself has no HTTPS), even when the main app was opened over it."""
    if PICKER_PUBLIC_URL:
        return PICKER_PUBLIC_URL + "/"
    return f"http://{_request_host(request)}:{PICKER_PUBLIC_PORT}/"


# ---------------------------------------------------------------------------
# The switch (saved in the database) and the listener
# ---------------------------------------------------------------------------

def saved_enabled() -> bool:
    db = SessionLocal()
    try:
        s = db.get(models.PickerSettings, 1)
        return bool(s and s.enabled)
    finally:
        db.close()


def _save_enabled(on: bool):
    db = SessionLocal()
    try:
        s = db.get(models.PickerSettings, 1)
        if s is None:
            s = models.PickerSettings(id=1)
            db.add(s)
        s.enabled = bool(on)
        db.commit()
    finally:
        db.close()


_app: Optional[FastAPI] = None        # the picker port's app (create_app)
_server = None
_server_task: Optional[asyncio.Task] = None
_listen_error: Optional[str] = None   # "port_in_use" / "failed", until the next start
_switch_lock: Optional[tuple] = None  # (event loop, asyncio.Lock)


def running() -> bool:
    return _server is not None and bool(_server.started)


# main.py sets this: whether RECIPE_APP_API_KEY is set (read at call time).
_api_key_set = lambda: False


def set_api_key_check(check):
    global _api_key_set
    _api_key_set = check


def _on_picker_port(request: Optional[Request]) -> bool:
    return request is not None and _app is not None and request.scope.get("app") is _app


def status(request: Optional[Request] = None) -> dict:
    """enabled: switched on AND the listener is running (what the main
    app's top-bar link goes by). on: the saved switch. listen_error: why it
    isn't running while switched on. api_key_set, on the main port only (where
    the key is needed to read it): Settings then says the key doesn't cover
    this page."""
    on, up = saved_enabled(), running()
    extra = {} if _on_picker_port(request) else {"api_key_set": bool(_api_key_set())}
    return {
        **extra,
        "enabled": on and up,
        "url": picker_url(request) if on and up else None,
        "on": on,
        "port": LISTEN_PORT,
        "public_port": PICKER_PUBLIC_PORT,
        "listen_error": _listen_error if on and not up else None,
    }


def _make_server(app: FastAPI):
    import uvicorn

    class Server(uvicorn.Server):
        # The main server owns the process's signal handling.
        @contextlib.contextmanager
        def capture_signals(self):
            yield

    # Proxy headers and FORWARDED_ALLOW_IPS as on the main port, so the rate
    # limit counts the real visitor behind a proxy. log_config and log_level
    # None: uvicorn's loggers are process-wide, and any other value
    # reconfigures them for the main port too (https_setup._make_server).
    config = uvicorn.Config(app, host="0.0.0.0", port=LISTEN_PORT, lifespan="off",
                            log_config=None, log_level=None, server_header=False, proxy_headers=True)
    return Server(config)


async def _serve(server):
    global _server, _server_task, _listen_error
    try:
        await server.serve()
    except SystemExit:
        # uvicorn exits the process when it can't bind; here that must only
        # end this listener, never the app.
        log.error("What to eat?: couldn't listen on port %s (in use?)", LISTEN_PORT)
        if _server is server:
            _listen_error = "port_in_use"
    except Exception:
        log.exception("What to eat? listener stopped")
        if _server is server:
            _listen_error = "failed"
    finally:
        if _server is server:
            _server = None
            _server_task = None


async def start_server():
    """Starts the picker listener unless it's already running."""
    global _server, _server_task, _listen_error
    if _server is not None or _app is None:
        return
    _listen_error = None
    server = _make_server(_app)
    _server = server
    _server_task = asyncio.create_task(_serve(server))
    # Give it a moment to bind, so a port problem shows up in the status.
    for _ in range(50):
        if server.started or _server is not server:
            break
        await asyncio.sleep(0.1)
    if server.started:
        log.info("What to eat?: listening on port %s", LISTEN_PORT)
        # Guess every recipe's language now, in the background, so the
        # first visitor doesn't wait for it (a few seconds at 5,000 recipes).
        _warm_task = asyncio.create_task(asyncio.to_thread(warm_languages))
        _background.add(_warm_task)
        _warm_task.add_done_callback(_background.discard)


async def stop_server():
    global _server, _server_task, _listen_error
    server, task = _server, _server_task
    _server, _server_task, _listen_error = None, None, None
    if server is not None:
        server.should_exit = True
    if task is not None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, timeout=10)
        log.info("What to eat?: stopped")


def _lock() -> asyncio.Lock:
    # One switch change at a time. Created for the running loop (tests run
    # more than one).
    global _switch_lock
    loop = asyncio.get_running_loop()
    if _switch_lock is None or _switch_lock[0] is not loop:
        _switch_lock = (loop, asyncio.Lock())
    return _switch_lock[1]


async def startup():
    """At app start: serve the picker if the saved switch is on (also after
    a restored backup, which is put back with the app stopped)."""
    if saved_enabled():
        await start_server()


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

router = APIRouter()           # both ports
settings_router = APIRouter()  # main port only


def _ingredient_lines(db: Session, ids: list[int]) -> dict[int, list[str]]:
    lines: dict[int, list[str]] = {}
    for start in range(0, len(ids), 500):        # SQLite's bound-parameter limit
        for rid, line in db.query(models.Ingredient.recipe_id, models.Ingredient.raw_line).filter(
                models.Ingredient.recipe_id.in_(ids[start:start + 500])):
            lines.setdefault(rid, []).append(line)
    return lines


# Feeds as a source (owner, 2026-12-06): the posts on the Feeds page not
# dismissed and not yet added (added ones are recipes, the Library's).
FEED_STATES = ("new", "seen")


def _feed_in_season(title: str, summary: str, month: int) -> bool:
    """As the Feeds page's In season mark: produce named in the title or
    the summary (routes.feeds._in_season)."""
    return bool((seasons.text_months(title) | seasons.text_months(summary)) & (1 << (month - 1)))


def _feed_rows(db: Session):
    # Not a post whose page gave no recipe (0303): checked after each
    # refresh (feeds.check_posts); one not checked yet can still be picked.
    return (db.query(models.FeedItem.id, models.FeedItem.title, models.FeedItem.summary)
            .filter(models.FeedItem.state.in_(FEED_STATES),
                    or_(models.FeedItem.readable.is_(None), models.FeedItem.readable.is_(True))).all())


@router.get("/api/picker/options")
def picker_options(request: Request, month: int | None = Query(default=None, ge=1, le=12),
                   source: Literal["library", "feeds"] = "library", db: Session = Depends(get_db)):
    """The tags of the three built-in categories, and the pace values, that
    are on at least one pickable recipe, with how many. With the device's
    month, how many are in season in Quebec (0282: the chip shows only
    when some are). `feeds`: how many feed posts can be picked (the page's
    Library / Feeds switch shows when there are some). With source=feeds,
    the counts are the posts': no tags, pace or language, only In season."""
    feed_rows = _feed_rows(db)
    if source == "feeds":
        out = {c: [] for c in CATEGORIES}
        out.update(pace=[], language=[], total=len(feed_rows), feeds=len(feed_rows), main_url=main_url(request))
        if month is not None:
            out["in_season"] = sum(1 for _, title, summary in feed_rows if _feed_in_season(title, summary, month))
        return out
    drinks = _drink_recipe_ids()
    rows = (db.query(models.Tag.id, models.Tag.name, models.Tag.category, models.Tag.subgroup,
                     func.count(models.recipe_tags.c.recipe_id))
            .join(models.recipe_tags, models.recipe_tags.c.tag_id == models.Tag.id)
            # Through Recipe, so recipes in Recently deleted aren't counted.
            .join(models.Recipe, models.Recipe.id == models.recipe_tags.c.recipe_id)
            .filter(models.Tag.category.in_(CATEGORIES), models.recipe_tags.c.recipe_id.notin_(drinks))
            .group_by(models.Tag.id).all())
    out = {c: [] for c in CATEGORIES}
    for tag_id, name, category, subgroup, count in sorted(rows, key=lambda r: _tag_order(r[1], r[2])):
        if count and not _is_cocktail_tag(category, name, subgroup):
            out[category].append({"id": tag_id, "name": name, "subgroup": subgroup, "count": count})
    pace_counts = dict(db.query(models.Recipe.cook_time_rating, func.count(models.Recipe.id))
                       .filter(models.Recipe.id.notin_(drinks), models.Recipe.cook_time_rating.in_(PACES))
                       .group_by(models.Recipe.cook_time_rating).all())
    out["pace"] = [{"value": p, "count": pace_counts[p]} for p in PACES if pace_counts.get(p)]
    lang_counts = Counter(_recipe_languages(db).values())
    out["language"] = [{"value": lang, "count": lang_counts[lang]} for lang in LANGUAGES if lang_counts.get(lang)]
    out["total"] = db.query(func.count(models.Recipe.id)).filter(models.Recipe.id.notin_(drinks)).scalar() or 0
    if month is not None:
        ids = [rid for (rid,) in db.query(models.Recipe.id).filter(models.Recipe.id.notin_(drinks))]
        lines = _ingredient_lines(db, ids)
        out["in_season"] = sum(1 for rid in ids if seasons.in_season(lines.get(rid, ()), month))
    out["feeds"] = len(feed_rows)
    out["main_url"] = main_url(request)
    return out


# The guessed language of each recipe, by id, with the length of its title
# and text when guessed (Claude review round 14): guessing reads the whole
# text, which made the options and every language-filtered pick 35-50 times
# slower (2 s at 5,000 recipes). A recipe is guessed again only when its
# title or text (ingredients and steps, content_text, kept by the database's
# triggers) changes length, which SQLite reports without reading the text
# out; so an edit costs one guess, not the whole library's. Saving a
# recipe's text (Edit, Merge) also forgets its guess, for an edit that
# keeps the same lengths: forget_language(). A restore replaces every
# recipe: forget_languages().
_guessed: dict[int, tuple[tuple, str]] = {}
_guessed_lock = threading.Lock()


_background: set = set()     # tasks kept referenced until they finish


def forget_languages():
    with _guessed_lock:
        _guessed.clear()


def forget_language(recipe_id: int):
    """One recipe's text was saved (Edit, Merge): guess it again even if its
    lengths came out the same (GPT review of 0129)."""
    with _guessed_lock:
        _guessed.pop(recipe_id, None)


def warm_languages():
    """Fill the guesses ahead of the first request (picker start)."""
    db = SessionLocal()
    try:
        _recipe_languages(db)
    except Exception:
        log.warning("What to eat?: couldn't guess the recipes' languages ahead of time", exc_info=True)
    finally:
        db.close()


def _recipe_languages(db: Session) -> dict:
    """{recipe id: 'en' | 'fr'} for every pickable recipe: the Language
    set in Edit recipe, otherwise the guess from the text
    (app/language.py)."""
    rows = (db.query(models.Recipe.id, models.Recipe.language,
                     func.length(models.Recipe.title), func.length(models.Recipe.content_text))
            .filter(models.Recipe.id.notin_(_drink_recipe_ids())).all())
    with _guessed_lock:
        stale = {rid: (tl, cl) for rid, lang, tl, cl in rows
                 if lang not in LANGUAGES and _guessed.get(rid, (None,))[0] != (tl, cl)}
    if stale:
        ids, guessed = list(stale), {}
        for start in range(0, len(ids), 500):
            for rid, title, text in (db.query(models.Recipe.id, models.Recipe.title, models.Recipe.content_text)
                                     .filter(models.Recipe.id.in_(ids[start:start + 500])).all()):
                guessed[rid] = ((len(title) if title is not None else None,
                                 len(text) if text is not None else None), recipe_language(None, title, text))
        with _guessed_lock:
            _guessed.update(guessed)
    with _guessed_lock:
        return {rid: lang if lang in LANGUAGES else _guessed.get(rid, (None, "en"))[1] for rid, lang, _, _ in rows}


def weighted_choice(candidates: list, rng: random.Random = None) -> int:
    """One recipe id from [(id, tastiness_rating)], tastier ones slightly
    more often (TASTINESS_WEIGHTS)."""
    rng = rng or _rng
    ids = [rid for rid, _ in candidates]
    weights = [TASTINESS_WEIGHTS.get(rating, 1.0) for _, rating in candidates]
    return rng.choices(ids, weights=weights, k=1)[0]


def _selected_tags(db: Session, chosen: dict) -> dict:
    """The tag ids chosen per category, checked: an id that doesn't exist
    is ignored (deleted since the page loaded); one from another category
    is a mistake in the request."""
    wanted = {cat: list(dict.fromkeys(ids or []))[:MAX_IDS_PER_CATEGORY] for cat, ids in chosen.items()}
    all_ids = {i for ids in wanted.values() for i in ids}
    known = dict(db.query(models.Tag.id, models.Tag.category).filter(models.Tag.id.in_(all_ids)).all()) if all_ids else {}
    selected = {}
    for cat, ids in wanted.items():
        for i in ids:
            if i not in known:
                continue
            if known[i] != cat:
                raise HTTPException(status_code=422, detail="A chosen tag isn't in the category it was sent as.")
            selected.setdefault(cat, []).append(i)
    return selected


def _recipe_out(recipe: models.Recipe) -> dict:
    tags = sorted((t for t in recipe.tags if t.category in CATEGORIES),
                  key=lambda t: (CATEGORIES.index(t.category), _tag_order(t.name, t.category)))
    return {
        "id": recipe.id,
        "title": recipe.title,
        "image_path": _safe_image(recipe.image_path),
        "cook_time_rating": recipe.cook_time_rating if recipe.cook_time_rating in PACES else None,
        "tags": [{"name": t.name, "category": t.category} for t in tags],
    }


@router.get("/api/picker/random")
def picker_random(
    meal_type: list[schemas.DbInt] | None = Query(default=None),
    cooking_style: list[schemas.DbInt] | None = Query(default=None),
    main_ingredient: list[schemas.DbInt] | None = Query(default=None),
    pace: list[Literal["quick", "moderate", "long"]] | None = Query(default=None),
    language: list[Literal["en", "fr"]] | None = Query(default=None),
    exclude: list[schemas.DbInt] | None = Query(default=None),
    # 0282 (owner): chips that leave recipes out, as in the library ("dinner,
    # no fish"); In season (Quebec, the device's month; false leaves those
    # out); and the recipes hidden on this device with "Not this one".
    not_meal_type: list[schemas.DbInt] | None = Query(default=None),
    not_cooking_style: list[schemas.DbInt] | None = Query(default=None),
    not_main_ingredient: list[schemas.DbInt] | None = Query(default=None),
    not_pace: list[Literal["quick", "moderate", "long"]] | None = Query(default=None),
    in_season: bool | None = None,
    month: int | None = Query(default=None, ge=1, le=12),
    hidden: list[schemas.DbInt] | None = Query(default=None),
    source: Literal["library", "feeds"] = "library",
    db: Session = Depends(get_db),
):
    """One random pickable recipe matching the choices: OR within a
    category, AND across them; none with a left-out tag or pace, nor one
    hidden on this device. `exclude` holds the recipes already shown this
    round; when every match is in it, the answer says exhausted and the
    page starts a new round. source=feeds: a feed post instead (only In
    season applies; ids are the posts', hidden and exclude included)."""
    if source == "feeds":
        return _random_feed_post(db, in_season, month, set((hidden or [])[:MAX_HIDDEN]),
                                 set((exclude or [])[:MAX_EXCLUDE]))
    selected = _selected_tags(db, {"meal_type": meal_type, "cooking_style": cooking_style,
                                   "main_ingredient": main_ingredient})
    left_out = _selected_tags(db, {"meal_type": not_meal_type, "cooking_style": not_cooking_style,
                                   "main_ingredient": not_main_ingredient})
    query = db.query(models.Recipe.id, models.Recipe.tastiness_rating).filter(
        models.Recipe.id.notin_(_drink_recipe_ids()))
    for ids in selected.values():
        query = query.filter(models.Recipe.id.in_(
            select(models.recipe_tags.c.recipe_id).where(models.recipe_tags.c.tag_id.in_(ids))))
    out_ids = [i for ids in left_out.values() for i in ids]
    if out_ids:
        query = query.filter(models.Recipe.id.notin_(
            select(models.recipe_tags.c.recipe_id).where(models.recipe_tags.c.tag_id.in_(out_ids))))
    if pace:
        query = query.filter(models.Recipe.cook_time_rating.in_(set(pace)))
    if not_pace:
        # A recipe without a pace isn't one of them: it stays (as in the library).
        query = query.filter(or_(models.Recipe.cook_time_rating.is_(None),
                                 models.Recipe.cook_time_rating.notin_(set(not_pace))))
    if hidden:
        query = query.filter(models.Recipe.id.notin_(set(hidden[:MAX_HIDDEN])))
    matches = query.all()
    if in_season is not None and matches:
        # Worked out on every pick, over the matches only: one query per 500
        # of them for their ingredient lines, each line's months cached in
        # seasons.line_months. Fine for a home library of hundreds; a
        # per-month cache would be the next step for many thousands
        # (DeepSeek review of 0282).
        lines = _ingredient_lines(db, [rid for rid, _ in matches])
        when = month or datetime.now().month
        matches = [(rid, rating) for rid, rating in matches
                   if seasons.in_season(lines.get(rid, ()), when) == in_season]
    if language:
        langs = _recipe_languages(db) if matches else {}
        matches = [(rid, rating) for rid, rating in matches if langs.get(rid) in set(language)]

    shown = set((exclude or [])[:MAX_EXCLUDE])
    left = [(rid, rating) for rid, rating in matches if rid not in shown]
    nothing = {"recipe": None, "shuffle_titles": [], "match_count": len(matches), "remaining": 0}
    if not matches:
        return {**nothing, "exhausted": False}
    if not left:
        return {**nothing, "exhausted": True}

    chosen = weighted_choice(left)
    others = [rid for rid, _ in matches if rid != chosen]
    shuffle_ids = _rng.sample(others, min(SHUFFLE_TITLES, len(others)))
    titles = dict(db.query(models.Recipe.id, models.Recipe.title)
                  .filter(models.Recipe.id.in_(shuffle_ids)).all()) if shuffle_ids else {}
    recipe = (db.query(models.Recipe).options(selectinload(models.Recipe.tags))
              .filter(models.Recipe.id == chosen).one())
    return {
        "recipe": _recipe_out(recipe),
        "shuffle_titles": [titles[i] for i in shuffle_ids if i in titles],
        "match_count": len(matches),
        "remaining": len(left) - 1,
        "exhausted": False,
    }


def _https_image(value: Optional[str]) -> Optional[str]:
    """A feed's thumbnail, loaded by the browser straight from the blog:
    https only (the page's img-src allows https:, not plain http)."""
    try:
        parts = urlsplit(value or "")
    except ValueError:
        return None
    return value if parts.scheme.lower() == "https" and parts.netloc else None


def _feed_out(item: models.FeedItem, feed_name: str) -> dict:
    return {
        "id": item.id, "kind": "feed", "title": item.title or "", "image_path": None,
        "thumbnail_url": _https_image(item.thumbnail_url), "feed": feed_name, "link": _web_link(item.link),
        "cook_time_rating": None, "tags": [],
    }


def _random_feed_post(db: Session, in_season: bool | None, month: int | None, hidden: set, shown: set) -> dict:
    rows = _feed_rows(db)
    if in_season is not None:
        when = month or datetime.now().month
        rows = [r for r in rows if _feed_in_season(r[1], r[2], when) == in_season]
    matches = [(fid, title) for fid, title, _ in rows if fid not in hidden]
    left = [m for m in matches if m[0] not in shown]
    nothing = {"recipe": None, "shuffle_titles": [], "match_count": len(matches), "remaining": 0}
    if not matches:
        return {**nothing, "exhausted": False}
    if not left:
        return {**nothing, "exhausted": True}
    chosen = _rng.choice(left)[0]
    others = [title for fid, title in matches if fid != chosen and title]
    item, name = (db.query(models.FeedItem, models.Feed.name)
                  .join(models.Feed, models.Feed.id == models.FeedItem.feed_id)
                  .filter(models.FeedItem.id == chosen).one())
    return {"recipe": _feed_out(item, name), "shuffle_titles": _rng.sample(others, min(SHUFFLE_TITLES, len(others))),
            "match_count": len(matches), "remaining": len(left) - 1, "exhausted": False}


@router.get("/api/picker/feed-items/{item_id}")
def picker_feed_item(item_id: schemas.DbId, request: Request):
    """A feed post's recipe to read, as the Feeds page's preview reads it
    (the post's page through the URL import, kept in the same preview
    cache), for a post this port can pick (new or seen). Read-only: unlike
    the Feeds page's preview, it doesn't mark the post seen.

    A GET that fetches a page, so it wants X-Requested-With, as the main
    port's writes do (GPT review of 0296): another site's <img> or link
    can't send it, and a script from another origin would need a preflight
    this port never answers. Without it, a page anywhere could make the
    server fetch feed posts."""
    if request.headers.get("x-requested-with") != "XMLHttpRequest":
        raise HTTPException(status_code=403, detail="Missing X-Requested-With header. "
                                                    "This request must come from the What to eat? page.")
    from .routes import feeds as feed_routes
    from . import feeds
    with SessionLocal() as db:
        row = (db.query(models.FeedItem, models.Feed.name)
               .join(models.Feed, models.Feed.id == models.FeedItem.feed_id)
               .filter(models.FeedItem.id == item_id, models.FeedItem.state.in_(FEED_STATES)).first())
        if row is None:
            raise HTTPException(status_code=404, detail="Feed post not found")
        item, name = row
        db.expunge(item)
    link = _web_link(item.link)
    if not link:
        raise HTTPException(status_code=422, detail="This item has no link to open.")
    # The address just checked is the one fetched (Perplexity review).
    draft = feeds.preview_cache.get(item.id, link)
    if draft is None:
        try:
            draft = feed_routes._draft(link)
        except Exception as e:
            log.info("What to eat?: feed post %s: %s", item.id, e)
            feeds.note_check(item.id, item.link, e)
            raise feed_routes._failure(e)
        feeds.preview_cache.put(item.id, link, draft)
        feeds.note_check(item.id, item.link)
    return {**_feed_out(item, name), "title": draft.title or item.title or "", "servings": draft.servings,
            "prep_time": draft.prep_time, "cook_time": draft.cook_time, "total_time": draft.total_time,
            "ingredients": list(draft.ingredients or []), "steps": list(draft.steps or []),
            "source_url": _web_link(draft.final_url) or link}


DIFFICULTIES = ("easy", "medium", "hard")


def _web_link(value: Optional[str]) -> Optional[str]:
    # "View original": the database can come from a restored backup, so only
    # an http(s) address is passed on.
    try:
        parts = urlsplit(value or "")
    except ValueError:
        return None
    return value if parts.scheme.lower() in ("http", "https") and parts.netloc else None


def _pickable_recipe(db: Session, recipe_id: int):
    """The recipe, if this port could pick it: cocktails are a 404 here as
    everywhere on the picker, so this port shows nothing it couldn't pick."""
    is_drink = db.query(models.recipe_tags.c.recipe_id).filter(
        models.recipe_tags.c.recipe_id == recipe_id,
        models.recipe_tags.c.recipe_id.in_(_drink_recipe_ids())).first()
    recipe = None if is_drink else (
        db.query(models.Recipe)
        .options(selectinload(models.Recipe.tags), selectinload(models.Recipe.ingredients),
                 selectinload(models.Recipe.steps))
        .filter(models.Recipe.id == recipe_id).first())
    if recipe is None:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@router.get("/api/picker/recipes/{recipe_id}")
def picker_recipe(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    """One pickable recipe, to read in the picker: what the main app's
    recipe page shows, read-only."""
    recipe = _pickable_recipe(db, recipe_id)
    out = _recipe_out(recipe)
    out.update({
        "source_url": _web_link(recipe.source_url),
        "servings": recipe.servings,
        "prep_time": recipe.prep_time,
        "cook_time": recipe.cook_time,
        "total_time": recipe.total_time,
        "actual_cook_time": recipe.actual_cook_time,
        "tastiness_rating": recipe.tastiness_rating if recipe.tastiness_rating in (1, 2, 3, 4, 5) else None,
        "difficulty_rating": recipe.difficulty_rating if recipe.difficulty_rating in DIFFICULTIES else None,
        "favorite": bool(recipe.favorite),
        # For Volumes in the reader: cups and spoons in English, tasses and
        # cuillères in French. The Language set in Edit recipe, else guessed.
        "language": recipe.language if recipe.language in LANGUAGES else recipe.detected_language,
        "notes": (recipe.notes or "").strip() or None,
        "ingredients": [(i.raw_line or " ".join(p for p in (i.quantity, i.unit, i.name) if p)).strip()
                        for i in recipe.ingredients],
        "steps": [s.text for s in recipe.steps],
    })
    return out


# Share -> Download PDF / HTML / JSON in the picker's recipe view (owner,
# 2026-11-28): the main app's own exports, of a recipe this port can show.
# Read-only, like everything here. Email PDF stays in the main app: it
# sends from your email account, behind the settings password.
@router.get("/api/picker/recipes/{recipe_id}/export.pdf")
def picker_export_pdf(recipe_id: schemas.DbId, include_notes: bool = False, db: Session = Depends(get_db)):
    return recipe_export_response(_pickable_recipe(db, recipe_id), "pdf", include_notes)


@router.get("/api/picker/recipes/{recipe_id}/export.html")
def picker_export_html(recipe_id: schemas.DbId, include_notes: bool = False, db: Session = Depends(get_db)):
    return recipe_export_response(_pickable_recipe(db, recipe_id), "html", include_notes)


@router.get("/api/picker/recipes/{recipe_id}/export.json")
def picker_export_json(recipe_id: schemas.DbId, db: Session = Depends(get_db)):
    return recipe_export_response(_pickable_recipe(db, recipe_id), "json")


@router.get("/api/picker/status")
def picker_status(request: Request):
    return status(request)


@settings_router.put("/api/picker/settings")
async def picker_settings(payload: schemas.PickerSettingsIn, request: Request):
    """Settings -> What to eat?: saves the switch and starts or stops the
    listener at once. A port that's in use leaves the switch on with the
    reason in listen_error, like the HTTPS listen error."""
    async with _lock():
        _save_enabled(payload.enabled)
        if payload.enabled:
            await start_server()
        else:
            await stop_server()
    return status(request)


# ---------------------------------------------------------------------------
# The picker port's app
# ---------------------------------------------------------------------------

_HERE = os.path.dirname(os.path.abspath(__file__))


def _first_dir(*candidates: str) -> str:
    # The image copies the files next to the app (Dockerfile); a checkout
    # has them at the repository's top level (tests, running from source).
    for c in candidates:
        if os.path.isdir(c):
            return c
    return candidates[0]


PICKER_STATIC_DIR = _first_dir(os.path.join(_HERE, "..", "picker-static"),
                               os.path.join(_HERE, "..", "..", "frontend-picker"))
MAIN_STATIC_DIR = _first_dir(os.path.join(_HERE, "..", "static"),
                             os.path.join(_HERE, "..", "..", "frontend"))


def _not_found():
    return JSONResponse(status_code=404, content={"detail": "Not Found"})


def create_app(middleware: list) -> FastAPI:
    """The app served on the picker port. `middleware` is main.py's own
    (host check, rate limit, error logging, cache headers, language), in
    the order to add them (the last added runs first)."""
    global _app
    a = FastAPI(title="What to eat?", docs_url=None, redoc_url=None, openapi_url=None)
    a.include_router(router)

    @a.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @a.get("/")
    def page():
        path = os.path.join(PICKER_STATIC_DIR, "index.html")
        return FileResponse(path) if os.path.isfile(path) else _not_found()

    # Shared with the main app: i18n.js (the language, the French catalog
    # and the tag labels); weights.js and amounts.js (scaling, Weights and
    # Volumes in the reader); share.js (the recipe image, Copy as text).
    # These four names only.
    def _main_js(name):
        path = os.path.join(MAIN_STATIC_DIR, "js", name)
        return FileResponse(path) if os.path.isfile(path) else _not_found()

    @a.get("/js/i18n.js")
    def i18n_js():
        return _main_js("i18n.js")

    @a.get("/js/weights.js")
    def weights_js():
        return _main_js("weights.js")

    @a.get("/js/amounts.js")
    def amounts_js():
        return _main_js("amounts.js")

    @a.get("/js/share.js")
    def share_js():
        return _main_js("share.js")

    @a.get("/uploads/{name}")
    def photo(name: str):
        # Recipe photos only: a name the app could have stored (the same
        # allow-list and safe_join as everywhere else), with an image
        # extension.
        path = safe_join(UPLOADS_DIR, name)
        if not path or not name.endswith(IMAGE_EXTENSIONS) or not os.path.isfile(path):
            return _not_found()
        return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})

    if os.path.isdir(PICKER_STATIC_DIR):
        a.mount("/picker-static", StaticFiles(directory=PICKER_STATIC_DIR), name="picker-static")
    else:
        log.warning("No picker page files at %s: the What to eat? page won't load",
                    os.path.realpath(PICKER_STATIC_DIR))

    for m in middleware:
        a.middleware("http")(m)

    # Added last, so it runs first: nothing on this port takes anything but
    # GET, and every other request is a plain 404 (not the main port's 403
    # for a write without X-Requested-With, which would suggest the route
    # exists here).
    @a.middleware("http")
    async def read_only(request: Request, call_next):
        if request.method not in ("GET", "HEAD"):
            return _not_found()
        return await call_next(request)

    _app = a
    return a
