"""The Feeds page (0256; specs/rss-feeds-spec.md): feeds added, renamed,
removed and refreshed; their items listed, marked seen, dismissed and
restored, previewed through the URL import, and added as recipes to review.
Fetching, parsing and retention are in app/feeds.py."""
import json
import re
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import and_, case, func, update
from sqlalchemy.orm import Session

from .. import duplicates, feeds, models, schemas, search, seasons
from ..database import get_db, SessionLocal, TMP_DIR
from ..ingestion.email_processing import _build_result
from ..ingestion.url_ingest import SiteRefusedError, UrlValidationError, ingest_url, log_url, require_complete
from ..logging_setup import get_logger
from .common import _discard_temp_file, _download_and_save_showcase_image, _iso_utc, _run_heavy, save_lock, save_unreviewed_recipe
from ..db_helpers import singleton

log = get_logger("feeds")
router = APIRouter()

ITEM_NOT_FOUND = "This item is no longer in your feeds."
FEED_NOT_FOUND = "This feed is no longer in your list."
FEED_TAB = ("new", "seen", "added")
# What the two tabs show. A cleared item (Clear dismissed) is in neither and
# stays out: an old link to it (#feeds-item-<id>) finds nothing, and it
# can't be previewed or added back (GPT review of 0299).
LISTED = FEED_TAB + ("dismissed",)


def _feed_out(f: models.Feed) -> dict:
    return {"id": f.id, "name": f.name, "url": f.url, "status": f.last_status, "error": f.last_error,
            "new": f.last_new or 0, "ruled": f.last_ruled or 0, "trimmed": bool(f.trimmed),
            "refreshed_at": _iso_utc(f.last_refreshed_at), "rules": feeds.load_rules(f.rules),
            "rules_off": feeds.load_rules(f.rules_off)}


@router.get("/api/feeds")
def list_feeds(db: Session = Depends(get_db)):
    rows = db.query(models.Feed).order_by(func.lower(models.Feed.name), models.Feed.id).all()
    row = db.get(models.FeedSettings, 1)
    return {"feeds": [_feed_out(f) for f in rows], "max": feeds.MAX_FEEDS,
            "rules": feeds.load_rules(row.rules) if row else [],
            "rules_off": feeds.load_rules(row.rules_off) if row else [],
            "max_rules": feeds.MAX_RULES, "rule_chars": feeds.RULE_CHARS}


def _clean_rules(payload: schemas.FeedRules) -> tuple[list[str], list[str]]:
    """The rules and, of them, those switched off (0308)."""
    try:
        rules = feeds.clean_rules(payload.rules)
    except feeds.FeedError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return rules, feeds.clean_off(payload.off, rules)


@router.put("/api/feed-rules")
def save_global_rules(payload: schemas.FeedRules, db: Session = Depends(get_db)):
    """Keyword rules for every feed (0275). New items already listed that a
    rule now matches are dismissed too; seen and added ones are left alone."""
    rules, off = _clean_rules(payload)
    row = singleton(db, models.FeedSettings)
    row.rules, row.rules_off = json.dumps(rules), json.dumps(off)
    db.flush()
    count = feeds.dismiss_by_rules(db)
    db.commit()
    return {"rules": rules, "off": off, "dismissed": count}


@router.put("/api/feeds/{feed_id}/rules")
def save_feed_rules(feed_id: schemas.DbId, payload: schemas.FeedRules, db: Session = Depends(get_db)):
    """One feed's own keyword rules (0275), checked beside the ones for
    every feed."""
    feed = db.get(models.Feed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail=FEED_NOT_FOUND)
    rules, off = _clean_rules(payload)
    feed.rules, feed.rules_off = json.dumps(rules), json.dumps(off)
    db.flush()
    count = feeds.dismiss_by_rules(db, feed_id)
    db.commit()
    return {"rules": rules, "off": off, "dismissed": count}


@router.post("/api/feeds")
def add_feed(payload: schemas.FeedCreate):
    """A site's or a feed's address (the feed is found from the site's page),
    with the items it has now. Not behind the heavy-job slots, like a
    refresh: fetching only (at most two 30-second downloads), no OCR or PDF
    work."""
    try:
        feed = feeds.add_feed(payload.url.strip(), payload.name)
    except (feeds.FeedError, UrlValidationError) as e:
        log.info("Feeds: %s not added: %s", log_url(payload.url), e)
        raise HTTPException(status_code=400, detail=str(e))
    feeds.start_checks()        # its posts, as after a refresh (0303)
    return _feed_out(feed)


@router.get("/api/feeds/opml")
def export_feeds(db: Session = Depends(get_db)):
    """The feeds as an OPML file (0277): names and addresses."""
    return Response(feeds.export_opml(db), media_type="text/x-opml; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="open-the-pantry-feeds.opml"'})


@router.post("/api/feeds/opml")
def import_feeds(file: UploadFile = File(...)):
    """Feeds from an OPML file of at most 1 MB (0277), stored without
    fetching; the page refreshes right after. Each one left out is listed
    with the reason."""
    data = file.file.read(feeds.MAX_OPML_BYTES + 1)
    try:
        return feeds.import_opml(data)
    except feeds.FeedError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch("/api/feeds/{feed_id}")
def rename_feed(feed_id: schemas.DbId, payload: schemas.FeedRename, db: Session = Depends(get_db)):
    """Only the name changes."""
    feed = db.get(models.Feed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail=FEED_NOT_FOUND)
    name = feeds.clean_text(payload.name, feeds.NAME_CHARS)
    if not name:
        raise HTTPException(status_code=400, detail="A feed needs a name.")
    feed.name = name
    db.commit()
    return _feed_out(feed)


@router.delete("/api/feeds/{feed_id}")
def remove_feed(feed_id: schemas.DbId, db: Session = Depends(get_db)):
    """The feed and its items (the database cascades); recipes added from it
    stay."""
    feed = db.get(models.Feed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail=FEED_NOT_FOUND)
    db.delete(feed)
    db.commit()
    log.info("Feeds: removed %s", log_url(feed.url))
    return {"ok": True}


ALREADY_REFRESHING = {"status": "already_refreshing", "message": "Your feeds are already being refreshed.", "feeds": []}


@router.post("/api/feeds/refresh")
def refresh_feeds(payload: schemas.FeedRefresh | None = None):
    """Page open (skip_recent) and Refresh: every feed, within
    feeds.MAX_FEED_REFRESH_SECONDS, in a thread of its own. The answer
    waits feeds.REFRESH_WAIT_SECONDS for the result, then is
    {"status": "running"}: the page asks GET /api/feeds/refresh. A second
    request while one runs is told so and fetches nothing."""
    run = feeds.start_refresh(skip_recent=bool(payload and payload.skip_recent))
    if run is None:
        return ALREADY_REFRESHING
    if run.done.wait(feeds.REFRESH_WAIT_SECONDS):
        return run.result
    return {"status": "running"}


@router.get("/api/feeds/refresh")
def refresh_status():
    """The refresh under way ("running"), else the last one's result."""
    return feeds.refresh_status()


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------
def _library_index(db: Session) -> duplicates.Index:
    """Recipes in the library and in Recently deleted, by link and title."""
    return duplicates.Index(db, include_deleted=True)


def _match_out(found: dict | None) -> dict | None:
    return {"id": found["id"], "title": found["title"], "deleted": bool(found.get("deleted"))} if found else None


def _library_match(index: duplicates.Index, links, titles) -> tuple[dict | None, dict | None]:
    """(a recipe with one of these links, else None; one with one of these
    titles, when no link matched). A link match is the same page: "In
    library", nothing saved. A title alone is only a warning, as on the
    review screen and in email imports: generic titles ("Banana Bread")
    are common across blogs (review-0258 #1)."""
    for link in links:
        found = index.same_link(link)
        if found:
            return found, None
    for title in titles:
        found = index.same_title(title)
        if found:
            return None, found
    return None, None


def _recipes_by_id(db: Session, ids) -> dict:
    ids = [i for i in ids if i is not None]
    if not ids:
        return {}
    rows = (db.query(models.Recipe.id, models.Recipe.title, models.Recipe.deleted_at)
            .execution_options(include_deleted=True).filter(models.Recipe.id.in_(ids)))
    return {rid: {"id": rid, "title": title, "deleted": deleted is not None} for rid, title, deleted in rows}


def _item_out(item: models.FeedItem, feed_name: str, recipes: dict, index: duplicates.Index | None) -> dict:
    # An added item keeps its recipe when dismissed (owner, 2026-12-04).
    recipe = recipes.get(item.recipe_id) if item.recipe_id is not None else None
    in_library = same_title = None
    if item.state != "added" and item.recipe_id is None and index is not None:
        in_library, same_title = map(_match_out, _library_match(index, [item.link], [item.title]))
    return {"id": item.id, "feed_id": item.feed_id, "feed_name": feed_name, "title": item.title,
            "summary": item.summary, "link": item.link,
            # Checked again on the way out: a restored backup or an older
            # database may hold one the refresh would refuse (Mistral review).
            "thumbnail_url": feeds.safe_thumbnail(item.thumbnail_url),
            "date": _iso_utc(item.effective_at), "state": item.state, "recipe": recipe, "in_library": in_library,
            "same_title": same_title, "dismissed_by": item.dismissed_by if item.state == "dismissed" else None,
            # Its page gave no recipe (0303): the reason, for the mark; not
            # once a recipe was saved from it.
            "unreadable": (item.unreadable_reason or "") if item.readable is False and recipe is None else None}


def _word_stems(text: str) -> list[list[str]]:
    """Each typed word as the stems of its parts ("crème-brûlée": creme,
    brulee), for matching from the start of a word, as the library's
    search does ("-berries" leaves out "berry")."""
    return [[search.stem(t) for t in re.findall(r"\w+", search.normalize(w))] for w in text]


def _has_word(words: list[str], stems: list[str]) -> bool:
    return bool(stems) and all(any(w.startswith(s) for w in words) for s in stems)


def _matcher(q: str):
    """Search in a tab (owner, 2026-12-04): every word in the title, summary
    or feed name, none of the -words; case and accents don't count. No typo
    correction: the library's word list is built from recipes."""
    include, exclude = search.parse(q)
    include, exclude = _word_stems(include), _word_stems(exclude)

    def matches(item: models.FeedItem, feed_name: str) -> bool:
        words = re.findall(r"\w+", search.normalize(f"{item.title} {item.summary} {feed_name}"))
        return all(_has_word(words, s) for s in include if s) and not any(_has_word(words, s) for s in exclude)
    return matches


def _in_season(item: models.FeedItem, month: int) -> bool:
    """Produce in season this month (Quebec, seasons.py) named in the
    title or summary: items have no ingredient lines until previewed, so
    prose is all there is (seasons.text_months)."""
    return bool((seasons.text_months(item.title) | seasons.text_months(item.summary)) & (1 << (month - 1)))


@router.get("/api/feed-items/{item_id}")
def get_item(item_id: schemas.DbId, db: Session = Depends(get_db)):
    """One item, as the list gives it: for a link to it (What to eat?'s
    "Add it from the Feeds page" opens its preview; owner, 2026-12-06)."""
    row = (db.query(models.FeedItem, models.Feed.name).join(models.Feed, models.Feed.id == models.FeedItem.feed_id)
           .filter(models.FeedItem.id == item_id, models.FeedItem.state.in_(LISTED)).first())
    if row is None:
        raise HTTPException(status_code=404, detail=ITEM_NOT_FOUND)
    item, name = row
    return _item_out(item, name, _recipes_by_id(db, [item.recipe_id]), _library_index(db))


@router.get("/api/feed-items")
def list_items(tab: str = Query("feed", pattern="^(feed|dismissed)$"), offset: int = Query(0, ge=0, le=1_000_000),
               q: str | None = Query(default=None, max_length=500),
               month: int | None = Query(default=None, ge=1, le=12), in_season: bool = False,
               db: Session = Depends(get_db)):
    """One tab, newest first by the item's date, feeds.PAGE_SIZE at a time
    ("Show more"). Feed: new, seen and added items; Dismissed: the rest.
    With q, only the items matching it; with in_season, only those whose
    title or summary names produce in season in `month` (total and
    has_more count those). With month, each item says whether it does
    (the In season badge, 0276; sent only while the device's season
    setting is on)."""
    states = FEED_TAB if tab == "feed" else ("dismissed",)
    base = db.query(models.FeedItem, models.Feed.name).join(models.Feed, models.Feed.id == models.FeedItem.feed_id) \
        .filter(models.FeedItem.state.in_(states))
    ordered = base.order_by(models.FeedItem.effective_at.desc(), models.FeedItem.id.desc())
    searched = bool(q and q.strip())
    if in_season and month is None:
        month = datetime.now().month
    if searched or in_season:
        # In Python over the tab's rows: at most 50 feeds of 50 items, with
        # summaries of 500 characters or fewer.
        matches = _matcher(q) if searched else (lambda i, name: True)
        found = [(i, name) for i, name in ordered.all()
                 if matches(i, name) and (not in_season or _in_season(i, month))]
        total, rows = len(found), found[offset:offset + feeds.PAGE_SIZE]
    else:
        total = base.count()
        rows = ordered.offset(offset).limit(feeds.PAGE_SIZE).all()
    recipes = _recipes_by_id(db, [i.recipe_id for i, _ in rows if i.recipe_id is not None])
    index = _library_index(db) if any(i.state != "added" for i, _ in rows) else None
    counts = dict(db.query(models.FeedItem.state, func.count()).group_by(models.FeedItem.state).all())
    # The newest item stored now, for Mark all seen: what a later refresh
    # adds has a higher id (never reused), and stays new.
    max_id = db.query(func.max(models.FeedItem.id)).scalar() or 0
    out = [_item_out(i, name, recipes, index) for i, name in rows]
    if month is not None:
        for o, (i, _) in zip(out, rows):
            o["in_season"] = _in_season(i, month)
    return {"items": out, "total": total, "offset": offset,
            "has_more": offset + len(rows) < total, "dismissed": counts.get("dismissed", 0),
            "new": counts.get("new", 0), "feeds": db.query(models.Feed).count(), "max_id": max_id,
            "searched": searched, "in_season": in_season}


@router.post("/api/feed-items/mark-seen")
def mark_all_seen(payload: schemas.FeedMarkSeen, db: Session = Depends(get_db)):
    """New items in the Feed tab, all of them up to the newest stored when
    the page read the list (its max_id), shown yet or not ("Show more");
    never dismissed or added ones, nor any a refresh added since."""
    result = db.execute(update(models.FeedItem)
                        .where(models.FeedItem.state == "new", models.FeedItem.id <= payload.up_to_id)
                        .values(state="seen"))
    db.commit()
    return {"count": result.rowcount or 0}


def _move(db: Session, item_id: int, from_states: tuple, to_state: str, refusal: str) -> dict:
    result = db.execute(update(models.FeedItem)
                        .where(models.FeedItem.id == item_id, models.FeedItem.state.in_(from_states))
                        .values(state=to_state, dismissed_by=None))
    db.commit()
    if not result.rowcount:
        item = db.get(models.FeedItem, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail=ITEM_NOT_FOUND)
        if item.state != to_state:
            raise HTTPException(status_code=409, detail=refusal)
    return {"id": item_id, "state": to_state}


@router.post("/api/feed-items/dismiss-all")
def dismiss_all(payload: schemas.FeedMarkSeen, db: Session = Depends(get_db)):
    """Every item in the Feed tab (new, seen, added) up to the newest stored
    when the page read the list, as Mark all seen counts them; none a
    refresh added since (owner, 2026-12-04)."""
    result = db.execute(update(models.FeedItem)
                        .where(models.FeedItem.state.in_(FEED_TAB), models.FeedItem.id <= payload.up_to_id)
                        .values(state="dismissed", dismissed_by=None))
    db.commit()
    return {"count": result.rowcount or 0}


@router.post("/api/feed-items/clear-dismissed")
def clear_dismissed(db: Session = Depends(get_db)):
    """Empties the Dismissed tab (owner, 2026-12-04). The items are kept,
    out of both tabs ("cleared"), until the usual purge (30 days after their
    date; an undated one while its feed lists it): deleted now, a feed still
    listing them would bring them back as new."""
    result = db.execute(update(models.FeedItem).where(models.FeedItem.state == "dismissed")
                        .values(state="cleared"))
    db.commit()
    return {"count": result.rowcount or 0}


@router.post("/api/feed-items/{item_id}/dismiss")
def dismiss_item(item_id: schemas.DbId, db: Session = Depends(get_db)):
    # Added ones too: the recipe stays, and the item keeps it (owner, 2026-12-04).
    return _move(db, item_id, FEED_TAB, "dismissed", "This item is already dismissed.")


@router.post("/api/feed-items/{item_id}/restore")
def restore_item(item_id: schemas.DbId, db: Session = Depends(get_db)):
    """Back to the Feed tab: "added" again if it was saved, else seen."""
    result = db.execute(update(models.FeedItem)
                        .where(models.FeedItem.id == item_id, models.FeedItem.state == "dismissed")
                        .values(state=case((models.FeedItem.recipe_id.isnot(None), "added"), else_="seen"),
                                dismissed_by=None))
    db.commit()
    item = db.get(models.FeedItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=ITEM_NOT_FOUND)
    if not result.rowcount and item.state not in ("seen", "added"):     # restored already: fine
        raise HTTPException(status_code=409, detail="Only a dismissed item can be restored.")
    return {"id": item_id, "state": item.state}


def _draft(link: str):
    """The recipe on an item's page, through the URL import, waiting for a
    heavy-job slot like an import from an email. Raises UrlValidationError
    (with the reason) when the page has no complete recipe."""
    # Asked for as the feed was, under the app's own name: the owner's blogs
    # refused the browser name with 403 for the posts too (2026-12-04).
    # No second try as a browser when the page is refused: that is the
    # site's choice; only the photo, a public file, is (GPT review of 0272).
    return require_complete(_run_heavy(ingest_url, link, user_agent=feeds.FEED_USER_AGENT))


def _load_item(item_id: int):
    """(item, feed name) as plain values, the session closed: nothing is held
    open during a page fetch. A cleared item is gone, as for the tabs; one
    cleared while an Add runs is the Add's own business (it keeps it)."""
    db = SessionLocal()
    try:
        row = db.query(models.FeedItem, models.Feed.name).join(models.Feed, models.Feed.id == models.FeedItem.feed_id) \
            .filter(models.FeedItem.id == item_id, models.FeedItem.state.in_(LISTED)).first()
        if row is None:
            raise HTTPException(status_code=404, detail=ITEM_NOT_FOUND)
        item, name = row
        db.expunge(item)
        return item, name
    finally:
        db.close()


def read_post(item, link: str | None = None, cache: bool = True, where: str = "Feeds"):
    """A feed post's recipe: from the preview cache, else read from its page
    (fetched at link, the address already checked, or the item's). Every
    read records the outcome on the item (0303: feeds.note_check, keyed by
    the item's stored link), and a failure becomes the HTTP error to send.
    cache False: the draft isn't kept (Add saves it at once). The Feeds
    page's preview and Add, and What to eat?'s reader (review-0316 #1)."""
    link = link or item.link
    draft = feeds.preview_cache.get(item.id, link)
    if draft is not None:
        return draft
    try:
        draft = _draft(link)
    except Exception as e:
        log.info("%s: item %s (%s): %s", where, item.id, log_url(link), e,
                 exc_info=not isinstance(e, UrlValidationError))
        feeds.note_check(item.id, item.link, e)
        raise _failure(e)
    if cache:
        feeds.preview_cache.put(item.id, link, draft)
    feeds.note_check(item.id, item.link)
    return draft


def _failure(e: Exception) -> HTTPException:
    """The reason a page gave no recipe (no recipe, a refusal, the network),
    or a plain sentence for anything unexpected; logged where it's caught."""
    if isinstance(e, SiteRefusedError):
        # Worded for a feed reader, not the link import's PDF advice.
        return HTTPException(status_code=422, detail=feeds.refused_message(e, "post"))
    if isinstance(e, UrlValidationError):
        return HTTPException(status_code=422, detail=str(e))
    return HTTPException(status_code=422, detail="This recipe couldn't be read. Open the original to see it.")


@router.post("/api/feed-items/{item_id}/preview")
def preview_item(item_id: schemas.DbId):
    """The item's page through the URL import, for the recipe dialog. Marks
    a new item seen. The draft is kept for this item (feeds.preview_cache),
    for Add; the feed's own HTML is never shown."""
    item, _ = _load_item(item_id)
    if not item.link:
        raise HTTPException(status_code=422, detail="This item has no link to open.")
    with SessionLocal() as db:
        db.execute(update(models.FeedItem).where(models.FeedItem.id == item_id, models.FeedItem.state == "new")
                   .values(state="seen"))
        db.commit()
    draft = read_post(item)
    with SessionLocal() as db:
        current = db.get(models.FeedItem, item_id)
        state = current.state if current else item.state
        # Its recipe whatever its state: an added item can be dismissed (GPT
        # review of 0271).
        recipe = (_recipes_by_id(db, [current.recipe_id]).get(current.recipe_id)
                  if current and current.recipe_id is not None else None)
        in_library = same_title = None
        if not recipe:
            in_library, same_title = map(_match_out, _library_match(
                _library_index(db), [item.link, draft.final_url], [item.title, draft.title]))
    return {"item_id": item.id, "title": draft.title, "servings": draft.servings, "prep_time": draft.prep_time,
            "cook_time": draft.cook_time, "total_time": draft.total_time, "ingredients": list(draft.ingredients or []),
            "steps": list(draft.steps or []), "source_url": draft.final_url or item.link, "state": state,
            "recipe": recipe, "in_library": in_library, "same_title": same_title}


def _in_library_message(found: dict) -> str:
    return "Already in your library, in Recently deleted." if found.get("deleted") else "Already in your library."


def _showcase_photo(page_image: str | None, thumbnail: str | None) -> str | None:
    """The added recipe's photo (owner, 2026-12-04: the feed shows one, the
    recipe should have it): the page's own photo, else the thumbnail the
    feed listed; each asked for as the feed was, then (a photo is a public
    file; the + menu asks for everything so) as a browser. The usual checks
    either way (_download_and_save_showcase_image); None if none loads."""
    for url in dict.fromkeys(u for u in (page_image, thumbnail) if u):
        for agent in (feeds.FEED_USER_AGENT, None):
            path = _download_and_save_showcase_image(url, TMP_DIR, f"url-img-{uuid.uuid4().hex}", user_agent=agent)
            if path:
                return path
    return None


@router.post("/api/feed-items/{item_id}/add")
def add_item(item_id: schemas.DbId):
    """The item's recipe saved to review (needs_review), once: a per-item lock
    covers checking the item and the library, and saving, so a second Add
    from anywhere waits, then answers "Already added". In order: the draft
    (the preview's, or the page fetched again); nothing saved if the
    library has its link (Recently deleted included; a title alone only
    adds a note to the answer); saved through the email
    import's save, source "feed", from the page's address after redirects;
    the item set to added in the same transaction. Any failure leaves the
    item as it was."""
    with feeds.item_lock(item_id):
        item, feed_name = _load_item(item_id)
        with SessionLocal() as db:
            if item.recipe_id is not None:          # added (and maybe dismissed since)
                recipe = _recipes_by_id(db, [item.recipe_id]).get(item.recipe_id)
                if recipe:
                    return {"result": "already_added", "recipe": recipe, "message": "Already added."}
            found, _ = _library_match(_library_index(db), [item.link], [])
        if found:
            return {"result": "in_library", "recipe": _match_out(found), "message": _in_library_message(found)}
        if not item.link:
            raise HTTPException(status_code=422, detail="This item has no link to open.")
        draft = read_post(item, cache=False)
        source_url = (draft.final_url or item.link)[:feeds.MAX_URL_CHARS]
        detail = f"from the feed {feed_name}"
        image_path = None
        try:
            image_path = _showcase_photo(draft.image_url, item.thumbnail_url)
            result = _build_result(draft.title, draft.ingredients, draft.steps, draft.raw_text, image_path=image_path,
                                   source_detail=detail, source_url=source_url, servings=draft.servings,
                                   times={k: getattr(draft, k, None) for k in ("prep_time", "cook_time", "total_time")})
            # The library read again and the recipe saved under one lock for
            # every item: the fetch can take a while, and another feed's item
            # for the same page may be saving it now (GPT review of 0259).
            with save_lock:
                with SessionLocal() as db:
                    found, same_title = _library_match(_library_index(db), [item.link, source_url],
                                                       [item.title, draft.title])
                if not found:
                    with SessionLocal() as save_db:
                        recipe_id = save_unreviewed_recipe(
                            save_db, result, "feed",
                            # A Dismiss (or Clear dismissed) that came while the
                            # page was fetched stands: the item keeps it, with
                            # the recipe (GPT review of 0271). One already
                            # dismissed when Add was pressed (from the Dismissed
                            # tab) is added as before.
                            before_commit=lambda recipe: save_db.execute(
                                update(models.FeedItem).where(models.FeedItem.id == item.id)
                                .values(recipe_id=recipe.id, state=case(
                                    (and_(models.FeedItem.state.in_(("dismissed", "cleared")),
                                          models.FeedItem.state != item.state), models.FeedItem.state),
                                    else_="added"))))
        except Exception:
            # A failed save puts a promoted photo back in tmp/: gone from there too.
            _discard_temp_file(image_path)
            log.exception("Feeds: item %s (%s) not saved", item.id, log_url(item.link))
            raise HTTPException(status_code=422, detail="This recipe couldn't be saved. Try again.")
        if found:
            _discard_temp_file(image_path)
            return {"result": "in_library", "recipe": _match_out(found), "message": _in_library_message(found)}
        feeds.preview_cache.drop(item.id)
        log.info("Feeds: saved recipe %s (%r), %s", recipe_id, result["title"], detail)
        message = f"Added to your recipes, {detail}."
        if same_title:
            message += " A recipe with this title was already in your library."
        return {"result": "added", "recipe": {"id": recipe_id, "title": result["title"], "deleted": False},
                "message": message}
