"""RSS and Atom feeds for the Feeds page (0256; specs/rss-feeds-spec.md).

Recipe discovery, not a feed reader: feeds are refreshed when the page
opens and on Refresh, never on a schedule (the refresh itself runs in a
thread of its own, so a slow one outlives no request: start_refresh); their items are kept 30
days; nothing is saved as a recipe until someone taps Add, and then with
needs_review (routes/feeds.py).

Every request goes through url_ingest.safe_get, the fetcher web pages use:
public addresses only, every redirect checked again, 10 MB and 30 seconds.
feedparser never fetches anything. It is handed the downloaded bytes, in a
BytesIO: given a URL it would make its own requests (past those checks),
and given bare bytes it first tries them as a file name to open
(feedparser.api._open_resource), so a feed whose body was a path on this
server would have been read from the disk. Before feedparser, defusedxml
refuses a document type or entity declaration (screen_xml).

Feed text (titles, summaries, guids, links, thumbnail addresses, errors) is
untrusted: summaries and titles are reduced to plain text here, and the
page only ever sets them as text."""
from __future__ import annotations

import functools
import io
import os
import ipaddress
import re
import threading
import time
import warnings
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import defusedxml
import defusedxml.ElementTree
import feedparser
from feedparser.encodings import convert_to_utf8   # what feedparser.parse decodes with (6.0.x)
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
from sqlalchemy import case, delete, exists, func, insert, literal, or_, select, update, DateTime, Integer, Text, String

from . import duplicates, models, search
from .database import SessionLocal
from .ingestion.url_ingest import (SiteRefusedError, UrlValidationError, log_url, redact_urls, safe_get,
                                   TOTAL_FETCH_SECONDS, validate_public_url)
from .logging_setup import get_logger
from .db_helpers import json_list

log = get_logger("feeds")

# A feed title or summary that looks like a file name or an address
# ("recipes.html") is still only text to clean: bs4's warning that it
# might be meant as a file is noise here (review-0258 N3). Set once, at
# import: catch_warnings() isn't safe across the refresh's threads.
warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

MAX_FEEDS = 50
# A whole refresh, page open or Refresh: at most 4 feeds fetched at once,
# and what isn't reached by then is reported as not refreshed (not failed).
MAX_FEED_REFRESH_SECONDS = 120
MAX_PARALLEL_FETCHES = 4
# A refresh runs in a thread of its own; the request that started it waits
# this long for the result, then answers "running" and the page asks again
# (GET /api/feeds/refresh). Under a proxy's usual 60-second timeout
# (review-0258 #4).
REFRESH_WAIT_SECONDS = 20
# Opening the page leaves out feeds refreshed this recently (Refresh
# doesn't): coming back to the page doesn't fetch every feed again.
RECENT_SECONDS = 15 * 60
RETENTION_DAYS = 30
MAX_ITEMS_PER_FEED = 50
PAGE_SIZE = 100
SUMMARY_CHARS = 280
TITLE_CHARS = 300
NAME_CHARS = 200
MAX_URL_CHARS = 2000            # as a recipe's source_url (schemas.UrlIngestRequest)
# Markup in a feed, counted as its "<" once decoded: feedparser's time
# grows with it, and a thread can't be stopped mid-parse. 10 MB of the
# smallest items (about 1.3 million "<") took 16 s; this many, about 3 s.
# A full-content feed of 50 long posts has some tens of thousands.
MAX_FEED_MARKUP = 200_000
PREVIEW_CACHE_SIZE = 20
PREVIEW_CACHE_SECONDS = 10 * 60

# cleared: dismissed, then cleared from the Dismissed tab (owner,
# 2026-12-04). In neither tab, but kept until the usual purge, so a feed
# still listing it doesn't bring it back as new.
STATES = ("new", "seen", "dismissed", "added", "cleared")

# Feeds are asked for under the app's own name, as feed readers do: a
# browser's name from a client that isn't one (no browser headers, its
# own TLS handshake) is what bot checks look for, and the owner saw many
# 403s that way. Recipe pages (previews, Add) still go as a browser
# (url_ingest.USER_AGENT, 0153).
FEED_USER_AGENT = "OpenThePantry (feed reader; +https://github.com/djerodek/open-the-pantry)"
ACCEPT = ("application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, "
          "text/html;q=0.8, */*;q=0.5")

# Messages for the page (translated by i18n.py on the way out).
UNREADABLE = "This feed can't be read."
NO_FEED_FOUND = "No RSS or Atom feed found at this address."
ALREADY_IN_FEEDS = "Already in your feeds."
TOO_LARGE = "This feed is too large to read."
TOO_MANY_FEEDS = f"You have {MAX_FEEDS} feeds, the most there can be. Remove one to add another."


class FeedError(Exception):
    """A feed that can't be added or read; the message is for the page."""


class NotAFeed(FeedError):
    """Neither RSS nor Atom (nothing feedparser recognised): "can't be read"
    on a refresh, "no feed found" when adding."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Parsing: defusedxml first, then feedparser on the bytes
# ---------------------------------------------------------------------------
_FORBIDDEN = (defusedxml.DTDForbidden, defusedxml.EntitiesForbidden, defusedxml.ExternalReferenceForbidden)


def _declaration_pattern() -> re.Pattern:
    """<!DOCTYPE or <!ENTITY, any case, as UTF-8, UTF-16 or UTF-32 (little
    and big endian) would write them. UTF-32 isn't in the spec: expat
    can't read it, so it lands here, and feedparser can (0256)."""
    alternatives = []
    for word in ("<!DOCTYPE", "<!ENTITY"):
        for enc in ("utf-8", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
            alternatives.append(b"".join(
                b"(?:" + b"|".join(re.escape(c.encode(enc)) for c in sorted({ch.lower(), ch.upper()})) + b")"
                for ch in word))
    return re.compile(b"|".join(alternatives))


_DECLARATION = _declaration_pattern()


def screen_xml(data: bytes) -> None:
    """Refuses (FeedError) a feed with a document type or an entity
    declaration, before feedparser sees it. A strict parse forbids them;
    one that stops on malformed XML instead (feedparser accepts many such
    feeds) has the bytes searched for either declaration anywhere, not only
    after where the parse stopped: a broken comment before a DOCTYPE stops
    the parse before it gets there. So old RSS 0.91 feeds, which carry a
    Netscape DOCTYPE, are refused (accepted in the spec: rare today)."""
    try:
        defusedxml.ElementTree.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except _FORBIDDEN:
        raise FeedError(UNREADABLE)
    except Exception:
        # Malformed (ParseError, an encoding expat doesn't know...).
        log.debug("Feeds: not well-formed XML; searched for declarations instead", exc_info=True)
        if _DECLARATION.search(data):
            raise FeedError(UNREADABLE)


def parse_feed(data: bytes, url: str, content_type: str | None = None):
    """feedparser's result for downloaded bytes, after screen_xml. Raises
    FeedError when it isn't a feed at all. url: the feed's address, the
    base for relative links."""
    headers = {"content-location": url}
    if content_type:
        headers["content-type"] = content_type
    # The feed as feedparser will read it: decoded by the charset the server
    # or the document names. Its markup counted first, before any parser
    # builds anything (defusedxml's tree in screen_xml included): the work
    # grows with it, not with the items kept (GPT reviews of 0259, 0260).
    try:
        decoded = convert_to_utf8(dict(headers), data, feedparser.FeedParserDict())
    except Exception:
        # A Content-Type it can't take (a NUL in the charset raised
        # ValueError): unreadable, not a 500 when adding (DeepSeek review
        # of 0260).
        log.info("Feeds: charset of %s not usable", log_url(url), exc_info=True)
        raise FeedError(UNREADABLE)
    if decoded.count(b"<") > MAX_FEED_MARKUP:
        raise FeedError(TOO_LARGE)
    # Declarations searched in that text too: in UTF-7 or EBCDIC, which
    # expat doesn't read and in which "<!DOCTYPE" isn't ASCII, screen_xml
    # sees nothing (review-0258 #2).
    if _DECLARATION.search(decoded):
        raise FeedError(UNREADABLE)
    screen_xml(data)
    # BytesIO, never bytes or a URL: see the module's docstring.
    # sanitize_html=False: feedparser's own HTML sanitizer (CVE-2026-142694,
    # javascript: URIs kept in some attributes; no fixed release yet) isn't
    # run. Nothing of a feed is ever shown as HTML here: every text goes
    # through clean_text (an HTML parser, scripts and styles dropped, then
    # text only), links and thumbnails through http_url/safe_thumbnail.
    parsed = feedparser.parse(io.BytesIO(data), response_headers=headers, sanitize_html=False)
    if not parsed.get("version") and not parsed.get("entries"):
        raise NotAFeed(UNREADABLE)
    _drop_guid_links(parsed, data, headers)
    return parsed


def _drop_guid_links(parsed, data: bytes, headers: dict) -> None:
    """An RSS item with no <link> gets its <guid> as its link (a permalink
    by default), joined to the feed's address: "abc" became
    https://blog.example/abc, a page that doesn't exist (review-0258). Only
    a guid that is an address itself is kept as the link. feedparser
    resolves the guid too, so the guids as written come from a second
    parse without the base, done only when such an item is there."""
    entries = parsed.get("entries") or []
    if not any(e.get("guidislink") and not e.get("links") for e in entries):
        return
    plain = feedparser.parse(io.BytesIO(data), sanitize_html=False,
                             response_headers={k: v for k, v in headers.items() if k != "content-location"})
    raw = plain.get("entries") or []
    if len(raw) != len(entries):
        return
    for entry, written in zip(entries, raw):
        if entry.get("guidislink") and not entry.get("links") and not http_url(written.get("id")):
            entry["link"] = None


_FEED_START = re.compile(rb"\s*(?:<\?xml[^>]*>\s*)?(?:<!--.*?-->\s*)*<(?:rss|feed|rdf:rdf)\b", re.I | re.S)
_HTML_START = re.compile(rb"\s*(?:<!--.*?-->\s*)*<(?:!doctype\s+html|html)\b", re.I | re.S)


def looks_like_html(data: bytes, content_type: str | None) -> bool:
    """A web page to look for a feed in, rather than a feed: by the start
    of the document, else by its Content-Type (some servers label RSS
    text/html)."""
    head = data[:4096].lstrip(b"\xef\xbb\xbf")
    if _FEED_START.match(head):
        return False
    if _HTML_START.match(head):
        return True
    ct = (content_type or "").lower()
    return "html" in ct and "xml" not in ct


def discover(html: bytes, page_url: str) -> str | None:
    """The page's first <link rel="alternate" type="application/rss+xml"> or
    atom+xml, as an absolute address. Never fetched here."""
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.find_all("link", href=True):
        rel = link.get("rel") or []
        rels = [r.lower() for r in (rel if isinstance(rel, list) else str(rel).split())]
        kind = (link.get("type") or "").split(";")[0].strip().lower()
        if "alternate" in rels and kind in ("application/rss+xml", "application/atom+xml"):
            href = str(link["href"]).strip()
            if href:
                return urljoin(page_url, href)
    return None


# ---------------------------------------------------------------------------
# Items: text, links, dates, thumbnails
# ---------------------------------------------------------------------------
_UNSAFE_URL = re.compile(r"[\\\x00-\x20\x7f]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MARKUP = re.compile(r"<[A-Za-z!/?]|&(?:#\d+|#x[0-9A-Fa-f]+|[A-Za-z]+);")
_TAG_START = re.compile(r"<(?=[A-Za-z!/?])")


def clean_text(value, limit: int) -> str:
    """Feed text as plain text: HTML removed by an HTML parser (twice at
    most, for a summary escaped twice), entities decoded, whitespace
    collapsed, then cut to `limit` characters. What's left can't read as
    markup: a "<" before a letter becomes "‹", so cutting can't leave half
    a tag either."""
    if not isinstance(value, str):
        return ""
    text = value
    for _ in range(2):
        if not _MARKUP.search(text):
            break
        soup = BeautifulSoup(text, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = soup.get_text(" ")
    text = _TAG_START.sub("‹", _CONTROL.sub(" ", text))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text


def http_url(value) -> str | None:
    """An item's link: http(s), with a host, nothing a browser and a parser
    could read two ways, at most MAX_URL_CHARS. Else None."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url or len(url) > MAX_URL_CHARS or _UNSAFE_URL.search(url):
        return None
    try:
        parts = urlsplit(url)
        _ = parts.port                  # ValueError for a bad port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return url


_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".localhost")
_HOST_CHARS = re.compile(r"[a-z0-9_.-]+")
_NUMERIC_LABEL = re.compile(r"\d+|0x[0-9a-f]*")


def safe_thumbnail(value) -> str | None:
    """A thumbnail address the browser may load straight from the blog, or
    None. Kept only if https://, a URL, no user name or password, no port
    but 443, and a host that isn't an IP address, localhost, a single-label
    name or a local suffix (a trailing dot removed first). No DNS check:
    the browser looks the name up itself, so a public name pointing at a
    LAN address isn't caught (accepted in the spec).

    Hosts are judged as a browser reads them: a Unicode name in its IDNA
    form (fullwidth "ｌｏｃａｌｈｏｓｔ" is localhost), and a last label of
    digits or 0x... is an IPv4 address there ("127.1", "0x7f.1")."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url or len(url) > MAX_URL_CHARS or _UNSAFE_URL.search(url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not host or "@" in parts.netloc:
        return None
    if port is not None and port != 443:
        return None
    if not host.isascii():
        try:
            import idna
            host = idna.encode(host, uts46=True).decode("ascii")
        except (idna.IDNAError, UnicodeError):
            return None
    host = host.lower().rstrip(".")
    if not host or not _HOST_CHARS.fullmatch(host):
        return None                     # a bracketed IPv6 literal ends here too (":"), and "%"-escapes
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    if host == "localhost" or "." not in host or host.endswith(_LOCAL_SUFFIXES):
        return None
    if _NUMERIC_LABEL.fullmatch(host.rsplit(".", 1)[-1]):
        return None
    return url


def _entry_html(entry) -> str:
    """The entry's content, else its summary: where a thumbnail is looked for."""
    for c in entry.get("content") or []:
        if isinstance(c, dict) and isinstance(c.get("value"), str) and c["value"].strip():
            return c["value"]
    s = entry.get("summary")
    return s if isinstance(s, str) else ""


def _entry_summary(entry) -> str:
    """The first of the content and the summary with any text once cleaned:
    content holding only an image doesn't hide a real summary (review-0258)."""
    values = [c.get("value") for c in entry.get("content") or [] if isinstance(c, dict)]
    for value in values + [entry.get("summary")]:
        text = clean_text(value, SUMMARY_CHARS)
        if text:
            return text
    return ""


def find_thumbnail(entry, base: str | None) -> str | None:
    """In this order: media:thumbnail, media:content (an image), an image
    enclosure, the first <img src> in the content; the first that passes
    safe_thumbnail. Relative addresses against the item's link."""
    candidates = []
    for m in entry.get("media_thumbnail") or []:
        if isinstance(m, dict):
            candidates.append(m.get("url"))
    for m in entry.get("media_content") or []:
        if isinstance(m, dict) and (m.get("medium") == "image" or str(m.get("type") or "").startswith("image/")):
            candidates.append(m.get("url"))
    for enc in entry.get("enclosures") or []:
        if isinstance(enc, dict) and str(enc.get("type") or "").startswith("image/"):
            candidates.append(enc.get("href"))
    html = _entry_html(entry)
    if "<img" in html.lower():
        img = BeautifulSoup(html, "html.parser").find("img", src=True)
        if img is not None:
            candidates.append(str(img["src"]))
    for c in candidates:
        if not isinstance(c, str) or not c.strip():
            continue
        try:
            absolute = urljoin(base, c.strip()) if base else c.strip()
        except ValueError:
            continue
        kept = safe_thumbnail(absolute)
        if kept:
            return kept
    return None


def usable_date(entry, now: datetime) -> datetime | None:
    """The published date (an Atom entry's updated date when it has no
    published one), in UTC; None if missing, unreadable or in the future."""
    st = entry.get("published_parsed") or entry.get("updated_parsed")
    if not st:
        return None
    try:
        when = datetime(*st[:6])
    except (TypeError, ValueError, OverflowError):
        return None
    return None if when > now else when


@dataclass
class Item:
    identifier: str
    link: str
    title: str
    summary: str
    thumbnail_url: str | None
    published_at: datetime | None


def item_from_entry(entry, feed_url: str, now: datetime) -> Item | None:
    """One entry as an item, or None to drop it. Identifier: the guid if not
    empty (compared as given, not as a URL), else the link. An entry without
    an http(s) link is dropped as well, guid or not: nothing could open it
    or add it."""
    link = http_url(entry.get("link"))
    if not link:
        return None
    guid = entry.get("id")
    guid = guid if isinstance(guid, str) and guid.strip() else None
    identifier = guid or link
    if len(identifier) > MAX_URL_CHARS:
        return None
    return Item(identifier=identifier, link=link,
                title=clean_text(entry.get("title"), TITLE_CHARS) or clean_text(link, TITLE_CHARS),
                summary=_entry_summary(entry),
                thumbnail_url=find_thumbnail(entry, link or feed_url),
                published_at=usable_date(entry, now))


@dataclass
class Candidates:
    items: list                 # newest first, at most MAX_ITEMS_PER_FEED, none older than 30 days
    usable: int                 # entries with a link, before the age limit
    over_cap: bool              # more than MAX_ITEMS_PER_FEED recent ones


def candidates(parsed, feed_url: str, now: datetime) -> Candidates:
    """The items a refresh may insert: none older than 30 days, newest first
    by the date they would get (published, else now), the feed's own order
    breaking ties, then cut to the newest 50. An item the cap would trim at
    once isn't inserted, so a feed longer than 50 doesn't bring its tail
    back on every refresh (and, undated, as new)."""
    cutoff = now - timedelta(days=RETENTION_DAYS)
    usable = []
    for position, entry in enumerate(parsed.get("entries") or []):
        item = item_from_entry(entry, feed_url, now)
        if item is not None:
            usable.append((position, item))
    recent = [(p, it) for p, it in usable if (it.published_at or now) >= cutoff]
    recent.sort(key=lambda pi: (now - (pi[1].published_at or now), pi[0]))
    return Candidates(items=[it for _, it in recent[:MAX_ITEMS_PER_FEED]], usable=len(usable),
                      over_cap=len(recent) > MAX_ITEMS_PER_FEED)


# ---------------------------------------------------------------------------
# Keyword rules (0275; specs/rss-feeds-2-spec.md, part 2)
# ---------------------------------------------------------------------------
# A word or phrase; an item whose title has it, as whole words (case and
# accents aside, the last word's plural too), is stored dismissed. Titles
# only: a regular post mentions a giveaway or a sponsor in passing.
MAX_RULES = 500          # 50 until 0329 (owner: too few)
RULE_CHARS = 60
TOO_MANY_RULES = f"At most {MAX_RULES} rules in a list."
RULE_TOO_LONG = f"A rule is at most {RULE_CHARS} characters."


def _rule_words(text: str) -> list[str]:
    return re.findall(r"\w+", search.normalize(text))


# Words ending in "s" that aren't plurals, kept whole by the rules: a rule
# "news" mustn't dismiss "New recipes for fall" (review-0289 #2), nor "new"
# "Kitchen news". A list, not endings: "menus" and "kiwis" are plurals
# (Perplexity review of 0290). word_forms leaves -ss words alone.
_NOT_PLURALS = frozenset({"news", "series", "species", "means", "always", "sometimes", "perhaps", "whereas",
                          "lens", "chaos", "canvas", "atlas", "alias", "bias", "gas", "yes", "plus", "fois",
                          "pas", "dans", "sans", "tres", "apres", "pres", "jus", "repas", "frais", "anglais",
                          "francais", "mais"})


def _rule_singulars(word: str) -> frozenset:
    """A rule word's singular forms: itself, and for a plural its singular."""
    from .have import word_forms
    if word in _NOT_PLURALS:
        return frozenset({word})
    return word_forms(word)


def _rule_key(word: str) -> str:
    from .have import word_key
    return word if word in _NOT_PLURALS else word_key(word)


def clean_rules(values: list) -> list[str]:
    """The rules as saved: split at commas as well as lines ("roundup,
    giveaway" is two rules; owner, 2026-12-07), whitespace collapsed, empty
    ones and repeats (case and accents aside) dropped, in the order given.
    FeedError past the limits."""
    out, seen = [], set()
    for value in (part for v in values for part in str(v).split(",")):
        rule = " ".join(value.split())
        if not rule or not _rule_words(rule):
            continue
        if len(rule) > RULE_CHARS:
            raise FeedError(RULE_TOO_LONG)
        # "meal plan" and "meal plans" are one rule (DeepSeek review of 0280);
        # "news" and "new" two (review-0289 #2).
        key = tuple(_rule_key(w) for w in _rule_words(rule))
        if key in seen:
            continue
        seen.add(key)
        out.append(rule)
    if len(out) > MAX_RULES:
        raise FeedError(TOO_MANY_RULES)
    return out


def load_rules(text: str | None) -> list[str]:
    return json_list(text)


def clean_off(off: list, rules: list[str]) -> list[str]:
    """The rules switched off (0308; owner, 2026-12-11), as spelled in
    rules, in their order; anything not a rule there dropped."""
    keys = {tuple(_rule_key(w) for w in _rule_words(str(r))) for r in off}
    return [r for r in rules if tuple(_rule_key(w) for w in _rule_words(r)) in keys]


def active_rules(row) -> list[str]:
    """A row's rules (FeedSettings or Feed) that are switched on."""
    if row is None:
        return []
    off = set(load_rules(row.rules_off))
    return [r for r in load_rules(row.rules) if r not in off]


def global_rules(db) -> list[str]:
    return active_rules(db.get(models.FeedSettings, 1))


@functools.lru_cache(maxsize=2048)
def _prepared_rule(rule: str) -> tuple[tuple[str, ...], frozenset] | None:
    """A rule's leading words and the forms its last word may take, worked
    out once: with up to MAX_RULES rules, every title checked against every
    rule (0329)."""
    want = _rule_words(rule)
    if not want:
        return None
    *head, last = want
    singular = _rule_singulars(last)
    ends = singular | {f + end for f in singular for end in ("s", "es", "x") if f + end not in _NOT_PLURALS} \
        | {f[:-1] + "ies" for f in singular if f.endswith("y")}
    return tuple(head), frozenset(ends)


def rule_match(rules: list[str], title: str) -> str | None:
    """The first rule the title has, as whole words; the last word in
    either number (s, es, x, ies): "roundup" finds "roundups", and
    "giveaways" finds "giveaway" (DeepSeek review of 0280); "news" doesn't
    find "new" (review-0289 #2)."""
    words = _rule_words(title)
    present = set(words)
    for rule in rules:
        prepared = _prepared_rule(rule)
        if prepared is None:
            continue
        head, ends = prepared
        if present.isdisjoint(ends):
            continue
        n = len(head)
        for i in range(len(words) - n):
            if words[i + n] in ends and tuple(words[i:i + n]) == head:
                return rule
    return None


def feed_rules(db, feed_id: int) -> list[str]:
    return global_rules(db) + active_rules(db.get(models.Feed, feed_id))


def dismiss_by_rules(db, feed_id: int | None = None) -> int:
    """New items (the Feed tab's, not looked at yet) whose title a rule
    has, dismissed with the rule: rules just saved, for every feed or one.
    Seen and added items are left alone. The caller commits."""
    q = db.query(models.FeedItem).filter(models.FeedItem.state == "new")
    if feed_id is not None:
        q = q.filter(models.FeedItem.feed_id == feed_id)
    cache: dict[int, list[str]] = {}
    count = 0
    for item in q.all():
        rules = cache.setdefault(item.feed_id, feed_rules(db, item.feed_id))
        rule = rule_match(rules, item.title) if rules else None
        if rule:
            item.state, item.dismissed_by = "dismissed", rule
            count += 1
    return count


# ---------------------------------------------------------------------------
# Storing and retention
# ---------------------------------------------------------------------------
_items = models.FeedItem.__table__


@dataclass
class Stored:
    new: int = 0          # stored as new
    ruled: int = 0        # stored dismissed by a keyword rule


def store_items(db, feed_id: int, items: list, now: datetime) -> Stored:
    """Inserts the items not already stored; returns how many went in, new
    and dismissed by a keyword rule (0275: rules apply only here, when an
    item is first stored, so a restored one isn't dismissed again).
    Oldest first, so insertion order follows the feed (ties in the effective
    date are broken by it). Each row goes in only if its feed still exists,
    checked in the same statement: a refresh still running for a feed just
    removed stores nothing for it. INSERT OR IGNORE: the unique (feed,
    identifier) and (feed, link) keep the first copy stored, whichever way
    the feed identifies it later. Every item given, stored before or not, is
    marked listed now (purge). The caller commits."""
    stored = Stored()
    rules = feed_rules(db, feed_id)
    feed_exists = exists().where(models.Feed.id == feed_id)
    for item in reversed(items):
        rule = rule_match(rules, item.title) if rules else None
        row = select(
            literal(feed_id, Integer), literal(item.identifier, Text), literal(item.title, Text),
            literal(item.summary, Text), literal(item.link, Text), literal(item.thumbnail_url, Text),
            literal(item.published_at, DateTime), literal(now, DateTime),
            literal(item.published_at or now, DateTime), literal("dismissed" if rule else "new", String),
            literal(now, DateTime), literal(rule, Text),
        ).where(feed_exists)
        result = db.execute(insert(_items).prefix_with("OR IGNORE").from_select(
            ["feed_id", "identifier", "title", "summary", "link", "thumbnail_url", "published_at",
             "first_seen_at", "effective_at", "state", "listed_at", "dismissed_by"], row))
        if max(result.rowcount or 0, 0):
            if rule:
                stored.ruled += 1
            else:
                stored.new += 1
    if items:
        db.execute(update(_items).where(
            _items.c.feed_id == feed_id,
            or_(_items.c.identifier.in_([i.identifier for i in items]), _items.c.link.in_([i.link for i in items])),
        ).values(listed_at=now))
    return stored


def purge(db, now: datetime) -> set:
    """Items older than 30 days go, whatever their state (an added item
    loses only its row here, never its recipe), but an undated one only
    once its feed hasn't listed it for 30 days: else the next refresh would
    bring it back as new. Then each feed keeps its newest 50, ties broken
    by insertion order. Returns the ids of feeds the cap trimmed. The
    caller commits."""
    cutoff = now - timedelta(days=RETENTION_DAYS)
    db.execute(delete(_items).where(
        _items.c.effective_at < cutoff,
        or_(_items.c.published_at.isnot(None), _items.c.listed_at.is_(None), _items.c.listed_at < cutoff)))
    trimmed = set()
    over = db.execute(select(_items.c.feed_id).group_by(_items.c.feed_id)
                      .having(func.count() > MAX_ITEMS_PER_FEED)).scalars().all()
    for feed_id in over:
        keep = (select(_items.c.id).where(_items.c.feed_id == feed_id)
                .order_by(_items.c.effective_at.desc(), _items.c.id.desc()).limit(MAX_ITEMS_PER_FEED))
        result = db.execute(delete(_items).where(_items.c.feed_id == feed_id, _items.c.id.notin_(keep.scalar_subquery())))
        if result.rowcount:
            trimmed.add(feed_id)
    return trimmed


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
def fetch(url: str, deadline: float, etag: str | None = None, last_modified: str | None = None):
    """The guarded fetch (safe_get), with Accept and the conditional GET."""
    headers = {"Accept": ACCEPT}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    try:
        return safe_get(url, deadline=deadline, extra_headers=headers, user_agent=FEED_USER_AGENT)
    except SiteRefusedError as e:
        raise FeedError(refused_message(e)) from e


def refused_message(e: SiteRefusedError, what: str = "feed") -> str:
    """Why a site turned the feed (or one of its posts) away, in the page's
    words (the link fetcher's own advice, a PDF or screenshot, is for the
    Add dialog)."""
    if e.challenge:
        return f"{e.host} asks for a browser check (Cloudflare), which a feed reader can't pass."
    if e.status in (401, 403):
        return f"{e.host} refused the {what} (HTTP {e.status}): the site turns away feed readers it doesn't know."
    if e.status in (429, 503):
        return f"{e.host} is busy or limiting requests (HTTP {e.status}). Try again later."
    return f"{e.host} answered with HTTP {e.status}."


def _validator(resp, name: str) -> str | None:
    value = resp.headers.get(name)
    return value[:500] if isinstance(value, str) and value.strip() and len(value) <= 500 else None


@dataclass
class Found:
    """A feed found from what was typed: its address, and the response and
    parse it came with (not fetched twice)."""
    url: str
    final_url: str
    parsed: object
    etag: str | None
    last_modified: str | None
    title: str


def find_feed(url: str) -> Found:
    """A site's or a feed's address: the feed, found by the site page's
    <link rel="alternate">, and parsed. Every request goes through the
    guarded fetcher, the discovered address checked like any other."""
    deadline = time.monotonic() + TOTAL_FETCH_SECONDS
    resp = fetch(url, deadline)
    content_type = resp.headers.get("Content-Type")
    feed_url = url
    if looks_like_html(resp.content, content_type):
        feed_url = discover(resp.content, resp.url or url)
        if not feed_url or not http_url(feed_url):
            raise FeedError(NO_FEED_FOUND)
        log.info("Feeds: %s names its feed %s", log_url(url), log_url(feed_url))
        resp = fetch(feed_url, time.monotonic() + TOTAL_FETCH_SECONDS)
        content_type = resp.headers.get("Content-Type")
        if looks_like_html(resp.content, content_type):
            raise FeedError(NO_FEED_FOUND)
    try:
        parsed = parse_feed(resp.content, resp.url or feed_url, content_type)
    except NotAFeed:
        # Neither a web page nor a feed (an image, JSON, plain text).
        raise FeedError(NO_FEED_FOUND)
    title = clean_text((parsed.get("feed") or {}).get("title"), NAME_CHARS)
    return Found(url=feed_url, final_url=resp.url or feed_url, parsed=parsed, etag=_validator(resp, "ETag"),
                 last_modified=_validator(resp, "Last-Modified"), title=title)


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------
# One refresh at a time, across every tab and device: the app runs as a
# single process by design (main._acquire_single_instance_lock), so a
# module-level lock covers them all. If the app ever runs several workers,
# this must become an inter-process lock (a file or database lock).
_refresh_lock = threading.Lock()


@dataclass
class Outcome:
    feed_id: int
    status: str                         # refreshed / not_changed / empty / nothing_recent / failed / not_reached
    error: str | None = None
    items: list = field(default_factory=list)
    over_cap: bool = False
    etag: str | None = None
    last_modified: str | None = None
    full: bool = False                  # a 200: the validators are replaced (or cleared)
    final_url: str | None = None        # where a 200 came from, after redirects
    new_url: str | None = None          # an imported site's address: the feed its page names (0277)
    url: str | None = None              # the address fetched, as the feed had it then


def _refresh_one(feed: dict, deadline: float, now: datetime) -> Outcome:
    """Fetches and parses one feed, in a worker thread. Started only before
    the refresh's deadline, and its fetch ends by it."""
    if time.monotonic() >= deadline:
        return Outcome(feed["id"], "not_reached")
    fetch_deadline = min(time.monotonic() + TOTAL_FETCH_SECONDS, deadline)
    try:
        resp = fetch(feed["url"], fetch_deadline, feed["etag"], feed["last_modified"])
        if resp.status_code == 304:
            # Where it led, kept as for a 200: a redirect learned on a 304
            # counts against adding the feed again (GPT review of 0271).
            return Outcome(feed["id"], "not_changed", final_url=(resp.url or feed["url"])[:MAX_URL_CHARS])
        if time.monotonic() >= deadline:
            return Outcome(feed["id"], "not_reached")
        content_type = resp.headers.get("Content-Type")
        new_url = None
        if feed.get("fresh") and looks_like_html(resp.content, content_type):
            # Imported from OPML and never fetched (0277): some exports list
            # a site's address. Its page names the feed, as when one is
            # added by hand (find_feed); the feed's address is kept.
            named = discover(resp.content, resp.url or feed["url"])
            if not named or not http_url(named):
                raise FeedError(NO_FEED_FOUND)
            new_url = named[:MAX_URL_CHARS]
            resp = fetch(new_url, min(time.monotonic() + TOTAL_FETCH_SECONDS, deadline))
            content_type = resp.headers.get("Content-Type")
            if looks_like_html(resp.content, content_type):
                raise FeedError(NO_FEED_FOUND)
            if time.monotonic() >= deadline:
                return Outcome(feed["id"], "not_reached")
        parsed = parse_feed(resp.content, resp.url or new_url or feed["url"], content_type)
        found = candidates(parsed, new_url or feed["url"], now)
        if time.monotonic() >= deadline:
            # Read past the deadline (a parse can't be stopped; at most a
            # few seconds, MAX_FEED_MARKUP): not stored, as if not reached.
            return Outcome(feed["id"], "not_reached")
    except (FeedError, UrlValidationError) as e:
        if time.monotonic() >= deadline:
            return Outcome(feed["id"], "not_reached")
        log.info("Feeds: %s failed: %s", log_url(feed["url"]), redact_urls(e))
        return Outcome(feed["id"], "failed", error=str(e)[:500])
    except Exception:
        if time.monotonic() >= deadline:
            return Outcome(feed["id"], "not_reached")
        log.exception("Feeds: %s couldn't be read", log_url(feed["url"]))
        return Outcome(feed["id"], "failed", error=UNREADABLE)
    status = "refreshed" if found.items else ("nothing_recent" if found.usable else "empty")
    return Outcome(feed["id"], status, items=found.items, over_cap=found.over_cap,
                   etag=_validator(resp, "ETag"), last_modified=_validator(resp, "Last-Modified"), full=True,
                   final_url=(resp.url or new_url or feed["url"])[:MAX_URL_CHARS], new_url=new_url)


def _save_outcome(db, outcome: Outcome, now: datetime) -> Stored:
    if outcome.url is not None:
        # Still the feed that was fetched? Removed during the refresh, its
        # id could already be a new feed's, which got the removed one's
        # posts, validators and address (review-0329 #2); a restore during
        # a refresh too. Checked by a write, so the check and what follows
        # are one transaction, which a removal can't come between.
        same = db.execute(update(models.Feed).where(models.Feed.id == outcome.feed_id,
                                                    models.Feed.url == outcome.url)
                          .values(url=models.Feed.url)).rowcount
        if not same:
            db.rollback()
            log.info("Feeds: feed %s was removed or changed during the refresh; its result isn't kept",
                     outcome.feed_id)
            return Stored()
    if outcome.new_url:
        # The feed an imported site's page names: its address from now on,
        # unless another feed already is that feed.
        with _feed_list_lock:
            if _already_listed(db, {outcome.new_url, outcome.final_url}, but=outcome.feed_id):
                outcome.status, outcome.error, outcome.items, outcome.full = "failed", ALREADY_IN_FEEDS, [], False
                outcome.final_url = None
            else:
                db.execute(update(models.Feed).where(models.Feed.id == outcome.feed_id).values(url=outcome.new_url))
    stored = store_items(db, outcome.feed_id, outcome.items, now) if outcome.items else Stored()
    values = {"last_refreshed_at": now, "last_status": outcome.status, "last_error": outcome.error,
              "last_new": stored.new, "last_ruled": stored.ruled, "trimmed": outcome.over_cap}
    if outcome.full:
        values.update(etag=outcome.etag, last_modified=outcome.last_modified)
    if outcome.final_url:
        values["final_url"] = outcome.final_url
    if outcome.status in ("not_changed", "not_reached", "failed"):
        values.pop("trimmed")           # unknown this time: as it was
    if outcome.status == "not_changed":
        # The same document: it still lists its undated items.
        db.execute(update(_items).where(_items.c.feed_id == outcome.feed_id, _items.c.published_at.is_(None))
                   .values(listed_at=now))
    db.execute(update(models.Feed).where(models.Feed.id == outcome.feed_id).values(**values))
    db.commit()
    return stored


class Run:
    """One refresh, running in its own thread: done is set once result (as
    refresh() returns it) is there."""

    def __init__(self):
        self.done = threading.Event()
        self.result: dict | None = None


_last_run: Run | None = None


def start_refresh(skip_recent: bool = False, now: datetime | None = None) -> Run | None:
    """Starts a refresh in a thread of its own, or None when one is running
    (it fetches nothing then). The thread holds _refresh_lock until it ends,
    MAX_FEED_REFRESH_SECONDS at most, whether anyone waits for it or not."""
    global _last_run
    if not _refresh_lock.acquire(blocking=False):
        return None
    previous, run = _last_run, Run()
    _last_run = run

    def work():
        try:
            run.result = _refresh_locked(now, skip_recent)
        except Exception:
            log.exception("Feeds: refresh failed")
            run.result = {"status": "done", "feeds": [], "skipped": 0}
        finally:
            _refresh_lock.release()
            run.done.set()
        start_checks()
    try:
        threading.Thread(target=work, name="feed-refresh", daemon=True).start()
    except Exception:
        # Not left as a run that never ends: GET would answer "running"
        # until a restart (DeepSeek review of 0260).
        _last_run = previous
        log.exception("Feeds: couldn't start the refresh")
        _refresh_lock.release()
        raise
    return run


def refresh(now: datetime | None = None, skip_recent: bool = False) -> dict:
    """Every feed, at most MAX_PARALLEL_FETCHES at once, within
    MAX_FEED_REFRESH_SECONDS; then the purge. One failing feed never stops
    the others. {"status": "already_refreshing"} when one is running: it
    fetches nothing. skip_recent: leaves out feeds refreshed in the last
    RECENT_SECONDS (page open). Waits for the end (start_refresh doesn't)."""
    run = start_refresh(skip_recent, now)
    if run is None:
        return {"status": "already_refreshing"}
    run.done.wait()
    return run.result


def refresh_status() -> dict:
    """The refresh running ({"status": "running"}), else the last one's
    result, else {"status": "idle"}."""
    run = _last_run
    if run is None:
        return {"status": "idle"}
    return run.result if run.done.is_set() else {"status": "running"}


def _recent(f: models.Feed, now: datetime) -> bool:
    return (f.last_refreshed_at is not None and f.last_status not in ("failed", "not_reached")
            and timedelta(0) <= now - f.last_refreshed_at < timedelta(seconds=RECENT_SECONDS))


def _refresh_locked(now: datetime | None, skip_recent: bool = False) -> dict:
    now = now or utc_now()
    db = SessionLocal()
    try:
        # Feeds the last refresh didn't reach go first, so slow feeds early
        # in the list can't keep later ones waiting (GPT review of 0259).
        rows = db.query(models.Feed).order_by(case((models.Feed.last_status == "not_reached", 0), else_=1),
                                              models.Feed.id).all()
        kept = [f for f in rows if not (skip_recent and _recent(f, now))]
        feeds = [{"id": f.id, "url": f.url, "etag": f.etag, "last_modified": f.last_modified,
                  # Never reached (no 200 or 304 yet): an OPML import's.
                  "fresh": f.final_url is None} for f in kept]
        skipped = len(rows) - len(kept)
    finally:
        db.close()
    deadline = time.monotonic() + MAX_FEED_REFRESH_SECONDS
    fetched = {f["id"]: f["url"] for f in feeds}
    outcomes: dict[int, Outcome] = {}
    added: dict[int, Stored] = {}
    db = SessionLocal()

    def record(outcome: Outcome):
        # Stored as each feed finishes, on this thread: one session, and
        # SQLite's writes one at a time anyway. The fetch threads never touch
        # db; keep every write here, or give each thread its own session.
        outcome.url = fetched.get(outcome.feed_id)
        try:
            added[outcome.feed_id] = _save_outcome(db, outcome, now)
        except Exception:
            db.rollback()
            log.exception("Feeds: couldn't store feed %s", outcome.feed_id)
            outcome = Outcome(outcome.feed_id, "failed", error=UNREADABLE)
        outcomes[outcome.feed_id] = outcome

    try:
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL_FETCHES, thread_name_prefix="feed") as pool:
            pending = {pool.submit(_refresh_one, f, deadline, now): f["id"] for f in feeds}
            while pending:
                left = deadline - time.monotonic()
                done, _ = wait(pending, timeout=max(left, 0) + 1, return_when=FIRST_COMPLETED)
                if not done:
                    # Past the deadline: a feed not started won't be (and is
                    # reported as not reached); a fetch under way ends at the
                    # deadline, its own.
                    for fut in list(pending):
                        if fut.cancel():
                            record(Outcome(pending.pop(fut), "not_reached"))
                    continue
                for fut in done:
                    feed_id = pending.pop(fut)
                    try:
                        outcome = fut.result()
                    except Exception:
                        log.exception("Feeds: refresh of feed %s failed", feed_id)
                        outcome = Outcome(feed_id, "failed", error=UNREADABLE)
                    record(outcome)
        trimmed = purge(db, now)
        if trimmed:
            db.execute(update(models.Feed).where(models.Feed.id.in_(trimmed)).values(trimmed=True))
        db.commit()
        rows = {f.id: f for f in db.query(models.Feed).filter(models.Feed.id.in_([f["id"] for f in feeds]))}
        result = []
        for f in feeds:
            row = rows.get(f["id"])
            if row is None:
                continue                # removed while this refresh ran
            outcome = outcomes.get(f["id"]) or Outcome(f["id"], "not_reached")
            result.append({"id": row.id, "name": row.name, "status": outcome.status, "error": outcome.error,
                           "new": added.get(f["id"], Stored()).new, "ruled": added.get(f["id"], Stored()).ruled,
                           "trimmed": bool(row.trimmed)})
        counts = {}
        for r in result:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        log.info("Feeds: refreshed %d feed(s): %s%s", len(result), counts,
                 f", {skipped} refreshed less than {RECENT_SECONDS // 60} minutes ago" if skipped else "")
        return {"status": "done", "feeds": result, "skipped": skipped}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Adding a feed
# ---------------------------------------------------------------------------
_feed_list_lock = threading.Lock()


def _already_listed(db, urls, but: int | None = None) -> bool:
    """Whether a feed's address, or where it last led, is one of these
    (compared as duplicates.normalize_url does): two addresses redirecting
    to one feed are the same feed (GPT review of 0265)."""
    wanted = {duplicates.normalize_url(u) for u in urls if u} - {None}
    q = db.query(models.Feed.url, models.Feed.final_url)
    if but is not None:
        q = q.filter(models.Feed.id != but)
    return any({duplicates.normalize_url(u) for u in row if u} & wanted for row in q)


def add_feed(url: str, name: str | None = None, now: datetime | None = None) -> models.Feed:
    """A site's or a feed's address into the list, with the items it has now.
    Refused past MAX_FEEDS, and when the feed (compared after discovery, on
    its resolved address) is already there."""
    now = now or utc_now()
    if not http_url(url):
        raise FeedError("Only http and https addresses can be added.")
    with _feed_list_lock:
        db = SessionLocal()
        try:
            if db.query(models.Feed).count() >= MAX_FEEDS:
                raise FeedError(TOO_MANY_FEEDS)
        finally:
            db.close()
    found = find_feed(url)          # outside the lock: up to two fetches
    with _feed_list_lock:
        db = SessionLocal()
        try:
            if db.query(models.Feed).count() >= MAX_FEEDS:
                raise FeedError(TOO_MANY_FEEDS)
            if _already_listed(db, {found.url, found.final_url}):
                raise FeedError(ALREADY_IN_FEEDS)
            label = clean_text(name, NAME_CHARS) if name and name.strip() else ""
            feed = models.Feed(url=found.url[:MAX_URL_CHARS], final_url=found.final_url[:MAX_URL_CHARS],
                               name=label or found.title or (urlsplit(found.url).hostname or found.url)[:NAME_CHARS],
                               etag=found.etag, last_modified=found.last_modified, created_at=now)
            db.add(feed)
            db.flush()
            got = candidates(found.parsed, found.url, now)
            stored = store_items(db, feed.id, got.items, now)
            feed.last_refreshed_at, feed.last_new, feed.last_ruled = now, stored.new, stored.ruled
            feed.last_status = "refreshed" if got.items else ("nothing_recent" if got.usable else "empty")
            feed.trimmed = got.over_cap
            db.commit()
            db.refresh(feed)
            db.expunge(feed)
            log.info("Feeds: added %s (%s), %d item(s)", log_url(feed.url), feed.name, stored.new + stored.ruled)
            return feed
        finally:
            db.close()


# ---------------------------------------------------------------------------
# Preview drafts and per-item locks (routes/feeds.py)
# ---------------------------------------------------------------------------
class PreviewCache:
    """A preview's parsed recipe, keyed to its feed item: at most 20, each
    for 10 minutes, the least recently used dropped first. Kept with the
    item's link, and only given back for that link: an item's draft can't
    be saved under another (ids are never reused either: AUTOINCREMENT)."""

    def __init__(self, size: int = PREVIEW_CACHE_SIZE, seconds: float = PREVIEW_CACHE_SECONDS):
        self.size, self.seconds = size, seconds
        self.clock = time.monotonic
        self._entries: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    def get(self, item_id: int, link: str):
        with self._lock:
            entry = self._entries.get(item_id)
            if entry is None:
                return None
            stored_at, stored_link, draft = entry
            if stored_link != link or self.clock() - stored_at > self.seconds:
                del self._entries[item_id]
                return None
            self._entries.move_to_end(item_id)
            return draft

    def put(self, item_id: int, link: str, draft) -> None:
        with self._lock:
            self._entries[item_id] = (self.clock(), link, draft)
            self._entries.move_to_end(item_id)
            while len(self._entries) > self.size:
                self._entries.popitem(last=False)

    def drop(self, item_id: int) -> None:
        with self._lock:
            self._entries.pop(item_id, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


preview_cache = PreviewCache()

_item_locks: dict[int, list] = {}
_item_locks_guard = threading.Lock()


@contextmanager
def item_lock(item_id: int):
    """Add for one item, one at a time (the app is a single process): a
    second Add, from any device, waits for the first, then finds the item
    added. The lock goes once nobody holds or waits for it."""
    with _item_locks_guard:
        entry = _item_locks.setdefault(item_id, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _item_locks_guard:
            entry[1] -= 1
            if entry[1] == 0 and _item_locks.get(item_id) is entry:
                del _item_locks[item_id]


# ---------------------------------------------------------------------------
# Readable posts (0303; owner, 2026-12-07)
# ---------------------------------------------------------------------------
# After each refresh, the posts on the Feeds tab not checked yet go through
# the URL import one at a time, as a preview would: a post whose page gives
# no recipe is left out of What to eat? and marked on the Feeds page. One
# heavy-job slot at most (the others stay free for previews and imports), a
# pause between pages, and at most 60 pages or 15 minutes a run: the rest
# wait for the next refresh. Every preview stores its outcome the same way.
CHECK_AFTER_REFRESH = os.environ.get("RECIPE_APP_FEED_CHECKS", "1") != "0"
CHECK_STATES = ("new", "seen")
MAX_CHECKS_PER_RUN = 60
MAX_CHECK_SECONDS = 15 * 60
CHECK_PAUSE_SECONDS = 1.0
# A site that didn't answer, or was busy, says nothing about the post: tried
# again after a day, not at every refresh.
RECHECK_AFTER = timedelta(days=1)
REASON_CHARS = 300
_check_lock = threading.Lock()


# The statuses that answer for the post itself: it needs a login, is
# refused, or is gone. Any other status (408, 500, 502, 504…) is the
# site's trouble, not the post's (GPT and Perplexity reviews of 0303).
FINAL_STATUSES = (401, 403, 404, 410)


def failure_is_final(e: Exception) -> bool:
    """Whether a page's failure says the post has no recipe to read: no
    recipe or half of one, too large, refused for good (401, 403, 404, 410)
    or a bot check. Everything else is tried again a day later: a site that
    didn't answer, a host that didn't resolve, a download past its time,
    too many redirects, another error status (429, 503, 5xx, 408), and
    anything unexpected (GPT and Perplexity reviews of 0303)."""
    from .ingestion.url_ingest import FetchTooLargeError, IncompleteRecipeError, NoRecipeFoundError
    if isinstance(e, SiteRefusedError):
        return e.challenge or e.status in FINAL_STATUSES
    return isinstance(e, (NoRecipeFoundError, IncompleteRecipeError, FetchTooLargeError))


def unreadable_reason(e: Exception) -> str:
    text = refused_message(e, "post") if isinstance(e, SiteRefusedError) else str(e)
    return text[:REASON_CHARS]


def note_check(item_id: int, link: str, error: Exception | None = None, now: datetime | None = None) -> None:
    """A post's page outcome: readable with no error; unreadable, with the
    reason, for a final failure; only the time for any other. Stored only
    while the item still has that link. A failure that isn't final leaves
    an earlier verdict as it was: a marked post previewed while its site is
    down keeps its mark until a read succeeds (DeepSeek review of 0303)."""
    values = {"checked_at": now or utc_now()}
    if error is None:
        values.update(readable=True, unreadable_reason=None)
    elif failure_is_final(error):
        values.update(readable=False, unreadable_reason=unreadable_reason(error))
    try:
        with SessionLocal() as db:
            db.execute(update(models.FeedItem)
                       .where(models.FeedItem.id == item_id, models.FeedItem.link == link).values(**values))
            db.commit()
    except Exception:
        log.exception("Feeds: couldn't store the check of item %s", item_id)


def _due(db, now: datetime, tried: set, oldest: bool = False):
    """The next post to check: the newest due, or with oldest the oldest.
    check_posts takes them in turn, so a backlog shrinks from its old end
    even when each refresh brings more new posts than a run checks (GPT
    review of 0303: newest-first alone could leave old posts unchecked)."""
    order = ((models.FeedItem.effective_at.asc(), models.FeedItem.id.asc()) if oldest
             else (models.FeedItem.effective_at.desc(), models.FeedItem.id.desc()))
    return (db.query(models.FeedItem.id, models.FeedItem.link)
            .filter(models.FeedItem.state.in_(CHECK_STATES), models.FeedItem.readable.is_(None),
                    models.FeedItem.link.isnot(None), models.FeedItem.id.notin_(tried),
                    or_(models.FeedItem.checked_at.is_(None), models.FeedItem.checked_at < now - RECHECK_AFTER))
            .order_by(*order).first())


def check_posts(draft=None, sleep=time.sleep) -> int:
    """Checks the posts due, newest and oldest in turn, within the limits
    above; returns how many pages it fetched. draft(link): the recipe on a
    page, or raises (routes.feeds._draft). One run at a time: a second
    returns 0 at once. A daemon thread: a shutdown mid-run drops the page
    being read, while each verdict before it is already stored, and the
    posts left are due at the next refresh (DeepSeek review of 0303)."""
    if draft is None:
        from .routes.feeds import _draft as draft
    if not _check_lock.acquire(blocking=False):
        return 0
    try:
        deadline = time.monotonic() + MAX_CHECK_SECONDS
        fetched, tried = 0, set()
        while fetched < MAX_CHECKS_PER_RUN and time.monotonic() < deadline:
            with SessionLocal() as db:
                row = _due(db, utc_now(), tried, oldest=len(tried) % 2 == 1)
            if row is None:
                break
            item_id, link = row
            tried.add(item_id)
            if preview_cache.get(item_id, link) is not None:      # just previewed
                note_check(item_id, link)
                continue
            error = None
            try:
                draft(link)
            except Exception as e:
                error = e
                log.info("Feeds: check of item %s (%s): %s", item_id, log_url(link), e,
                         exc_info=not isinstance(e, UrlValidationError))
            note_check(item_id, link, error)
            fetched += 1
            sleep(CHECK_PAUSE_SECONDS)
        if fetched:
            log.info("Feeds: checked %d post(s)", fetched)
        return fetched
    finally:
        _check_lock.release()


def start_checks() -> None:
    """check_posts in a thread of its own, after a refresh: the refresh
    reports done without waiting for it."""
    if not CHECK_AFTER_REFRESH:
        return
    try:
        threading.Thread(target=check_posts, name="feed-checks", daemon=True).start()
    except Exception:
        log.exception("Feeds: couldn't start the post checks")


# ---------------------------------------------------------------------------
# OPML (0277; specs/rss-feeds-2-spec.md, part 4)
# ---------------------------------------------------------------------------
MAX_OPML_BYTES = 1_000_000
OPML_CHECK_SECONDS = 60          # looking up every address of a file, at most
MAX_SKIPPED_LISTED = 100
OPML_UNREADABLE = "This file can't be read as OPML."
OPML_TOO_LARGE = "This file is over 1 MB, too large for a list of feeds."
OPML_NO_FEEDS = "No feeds found in this file."
SKIP_NOT_HTTP = "Not an http or https address."
SKIP_TWICE = "In the file twice."
SKIP_NOT_CHECKED = "Its address couldn't be checked in time; add it by hand."


def export_opml(db) -> bytes:
    """OPML 2.0, a feed an outline (name and address). Rules aren't in it:
    OPML has nowhere for them (they're in backups)."""
    import xml.etree.ElementTree as ET
    from email.utils import format_datetime
    root = ET.Element("opml", version="2.0")
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "title").text = "Open the Pantry feeds"
    ET.SubElement(head, "dateCreated").text = format_datetime(datetime.now(timezone.utc))
    body = ET.SubElement(root, "body")
    for f in db.query(models.Feed).order_by(func.lower(models.Feed.name), models.Feed.id):
        ET.SubElement(body, "outline", type="rss", text=f.name, title=f.name, xmlUrl=f.url)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def read_opml(data: bytes) -> list[tuple[str, str]]:
    """(name, address) of every outline with an xmlUrl, at any depth: the
    Feeds page has no categories. Parsed by defusedxml, DTDs and entities
    refused, as for feeds."""
    if len(data) > MAX_OPML_BYTES:
        raise FeedError(OPML_TOO_LARGE)
    try:
        root = defusedxml.ElementTree.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except Exception as e:
        log.info("Feeds: an OPML file couldn't be read: %s", type(e).__name__)
        raise FeedError(OPML_UNREADABLE)
    out = []
    for node in root.iter():
        if _local(node.tag) != "outline":
            continue
        attrs = {k.lower(): v for k, v in node.attrib.items()}
        url = attrs.get("xmlurl")
        if url is None:
            continue
        name = attrs.get("title") or attrs.get("text") or ""
        out.append((name, url))
    if not out:
        raise FeedError(OPML_NO_FEEDS)
    return out


def import_opml(data: bytes, now: datetime | None = None) -> dict:
    """Feeds from an OPML file, stored without fetching (the next refresh
    fetches them, and reports each). Left out, with the reason: an address
    already in the feeds (or where one led), twice in the file, not http(s),
    a private address, or past the 50-feed limit ("error", so it is
    translated on the way out like any message)."""
    now = now or utc_now()
    entries = read_opml(data)
    imported, skipped = [], []
    candidates_: list[tuple[str, str]] = []
    seen: set = set()
    db = SessionLocal()
    try:
        listed = {duplicates.normalize_url(u) for row in db.query(models.Feed.url, models.Feed.final_url)
                  for u in row if u}
        room = MAX_FEEDS - db.query(models.Feed).count()
    finally:
        db.close()
    deadline = time.monotonic() + OPML_CHECK_SECONDS
    for name, raw in entries:
        url = http_url(raw)
        label = clean_text(name, NAME_CHARS) if name and name.strip() else ""
        shown = label or (raw.strip()[:200] if isinstance(raw, str) else "")
        if not url:
            skipped.append({"name": shown, "url": (raw or "")[:MAX_URL_CHARS], "error": SKIP_NOT_HTTP})
            continue
        key = duplicates.normalize_url(url)
        if key in seen:
            skipped.append({"name": shown, "url": url, "error": SKIP_TWICE})
            continue
        seen.add(key)
        if key in listed:              # before looking it up (checked again when stored)
            skipped.append({"name": shown, "url": url, "error": ALREADY_IN_FEEDS})
            continue
        # Past the 50-feed limit, nothing more is looked up (review-0278 #8:
        # a large file spent its minute on addresses that couldn't be kept).
        if len(candidates_) >= room:
            skipped.append({"name": shown, "url": url, "error": TOO_MANY_FEEDS})
            continue
        # Checked like any feed address now, not at the first refresh: a
        # private address is refused here.
        if time.monotonic() >= deadline:
            skipped.append({"name": shown, "url": url, "error": SKIP_NOT_CHECKED})
            continue
        try:
            validate_public_url(url, deadline)
        except UrlValidationError as e:
            skipped.append({"name": shown, "url": url, "error": str(e)})
            continue
        candidates_.append((label or (urlsplit(url).hostname or url)[:NAME_CHARS], url))
    with _feed_list_lock:
        db = SessionLocal()
        try:
            count = db.query(models.Feed).count()
            for label, url in candidates_:
                if _already_listed(db, {url}):
                    skipped.append({"name": label, "url": url, "error": ALREADY_IN_FEEDS})
                    continue
                if count >= MAX_FEEDS:
                    skipped.append({"name": label, "url": url, "error": TOO_MANY_FEEDS})
                    continue
                db.add(models.Feed(url=url, name=label, created_at=now))
                db.flush()
                count += 1
                imported.append({"name": label, "url": url})
            db.commit()
        finally:
            db.close()
    log.info("Feeds: OPML import, %d feed(s) added, %d left out", len(imported), len(skipped))
    # The first 100 listed, and how many more (review-0278 #8).
    return {"imported": imported, "skipped": skipped[:MAX_SKIPPED_LISTED],
            "skipped_more": max(len(skipped) - MAX_SKIPPED_LISTED, 0)}
