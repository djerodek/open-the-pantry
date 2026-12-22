"""The Feeds page (0256; specs/rss-feeds-spec.md): fetching through the
guarded fetcher, parsing, retention, refresh, item states, preview and Add,
source type "feed", backups, thumbnails.

The web is faked one level below safe_get (url_ingest._resolve and
http_get), so every address check, redirect check and size limit runs as
it does for real: a host mapped to a private address is refused by the
same code that refuses it in production."""
import io
import json
import os
import re
import socket
import sqlite3
import threading
import time
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
import requests
from requests.structures import CaseInsensitiveDict

H = {"X-Requested-With": "OpenThePantry"}
PUBLIC, PRIVATE = "93.184.216.34", "10.0.0.5"


class FakeWeb:
    """Hosts (name -> address) and pages (URL -> (status, headers, body), or a
    function of the request's headers giving one). Records every request."""

    def __init__(self):
        self.dns, self.pages, self.requests = {}, {}, []
        self.lock = threading.Lock()

    def host(self, name, address=PUBLIC):
        self.dns[name] = address

    def page(self, url, body=b"", status=200, headers=None, content_type="application/rss+xml"):
        hdrs = {"Content-Type": content_type, **(headers or {})}
        self.pages[url] = (status, hdrs, body if isinstance(body, bytes) else body.encode())
        from urllib.parse import urlsplit
        self.dns.setdefault(urlsplit(url).hostname, PUBLIC)

    def resolve(self, host, deadline):
        import ipaddress
        try:
            address = str(ipaddress.ip_address(host))      # a literal answers for itself
        except ValueError:
            address = self.dns.get(host)
        if address is None:
            raise socket.gaierror("unknown")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    def get(self, url, headers=None, **kwargs):
        with self.lock:
            self.requests.append((url, dict(headers or {})))
        page = self.pages.get(url)
        if callable(page):
            page = page(headers or {})
        status, hdrs, body = page if page is not None else (404, {"Content-Type": "text/plain"}, b"missing")
        resp = requests.Response()
        resp.status_code, resp.headers, resp.url = status, CaseInsensitiveDict(hdrs), url
        resp.raw = io.BytesIO(body)
        return resp

    def urls(self):
        return [u for u, _ in self.requests]


@pytest.fixture
def web(monkeypatch):
    from app.ingestion import url_ingest
    w = FakeWeb()
    monkeypatch.setattr(url_ingest, "_resolve", w.resolve)
    monkeypatch.setattr(url_ingest, "http_get", w.get)
    return w


@pytest.fixture(autouse=True)
def clean(client):
    """No feeds or items from another test (the session shares one database)."""
    from app import feeds
    from app.database import engine
    from sqlalchemy import text

    def wipe():
        with engine.begin() as c:
            c.execute(text("DELETE FROM feed_items"))
            c.execute(text("DELETE FROM feeds"))
        feeds.preview_cache.clear()
    wipe()
    yield
    wipe()


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def rfc822(dt):
    return format_datetime(dt.replace(tzinfo=timezone.utc), usegmt=True)


def rss(items, title="Test Kitchen", extra_ns="", head=""):
    """An RSS 2.0 document. items: dicts with title, link, guid, date
    (datetime or a string), description, more (raw XML inside <item>)."""
    parts = []
    for it in items:
        x = [f"<title>{it.get('title', 'Untitled')}</title>"]
        if it.get("link") is not None:
            x.append(f"<link>{it['link']}</link>")
        if it.get("guid") is not None:
            x.append(f'<guid isPermaLink="false">{it["guid"]}</guid>')
        if it.get("date") is not None:
            d = it["date"]
            x.append(f"<pubDate>{rfc822(d) if isinstance(d, datetime) else d}</pubDate>")
        if it.get("description") is not None:
            x.append(f"<description>{it['description']}</description>")
        x.append(it.get("more", ""))
        parts.append("<item>" + "".join(x) + "</item>")
    return (f'<?xml version="1.0" encoding="utf-8"?>{head}<rss version="2.0" '
            f'xmlns:media="http://search.yahoo.com/mrss/"{extra_ns}><channel><title>{title}</title>'
            f"<link>https://blog.example/</link>{''.join(parts)}</channel></rss>")


def atom(entries, title="Atom Kitchen"):
    parts = []
    for e in entries:
        parts.append(f"<entry><id>{e['id']}</id><title>{e.get('title', 'Untitled')}</title>"
                     f'<link rel="alternate" href="{e["link"]}"/><updated>{e["updated"]}</updated>'
                     f"<summary>{e.get('summary', '')}</summary></entry>")
    return f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>{title}</title>{"".join(parts)}</feed>'


def recipe_page(title, image=None):
    data = {"@context": "https://schema.org", "@type": "Recipe", "name": title,
            "recipeIngredient": ["2 cups flour", "1 egg"], "recipeInstructions": ["Mix.", "Bake 20 minutes."]}
    if image:
        data["image"] = image
    return f'<html><head><script type="application/ld+json">{json.dumps(data)}</script></head><body></body></html>'


def add(client, url, name=None):
    return client.post("/api/feeds", headers=H, json={"url": url, **({"name": name} if name else {})})


def items(client, tab="feed", offset=0):
    r = client.get(f"/api/feed-items?tab={tab}&offset={offset}")
    assert r.status_code == 200, r.text
    return r.json()


def refresh(client):
    r = client.post("/api/feeds/refresh", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def by_title(body):
    return {i["title"]: i for i in body["items"]}


def one_feed(web, client, items_, url="https://blog.example/feed", **kw):
    web.page(url, rss(items_), **kw)
    r = add(client, url)
    assert r.status_code == 200, r.text
    return r.json()


def recent(hours=1):
    return now_utc() - timedelta(hours=hours)


# ---------------------------------------------------------------------------
# Network: every hop through the guarded fetcher
# ---------------------------------------------------------------------------
def test_ssrf_refused_for_the_site_address(client, web):
    web.page("https://nas.example/", "<html></html>", content_type="text/html")
    web.host("nas.example", PRIVATE)
    r = add(client, "https://nas.example/")
    assert r.status_code == 400 and "private" in r.json()["detail"]
    assert web.requests == []


def test_ssrf_refused_for_the_discovered_feed(client, web):
    web.page("https://site.example/", '<html><head><link rel="alternate" type="application/rss+xml" '
             'href="http://intranet.example/feed"></head></html>', content_type="text/html")
    web.page("http://intranet.example/feed", rss([]))
    web.host("intranet.example", PRIVATE)
    r = add(client, "https://site.example/")
    assert r.status_code == 400 and "private" in r.json()["detail"]
    assert "http://intranet.example/feed" not in web.urls()


def test_ssrf_refused_for_a_redirect_target(client, web):
    web.page("https://blog.example/feed", status=302, headers={"Location": "http://169.254.169.254/latest"})
    r = add(client, "https://blog.example/feed")
    assert r.status_code == 400 and "private" in r.json()["detail"]
    assert web.urls() == ["https://blog.example/feed"]


def test_ssrf_refused_for_an_item_link_on_preview_and_add(client, web):
    one_feed(web, client, [{"title": "Inside", "link": "https://lan.example/recipe", "date": recent()}])
    web.page("https://lan.example/recipe", recipe_page("Inside"), content_type="text/html")
    web.host("lan.example", PRIVATE)
    item = items(client)["items"][0]
    for action in ("preview", "add"):
        r = client.post(f"/api/feed-items/{item['id']}/{action}", headers=H)
        assert r.status_code == 422 and "private" in r.json()["detail"], action
    assert "https://lan.example/recipe" not in web.urls()
    assert items(client)["items"][0]["state"] == "seen"          # the preview marked it; Add changed nothing


def test_feedparser_gets_bytes_only(client, web, monkeypatch, tmp_path):
    """Never a URL (it would fetch on its own) and never bare bytes (it tries
    them as a file name first): a BytesIO."""
    import feedparser
    from app import feeds
    seen = []
    real = feedparser.parse
    monkeypatch.setattr(feedparser, "parse", lambda src, **kw: seen.append(type(src)) or real(src, **kw))
    monkeypatch.setattr(feedparser.api.http, "get", lambda *a, **k: pytest.fail("feedparser fetched something"))
    one_feed(web, client, [{"title": "Bytes", "link": "https://blog.example/b", "date": recent()}])
    assert seen and all(t is io.BytesIO for t in seen)
    # A body that is a path on this server is not read from the disk.
    local = tmp_path / "local-feed.xml"
    local.write_text(rss([{"title": "From the disk", "link": "https://blog.example/disk", "date": recent()}]))
    with pytest.raises(feeds.FeedError):
        feeds.parse_feed(str(local).encode(), "https://blog.example/x")


# ---------------------------------------------------------------------------
# Parsing: DTDs and entities refused
# ---------------------------------------------------------------------------
NETSCAPE = ('<?xml version="1.0"?><!DOCTYPE rss PUBLIC "-//Netscape Communications//DTD RSS 0.91//EN" '
            '"http://my.netscape.com/publish/formats/rss-0.91.dtd"><rss version="0.91"><channel><title>Old</title>'
            '<item><title>x</title><link>https://old.example/x</link></item></channel></rss>')
BODY = ('<rss version="2.0"><channel><title>T</title><item><title>&x;</title>'
        '<link>https://blog.example/e</link></item></channel></rss>')


@pytest.mark.parametrize("doc", [
    # A strict parse forbids these.
    '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "boom">]>' + BODY,
    '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]>' + BODY,
    NETSCAPE,
    # Malformed before the declaration: a broken comment, a broken
    # processing instruction (a second XML declaration).
    '<?xml version="1.0"?><!-- broken -- comment --><!DOCTYPE rss [<!ENTITY x "boom">]>' + BODY,
    '<?xml version="1.0"?><?xml again?><!DOCTYPE rss [<!ENTITY x "boom">]>' + BODY,
    # An external entity, then malformed content.
    '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]>' + BODY + "<unclosed>",
    # Lower case, and an ENTITY on its own after malformed content.
    '<?xml version="1.0"?><!-- -- --><!doctype rss>' + BODY,
    '<rss><channel><title>&bad<title></channel><!EnTiTy x "y"></rss>',
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-16-be"])
def test_dtd_and_entity_declarations_refused(doc, encoding):
    from app import feeds
    data = doc.encode(encoding)
    if encoding != "utf-8":
        data = ("﻿" + doc.replace('<?xml version="1.0"?>', '<?xml version="1.0" encoding="UTF-16"?>')).encode(encoding)
    with pytest.raises(feeds.FeedError) as e:
        feeds.parse_feed(data, "https://blog.example/feed")
    assert str(e.value) == "This feed can't be read."


def test_utf32_declarations_refused_too():
    from app import feeds
    doc = '<?xml version="1.0"?><!-- -- --><!DOCTYPE rss [<!ENTITY x "boom">]>' + BODY
    for enc in ("utf-32-le", "utf-32-be"):
        with pytest.raises(feeds.FeedError):
            feeds.parse_feed(doc.encode(enc), "https://blog.example/feed")


@pytest.mark.parametrize("broken", ["", "<unclosed>"])
def test_xinclude_is_ordinary_content(broken, monkeypatch):
    from app import feeds
    import builtins
    real_open = builtins.open

    def guarded(path, *a, **k):
        assert "passwd" not in str(path), "XInclude was followed"
        return real_open(path, *a, **k)
    monkeypatch.setattr(builtins, "open", guarded)
    doc = ('<?xml version="1.0"?><rss version="2.0" xmlns:xi="http://www.w3.org/2001/XInclude"><channel>'
           '<title>X</title><item><title>Has an include</title><link>https://blog.example/xi</link>'
           '<description>before <xi:include href="file:///etc/passwd" parse="text"/> after</description>'
           f'<xi:include href="file:///etc/passwd"/></item>{broken}</channel></rss>')
    parsed = feeds.parse_feed(doc.encode(), "https://blog.example/feed")
    got = feeds.candidates(parsed, "https://blog.example/feed", now_utc())
    assert [i.title for i in got.items] == ["Has an include"]
    assert "root:" not in got.items[0].summary


def test_netscape_rss_091_refused_through_the_api(client, web):
    web.page("https://old.example/rss", NETSCAPE)
    r = add(client, "https://old.example/rss")
    assert r.status_code == 400 and r.json()["detail"] == "This feed can't be read."


def test_a_malformed_feed_with_items_is_accepted(client, web):
    doc = rss([{"title": "Fish & chips", "link": "https://blog.example/fish", "date": recent()}]).replace("&amp;", "&")
    web.page("https://blog.example/feed", doc)
    r = add(client, "https://blog.example/feed")
    assert r.status_code == 200, r.text
    assert [i["title"] for i in items(client)["items"]] == ["Fish & chips"]


def test_empty_and_old_feeds_are_reported(client, web):
    web.page("https://empty.example/feed", rss([{"title": "No link at all"}]))
    web.page("https://old.example/feed", rss([{"title": "Ancient", "link": "https://old.example/a",
                                                "date": now_utc() - timedelta(days=45)}]))
    assert add(client, "https://empty.example/feed").json()["status"] == "empty"
    assert add(client, "https://old.example/feed").json()["status"] == "nothing_recent"
    result = refresh(client)
    assert sorted(f["status"] for f in result["feeds"]) == ["empty", "nothing_recent"]
    assert items(client)["items"] == []


def test_a_51st_feed_is_refused(client, web):
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        for n in range(50):
            db.add(models.Feed(url=f"https://f{n}.example/feed", name=f"F{n}", created_at=now_utc()))
        db.commit()
    web.page("https://one-more.example/feed", rss([]))
    r = add(client, "https://one-more.example/feed")
    assert r.status_code == 400
    assert r.json()["detail"] == "You have 50 feeds, the most there can be. Remove one to add another."
    assert web.requests == []          # refused before fetching


def test_an_oversized_feed_is_refused_before_parsing(client, web, monkeypatch):
    from app import feeds
    monkeypatch.setattr(feeds, "screen_xml", lambda data: pytest.fail("parsed an oversized feed"))
    web.page("https://big.example/feed", b"<rss>" + b" " * (10 * 1024 * 1024 + 1) + b"</rss>")
    r = add(client, "https://big.example/feed")
    assert r.status_code == 400 and "larger than 10 MB" in r.json()["detail"]


def test_http_feed_accepted_http_thumbnail_dropped(client, web):
    one_feed(web, client, [{"title": "Plain", "link": "http://plain.example/p", "date": recent(),
                            "more": '<media:thumbnail url="http://plain.example/t.jpg"/>'}],
             url="http://plain.example/feed")
    item = items(client)["items"][0]
    assert item["link"] == "http://plain.example/p" and item["thumbnail_url"] is None


# ---------------------------------------------------------------------------
# Items: identity and uniqueness
# ---------------------------------------------------------------------------
def test_rss_and_atom(client, web):
    one_feed(web, client, [{"title": "From RSS", "link": "https://blog.example/r", "guid": "r-1", "date": recent()}])
    when = (now_utc() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    web.page("https://atom.example/feed", atom([{"id": "urn:a", "title": "From Atom", "link": "https://atom.example/a",
                                                 "updated": when, "summary": "An atom summary"}]),
             content_type="application/atom+xml")
    feed = add(client, "https://atom.example/feed").json()
    assert feed["name"] == "Atom Kitchen"
    got = by_title(items(client))
    assert set(got) == {"From RSS", "From Atom"}
    assert got["From Atom"]["summary"] == "An atom summary" and got["From Atom"]["feed_name"] == "Atom Kitchen"


def _rows():
    from app.database import engine
    from sqlalchemy import text
    with engine.connect() as c:
        return [tuple(r) for r in c.execute(text("SELECT identifier, link FROM feed_items ORDER BY id"))]


def test_guid_link_fallback_and_dropped_items(client, web):
    one_feed(web, client, [
        {"title": "Guid", "link": "https://blog.example/g", "guid": "tag:g", "date": recent()},
        {"title": "Link only", "link": "https://blog.example/l", "date": recent()},
        {"title": "Neither", "date": recent()},
        {"title": "Guid, no link", "guid": "tag:nolink", "date": recent()},
        {"title": "Script link", "link": "javascript:alert(1)", "guid": "tag:js", "date": recent()},
    ])
    assert sorted(_rows()) == [("https://blog.example/l", "https://blog.example/l"), ("tag:g", "https://blog.example/g")]


def test_duplicates_in_one_feed_and_across_refreshes(client, web):
    url = "https://blog.example/feed"
    same = {"title": "Twice", "link": "https://blog.example/t", "guid": "tag:t", "date": recent()}
    one_feed(web, client, [same, same])
    assert len(_rows()) == 1
    # The feed drops its guids: the same item by link alone stays one row.
    web.page(url, rss([{**same, "guid": None}]))
    refresh(client)
    assert _rows() == [("tag:t", "https://blog.example/t")]


def test_first_representation_wins(client, web):
    """Stored as guid A + link L; then B + L (ignored on the link), then
    A + L2 (ignored on the identifier): the row keeps A + L."""
    url = "https://blog.example/feed"
    one_feed(web, client, [{"title": "A", "link": "https://blog.example/L", "guid": "A", "date": recent()}])
    for guid, link in (("B", "https://blog.example/L"), ("A", "https://blog.example/L2")):
        web.page(url, rss([{"title": "A", "link": link, "guid": guid, "date": recent()}]))
        refresh(client)
    assert _rows() == [("A", "https://blog.example/L")]


def test_guids_are_compared_as_given(client, web):
    one_feed(web, client, [
        {"title": "One", "link": "https://blog.example/1", "guid": "https://blog.example/post", "date": recent()},
        {"title": "Two", "link": "https://blog.example/2", "guid": "https://blog.example/post/", "date": recent()},
    ])
    assert len(_rows()) == 2


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["application/rss+xml", "application/atom+xml"])
def test_discovery_finds_the_feed(client, web, kind):
    web.page("https://site.example/blog/", f'<!doctype html><html><head><link rel="stylesheet" href="/s.css">'
             f'<link rel="alternate" type="{kind}" title="Posts" href="/feed.xml"></head><body></body></html>',
             content_type="text/html; charset=utf-8")
    web.page("https://site.example/feed.xml", rss([{"title": "Found", "link": "https://site.example/f", "date": recent()}]))
    r = add(client, "https://site.example/blog/")
    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://site.example/feed.xml"
    # Compared after discovery: the feed's own address is the same feed.
    assert add(client, "https://site.example/feed.xml").json()["detail"] == "Already in your feeds."
    assert add(client, "https://site.example/blog/").json()["detail"] == "Already in your feeds."


def test_discovery_without_a_feed(client, web):
    web.page("https://nofeed.example/", "<html><head><title>Hi</title></head></html>", content_type="text/html")
    r = add(client, "https://nofeed.example/")
    assert r.status_code == 400 and r.json()["detail"] == "No RSS or Atom feed found at this address."
    web.page("https://json.example/api", b'{"not": "a feed"}', content_type="application/json")
    assert add(client, "https://json.example/api").json()["detail"] == "No RSS or Atom feed found at this address."


def test_a_name_and_renaming(client, web):
    web.page("https://blog.example/feed", rss([]))
    feed = add(client, "https://blog.example/feed", name="  My blog ").json()
    assert feed["name"] == "My blog"
    r = client.patch(f"/api/feeds/{feed['id']}", headers=H, json={"name": "Renamed"})
    assert r.json()["name"] == "Renamed" and r.json()["url"] == "https://blog.example/feed"
    assert client.patch(f"/api/feeds/{feed['id']}", headers=H, json={"name": "\x01"}).status_code == 400


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------
def test_summary_markup_removed_entities_decoded_and_cut_safely():
    from app import feeds
    assert feeds.clean_text("<p>Hello &amp; <b>welcome</b>&nbsp;to&#x20;<i>it</i></p><script>x()</script>", 100) == \
        "Hello & welcome to it"
    # Escaped twice: still plain text.
    assert feeds.clean_text("&lt;b&gt;Bold&lt;/b&gt; &amp;amp; more", 100) == "Bold & more"
    assert feeds.clean_text("&lt;script&gt;alert(1)&lt;/script&gt;ok", 100) == "ok"
    # Escaped more often than that: whatever is left can't read as a tag.
    for deep in ("&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;",
                 "&amp;amp;lt;img src=x onerror=alert(1)&amp;amp;gt; tail"):
        out = feeds.clean_text(deep, 100)
        assert not re.search(r"<[A-Za-z!/?]", out), out
    # Cut: the end can't be half a tag or half an entity.
    long = "<p>" + "word " * 100 + "</p>&lt;b&gt;"
    cut = feeds.clean_text(long, 50)
    assert len(cut) == 50 and cut.endswith("…") and "<" not in cut and "&" not in cut
    assert feeds.clean_text("3 < 5 and 7 > 2", 100) == "3 < 5 and 7 > 2"


# ---------------------------------------------------------------------------
# Dates and retention
# ---------------------------------------------------------------------------
def test_unusable_dates_use_first_seen(client, web):
    future = now_utc() + timedelta(days=3)
    one_feed(web, client, [
        {"title": "Dated", "link": "https://blog.example/d", "date": recent(5)},
        {"title": "Missing", "link": "https://blog.example/m"},
        {"title": "Garbled", "link": "https://blog.example/g", "date": "not a date"},
        {"title": "Future", "link": "https://blog.example/f", "date": future},
    ])
    got = items(client)["items"]
    dates = {i["title"]: datetime.fromisoformat(i["date"]).replace(tzinfo=None) for i in got}
    for t in ("Missing", "Garbled", "Future"):
        assert abs(dates[t] - now_utc()) < timedelta(minutes=5), t      # first seen, never the feed's date
    assert abs(dates["Dated"] - recent(5)) < timedelta(minutes=1)
    assert got[-1]["title"] == "Dated"                                  # the order follows
    # And purge: first seen is what ages out.
    from app import feeds
    from app.database import SessionLocal
    with SessionLocal() as db:
        feeds.purge(db, now_utc() + timedelta(days=30) - timedelta(hours=2))
        db.commit()
    assert {i["title"] for i in items(client)["items"]} == {"Missing", "Garbled", "Future"}


def test_the_exact_30_day_boundary():
    """An item published 2026-11-01 00:00 is purged by the first refresh
    after 2026-12-01 00:00, not by one at that instant."""
    from app import feeds, models
    from app.database import SessionLocal
    published = datetime(2026, 11, 1)
    with SessionLocal() as db:
        f = models.Feed(url="https://boundary.example/feed", name="B", created_at=published)
        db.add(f)
        db.flush()
        item = feeds.Item("b-1", "https://boundary.example/1", "Boundary", "", None, published)
        assert feeds.store_items(db, f.id, [item], published).new == 1
        db.commit()
        feeds.purge(db, datetime(2026, 12, 1))
        db.commit()
        assert db.query(models.FeedItem).count() == 1
        feeds.purge(db, datetime(2026, 12, 1, 0, 0, 0, 1))
        db.commit()
        assert db.query(models.FeedItem).count() == 0
    # Not inserted at all once older than that.
    parsed = {"entries": [{"link": "https://boundary.example/1", "title": "B",
                           "published_parsed": published.timetuple()}]}
    assert feeds.candidates(parsed, "https://boundary.example/feed", datetime(2026, 12, 1)).items
    assert not feeds.candidates(parsed, "https://boundary.example/feed", datetime(2026, 12, 1, 0, 0, 1)).items


def test_fifty_cap_with_ties_and_its_note(client, web):
    url = "https://many.example/feed"
    # 60 undated items: one date (first seen) for all, the feed's order decides.
    web.page(url, rss([{"title": f"Item {n:02d}", "link": f"https://many.example/{n}"} for n in range(60)]))
    feed = add(client, url).json()
    assert feed["trimmed"] is True
    body = items(client)
    assert body["total"] == 50
    assert [i["title"] for i in body["items"][:3]] == ["Item 00", "Item 01", "Item 02"]
    assert body["items"][-1]["title"] == "Item 49"
    # Refreshed again: the tail doesn't come back, nothing is new.
    result = refresh(client)
    assert result["feeds"][0]["new"] == 0 and result["feeds"][0]["trimmed"] is True
    assert items(client)["total"] == 50
    # Dated items past the cap: the 50 newest by date stay.
    from app import feeds
    from app.database import SessionLocal
    from app import models
    with SessionLocal() as db:
        fid = db.query(models.Feed.id).scalar()
        older = [feeds.Item(f"old-{n}", f"https://many.example/old/{n}", f"Old {n}", "", None,
                            now_utc() - timedelta(days=2, minutes=n)) for n in range(5)]
        feeds.store_items(db, fid, older, now_utc())
        db.commit()
        assert feeds.purge(db, now_utc()) == {fid}
        db.commit()
    assert not [i for i in items(client)["items"] if i["title"].startswith("Old")]
    # A refresh that learns nothing of the feed's length (304, failed)
    # keeps its note as it was (Mistral review of 0256).
    web.pages[url] = lambda h: (304, {}, b"")
    assert refresh(client)["feeds"][0]["trimmed"] is True
    web.page(url, status=500)
    result = refresh(client)["feeds"][0]
    assert result["status"] == "failed" and result["trimmed"] is True


def test_effective_date_never_moves(client, web):
    url = "https://blog.example/feed"
    one_feed(web, client, [{"title": "Fixed", "link": "https://blog.example/x", "guid": "x", "date": recent(10)}])
    before = items(client)["items"][0]["date"]
    web.page(url, rss([{"title": "Fixed", "link": "https://blog.example/x", "guid": "x", "date": recent(1)}]))
    refresh(client)
    assert items(client)["items"][0]["date"] == before


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------
def test_conditional_get(client, web):
    url = "https://blog.example/feed"
    state = {"body": rss([{"title": "First", "link": "https://blog.example/1", "date": recent()}]), "etag": '"v1"'}

    def serve(headers):
        if headers.get("If-None-Match") == state["etag"]:
            return 304, {}, b""
        hdrs = {"Content-Type": "application/rss+xml"}
        if state["etag"]:
            hdrs.update({"ETag": state["etag"], "Last-Modified": "Mon, 30 Nov 2026 10:00:00 GMT"})
        return 200, hdrs, state["body"].encode()
    web.dns["blog.example"] = PUBLIC
    web.pages[url] = serve
    assert add(client, url).status_code == 200
    assert refresh(client)["feeds"][0]["status"] == "not_changed"
    sent = web.requests[-1][1]
    assert sent["If-None-Match"] == '"v1"' and sent["If-Modified-Since"] == "Mon, 30 Nov 2026 10:00:00 GMT"
    # Changed: a 200 with new items and validators.
    state.update(body=rss([{"title": "Second", "link": "https://blog.example/2", "date": recent()}]), etag='"v2"')
    web.requests.clear()
    result = refresh(client)["feeds"][0]
    assert result["status"] == "refreshed" and result["new"] == 1
    assert web.requests[-1][1]["If-None-Match"] == '"v1"'
    # No validators any more: none sent next time.
    state.update(etag=None)
    refresh(client)
    web.requests.clear()
    refresh(client)
    assert "If-None-Match" not in web.requests[-1][1] and "If-Modified-Since" not in web.requests[-1][1]
    assert {i["title"] for i in items(client)["items"]} == {"First", "Second"}


def test_one_failing_feed_doesnt_stop_the_others(client, web):
    for n in range(3):
        one_feed(web, client, [{"title": f"Post {n}", "link": f"https://b{n}.example/p", "date": recent()}],
                 url=f"https://b{n}.example/feed")
    web.page("https://b1.example/feed", status=500)
    web.page("https://b0.example/feed", rss([{"title": "Post 0b", "link": "https://b0.example/q", "date": recent()}]))
    result = refresh(client)["feeds"]
    assert sorted(f["status"] for f in result) == ["failed", "refreshed", "refreshed"]
    failed = [f for f in result if f["status"] == "failed"][0]
    assert "HTTP 500" in failed["error"]
    assert "Post 0b" in by_title(items(client))


def test_the_deadline_leaves_the_rest_not_reached(client, web, monkeypatch):
    from app import feeds
    for n in range(3):
        one_feed(web, client, [{"title": f"P{n}", "link": f"https://s{n}.example/p", "date": recent()}],
                 url=f"https://s{n}.example/feed")
    # One at a time: the first finishes in time, the second is cut off at the
    # deadline, the third never starts. Neither is "failed".
    for n in (0, 1):
        body = rss([{"title": f"Slow {n}", "link": f"https://s{n}.example/slow", "date": recent()}]).encode()
        web.pages[f"https://s{n}.example/feed"] = lambda headers, body=body: (
            time.sleep(0.6), (200, {"Content-Type": "application/rss+xml"}, body))[1]
    monkeypatch.setattr(feeds, "MAX_FEED_REFRESH_SECONDS", 1)
    monkeypatch.setattr(feeds, "MAX_PARALLEL_FETCHES", 1)
    web.requests.clear()
    result = [f["status"] for f in refresh(client)["feeds"]]
    assert result == ["refreshed", "not_reached", "not_reached"]
    assert web.urls() == ["https://s0.example/feed", "https://s1.example/feed"]
    listed = [f["status"] for f in client.get("/api/feeds").json()["feeds"]]
    assert sorted(listed) == ["not_reached", "not_reached", "refreshed"]


def test_a_second_refresh_while_one_runs(client, web, data_dir):
    from fastapi.testclient import TestClient
    from app.main import app
    one_feed(web, client, [{"title": "P", "link": "https://slow.example/p", "date": recent()}],
             url="https://slow.example/feed")
    started, release = threading.Event(), threading.Event()
    body = rss([{"title": "P", "link": "https://slow.example/p", "date": recent()}]).encode()

    def slow(headers):
        started.set()
        release.wait(10)
        return 200, {"Content-Type": "application/rss+xml"}, body
    web.pages["https://slow.example/feed"] = slow
    web.requests.clear()
    first = {}
    t = threading.Thread(target=lambda: first.update(r=client.post("/api/feeds/refresh", headers=H).json()))
    t.start()
    assert started.wait(10)
    # Another tab or device: its own client, its own cookies.
    with TestClient(app, headers=H) as other:
        second = other.post("/api/feeds/refresh").json()
        third = client.post("/api/feeds/refresh", headers=H).json()
    assert second["status"] == third["status"] == "already_refreshing"
    assert second["message"] == "Your feeds are already being refreshed."
    assert len(web.requests) == 1              # nothing fetched by the others
    release.set()
    t.join(10)
    assert first["r"]["status"] == "done"


def test_a_feed_removed_during_a_refresh_stores_nothing(client, web):
    feed = one_feed(web, client, [{"title": "P", "link": "https://gone.example/p", "date": recent()}],
                    url="https://gone.example/feed")
    client.post(f"/api/feed-items/{items(client)['items'][0]['id']}/dismiss", headers=H)
    started, release = threading.Event(), threading.Event()
    body = rss([{"title": "New one", "link": "https://gone.example/new", "date": recent()}]).encode()

    def slow(headers):
        started.set()
        release.wait(10)
        return 200, {"Content-Type": "application/rss+xml"}, body
    web.pages["https://gone.example/feed"] = slow
    out = {}
    t = threading.Thread(target=lambda: out.update(r=client.post("/api/feeds/refresh", headers=H).json()))
    t.start()
    assert started.wait(10)
    assert client.delete(f"/api/feeds/{feed['id']}", headers=H).status_code == 200
    release.set()
    t.join(10)
    assert out["r"]["feeds"] == []
    assert _rows() == []



def test_a_feed_added_while_a_removed_one_refreshes_keeps_only_its_own(client, web):
    """review-0329 #2: feeds' ids are reused, and a refresh stores each
    result by id. Removed during a refresh, a feed's id went to the next
    feed added, which then got the removed feed's posts, validators and
    address (so adding the removed feed again said it was already there).
    A result is stored only if the feed still has the address fetched."""
    feed = one_feed(web, client, [{"title": "Old post", "link": "https://slow.example/old", "date": recent()}],
                    url="https://slow.example/feed")
    started, release = threading.Event(), threading.Event()
    body = rss([{"title": "Late post", "link": "https://slow.example/late", "date": recent()}]).encode()

    def slow(headers):
        started.set()
        release.wait(10)
        return 200, {"Content-Type": "application/rss+xml", "ETag": '"slow-etag"'}, body
    web.pages["https://slow.example/feed"] = slow
    out = {}
    t = threading.Thread(target=lambda: out.update(r=client.post("/api/feeds/refresh", headers=H).json()))
    t.start()
    assert started.wait(10)
    assert client.delete(f"/api/feeds/{feed['id']}", headers=H).status_code == 200
    web.page("https://fresh.example/feed", rss([{"title": "Fresh post", "link": "https://fresh.example/p",
                                                  "date": recent()}]))
    fresh = add(client, "https://fresh.example/feed").json()
    assert fresh["id"] == feed["id"]                         # the id reused: the case at hand
    release.set()
    t.join(10)
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        row = db.get(models.Feed, fresh["id"])
        assert (row.url, row.final_url, row.etag) == ("https://fresh.example/feed", "https://fresh.example/feed",
                                                      None)
        titles = {i.title for i in db.query(models.FeedItem).filter(models.FeedItem.feed_id == row.id)}
    assert titles == {"Fresh post"}
    web.page("https://slow.example/feed", rss([]))
    assert add(client, "https://slow.example/feed").status_code == 200       # not "already in your feeds"
    for f in client.get("/api/feeds").json()["feeds"]:
        client.delete(f"/api/feeds/{f['id']}", headers=H)

# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------
def _three(web, client):
    one_feed(web, client, [{"title": t, "link": f"https://blog.example/{t.lower()}", "date": recent(h)}
                           for h, t in enumerate(["Alpha", "Beta", "Gamma"], 1)])
    return by_title(items(client))


def test_transitions(client, web):
    got = _three(web, client)
    assert {i["state"] for i in got.values()} == {"new"}
    a, b, g = got["Alpha"]["id"], got["Beta"]["id"], got["Gamma"]["id"]
    assert client.post(f"/api/feed-items/{a}/dismiss", headers=H).json()["state"] == "dismissed"
    body = items(client)
    assert {i["title"] for i in body["items"]} == {"Beta", "Gamma"} and body["dismissed"] == 1
    assert [i["title"] for i in items(client, "dismissed")["items"]] == ["Alpha"]
    assert client.post(f"/api/feed-items/{a}/restore", headers=H).json()["state"] == "seen"
    assert client.post(f"/api/feed-items/{a}/restore", headers=H).json()["state"] == "seen"      # already: fine
    assert client.post(f"/api/feed-items/{g}/restore", headers=H).status_code == 409
    assert by_title(items(client))["Alpha"]["state"] == "seen"
    assert client.post("/api/feed-items/999999999/dismiss", headers=H).status_code == 404
    # Mark all seen: new items only, up to the newest stored when the list was read.
    client.post(f"/api/feed-items/{b}/dismiss", headers=H)
    assert items(client)["max_id"] == max(a, b, g)
    r = client.post("/api/feed-items/mark-seen", headers=H, json={"up_to_id": items(client)["max_id"]})
    assert r.json() == {"count": 1}                       # Gamma only: Alpha was seen, Beta dismissed
    assert items(client, "dismissed")["items"][0]["state"] == "dismissed"
    assert by_title(items(client))["Gamma"]["state"] == "seen"


def test_mark_all_seen_leaves_newer_and_added_items(client, web):
    got = _three(web, client)
    web.page("https://blog.example/alpha", recipe_page("Alpha cake"), content_type="text/html")
    assert client.post(f"/api/feed-items/{got['Alpha']['id']}/add", headers=H).json()["result"] == "added"
    up_to = got["Beta"]["id"]            # Gamma came in "after" what the page showed
    client.post("/api/feed-items/mark-seen", headers=H, json={"up_to_id": up_to})
    now = by_title(items(client))
    assert now["Alpha"]["state"] == "added" and now["Beta"]["state"] == "seen"
    assert now["Gamma"]["state"] == ("new" if got["Gamma"]["id"] > up_to else "seen")
    # An added item can be dismissed (owner, 2026-12-04): it keeps its
    # recipe, in Dismissed and when restored (to "added").
    rid = now["Alpha"]["recipe"]["id"]
    try:
        alpha = got["Alpha"]["id"]
        assert client.post(f"/api/feed-items/{alpha}/dismiss", headers=H).json()["state"] == "dismissed"
        dismissed = by_title(items(client, "dismissed"))["Alpha"]
        assert dismissed["recipe"]["id"] == rid and dismissed["in_library"] is None
        assert client.post(f"/api/feed-items/{alpha}/add", headers=H).json()["result"] == "already_added"
        assert client.post(f"/api/feed-items/{alpha}/restore", headers=H).json()["state"] == "added"
        assert by_title(items(client))["Alpha"]["recipe"]["id"] == rid
        # Dismissed again, its recipe deleted for good: it stays dismissed.
        client.post(f"/api/feed-items/{alpha}/dismiss", headers=H)
    finally:
        _forget(client, rid)
    gone = by_title(items(client, "dismissed"))["Alpha"]
    assert gone["state"] == "dismissed" and gone["recipe"] is None


def _forget(client, recipe_id):
    client.delete(f"/api/recipes/{recipe_id}", headers=H)
    client.delete(f"/api/recently-deleted/{recipe_id}", headers=H)


def test_dismissed_items_are_purged_at_30_days(client, web):
    got = _three(web, client)
    client.post(f"/api/feed-items/{got['Alpha']['id']}/dismiss", headers=H)
    from app import feeds
    from app.database import SessionLocal
    with SessionLocal() as db:
        feeds.purge(db, now_utc() + timedelta(days=30, hours=2))
        db.commit()
    assert items(client, "dismissed")["items"] == [] and items(client)["items"] == []


def test_added_item_follows_its_recipe(client, web):
    got = _three(web, client)
    web.page("https://blog.example/beta", recipe_page("Beta bread"), content_type="text/html")
    added = client.post(f"/api/feed-items/{got['Beta']['id']}/add", headers=H).json()
    rid = added["recipe"]["id"]
    item = by_title(items(client))["Beta"]
    assert item["state"] == "added" and item["recipe"] == {"id": rid, "title": "Beta bread", "deleted": False}
    client.delete(f"/api/recipes/{rid}", headers=H)                        # to Recently deleted
    assert by_title(items(client))["Beta"]["recipe"]["deleted"] is True
    client.post(f"/api/recently-deleted/{rid}/restore", headers=H)
    assert by_title(items(client))["Beta"]["recipe"]["deleted"] is False
    client.delete(f"/api/recipes/{rid}", headers=H)
    client.delete(f"/api/recently-deleted/{rid}", headers=H)               # for good
    item = by_title(items(client))["Beta"]
    assert item["state"] == "seen" and item["recipe"] is None


def test_added_item_seen_again_after_the_sweep_purges_its_recipe(client, web):
    from app.database import engine
    from app.routes.recipes import purge_recently_deleted
    from sqlalchemy import text
    got = _three(web, client)
    web.page("https://blog.example/gamma", recipe_page("Gamma pie"), content_type="text/html")
    rid = client.post(f"/api/feed-items/{got['Gamma']['id']}/add", headers=H).json()["recipe"]["id"]
    client.delete(f"/api/recipes/{rid}", headers=H)
    with engine.begin() as c:
        c.execute(text("UPDATE recipes SET deleted_at = :d WHERE id = :i"),
                  {"d": now_utc() - timedelta(days=40), "i": rid})
    assert purge_recently_deleted() >= 1
    assert by_title(items(client))["Gamma"]["state"] == "seen"


def test_in_library_includes_recently_deleted(client, web):
    old = client.post("/api/recipes", headers=H, json={
        "title": "Binned tart", "source_type": "url", "source_url": "https://blog.example/binned",
        "ingredients": [{"raw_line": "1 egg"}], "steps": ["Bake."], "tags": []}).json()
    live = client.post("/api/recipes", headers=H, json={
        "title": "Kept soup", "source_type": "manual", "ingredients": [{"raw_line": "1 leek"}],
        "steps": ["Simmer."], "tags": []}).json()
    client.delete(f"/api/recipes/{old['id']}", headers=H)
    try:
        one_feed(web, client, [{"title": "Binned tart again", "link": "https://blog.example/binned", "date": recent()},
                               {"title": "Kept Soup!", "link": "https://blog.example/soup", "date": recent()}])
        got = by_title(items(client))
        assert got["Binned tart again"]["in_library"] == {"id": old["id"], "title": "Binned tart", "deleted": True}
        # A title alone is a note, not "In library" (review-0258 #1).
        assert got["Kept Soup!"]["in_library"] is None
        assert got["Kept Soup!"]["same_title"] == {"id": live["id"], "title": "Kept soup", "deleted": False}
        assert got["Binned tart again"]["same_title"] is None
        web.page("https://blog.example/binned", recipe_page("Binned tart"), content_type="text/html")
        r = client.post(f"/api/feed-items/{got['Binned tart again']['id']}/add", headers=H).json()
        assert r["result"] == "in_library" and r["recipe"]["deleted"] is True
        assert r["message"] == "Already in your library, in Recently deleted."
        assert "https://blog.example/binned" not in web.urls()            # nothing fetched, nothing saved
        assert by_title(items(client))["Binned tart again"]["state"] == "new"
    finally:
        _forget(client, old["id"])
        _forget(client, live["id"])


def test_a_title_alone_doesnt_stop_add(client, web):
    """Another blog's recipe with a library recipe's title: Add saves it,
    with a note (review-0258 #1); only a link match is "In library"."""
    live = client.post("/api/recipes", headers=H, json={
        "title": "Banana bread", "source_type": "url", "source_url": "https://other.example/banana",
        "ingredients": [{"raw_line": "3 bananas"}], "steps": ["Bake."], "tags": []}).json()
    try:
        one_feed(web, client, [{"title": "Banana Bread", "link": "https://blog.example/banana", "date": recent()}])
        got = by_title(items(client))["Banana Bread"]
        assert got["in_library"] is None and got["same_title"]["id"] == live["id"]
        web.page("https://blog.example/banana", recipe_page("Banana Bread"), content_type="text/html")
        preview = client.post(f"/api/feed-items/{got['id']}/preview", headers=H).json()
        assert preview["in_library"] is None and preview["same_title"]["id"] == live["id"]
        r = client.post(f"/api/feed-items/{got['id']}/add", headers=H).json()
        assert r["result"] == "added" and r["recipe"]["id"] != live["id"]
        assert r["message"] == ("Added to your recipes, from the feed Test Kitchen. "
                                "A recipe with this title was already in your library.")
        from app.i18n import translate
        assert translate(r["message"], "fr") == ("Ajoutée à vos recettes, du fil Test Kitchen. "
                                                 "Une recette de ce titre était déjà dans votre bibliothèque.")
        _forget(client, r["recipe"]["id"])
    finally:
        _forget(client, live["id"])


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------
def test_preview_shows_the_recipe_marks_seen_and_is_cached(client, web):
    got = _three(web, client)
    web.page("https://blog.example/alpha", recipe_page("Alpha cake"), content_type="text/html")
    r = client.post(f"/api/feed-items/{got['Alpha']['id']}/preview", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["title"] == "Alpha cake" and body["ingredients"] == ["2 cups flour", "1 egg"]
    assert body["steps"] == ["Mix.", "Bake 20 minutes."] and body["in_library"] is None and body["state"] == "seen"
    assert by_title(items(client))["Alpha"]["state"] == "seen"
    client.post(f"/api/feed-items/{got['Alpha']['id']}/preview", headers=H)
    assert web.urls().count("https://blog.example/alpha") == 1          # the cached draft
    # Add uses it: not fetched again.
    rid = client.post(f"/api/feed-items/{got['Alpha']['id']}/add", headers=H).json()["recipe"]["id"]
    assert web.urls().count("https://blog.example/alpha") == 1
    _forget(client, rid)


def test_add_without_a_preview_doesnt_keep_the_draft(client, web):
    """DeepSeek review of 0316-0323: read_post(cache=False). Add saves the
    recipe at once, so the page it read isn't kept for a preview."""
    from app import feeds
    got = _three(web, client)
    web.page("https://blog.example/beta", recipe_page("Beta bread"), content_type="text/html")
    r = client.post(f"/api/feed-items/{got['Beta']['id']}/add", headers=H).json()
    assert r["result"] == "added"
    assert feeds.preview_cache.get(got["Beta"]["id"], "https://blog.example/beta") is None
    _forget(client, r["recipe"]["id"])


def test_a_cached_draft_cant_be_saved_under_another_item(client, web):
    got = _three(web, client)
    web.page("https://blog.example/alpha", recipe_page("Alpha cake"), content_type="text/html")
    web.page("https://blog.example/beta", recipe_page("Beta bread"), content_type="text/html")
    client.post(f"/api/feed-items/{got['Alpha']['id']}/preview", headers=H)
    r = client.post(f"/api/feed-items/{got['Beta']['id']}/add", headers=H).json()
    assert r["recipe"]["title"] == "Beta bread"
    from app import feeds
    # Keyed to the item and its link: another link gets nothing back.
    assert feeds.preview_cache.get(got["Alpha"]["id"], "https://blog.example/other") is None
    _forget(client, r["recipe"]["id"])


def test_add_after_the_draft_expired_fetches_again(client, web, monkeypatch):
    from app import feeds
    got = _three(web, client)
    web.page("https://blog.example/gamma", recipe_page("Gamma pie"), content_type="text/html")
    clock = [1000.0]
    monkeypatch.setattr(feeds.preview_cache, "clock", lambda: clock[0])
    client.post(f"/api/feed-items/{got['Gamma']['id']}/preview", headers=H)
    clock[0] += feeds.PREVIEW_CACHE_SECONDS + 1
    r = client.post(f"/api/feed-items/{got['Gamma']['id']}/add", headers=H).json()
    assert r["result"] == "added"
    assert web.urls().count("https://blog.example/gamma") == 2
    _forget(client, r["recipe"]["id"])


def test_preview_cache_size_and_order():
    from app import feeds
    cache = feeds.PreviewCache(size=3, seconds=60)
    for n in range(4):
        cache.put(n, f"l{n}", f"d{n}")
    assert cache.get(0, "l0") is None and cache.get(1, "l1") == "d1"
    cache.put(9, "l9", "d9")                              # 2 is now the least recently used
    assert cache.get(2, "l2") is None and cache.get(1, "l1") == "d1"


def test_previews_wait_for_a_heavy_job_slot(client, web):
    from app.routes import common
    got = _three(web, client)
    web.page("https://blog.example/alpha", recipe_page("Alpha cake"), content_type="text/html")
    held = [common._heavy_job_semaphore.acquire() for _ in range(common.MAX_CONCURRENT_HEAVY_JOBS)]
    out = {}
    t = threading.Thread(target=lambda: out.update(
        r=client.post(f"/api/feed-items/{got['Alpha']['id']}/preview", headers=H)))
    try:
        t.start()
        time.sleep(0.5)
        assert "r" not in out and "https://blog.example/alpha" not in web.urls()
    finally:
        for _ in held:
            common._heavy_job_semaphore.release()
    t.join(10)
    assert out["r"].status_code == 200


def test_preview_says_in_library(client, web):
    rec = client.post("/api/recipes", headers=H, json={
        "title": "Alpha cake", "source_type": "url", "source_url": "https://blog.example/alpha",
        "ingredients": [{"raw_line": "1 egg"}], "steps": ["Bake."], "tags": []}).json()
    try:
        got = _three(web, client)
        web.page("https://blog.example/alpha", recipe_page("Alpha cake"), content_type="text/html")
        body = client.post(f"/api/feed-items/{got['Alpha']['id']}/preview", headers=H).json()
        assert body["in_library"]["id"] == rec["id"] and body["same_title"] is None
    finally:
        _forget(client, rec["id"])


# ---------------------------------------------------------------------------
# Add
# ---------------------------------------------------------------------------
def _saved(rid):
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        r = db.query(models.Recipe).execution_options(include_deleted=True).filter_by(id=rid).one()
        return {"source_type": r.source_type, "source_url": r.source_url, "needs_review": r.needs_review,
                "title": r.title}


def test_add_saves_to_review_from_the_final_address(client, web):
    one_feed(web, client, [{"title": "Tracked", "link": "https://track.example/r/1", "date": recent()}])
    web.page("https://track.example/r/1", status=301, headers={"Location": "https://real.example/tart"})
    web.page("https://real.example/tart", recipe_page("Real tart"), content_type="text/html")
    item = items(client)["items"][0]
    r = client.post(f"/api/feed-items/{item['id']}/add", headers=H).json()
    assert r["result"] == "added" and r["message"] == "Added to your recipes, from the feed Test Kitchen."
    saved = _saved(r["recipe"]["id"])
    assert saved == {"source_type": "feed", "source_url": "https://real.example/tart", "needs_review": True,
                     "title": "Real tart"}
    assert client.get(f"/api/recipes/{r['recipe']['id']}").json()["source_type"] == "feed"
    # The recipe's page is in the library now: a second Add says so.
    again = client.post(f"/api/feed-items/{item['id']}/add", headers=H).json()
    assert again["result"] == "already_added" and again["recipe"]["id"] == r["recipe"]["id"]
    _forget(client, r["recipe"]["id"])


def test_two_simultaneous_adds_make_one_recipe(client, web):
    one_feed(web, client, [{"title": "Once", "link": "https://once.example/r", "date": recent()}])
    gate = threading.Event()
    page = recipe_page("Once only").encode()

    def slow(headers):
        gate.wait(5)
        return 200, {"Content-Type": "text/html"}, page
    web.dns["once.example"] = PUBLIC
    web.pages["https://once.example/r"] = slow
    item = items(client)["items"][0]
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        client.post(f"/api/feed-items/{item['id']}/add", headers=H).json())) for _ in range(2)]
    for t in threads:
        t.start()
    time.sleep(0.3)
    gate.set()
    for t in threads:
        t.join(15)
    assert sorted(r["result"] for r in results) == ["added", "already_added"]
    assert len({r["recipe"]["id"] for r in results}) == 1
    assert len([x for x in client.get("/api/recipes?q=Once only").json() if x["title"] == "Once only"]) == 1
    assert web.urls().count("https://once.example/r") == 1
    _forget(client, results[0]["recipe"]["id"])


def test_a_failed_add_leaves_the_item_to_retry(client, web, monkeypatch):
    one_feed(web, client, [{"title": "Roundup", "link": "https://blog.example/roundup", "date": recent()},
                           {"title": "Fails to save", "link": "https://blog.example/save", "date": recent()}])
    web.page("https://blog.example/roundup", "<html><body><h1>Ten great pies</h1></body></html>", content_type="text/html")
    got = by_title(items(client))
    r = client.post(f"/api/feed-items/{got['Roundup']['id']}/add", headers=H)
    assert r.status_code == 422 and "Couldn't find a recipe" in r.json()["detail"]
    assert by_title(items(client))["Roundup"]["state"] == "new"
    # A save that fails: nothing saved, the item as it was, and it can be tried again.
    web.page("https://blog.example/save", recipe_page("Saved later"), content_type="text/html")
    from app.routes import feeds as feed_routes

    def broken(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(feed_routes, "save_unreviewed_recipe", broken)
    r = client.post(f"/api/feed-items/{got['Fails to save']['id']}/add", headers=H)
    assert r.status_code == 422 and r.json()["detail"] == "This recipe couldn't be saved. Try again."
    assert by_title(items(client))["Fails to save"]["state"] == "new"
    monkeypatch.undo()
    from app.ingestion import url_ingest
    monkeypatch.setattr(url_ingest, "_resolve", web.resolve)
    monkeypatch.setattr(url_ingest, "http_get", web.get)
    r = client.post(f"/api/feed-items/{got['Fails to save']['id']}/add", headers=H).json()
    assert r["result"] == "added"
    assert by_title(items(client))["Fails to save"]["state"] == "added"
    _forget(client, r["recipe"]["id"])


def test_added_is_set_only_with_the_save(client, web, monkeypatch):
    """A failure inside the save's transaction rolls back the item's state
    with the recipe."""
    one_feed(web, client, [{"title": "Atomic", "link": "https://blog.example/atomic", "date": recent()}])
    web.page("https://blog.example/atomic", recipe_page("Atomic cake"), content_type="text/html")
    from app.routes import common
    real = common._apply_tags

    def fail_after(db, recipe, tags):
        real(db, recipe, tags)
        raise RuntimeError("late failure")
    monkeypatch.setattr(common, "_apply_tags", fail_after)
    item = items(client)["items"][0]
    assert client.post(f"/api/feed-items/{item['id']}/add", headers=H).status_code == 422
    assert items(client)["items"][0]["state"] == "new"
    assert not [x for x in client.get("/api/recipes?q=Atomic").json() if x["title"] == "Atomic cake"]


def test_duplicate_found_at_save_time(client, web):
    """The feed's title doesn't match, the recipe's page does: found after
    fetching, before saving."""
    rec = client.post("/api/recipes", headers=H, json={
        "title": "Grandma's pie", "source_type": "url", "source_url": "https://real.example/pie",
        "ingredients": [{"raw_line": "1 egg"}], "steps": ["Bake."], "tags": []}).json()
    try:
        one_feed(web, client, [{"title": "This week: a pie", "link": "https://track.example/9", "date": recent()}])
        web.page("https://track.example/9", status=302, headers={"Location": "https://real.example/pie?utm_source=rss"})
        web.page("https://real.example/pie?utm_source=rss", recipe_page("Pie, the old way"), content_type="text/html")
        item = items(client)["items"][0]
        assert item["in_library"] is None
        r = client.post(f"/api/feed-items/{item['id']}/add", headers=H).json()
        assert r["result"] == "in_library" and r["recipe"]["id"] == rec["id"]
        assert items(client)["items"][0]["state"] == "new"
    finally:
        _forget(client, rec["id"])


# ---------------------------------------------------------------------------
# Source type
# ---------------------------------------------------------------------------
def test_feed_source_round_trips_through_interchange(client):
    from app import interchange, models
    from app.database import SessionLocal
    rec = client.post("/api/recipes", headers=H, json={
        "title": "Interchange feed", "source_type": "feed", "source_url": "https://blog.example/i",
        "ingredients": [{"raw_line": "1 egg"}], "steps": ["Boil."], "tags": []}).json()
    new_ids = []
    try:
        with SessionLocal() as db:
            ld = interchange.recipe_to_jsonld(db.get(models.Recipe, rec["id"]))
        assert ld[interchange.EXT_KEY]["source_type"] == "feed"
        assert interchange.from_jsonld(ld, "test").source_type == "feed"
        ld["name"], ld["url"] = "Interchange feed, imported", "https://blog.example/i2"
        r = client.post("/api/import/recipes", headers=H,
                        files={"file": ("r.json", json.dumps(ld).encode(), "application/json")})
        assert r.status_code == 200, r.text
        new_ids = [s["recipe_id"] for s in r.json()["succeeded"]]
        assert new_ids and all(client.get(f"/api/recipes/{n}").json()["source_type"] == "feed" for n in new_ids)
    finally:
        for nid in [rec["id"], *new_ids]:
            _forget(client, nid)


def test_french_label_and_detail():
    from app import i18n
    assert i18n.t("Feed", "fr") == "Fil"
    assert i18n.translate("from the feed Smitten Kitchen", "fr") == "du fil Smitten Kitchen"
    assert i18n.translate("Added to your recipes, from the feed Smitten Kitchen.", "fr") == \
        "Ajoutée à vos recettes, du fil Smitten Kitchen."
    from app.export import SOURCE_LABELS
    assert SOURCE_LABELS["feed"] == "Feed"


def test_french_through_the_api(client, web):
    one_feed(web, client, [{"title": "Fr", "link": "https://blog.example/fr", "date": recent()}])
    web.page("https://blog.example/fr", recipe_page("Tarte"), content_type="text/html")
    item = items(client)["items"][0]
    r = client.post(f"/api/feed-items/{item['id']}/add", headers={**H, "X-App-Lang": "fr"}).json()
    assert r["message"] == "Ajoutée à vos recettes, du fil Test Kitchen."
    web.page("https://blog.example/feed", NETSCAPE)
    feeds_ = client.post("/api/feeds/refresh", headers={**H, "X-App-Lang": "fr"}).json()["feeds"]
    assert feeds_[0]["error"] == "Ce fil ne peut pas être lu."
    _forget(client, r["recipe"]["id"])


def test_the_export_labels_a_feed_recipe(client):
    rec = client.post("/api/recipes", headers=H, json={
        "title": "Exported feed", "source_type": "feed",
        "ingredients": [{"raw_line": "1 egg"}], "steps": ["Boil."], "tags": []}).json()
    try:
        html = client.get(f"/api/recipes/{rec['id']}/export.html", headers={"X-App-Lang": "fr"}).text
        assert "Source\u00a0: Fil" in html
    finally:
        _forget(client, rec["id"])


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------
def test_backup_keeps_feeds_and_dismissed_items_only(client, web):
    url = "https://blog.example/feed"
    web.dns["blog.example"] = PUBLIC
    web.pages[url] = lambda h: (304, {}, b"") if h.get("If-None-Match") == '"e1"' else (
        200, {"Content-Type": "application/rss+xml", "ETag": '"e1"', "Last-Modified": "Mon, 30 Nov 2026 10:00:00 GMT"},
        rss([{"title": t, "link": f"https://blog.example/{t}", "date": recent(n + 1)}
             for n, t in enumerate(["new", "keep", "seen", "added"])]).encode())
    add(client, url)
    got = by_title(items(client))
    client.post(f"/api/feed-items/{got['keep']['id']}/dismiss", headers=H)
    client.post("/api/feed-items/mark-seen", headers=H, json={"up_to_id": got["seen"]["id"]})
    web.page("https://blog.example/added", recipe_page("Added cake"), content_type="text/html")
    rid = client.post(f"/api/feed-items/{got['added']['id']}/add", headers=H).json()["recipe"]["id"]
    try:
        backup = client.get("/api/backup/database.zip").content
        path = f"/tmp/feeds-backup-{uuid.uuid4().hex}.db"
        with zipfile.ZipFile(io.BytesIO(backup)) as zf:
            open(path, "wb").write(zf.read("recipes.db"))
        con = sqlite3.connect(path)
        try:
            assert con.execute("SELECT url, name, etag, last_modified, last_refreshed_at, last_status FROM feeds"
                               ).fetchall() == [(url, "Test Kitchen", None, None, None, None)]
            assert con.execute("SELECT title, state FROM feed_items").fetchall() == [("keep", "dismissed")]
        finally:
            con.close()
            os.remove(path)
        with zipfile.ZipFile(io.BytesIO(backup)) as zf:
            notes = zf.read("RESTORE.txt").decode()
        assert "feed items you dismissed" in notes
        # The live database still has them all, validators included.
        assert {i["state"] for i in items(client)["items"]} == {"seen", "new", "added"}
        from app import models
        from app.database import SessionLocal
        with SessionLocal() as db:
            assert db.query(models.Feed.etag).scalar() == '"e1"'

        # Restored: dismissed stays dismissed, the first refresh fetches in full.
        from .test_restore import _check
        info = _check(client, backup).json()
        r = client.post("/api/backup/restore", headers=H, json={"token": info["token"]})
        assert r.status_code == 200, r.text
        assert [(i["title"], i["state"]) for i in items(client, "dismissed")["items"]] == [("keep", "dismissed")]
        assert items(client)["items"] == []
        web.requests.clear()
        # The page's own refresh (skip_recent), minutes after the backup:
        # the feed isn't left out as "refreshed a moment ago" (GPT review of 0259).
        result = client.post("/api/feeds/refresh", headers=H, json={"skip_recent": True}).json()["feeds"][0]
        assert result["status"] == "refreshed" and "If-None-Match" not in web.requests[-1][1]
        after = by_title(items(client))
        assert set(after) == {"seen", "new", "added"} and after["added"]["in_library"]["id"] == rid
        assert items(client)["dismissed"] == 1
        assert client.get(f"/api/recipes/{rid}").json()["source_type"] == "feed"      # through the backup
    finally:
        _forget(client, rid)


def test_backup_from_before_feeds_restores_with_empty_tables(client):
    from .test_restore import _check, _rezip
    backup = client.get("/api/backup/database.zip").content
    older = _rezip(backup, change_db=lambda c: (c.execute("DROP TABLE feed_items"), c.execute("DROP TABLE feeds"),
                                                c.execute("DROP TRIGGER IF EXISTS recipes_feed_item_release")))
    info = _check(client, older).json()
    assert client.post("/api/backup/restore", headers=H, json={"token": info["token"]}).status_code == 200
    assert client.get("/api/feeds").json()["feeds"] == [] and items(client)["items"] == []
    from app.database import engine
    from sqlalchemy import text
    with engine.connect() as c:
        assert c.execute(text("SELECT 1 FROM sqlite_master WHERE name = 'recipes_feed_item_release'")).fetchone()


# ---------------------------------------------------------------------------
# Thumbnails
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "http://img.example/a.jpg", "ftp://img.example/a.jpg", "https://user:pw@img.example/a.jpg",
    "https://user@img.example/a.jpg", "https://img.example:8443/a.jpg", "https://127.0.0.1/a.jpg",
    "https://[::1]/a.jpg", "https://[fe80::1]/a.jpg", "https://localhost/a.jpg", "https://localhost./a.jpg",
    "https://nas.lan./a.jpg", "https://nas/a.jpg", "https://printer.local/a.jpg", "https://box.home/a.jpg",
    "https://svc.internal/a.jpg", "https://app.localhost/a.jpg", "https://127.1/a.jpg", "https://0x7f.1/a.jpg",
    "https://10.0.0.1./a.jpg", "https://ｌｏｃａｌｈｏｓｔ/a.jpg",
    "https://%6c%6fcalhost/a.jpg", "https://img.example\\@evil/a.jpg", "javascript:alert(1)", "", None,
])
def test_thumbnail_hosts_refused(url):
    from app import feeds
    assert feeds.safe_thumbnail(url) is None


@pytest.mark.parametrize("url", ["https://img.example/a.jpg", "https://cdn.img.example:443/a.jpg?w=300",
                                 "https://img.example./a.jpg", "https://xn--caf-dma.example/x.png"])
def test_thumbnail_hosts_kept(url):
    from app import feeds
    assert feeds.safe_thumbnail(url) == url


def test_thumbnail_order(client, web):
    media = ('<media:thumbnail url="https://img.example/thumb.jpg"/>'
             '<media:content url="https://img.example/content.jpg" medium="image"/>'
             '<enclosure url="https://img.example/enc.jpg" type="image/jpeg" length="1"/>')
    one_feed(web, client, [
        {"title": "All", "link": "https://blog.example/1", "date": recent(), "more": media},
        {"title": "Unsafe first", "link": "https://blog.example/2", "date": recent(),
         "more": '<media:thumbnail url="https://localhost/x.jpg"/><enclosure url="https://img.example/enc2.jpg" '
                 'type="image/png" length="1"/>'},
        {"title": "In content", "link": "https://blog.example/3", "date": recent(),
         "description": "&lt;p&gt;Hi &lt;img src=&quot;/pics/rel.jpg&quot;&gt;&lt;/p&gt;"},
        {"title": "Not an image", "link": "https://blog.example/4", "date": recent(),
         "more": '<enclosure url="https://img.example/a.mp3" type="audio/mpeg" length="1"/>'},
    ])
    got = by_title(items(client))
    assert got["All"]["thumbnail_url"] == "https://img.example/thumb.jpg"
    assert got["Unsafe first"]["thumbnail_url"] == "https://img.example/enc2.jpg"
    assert got["In content"]["thumbnail_url"] == "https://blog.example/pics/rel.jpg"     # resolved, then checked
    assert got["Not an image"]["thumbnail_url"] is None


def test_relative_image_against_an_https_item(client, web):
    one_feed(web, client, [{"title": "Rel", "link": "https://secure.example/post", "date": recent(),
                            "description": "&lt;img src=&quot;/pics/rel.jpg&quot;&gt;"}],
             url="https://secure.example/feed")
    assert items(client)["items"][0]["thumbnail_url"] == "https://secure.example/pics/rel.jpg"


def test_referrer_policy_and_csp_for_thumbnails(client):
    r = client.get("/")
    csp = {d.split()[0]: d.split()[1:] for d in r.headers["content-security-policy"].split("; ")}
    assert csp["img-src"] == ["'self'", "data:", "blob:", "https:"]
    assert csp["script-src"] == ["'self'"] and csp["connect-src"][0] == "'self'"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert client.get("/api/feeds").headers["referrer-policy"] == "no-referrer"


# ---------------------------------------------------------------------------
# Items list
# ---------------------------------------------------------------------------
def test_pages_of_100(client, web, monkeypatch):
    from app import feeds
    monkeypatch.setattr(feeds, "MAX_ITEMS_PER_FEED", 150)
    one_feed(web, client, [{"title": f"N{n:03d}", "link": f"https://blog.example/{n}", "date": recent(n + 1)}
                           for n in range(130)])
    first = items(client)
    assert len(first["items"]) == 100 and first["has_more"] and first["total"] == 130
    second = items(client, offset=100)
    assert len(second["items"]) == 30 and not second["has_more"]
    assert [i["title"] for i in first["items"] + second["items"]] == [f"N{n:03d}" for n in range(130)]


def test_removing_a_feed_removes_its_items(client, web):
    feed = one_feed(web, client, [{"title": "Bye", "link": "https://blog.example/bye", "date": recent()}])
    assert client.delete(f"/api/feeds/{feed['id']}", headers=H).json() == {"ok": True}
    assert _rows() == [] and client.get("/api/feeds").json()["feeds"] == []
    assert client.delete(f"/api/feeds/{feed['id']}", headers=H).status_code == 404


def test_the_view_original_link_covers_feed(client):
    """sourceLink() links any http(s) source_url whatever the source type; the
    badge has a label and a class for feed."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "frontend/js/app.js").read_text(encoding="utf-8")
    body = src[src.index("function sourceLink(recipe)"):]
    body = body[:body.index("\n}\n")]
    assert "source_type" not in body                    # no list of types to leave feed out of
    assert 'feed: tx("Feed")' in src
    css = (Path(__file__).resolve().parents[2] / "frontend/css/styles.css").read_text(encoding="utf-8")
    assert ".badge-source-feed" in css


def _utf7_all_escaped(text: str) -> bytes:
    """UTF-7 with every character not a letter or digit in base64 (+...-),
    so not one "<" or "!" is ASCII."""
    import base64
    out = []
    for ch in text:
        if ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append("+" + base64.b64encode(ch.encode("utf-16-be")).decode().rstrip("=") + "-")
    return "".join(out).encode("ascii")


@pytest.mark.parametrize("charset", ["utf-7", "cp037"])
def test_a_declaration_in_a_charset_named_by_the_server_is_refused(charset):
    """Review-0258 #2: a DTD in UTF-7 (every sign escaped) or EBCDIC passed
    both screens; it is searched for again as feedparser decodes it."""
    from app import feeds
    doc = ('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY foo "BAR">]><rss version="2.0"><channel>'
           '<title>t</title><item><title>x &foo; y</title><link>https://blog.example/1</link></item>'
           '</channel></rss>')
    data = _utf7_all_escaped(doc) if charset == "utf-7" else doc.encode("cp037")
    with pytest.raises(feeds.FeedError):
        feeds.parse_feed(data, "https://blog.example/feed", f"application/rss+xml; charset={charset}")
    # The same feeds without the declaration are read.
    clean = doc.replace('<!DOCTYPE rss [<!ENTITY foo "BAR">]>', "").replace("&foo;", "and")
    data = _utf7_all_escaped(clean) if charset == "utf-7" else clean.encode("cp037")
    parsed = feeds.parse_feed(data, "https://blog.example/feed", f"application/rss+xml; charset={charset}")
    assert parsed.entries[0].title == "x and y"


def test_a_plain_guid_is_not_a_link(client, web):
    """<guid>abc</guid> with no <link>: feedparser made it a link joined to
    the feed's address, a page that doesn't exist; such an item is dropped.
    A guid that is an address itself is still the link (review-0258 #5)."""
    one_feed(web, client, [
        {"title": "Plain guid", "date": recent(),
         "more": "<guid>abc</guid>"},
        {"title": "Permalink guid", "date": recent(),
         "more": "<guid>https://blog.example/permalink</guid>"},
    ])
    assert _rows() == [("https://blog.example/permalink", "https://blog.example/permalink")]


def test_image_only_content_keeps_the_summary():
    """Atom content holding only an image: the summary is the text
    (review-0258 #5), the thumbnail still the image."""
    from app import feeds
    doc = ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>A</title><entry>'
           '<id>urn:soup</id><title>Soup</title><link rel="alternate" href="https://atom.example/soup"/>'
           '<updated>2026-11-30T10:00:00Z</updated><summary>Warm soup</summary>'
           '<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">'
           '<img src="https://img.example/soup.jpg"/></div></content></entry></feed>').encode()
    parsed = feeds.parse_feed(doc, "https://atom.example/feed")
    item = feeds.item_from_entry(parsed.entries[0], "https://atom.example/feed", datetime(2026, 12, 1))
    assert item.summary == "Warm soup" and item.thumbnail_url == "https://img.example/soup.jpg"


def test_an_undated_item_stays_while_its_feed_lists_it(client, web):
    """Undated: first seen 31 days ago but listed by the last refresh (or a
    304), it isn't purged, so it doesn't come back as new, nor a dismissed
    one undismissed; 30 days after the feed stops listing it, it goes
    (review-0258 #5)."""
    from app import feeds, models
    from app.database import SessionLocal
    url = "https://blog.example/feed"
    undated = {"title": "Undated", "link": "https://blog.example/u", "guid": "u"}
    one_feed(web, client, [undated])
    item = by_title(items(client))["Undated"]
    assert client.post(f"/api/feed-items/{item['id']}/dismiss", headers=H).status_code == 200
    long_ago = now_utc() - timedelta(days=31)
    with SessionLocal() as db:
        db.query(models.FeedItem).update({"first_seen_at": long_ago, "effective_at": long_ago, "listed_at": long_ago})
        db.commit()
    refresh(client)                                     # still listed
    assert [i["title"] for i in items(client, "dismissed")["items"]] == ["Undated"]
    assert "Undated" not in by_title(items(client))
    # A 304: the same document, still listing it.
    with SessionLocal() as db:
        db.query(models.FeedItem).update({"listed_at": long_ago})
        db.commit()
    web.pages[url] = lambda h: (304, {}, b"")
    refresh(client)
    assert items(client, "dismissed")["total"] == 1
    # Not listed any more, for 30 days: purged.
    web.page(url, rss([{"title": "Other", "link": "https://blog.example/o", "guid": "o"}]))
    refresh(client)
    with SessionLocal() as db:
        db.query(models.FeedItem).filter_by(identifier="u").update({"listed_at": long_ago})
        db.commit()
        feeds.purge(db, now_utc())
        db.commit()
        assert db.query(models.FeedItem).filter_by(identifier="u").count() == 0


def test_refresh_runs_on_after_the_request(client, web, monkeypatch):
    """The request waits REFRESH_WAIT_SECONDS, then answers "running"; the
    refresh goes on and GET gives its result (review-0258 #4)."""
    from app import feeds
    url = "https://slow.example/feed"
    one_feed(web, client, [{"title": "P", "link": "https://slow.example/p", "date": recent()}], url=url)
    started, release = threading.Event(), threading.Event()
    body = rss([{"title": "P", "link": "https://slow.example/p", "date": recent()},
                {"title": "Q", "link": "https://slow.example/q", "date": recent()}]).encode()

    def slow(headers):
        started.set()
        release.wait(10)
        return 200, {"Content-Type": "application/rss+xml"}, body
    web.pages[url] = slow
    monkeypatch.setattr(feeds, "REFRESH_WAIT_SECONDS", 0.2)
    assert refresh(client) == {"status": "running"}
    assert started.wait(10)
    assert client.get("/api/feeds/refresh").json() == {"status": "running"}
    release.set()
    for _ in range(100):
        status = client.get("/api/feeds/refresh").json()
        if status["status"] != "running":
            break
        time.sleep(0.05)
    assert status["status"] == "done" and status["feeds"][0]["new"] == 1


def test_page_open_leaves_out_feeds_refreshed_a_moment_ago(client, web):
    """skip_recent (page open): a feed refreshed in the last 15 minutes
    isn't fetched; Refresh fetches it (review-0258 #4)."""
    from app import models
    from app.database import SessionLocal
    url = "https://blog.example/feed"
    one_feed(web, client, [{"title": "P", "link": "https://blog.example/p", "date": recent()}])
    web.requests.clear()
    r = client.post("/api/feeds/refresh", headers=H, json={"skip_recent": True}).json()
    assert r["status"] == "done" and r["feeds"] == [] and r["skipped"] == 1
    assert web.urls() == []
    with SessionLocal() as db:
        db.query(models.Feed).update({"last_refreshed_at": now_utc() - timedelta(minutes=16)})
        db.commit()
    r = client.post("/api/feeds/refresh", headers=H, json={"skip_recent": True}).json()
    assert len(r["feeds"]) == 1 and r["skipped"] == 0 and web.urls() == [url]
    assert len(refresh(client)["feeds"]) == 1                 # Refresh: every feed


def test_a_feed_with_too_much_markup_is_refused_before_parsing(monkeypatch):
    """feedparser's time grows with the markup, not the 50 items kept (10 MB
    of tiny items: 16 s): over MAX_FEED_MARKUP "<", refused before it
    (GPT review of 0259)."""
    from app import feeds
    called = []
    monkeypatch.setattr(feeds.feedparser, "parse", lambda *a, **k: called.append("feedparser"))
    # Nor the strict parse's tree, built before feedparser (GPT review of 0260).
    monkeypatch.setattr(feeds.defusedxml.ElementTree, "fromstring", lambda *a, **k: called.append("defusedxml"))
    items_ = "".join(f"<item><title>T{i}</title><link>https://b.example/{i}</link></item>" for i in range(40000))
    doc = f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{items_}</channel></rss>'.encode()
    with pytest.raises(feeds.FeedError, match="too large"):
        feeds.parse_feed(doc, "https://b.example/feed", "application/rss+xml")
    assert called == []


def test_a_feed_read_past_the_deadline_is_not_stored(client, web, monkeypatch):
    """The deadline covers parsing too: a feed whose parse ends past it is
    "not reached", its items not stored (GPT review of 0259)."""
    from app import feeds
    url = "https://blog.example/feed"
    one_feed(web, client, [{"title": "P", "link": "https://blog.example/p", "date": recent()}])
    web.page(url, rss([{"title": "Late", "link": "https://blog.example/late", "date": recent()}]))
    real = feeds.parse_feed

    def slow_parse(*a, **k):
        parsed = real(*a, **k)
        time.sleep(0.3)
        return parsed
    monkeypatch.setattr(feeds, "parse_feed", slow_parse)
    monkeypatch.setattr(feeds, "MAX_FEED_REFRESH_SECONDS", 0.2)
    started = time.monotonic()
    result = refresh(client)["feeds"][0]
    assert result["status"] == "not_reached" and time.monotonic() - started < 5
    assert "Late" not in by_title(items(client))


def test_not_reached_feeds_go_first(client, web):
    """The feeds the last refresh didn't reach are fetched first (GPT
    review of 0259)."""
    from app import models
    from app.database import SessionLocal
    for name in ("one", "two", "three"):
        one_feed(web, client, [{"title": name, "link": f"https://{name}.example/p", "date": recent()}],
                 url=f"https://{name}.example/feed")
    with SessionLocal() as db:
        db.query(models.Feed).filter(models.Feed.url == "https://three.example/feed").update({"last_status": "not_reached"})
        db.commit()
    web.requests.clear()
    refresh(client)
    assert web.urls()[0] == "https://three.example/feed"


def test_two_feeds_items_for_one_page_save_it_once(client, web, monkeypatch):
    """Items of two feeds pointing at one recipe, added at the same time:
    the library check and the save are one step across items, so one is
    saved and the other is "In library" (GPT review of 0259)."""
    from app.routes import feeds as feed_routes
    for name in ("a", "b"):
        one_feed(web, client, [{"title": f"Same tart {name}", "link": "https://recipes.example/tart", "date": recent()}],
                 url=f"https://{name}.example/feed")
    web.page("https://recipes.example/tart", recipe_page("Same tart"), content_type="text/html")
    got = by_title(items(client))
    real = feed_routes.save_unreviewed_recipe
    inside = threading.Barrier(2, timeout=1)

    def slow_save(*a, **k):
        try:
            inside.wait()                   # both here at once only without the lock
        except threading.BrokenBarrierError:
            pass
        return real(*a, **k)
    monkeypatch.setattr(feed_routes, "save_unreviewed_recipe", slow_save)
    out = {}
    threads = [threading.Thread(target=lambda n=n: out.update({n: client.post(
        f"/api/feed-items/{got[f'Same tart {n}']['id']}/add", headers=H).json()})) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    results = sorted(r["result"] for r in out.values())
    assert results == ["added", "in_library"], out
    _forget(client, next(r["recipe"]["id"] for r in out.values() if r["result"] == "added"))


def test_an_email_and_a_feed_for_one_page_save_it_once(client, web, monkeypatch):
    """The Feeds page's Add and the email scan check the library and save
    under one lock (common.save_lock): while an email import holds it, an
    Add for the same page waits, then finds it (GPT review of 0260)."""
    from app.routes import common
    one_feed(web, client, [{"title": "Shared tart", "link": "https://recipes.example/shared", "date": recent()}])
    web.page("https://recipes.example/shared", recipe_page("Shared tart"), content_type="text/html")
    item = by_title(items(client))["Shared tart"]
    out = {}
    with common.save_lock:                      # an email import saving the same page
        t = threading.Thread(target=lambda: out.update(r=client.post(
            f"/api/feed-items/{item['id']}/add", headers=H).json()))
        t.start()
        time.sleep(0.5)
        assert t.is_alive()                     # waiting for the lock
        rec = client.post("/api/recipes", headers=H, json={
            "title": "Shared tart", "source_type": "email", "source_url": "https://recipes.example/shared",
            "ingredients": [{"raw_line": "1 egg"}], "steps": ["Bake."], "tags": []}).json()
    t.join(20)
    try:
        assert out["r"]["result"] == "in_library" and out["r"]["recipe"]["id"] == rec["id"]
    finally:
        _forget(client, rec["id"])


def test_an_unusable_charset_is_unreadable_not_a_500():
    """A Content-Type convert_to_utf8 can't take is "can't be read"
    (DeepSeek review of 0260)."""
    from app import feeds
    doc = b'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title></channel></rss>'
    with pytest.raises(feeds.FeedError, match="can't be read"):
        feeds.parse_feed(doc, "https://b.example/feed", 'text/xml; charset="\x00"')


def test_a_refresh_that_cant_start_isnt_left_running(monkeypatch):
    """A thread that can't be started: the lock is free and GET doesn't
    answer "running" for ever (DeepSeek review of 0260)."""
    from app import feeds

    class NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")
    before = feeds.refresh_status()
    monkeypatch.setattr(feeds.threading, "Thread", NoThread)
    with pytest.raises(RuntimeError):
        feeds.start_refresh()
    assert feeds.refresh_status() == before and feeds.refresh_status() != {"status": "running"}
    assert feeds._refresh_lock.acquire(blocking=False)
    feeds._refresh_lock.release()


def test_two_addresses_redirecting_to_one_feed_are_one_feed(client, web):
    """The second address, or the feed's own, after a first that redirects
    to it: "Already in your feeds" (GPT review of 0265)."""
    final = "https://cdn.example/recipes.xml"
    web.page(final, rss([{"title": "P", "link": "https://cdn.example/p", "date": recent()}]))
    web.page("https://feeds.example/a.xml", status=301, headers={"Location": final})
    web.page("https://mirror.example/rss", status=302, headers={"Location": final})
    assert client.post("/api/feeds", headers=H, json={"url": "https://feeds.example/a.xml"}).status_code == 200
    for again in ("https://mirror.example/rss", final):
        r = client.post("/api/feeds", headers=H, json={"url": again})
        assert r.status_code == 400 and r.json()["detail"] == "Already in your feeds.", again


def test_a_redirect_learned_on_refresh_counts_too(client, web):
    """A feed that starts redirecting later: its new home is learned on the
    next refresh, and adding that address is refused."""
    url, new_home = "https://blog.example/feed", "https://new.example/feed.xml"
    one_feed(web, client, [{"title": "P", "link": "https://blog.example/p", "date": recent()}])
    web.page(new_home, rss([{"title": "P", "link": "https://blog.example/p", "date": recent()}]))
    web.page(url, status=301, headers={"Location": new_home})
    refresh(client)
    r = client.post("/api/feeds", headers=H, json={"url": new_home})
    assert r.status_code == 400 and r.json()["detail"] == "Already in your feeds."


def test_feeds_are_asked_for_as_a_feed_reader(client, web):
    """Feeds go under the app's own name (a browser's name from a client
    that isn't one is what bot checks catch); recipe pages still go as a
    browser."""
    from app import feeds
    from app.ingestion.url_ingest import USER_AGENT
    one_feed(web, client, [{"title": "P", "link": "https://blog.example/p", "date": recent()}])
    assert {h["User-Agent"] for _, h in web.requests} == {feeds.FEED_USER_AGENT}
    assert "OpenThePantry" in feeds.FEED_USER_AGENT and "Chrome" not in feeds.FEED_USER_AGENT
    # The posts too, previewed or added (owner, 2026-12-04: refused with 403
    # under the browser name). The Add dialog's links still go as a browser.
    web.requests.clear()
    item = by_title(items(client))["P"]
    web.page("https://blog.example/p", recipe_page("P"), content_type="text/html")
    client.post(f"/api/feed-items/{item['id']}/preview", headers=H)
    assert web.requests and {h["User-Agent"] for _, h in web.requests} == {feeds.FEED_USER_AGENT}
    from app.ingestion.url_ingest import ingest_url
    web.requests.clear()
    ingest_url("https://blog.example/p")
    assert {h["User-Agent"] for _, h in web.requests} == {USER_AGENT}


@pytest.mark.parametrize("status,headers,expected", [
    (403, {}, "blog.example refused the feed (HTTP 403): the site turns away feed readers it doesn't know."),
    (403, {"cf-mitigated": "challenge"},
     "blog.example asks for a browser check (Cloudflare), which a feed reader can't pass."),
    (429, {}, "blog.example is busy or limiting requests (HTTP 429). Try again later."),
])
def test_a_refused_feed_says_why(client, web, status, headers, expected):
    """A refusal is worded for a feed (the PDF-or-screenshot advice is for
    recipe pages), in both languages."""
    from app.i18n import translate
    web.page("https://blog.example/feed", status=status, headers=headers, content_type="text/html")
    r = client.post("/api/feeds", headers=H, json={"url": "https://blog.example/feed"})
    assert r.status_code == 400 and r.json()["detail"] == expected
    assert translate(expected, "fr") != expected


def test_dismiss_all(client, web):
    """Dismiss all: every item in the Feed tab (new, seen, added) up to the
    newest the page read; none stored after (owner, 2026-12-04)."""
    got = _three(web, client)
    a, b, g = got["Alpha"]["id"], got["Beta"]["id"], got["Gamma"]["id"]
    client.post("/api/feed-items/mark-seen", headers=H, json={"up_to_id": a})
    up_to = sorted([a, b, g])[1]                       # the newest one came "after" the page read the list
    r = client.post("/api/feed-items/dismiss-all", headers=H, json={"up_to_id": up_to})
    assert r.json() == {"count": 2}
    left = items(client)
    assert [i["id"] for i in left["items"]] == [max(a, b, g)] and left["dismissed"] == 2
    assert client.post("/api/feed-items/dismiss-all", headers=H, json={"up_to_id": up_to}).json() == {"count": 0}


def test_a_refused_post_says_why(client, web):
    """A post's page refusing the app: worded for a feed reader, not the
    Add dialog's "save it as a PDF"."""
    one_feed(web, client, [{"title": "P", "link": "https://blog.example/p", "date": recent()}])
    item = by_title(items(client))["P"]
    web.page("https://blog.example/p", status=403, content_type="text/html")
    r = client.post(f"/api/feed-items/{item['id']}/preview", headers=H)
    assert r.status_code == 422
    assert r.json()["detail"] == ("blog.example refused the post (HTTP 403): "
                                  "the site turns away feed readers it doesn't know.")
    # Not asked for again as a browser: only the added recipe's photo is
    # (GPT review of 0272).
    assert web.urls().count("https://blog.example/p") == 1


def test_clear_dismissed(client, web):
    """Clear dismissed empties the Dismissed tab; the items aren't deleted
    but kept out of both tabs ("cleared"), so a refresh of a feed still
    listing them doesn't bring them back; they can't be restored (owner,
    2026-12-04)."""
    got = _three(web, client)
    a, b = got["Alpha"]["id"], got["Beta"]["id"]
    client.post(f"/api/feed-items/{a}/dismiss", headers=H)
    client.post(f"/api/feed-items/{b}/dismiss", headers=H)
    assert client.post("/api/feed-items/clear-dismissed", headers=H).json() == {"count": 2}
    assert items(client, "dismissed")["items"] == [] and items(client)["dismissed"] == 0
    refresh(client)                                   # the feed still lists them
    assert set(by_title(items(client))) == {"Gamma"}
    assert client.post(f"/api/feed-items/{a}/restore", headers=H).status_code == 409
    assert client.post("/api/feed-items/clear-dismissed", headers=H).json() == {"count": 0}
    # A backup keeps them, as it keeps dismissed ones.
    backup = client.get("/api/backup/database.zip").content
    path = f"/tmp/feeds-backup-{uuid.uuid4().hex}.db"
    with zipfile.ZipFile(io.BytesIO(backup)) as zf:
        open(path, "wb").write(zf.read("recipes.db"))
    con = sqlite3.connect(path)
    try:
        assert sorted(con.execute("SELECT title, state FROM feed_items").fetchall()) == [
            ("Alpha", "cleared"), ("Beta", "cleared")]
    finally:
        con.close()
        os.remove(path)


# ---------------------------------------------------------------------------
# 0272: GPT review of 0271, DeepSeek review of 0271, the added recipe's photo
# ---------------------------------------------------------------------------
def test_a_redirect_learned_through_a_304_counts_too(client, web):
    """The feed moved, and its new home answers the conditional request
    with 304: the new home is learned all the same (GPT review of 0271)."""
    url, new_home = "https://blog.example/feed", "https://new.example/feed.xml"
    body = rss([{"title": "P", "link": "https://blog.example/p", "date": recent()}]).encode()

    def serve(headers):
        if headers.get("If-None-Match") == '"v1"':
            return 304, {}, b""
        return 200, {"Content-Type": "application/rss+xml", "ETag": '"v1"'}, body
    web.dns["blog.example"] = web.dns["new.example"] = PUBLIC
    web.pages[url] = serve
    assert add(client, url).status_code == 200
    web.page(url, status=301, headers={"Location": new_home})
    web.pages[new_home] = serve
    assert refresh(client)["feeds"][0]["status"] == "not_changed"
    assert web.urls()[-1] == new_home
    r = client.post("/api/feeds", headers=H, json={"url": new_home})
    assert r.status_code == 400 and r.json()["detail"] == "Already in your feeds."


def test_the_preview_of_a_dismissed_added_item_shows_its_recipe(client, web):
    """Dismissed after it was added: the preview still offers its recipe
    (GPT review of 0271)."""
    got = _three(web, client)
    web.page("https://blog.example/alpha", recipe_page("Alpha cake"), content_type="text/html")
    rid = client.post(f"/api/feed-items/{got['Alpha']['id']}/add", headers=H).json()["recipe"]["id"]
    client.post(f"/api/feed-items/{got['Alpha']['id']}/dismiss", headers=H)
    body = client.post(f"/api/feed-items/{got['Alpha']['id']}/preview", headers=H).json()
    assert body["state"] == "dismissed" and body["recipe"]["id"] == rid
    _forget(client, rid)


@pytest.mark.parametrize("how", ["dismiss", "dismiss-all", "clear-dismissed"])
def test_a_dismiss_during_an_add_stands(client, web, how):
    """Dismiss, Dismiss all or Clear dismissed pressed while Add fetches the
    page: the recipe is saved, the item keeps the user's choice (GPT review
    of 0271)."""
    one_feed(web, client, [{"title": "Slow", "link": "https://slow.example/r", "date": recent()}])
    item = items(client)["items"][0]
    if how == "clear-dismissed":                       # dismissed first, added from the Dismissed tab
        client.post(f"/api/feed-items/{item['id']}/dismiss", headers=H)
    gate, fetching = threading.Event(), threading.Event()
    page = recipe_page("Slow cake").encode()

    def slow(headers):
        fetching.set()
        gate.wait(5)
        return 200, {"Content-Type": "text/html"}, page
    web.dns["slow.example"] = PUBLIC
    web.pages["https://slow.example/r"] = slow
    result = []
    t = threading.Thread(target=lambda: result.append(
        client.post(f"/api/feed-items/{item['id']}/add", headers=H).json()))
    t.start()
    assert fetching.wait(5)
    if how == "dismiss":
        client.post(f"/api/feed-items/{item['id']}/dismiss", headers=H)
    elif how == "dismiss-all":
        client.post("/api/feed-items/dismiss-all", headers=H, json={"up_to_id": item["id"]})
    else:
        assert client.post("/api/feed-items/clear-dismissed", headers=H).json() == {"count": 1}
    gate.set()
    t.join(15)
    assert result[0]["result"] == "added"
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        row = db.get(models.FeedItem, item["id"])
        assert row.recipe_id == result[0]["recipe"]["id"]
        assert row.state == ("cleared" if how == "clear-dismissed" else "dismissed")
    _forget(client, result[0]["recipe"]["id"])


def _photo_of(client, rid):
    return client.get(f"/api/recipes/{rid}").json()["image_path"]


def test_the_added_recipe_has_the_feeds_photo(client, web):
    """No photo on the page: the thumbnail the feed listed is the recipe's
    (owner, 2026-12-04)."""
    from .conftest import TINY_PNG
    one_feed(web, client, [{"title": "Pic", "link": "https://blog.example/pic", "date": recent(),
                            "more": '<media:thumbnail url="https://img.example/thumb.png"/>'}])
    web.page("https://blog.example/pic", recipe_page("Pic cake"), content_type="text/html")
    web.page("https://img.example/thumb.png", TINY_PNG, content_type="image/png")
    item = items(client)["items"][0]
    rid = client.post(f"/api/feed-items/{item['id']}/add", headers=H).json()["recipe"]["id"]
    assert _photo_of(client, rid)
    sent = dict(web.requests)["https://img.example/thumb.png"]
    assert sent["User-Agent"].startswith("OpenThePantry (feed reader")
    _forget(client, rid)


def test_the_pages_photo_first_then_the_feeds(client, web):
    """The page's own photo when it loads; when it doesn't, the feed's
    thumbnail; a photo refused to the feed reader is asked for again as a
    browser."""
    from .conftest import TINY_PNG
    one_feed(web, client, [
        {"title": "Own", "link": "https://blog.example/own", "date": recent(),
         "more": '<media:thumbnail url="https://img.example/t1.png"/>'},
        {"title": "Broken", "link": "https://blog.example/broken", "date": recent(),
         "more": '<media:thumbnail url="https://img.example/t2.png"/>'},
    ])
    web.page("https://blog.example/own", recipe_page("Own cake", image="https://img.example/own.png"),
             content_type="text/html")
    web.page("https://blog.example/broken", recipe_page("Broken cake", image="https://img.example/gone.png"),
             content_type="text/html")
    web.dns["img.example"] = PUBLIC
    web.pages["https://img.example/own.png"] = lambda h: (
        (403, {"Content-Type": "text/html"}, b"no bots") if h.get("User-Agent", "").startswith("OpenThePantry")
        else (200, {"Content-Type": "image/png"}, TINY_PNG))
    web.page("https://img.example/t1.png", TINY_PNG, content_type="image/png")
    web.page("https://img.example/t2.png", TINY_PNG, content_type="image/png")
    got = by_title(items(client))
    own = client.post(f"/api/feed-items/{got['Own']['id']}/add", headers=H).json()["recipe"]["id"]
    assert _photo_of(client, own)
    assert web.urls().count("https://img.example/own.png") == 2       # feed reader refused, browser served
    assert "https://img.example/t1.png" not in web.urls()
    broken = client.post(f"/api/feed-items/{got['Broken']['id']}/add", headers=H).json()["recipe"]["id"]
    assert _photo_of(client, broken)
    assert web.urls().count("https://img.example/gone.png") == 2 and "https://img.example/t2.png" in web.urls()
    _forget(client, own)
    _forget(client, broken)


def test_feedparsers_sanitizer_isnt_run(client, web, monkeypatch):
    """CVE-2026-142694 (feedparser <= 6.0.14's HTML sanitizer, no fixed
    release yet): the app keeps text only, so the sanitizer isn't asked
    for (DeepSeek review of 0271); markup still comes out as plain text."""
    import feedparser
    calls = []
    real = feedparser.parse
    monkeypatch.setattr(feedparser, "parse", lambda src, **kw: calls.append(kw) or real(src, **kw))
    svg = ("&lt;svg&gt;&lt;a xlink:href=&quot;javascript:alert(1)&quot;&gt;&lt;text&gt;Click&lt;/text&gt;"
           "&lt;/a&gt;&lt;/svg&gt; Soft rolls")
    one_feed(web, client, [{"title": "Rolls", "link": "https://blog.example/rolls", "date": recent(),
                            "description": svg}])
    assert calls and all(kw.get("sanitize_html") is False for kw in calls)
    summary = items(client)["items"][0]["summary"]
    assert "<" not in summary and "javascript" not in summary and "Soft rolls" in summary


# ---------------------------------------------------------------------------
# 0274: search in feed items (specs/rss-feeds-2-spec.md, part 1)
# ---------------------------------------------------------------------------
def _search(client, q, tab="feed", offset=0):
    r = client.get("/api/feed-items", params={"tab": tab, "q": q, "offset": offset})
    assert r.status_code == 200, r.text
    return r.json()


def test_search_in_feed_items(client, web):
    one_feed(web, client, [
        {"title": "Crème brûlée", "link": "https://blog.example/1", "date": recent(1), "description": "Custard."},
        {"title": "Strawberry shortcake", "link": "https://blog.example/2", "date": recent(2), "description": "Cream and berries."},
        {"title": "Weekly roundup", "link": "https://blog.example/3", "date": recent(3), "description": "Strawberries everywhere."},
    ])
    titles = lambda body: [i["title"] for i in body["items"]]      # noqa: E731
    assert titles(_search(client, "creme")) == ["Crème brûlée"]            # accents and case
    assert titles(_search(client, "STRAW")) == ["Strawberry shortcake", "Weekly roundup"]   # start of a word
    assert titles(_search(client, "berries")) == ["Strawberry shortcake"]  # a word's start: "Strawberries" isn't
    assert titles(_search(client, "strawberries")) == ["Strawberry shortcake", "Weekly roundup"]   # berry, berries
    assert titles(_search(client, "strawberry -roundup")) == ["Strawberry shortcake"]
    assert titles(_search(client, "cream strawberry")) == ["Strawberry shortcake"]   # every word, summary counts
    body = _search(client, "nothing-like-this")
    assert body["items"] == [] and body["total"] == 0 and body["searched"] is True
    # The tab's own counts don't change.
    assert body["new"] == 3
    assert _search(client, "   ")["searched"] is False and _search(client, "   ")["total"] == 3


def test_search_counts_the_feed_name_and_pages(client, web):
    one_feed(web, client, [{"title": f"Soup {n}", "link": f"https://blog.example/s{n}", "date": recent(n + 1)}
                           for n in range(5)])
    name = items(client)["items"][0]["feed_name"]
    word = re.findall(r"\w+", name)[0]
    assert _search(client, word)["total"] == 5
    from app import feeds as feeds_mod
    original = feeds_mod.PAGE_SIZE
    feeds_mod.PAGE_SIZE = 2
    try:
        first, second = _search(client, "soup"), _search(client, "soup", offset=2)
        assert first["total"] == 5 and first["has_more"] and len(first["items"]) == 2
        assert [i["title"] for i in second["items"]] == ["Soup 2", "Soup 3"]
        assert not _search(client, "soup", offset=4)["has_more"]
    finally:
        feeds_mod.PAGE_SIZE = original


def test_search_in_the_dismissed_tab_and_its_limit(client, web):
    got = _three(web, client)
    client.post(f"/api/feed-items/{got['Alpha']['id']}/dismiss", headers=H)
    assert [i["title"] for i in _search(client, "alpha", tab="dismissed")["items"]] == ["Alpha"]
    assert _search(client, "alpha")["items"] == []
    assert client.get("/api/feed-items", params={"q": "x" * 501}).status_code == 422


# ---------------------------------------------------------------------------
# 0275: keyword rules (specs/rss-feeds-2-spec.md, part 2)
# ---------------------------------------------------------------------------
def _rules(client, rules, feed_id=None):
    url = f"/api/feeds/{feed_id}/rules" if feed_id else "/api/feed-rules"
    return client.put(url, headers=H, json={"rules": rules})


@pytest.fixture
def no_rules(client):
    yield
    _rules(client, [])


def test_rule_matching():
    from app import feeds
    m = feeds.rule_match
    assert m(["roundup"], "Weekly Roundup: 10 soups") == "roundup"
    assert m(["roundup"], "Two roundups") == "roundup"                  # the last word's plural
    assert m(["pie"], "Pierogi night") is None                           # whole words
    assert m(["meal plan"], "My MEAL plans for May") == "meal plan"      # a phrase, case
    assert m(["meal plan"], "Meal ideas, plan ahead") is None
    assert m(["sélection"], "Notre selection de soupes") == "sélection"  # accents
    assert m(["giveaway", "sponsored"], "Lemon tart (sponsored)") == "sponsored"
    assert m([], "Anything") is None
    # Review-0289 #2: a word that isn't a plural keeps its "s".
    assert m(["news"], "New recipes for fall") is None
    assert m(["news"], "Kitchen news") == "news"
    assert m(["series"], "A new serie") is None
    assert m(["giveaways"], "Big giveaway") == "giveaways"              # a plural still both ways
    assert m(["sales"], "Big sale on knives") == "sales"
    # Perplexity review of 0290: plurals in -us and -is are plurals; "new"
    # doesn't find "news".
    assert m(["menus"], "Fall menu") == "menus"
    assert m(["kiwis"], "Kiwi tart") == "kiwis"
    assert m(["new"], "Kitchen news") is None
    assert m(["new"], "Two new soups") == "new"


def test_clean_rules():
    from app import feeds
    assert feeds.clean_rules(["  meal   plan ", "", "Meal Plan", "-", "roundup"]) == ["meal plan", "roundup"]
    with pytest.raises(feeds.FeedError, match="at most 60"):
        feeds.clean_rules(["x" * 61])
    with pytest.raises(feeds.FeedError, match="At most 500"):
        feeds.clean_rules([f"word{n}" for n in range(501)])
    assert len(feeds.clean_rules([f"word{n}" for n in range(500)] + ["word1"])) == 500
    assert feeds.clean_rules(["news", "new", "giveaways", "giveaway"]) == ["news", "new", "giveaways"]


def test_500_rules_check_5000_titles_quickly():
    """0329 (owner): 500 rules a list, up from 50. Each rule is worked out
    once (feeds._prepared_rule), so saving 500 rules against a full Feed tab
    stays quick: 10.7 s here before, 0.3 s after."""
    import time
    from app import feeds
    rules = [f"roundup{n} special" for n in range(499)] + ["weekly giveaway"]
    titles = [f"Easy chicken soup number {n} for busy nights" for n in range(5000)]
    start = time.monotonic()
    assert not any(feeds.rule_match(rules, t) for t in titles)
    assert time.monotonic() - start < 3
    assert feeds.rule_match(rules, "Our weekly giveaways are back") == "weekly giveaway"
    assert feeds.rule_match(rules, "A weekly treat, no giveaway") is None       # words in order

def test_a_matching_item_is_stored_dismissed(client, web, no_rules):
    assert _rules(client, ["roundup"]).json() == {"rules": ["roundup"], "off": [], "dismissed": 0}
    feed = one_feed(web, client, [
        {"title": "Friday roundup", "link": "https://blog.example/r", "date": recent(1)},
        {"title": "Lentil soup", "link": "https://blog.example/l", "date": recent(2)},
    ])
    assert feed["new"] == 1 and feed["ruled"] == 1
    assert [i["title"] for i in items(client)["items"]] == ["Lentil soup"]
    gone = items(client, "dismissed")["items"]
    assert [(i["title"], i["dismissed_by"]) for i in gone] == [("Friday roundup", "roundup")]
    # A feed's own rules count beside the ones for every feed, at refresh.
    assert _rules(client, ["giveaway"], feed["id"]).json()["rules"] == ["giveaway"]
    web.page("https://blog.example/feed", rss([
        {"title": "Big giveaway", "link": "https://blog.example/g", "date": recent(0.5)},
        {"title": "Bean stew", "link": "https://blog.example/b", "date": recent(0.6)},
    ]))
    result = refresh(client)["feeds"][0]
    assert result["new"] == 1 and result["ruled"] == 1
    assert client.get("/api/feeds").json()["feeds"][0]["ruled"] == 1
    assert {i["title"] for i in items(client, "dismissed")["items"]} == {"Friday roundup", "Big giveaway"}
    # Restored: back as seen, not dismissed again by the next refresh.
    rid = next(i["id"] for i in items(client, "dismissed")["items"] if i["title"] == "Friday roundup")
    assert client.post(f"/api/feed-items/{rid}/restore", headers=H).json()["state"] == "seen"
    web.page("https://blog.example/feed", rss([
        {"title": "Friday roundup", "link": "https://blog.example/r", "date": recent(1)}]))
    refresh(client)
    back = by_title(items(client))
    assert back["Friday roundup"]["state"] == "seen" and back["Friday roundup"]["dismissed_by"] is None


def test_saving_rules_dismisses_new_items_only(client, web, no_rules):
    got = _three(web, client)
    client.post(f"/api/feed-items/{got['Beta']['id']}/preview", headers=H)   # seen, preview or not
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        db.get(models.FeedItem, got["Beta"]["id"]).state = "seen"
        db.commit()
    r = _rules(client, ["alpha", "beta"]).json()
    assert r["dismissed"] == 1                                          # Alpha (new); Beta was seen
    assert [i["title"] for i in items(client, "dismissed")["items"]] == ["Alpha"]
    # A feed's rules dismiss only that feed's items.
    feed_id = got["Gamma"]["feed_id"]
    assert _rules(client, ["gamma"], feed_id).json()["dismissed"] == 1
    # Dismissed by hand: no rule shown.
    beta = got["Beta"]["id"]
    client.post(f"/api/feed-items/{beta}/dismiss", headers=H)
    assert by_title(items(client, "dismissed"))["Beta"]["dismissed_by"] is None


def test_rules_limits_and_french(client, no_rules):
    r = _rules(client, ["x" * 61])
    assert r.status_code == 400 and r.json()["detail"] == "A rule is at most 60 characters."
    r = client.put("/api/feed-rules", headers={**H, "X-App-Lang": "fr"}, json={"rules": ["x" * 61]})
    assert r.json()["detail"] == "Une règle a au plus 60 caractères."
    r = client.put("/api/feed-rules", headers={**H, "X-App-Lang": "fr"}, json={"rules": [f"w{n}" for n in range(501)]})
    assert r.status_code == 400 and r.json()["detail"] == "Au plus 500 règles par liste."
    assert client.put("/api/feed-rules", headers=H, json={"rules": ["x" * 4001]}).status_code == 422
    assert _rules(client, ["a"], 999999).status_code == 404
    body = client.get("/api/feeds").json()
    assert body["rules"] == [] and body["max_rules"] == 500 and body["rule_chars"] == 60


def test_backup_keeps_rules_and_who_dismissed(client, web, no_rules):
    _rules(client, ["roundup"])
    feed = one_feed(web, client, [{"title": "Roundup", "link": "https://blog.example/r", "date": recent()}])
    _rules(client, ["soup"], feed["id"])
    backup = client.get("/api/backup/database.zip").content
    path = f"/tmp/feeds-backup-{uuid.uuid4().hex}.db"
    try:
        with zipfile.ZipFile(io.BytesIO(backup)) as zf:
            open(path, "wb").write(zf.read("recipes.db"))
        con = sqlite3.connect(path)
        assert json.loads(con.execute("SELECT rules FROM feed_settings").fetchone()[0]) == ["roundup"]
        assert json.loads(con.execute("SELECT rules FROM feeds").fetchone()[0]) == ["soup"]
        assert con.execute("SELECT dismissed_by FROM feed_items").fetchall() == [("roundup",)]
        con.close()
    finally:
        os.remove(path)


# ---------------------------------------------------------------------------
# 0276: In season (specs/rss-feeds-2-spec.md, part 3)
# ---------------------------------------------------------------------------
def test_in_season_badge_and_filter(client, web):
    one_feed(web, client, [
        {"title": "Strawberry shortcake", "link": "https://blog.example/1", "date": recent(1)},
        {"title": "Lentil soup", "link": "https://blog.example/2", "date": recent(2),
         "description": "With a fresh tomato salad."},
        {"title": "Frozen strawberry pops", "link": "https://blog.example/3", "date": recent(3)},
    ])

    def get(**params):
        r = client.get("/api/feed-items", params=params)
        assert r.status_code == 200, r.text
        return r.json()
    # July: strawberries, not tomatoes yet (September).
    july = {i["title"]: i["in_season"] for i in get(month=7)["items"]}
    assert july == {"Strawberry shortcake": True, "Lentil soup": False, "Frozen strawberry pops": False}
    september = {i["title"]: i["in_season"] for i in get(month=9)["items"]}
    assert september["Lentil soup"] is True                     # from the summary
    # No month: no badge at all (the device's season setting is off).
    assert "in_season" not in get()["items"][0]
    only = get(month=7, in_season="true")
    assert [i["title"] for i in only["items"]] == ["Strawberry shortcake"] and only["total"] == 1
    assert only["in_season"] is True
    # With a search, both apply.
    assert get(month=9, in_season="true", q="soup")["total"] == 1
    assert get(month=9, in_season="true", q="strawberry")["total"] == 1
    assert client.get("/api/feed-items", params={"month": 13}).status_code == 422


# ---------------------------------------------------------------------------
# 0277: OPML import and export (specs/rss-feeds-2-spec.md, part 4)
# ---------------------------------------------------------------------------
def _import(client, body, lang=None):
    headers = {**H, **({"X-App-Lang": lang} if lang else {})}
    data = body.encode() if isinstance(body, str) else body
    return client.post("/api/feeds/opml", headers=headers, files={"file": ("feeds.opml", data, "text/x-opml")})


def opml(outlines):
    return ('<?xml version="1.0" encoding="UTF-8"?><opml version="2.0"><head><title>Mine</title></head><body>'
            + outlines + "</body></opml>")


def test_opml_round_trip(client, web):
    web.host("one.example")
    web.host("two.example")
    body = opml('<outline text="Baking">'
                '<outline type="rss" text="One &amp; Co" xmlUrl="https://one.example/feed"/></outline>'
                '<outline type="rss" title="Two" text="ignored" xmlUrl="https://two.example/rss"/>'
                '<outline text="A folder only"/>')
    r = _import(client, body)
    assert r.status_code == 200, r.text
    assert r.json() == {"imported": [{"name": "One & Co", "url": "https://one.example/feed"},
                                     {"name": "Two", "url": "https://two.example/rss"}], "skipped": [], "skipped_more": 0}
    assert web.requests == []                       # stored without fetching
    listed = client.get("/api/feeds").json()["feeds"]
    assert {(f["name"], f["url"], f["status"]) for f in listed} == {
        ("One & Co", "https://one.example/feed", None), ("Two", "https://two.example/rss", None)}
    out = client.get("/api/feeds/opml")
    assert out.status_code == 200 and out.headers["content-type"].startswith("text/x-opml")
    assert 'filename="open-the-pantry-feeds.opml"' in out.headers["content-disposition"]
    assert b"One &amp; Co" in out.content
    for f in listed:
        client.delete(f"/api/feeds/{f['id']}", headers=H)
    assert _import(client, out.content).json()["imported"] == [
        {"name": "One & Co", "url": "https://one.example/feed"}, {"name": "Two", "url": "https://two.example/rss"}]


def test_opml_what_is_left_out(client, web):
    web.host("blog.example")
    web.host("new.example")
    web.host("nas.example", PRIVATE)
    one_feed(web, client, [{"title": "A", "link": "https://blog.example/a", "date": recent()}])
    body = opml('<outline text="Have it" xmlUrl="https://blog.example/feed"/>'
                '<outline text="New" xmlUrl="https://new.example/feed"/>'
                '<outline text="New again" xmlUrl="https://NEW.example/feed"/>'
                '<outline text="Ftp" xmlUrl="ftp://new.example/feed"/>'
                '<outline text="NAS" xmlUrl="https://nas.example/feed"/>'
                '<outline text="Nowhere" xmlUrl="https://unknown.example/feed"/>')
    got = _import(client, body).json()
    assert got["imported"] == [{"name": "New", "url": "https://new.example/feed"}]
    reasons = {s["name"]: s["error"] for s in got["skipped"]}
    assert reasons["Have it"] == "Already in your feeds."
    assert reasons["New again"] == "In the file twice."
    assert reasons["Ftp"] == "Not an http or https address."
    assert "private" in reasons["NAS"]
    assert "Nowhere" in reasons
    french = _import(client, opml('<outline text="Ftp" xmlUrl="ftp://x.example/f"/>'), lang="fr").json()
    assert french["skipped"][0]["error"] == "Pas une adresse http ou https."


def test_opml_the_50_feed_limit(client, web):
    from app import feeds
    for n in range(48):
        web.host(f"s{n}.example")
    body = opml("".join(f'<outline text="S{n}" xmlUrl="https://s{n}.example/feed"/>' for n in range(48)))
    assert len(_import(client, body).json()["imported"]) == 48
    web.host("x1.example")
    web.host("x2.example")
    web.host("x3.example")
    got = _import(client, opml("".join(f'<outline text="X{n}" xmlUrl="https://x{n}.example/feed"/>'
                                       for n in (1, 2, 3)))).json()
    assert len(got["imported"]) == 2
    assert got["skipped"] == [{"name": "X3", "url": "https://x3.example/feed", "error": feeds.TOO_MANY_FEEDS}]


def test_opml_refused_files(client):
    assert _import(client, '<?xml version="1.0"?><!DOCTYPE opml [<!ENTITY a "b">]><opml><body>'
                   '<outline xmlUrl="https://a.example/&a;"/></body></opml>').json()["detail"] == \
        "This file can't be read as OPML."
    assert _import(client, "not xml at all").json()["detail"] == "This file can't be read as OPML."
    assert _import(client, opml('<outline text="Folder"/>')).json()["detail"] == "No feeds found in this file."
    r = _import(client, b"<opml>" + b" " * 1_000_001 + b"</opml>")
    assert r.status_code == 400 and r.json()["detail"] == "This file is over 1 MB, too large for a list of feeds."
    assert _import(client, "pas du xml", lang="fr").json()["detail"] == "Ce fichier ne peut pas être lu comme OPML."


def test_an_imported_site_address_finds_its_feed(client, web):
    """Some exports list a site's address: the first refresh finds the feed
    its page names, and keeps that address."""
    web.page("https://site.example/", '<html><head><link rel="alternate" type="application/rss+xml" '
             'href="https://site.example/feed.xml"></head></html>', content_type="text/html")
    web.page("https://site.example/feed.xml", rss([{"title": "Soup", "link": "https://site.example/soup",
                                                   "date": recent()}]))
    assert _import(client, opml('<outline text="Site" xmlUrl="https://site.example/"/>')).json()["imported"]
    result = refresh(client)["feeds"][0]
    assert result["status"] == "refreshed" and result["new"] == 1
    assert client.get("/api/feeds").json()["feeds"][0]["url"] == "https://site.example/feed.xml"
    # A later refresh asks for the feed itself.
    web.requests.clear()
    refresh(client)
    assert web.urls() == ["https://site.example/feed.xml"]


def test_an_imported_site_whose_feed_is_already_listed(client, web):
    one_feed(web, client, [{"title": "A", "link": "https://blog.example/a", "date": recent()}])
    web.page("https://www.blog.example/", '<html><head><link rel="alternate" type="application/rss+xml" '
             'href="https://blog.example/feed"></head></html>', content_type="text/html")
    assert _import(client, opml('<outline text="Same" xmlUrl="https://www.blog.example/"/>')).json()["imported"]
    result = {f["name"]: f for f in refresh(client)["feeds"]}["Same"]
    assert result["status"] == "failed" and result["error"] == "Already in your feeds."
    assert len(items(client)["items"]) == 1


def test_opml_stops_looking_up_past_the_limit(client, web, monkeypatch):
    """Review-0278 #8: past the 50-feed limit no address is looked up, and
    the left-out list holds 100 with a count of the rest."""
    from app import feeds
    looked = []
    real = feeds.validate_public_url
    monkeypatch.setattr(feeds, "validate_public_url", lambda url, deadline=None: looked.append(url) or real(url, deadline))
    for n in range(160):
        web.host(f"h{n}.example")
    body = opml("".join(f'<outline text="H{n}" xmlUrl="https://h{n}.example/feed"/>' for n in range(160)))
    got = _import(client, body).json()
    assert len(got["imported"]) == 50 and len(looked) == 50
    assert len(got["skipped"]) == 100 and got["skipped_more"] == 10
    assert {s["error"] for s in got["skipped"]} == {feeds.TOO_MANY_FEEDS}


def test_rules_in_either_number_and_one_rule_per_word():
    """DeepSeek review of 0280: "giveaways" finds "giveaway"; "meal plan"
    and "meal plans" are one rule."""
    from app import feeds
    assert feeds.rule_match(["giveaways"], "Big giveaway") == "giveaways"
    assert feeds.rule_match(["story"], "Kitchen stories") == "story"
    assert feeds.rule_match(["meal plans"], "This week's meal plan") == "meal plans"
    assert feeds.clean_rules(["meal plan", "Meal Plans", "giveaway", "giveaways"]) == ["meal plan", "giveaway"]


def test_an_opml_file_far_over_the_limit_says_so(client):
    """The body limit's 413 (DeepSeek review of 0280): its message said
    "max 0 MB" for OPML's 1,000,000 bytes."""
    r = _import(client, b"<opml>" + b" " * 3_000_000 + b"</opml>")
    assert r.status_code == 413 and r.json()["detail"] == "File too large (max 1 MB)."


def test_one_item_by_id(client, web):
    """GET /api/feed-items/{id} (owner, 2026-12-06): one item as the list
    gives it, for #feeds-item-<id>; 404 for an unknown id."""
    one_feed(web, client, [{"title": "Single soup", "link": "https://blog.example/single", "date": recent()}])
    listed = by_title(items(client))["Single soup"]
    r = client.get(f"/api/feed-items/{listed['id']}")
    assert r.status_code == 200 and r.json() == listed
    assert client.get("/api/feed-items/999999").status_code == 404


def test_a_cleared_item_stays_gone(client, web):
    """GPT review of 0299: after Clear dismissed, an item can't be fetched
    by id (an old #feeds-item-<id> link), previewed or added back; a
    dismissed one still can, as the Dismissed tab allows."""
    one_feed(web, client, [{"title": "Cleared cake", "link": "https://blog.example/cleared", "date": recent()}])
    item = items(client)["items"][0]
    client.post(f"/api/feed-items/{item['id']}/dismiss", headers=H)
    assert client.get(f"/api/feed-items/{item['id']}").json()["state"] == "dismissed"
    assert client.post("/api/feed-items/clear-dismissed", headers=H).json() == {"count": 1}
    assert client.get(f"/api/feed-items/{item['id']}").status_code == 404
    for action in ("preview", "add"):
        r = client.post(f"/api/feed-items/{item['id']}/{action}", headers=H)
        assert r.status_code == 404, action
        assert r.json()["detail"] == "This item is no longer in your feeds."
    assert "https://blog.example/cleared" not in web.urls()       # nothing fetched


# ---------------------------------------------------------------------------
# Readable posts (0303): checked after a refresh; marked; left out of What
# to eat?
# ---------------------------------------------------------------------------
def _checked(**kw):
    from app import feeds
    return feeds.check_posts(sleep=lambda s: None, **kw)


def _item_row(item_id):
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        return db.get(models.FeedItem, item_id)


def _readable_feed(web, client):
    web.page("https://blog.example/good", recipe_page("Good soup"), content_type="text/html")
    web.page("https://blog.example/none", "<html><body><p>Our favourite pans.</p></body></html>",
             content_type="text/html")
    web.page("https://blog.example/busy", "busy", status=503, content_type="text/plain")
    one_feed(web, client, [{"title": t, "link": f"https://blog.example/{k}", "date": recent(n)}
                           for n, (k, t) in enumerate((("good", "Good soup"), ("none", "Pan review"),
                                                       ("busy", "Busy site")), 1)])
    return by_title(items(client))


def test_checks_mark_unreadable_posts_with_the_reason(client, web):
    got = _readable_feed(web, client)
    assert all(i["unreadable"] is None for i in got.values())          # not checked yet: no mark
    assert _checked() == 3
    got = by_title(items(client))
    assert got["Good soup"]["unreadable"] is None and _item_row(got["Good soup"]["id"]).readable is True
    assert got["Pan review"]["unreadable"]                              # the import's own reason
    assert _item_row(got["Pan review"]["id"]).readable is False
    # A busy site says nothing about the post: not marked, tried a day later.
    busy = _item_row(got["Busy site"]["id"])
    assert got["Busy site"]["unreadable"] is None and busy.readable is None and busy.checked_at is not None
    assert _checked() == 0
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        db.get(models.FeedItem, busy.id).checked_at = now_utc() - timedelta(days=2)
        db.commit()
    web.page("https://blog.example/busy", recipe_page("Busy site"), content_type="text/html")
    assert _checked() == 1 and _item_row(busy.id).readable is True
    # Neither the page nor the item's state changes: still new.
    assert {i["state"] for i in items(client)["items"]} == {"new"}


def test_checks_keep_to_their_limits(client, web, monkeypatch):
    """At most MAX_CHECKS_PER_RUN pages a run, newest first; dismissed posts
    aren't checked; a run already going makes a second return at once."""
    from app import feeds
    got = _readable_feed(web, client)
    client.post(f"/api/feed-items/{got['Busy site']['id']}/dismiss", headers=H)
    monkeypatch.setattr(feeds, "MAX_CHECKS_PER_RUN", 1)
    seen = []
    assert _checked(draft=lambda link: seen.append(link)) == 1 and seen == ["https://blog.example/good"]
    assert _checked(draft=lambda link: seen.append(link)) == 1 and seen[-1] == "https://blog.example/none"
    assert _checked(draft=lambda link: seen.append(link)) == 0             # the dismissed one stays unchecked
    assert _item_row(got["Busy site"]["id"]).checked_at is None
    with feeds._check_lock:
        assert _checked(draft=lambda link: seen.append(link)) == 0


def test_a_preview_or_add_stores_the_outcome_and_clears_the_mark(client, web):
    got = _readable_feed(web, client)
    _checked()
    pan = got["Pan review"]["id"]
    assert client.post(f"/api/feed-items/{pan}/preview", headers=H).status_code == 422
    assert _item_row(pan).readable is False
    web.page("https://blog.example/none", recipe_page("Pan review"), content_type="text/html")
    assert client.post(f"/api/feed-items/{pan}/preview", headers=H).status_code == 200
    assert _item_row(pan).readable is True and by_title(items(client))["Pan review"]["unreadable"] is None
    # Add, fetching the page itself, stores it too; an added post shows no mark.
    from app import models
    from app.database import SessionLocal
    good = got["Good soup"]["id"]
    with SessionLocal() as db:
        db.get(models.FeedItem, good).readable = False
        db.commit()
    assert client.post(f"/api/feed-items/{good}/add", headers=H).json()["result"] == "added"
    assert _item_row(good).readable is True and by_title(items(client))["Good soup"]["unreadable"] is None


def test_the_reason_is_translated(client, web):
    got = _readable_feed(web, client)
    _checked()
    fr = client.get("/api/feed-items?tab=feed", headers={"X-App-Lang": "fr"}).json()
    en = by_title(items(client))["Pan review"]["unreadable"]
    assert by_title(fr)["Pan review"]["unreadable"] != en and by_title(fr)["Pan review"]["unreadable"]
    assert got


def test_a_refresh_and_a_new_feed_start_the_checks(client, web, monkeypatch):
    from app import feeds
    started = threading.Event()
    monkeypatch.setattr(feeds, "CHECK_AFTER_REFRESH", True)
    monkeypatch.setattr(feeds, "check_posts", lambda *a, **k: started.set())
    one_feed(web, client, [{"title": "Soup", "link": "https://blog.example/soup", "date": recent()}])
    assert started.wait(5)
    started.clear()
    refresh(client)
    assert started.wait(5)


def test_rules_split_at_commas(client, no_rules):
    r = _rules(client, ["roundup, giveaway ,meal plan", "Roundups"])
    assert r.status_code == 200 and r.json()["rules"] == ["roundup", "giveaway", "meal plan"]
    # One line of many short rules is fine; one rule over the limit isn't.
    assert _rules(client, [", ".join(f"word{n}" for n in range(40))]).status_code == 200
    r = _rules(client, ["roundup, " + "x" * 61])
    assert r.status_code == 400 and r.json()["detail"] == "A rule is at most 60 characters."


# GPT and Perplexity reviews of 0303: only what answers for the post marks it.
@pytest.mark.parametrize("status,challenge,final", [
    (401, False, True), (403, False, True), (404, False, True), (410, False, True),
    (408, False, False), (429, False, False), (500, False, False), (502, False, False),
    (503, False, False), (504, False, False), (400, False, False),
    (503, True, True), (429, True, True)])
def test_which_refusals_mark_a_post(status, challenge, final):
    from app import feeds
    from app.ingestion.url_ingest import SiteRefusedError
    e = SiteRefusedError("x", host="blog.example", status=status, challenge=challenge)
    assert feeds.failure_is_final(e) is final


def test_which_other_failures_mark_a_post():
    from app import feeds
    from app.ingestion.url_ingest import (FetchTooLargeError, IncompleteRecipeError, NoRecipeFoundError,
                                          SiteUnreachableError, UrlValidationError)
    for e in (NoRecipeFoundError("none"), IncompleteRecipeError("half", None), FetchTooLargeError("big")):
        assert feeds.failure_is_final(e), e
    for e in (UrlValidationError("Could not resolve host."),
              UrlValidationError("https://blog.example/x took longer than 30 seconds to download."),
              UrlValidationError("Too many redirects, or a redirect with no Location header."),
              SiteUnreachableError("blog.example couldn't be reached."), RuntimeError("boom")):
        assert not feeds.failure_is_final(e), e


def test_a_502_marks_nothing_and_keeps_an_earlier_verdict(client, web):
    got = _readable_feed(web, client)
    web.page("https://blog.example/none", "bad gateway", status=502, content_type="text/plain")
    _checked()
    pan = _item_row(got["Pan review"]["id"])
    assert pan.readable is None and pan.checked_at is not None
    assert by_title(items(client))["Pan review"]["unreadable"] is None
    # A marked post previewed while its site is down keeps its mark.
    from app import models
    from app.database import SessionLocal
    with SessionLocal() as db:
        row = db.get(models.FeedItem, pan.id)
        row.readable, row.unreadable_reason = False, "No recipe was found on this page."
        db.commit()
    assert client.post(f"/api/feed-items/{pan.id}/preview", headers=H).status_code >= 400
    assert _item_row(pan.id).readable is False


def test_checks_take_newest_and_oldest_in_turn(client, web, monkeypatch):
    """GPT review of 0303: a backlog shrinks from its old end too, so new
    posts arriving faster than a run checks can't leave old ones unchecked."""
    from app import feeds
    one_feed(web, client, [{"title": f"Post {n}", "link": f"https://blog.example/p{n}", "date": recent(n)}
                           for n in range(1, 6)])
    monkeypatch.setattr(feeds, "MAX_CHECKS_PER_RUN", 2)
    seen = []
    _checked(draft=lambda link: seen.append(link))
    assert seen == ["https://blog.example/p1", "https://blog.example/p5"]
    _checked(draft=lambda link: seen.append(link))
    assert seen[2:] == ["https://blog.example/p2", "https://blog.example/p4"]


def test_a_stored_thumbnail_is_checked_again_on_the_way_out(client, web):
    """Mistral review: a restored backup may hold a thumbnail the refresh
    would refuse; neither the Feeds page nor What to eat? passes it on."""
    from app import models
    from app.database import SessionLocal
    one_feed(web, client, [{"title": "Soup", "link": "https://blog.example/soup", "date": recent()}])
    item_id = items(client)["items"][0]["id"]
    for bad in ("https://192.168.1.10/x.jpg", "https://localhost/x.jpg", "https://nas.local/x.jpg"):
        with SessionLocal() as db:
            db.get(models.FeedItem, item_id).thumbnail_url = bad
            db.commit()
        assert items(client)["items"][0]["thumbnail_url"] is None, bad
        assert client.get("/api/picker/random", params={"source": "feeds"}).json()["recipe"]["thumbnail_url"] is None
    with SessionLocal() as db:
        db.get(models.FeedItem, item_id).thumbnail_url = "https://img.example/x.jpg"
        db.commit()
    assert items(client)["items"][0]["thumbnail_url"] == "https://img.example/x.jpg"


# Rules switched off (0308; owner, 2026-12-11): kept, not applied.
def test_a_rule_switched_off_is_kept_but_not_applied(client, web, no_rules):
    put = lambda rules, off, fid=None: client.put(  # noqa: E731
        f"/api/feeds/{fid}/rules" if fid else "/api/feed-rules", headers=H, json={"rules": rules, "off": off})
    r = put(["roundup", "giveaway"], ["Roundups", "not a rule"])
    assert r.json() == {"rules": ["roundup", "giveaway"], "off": ["roundup"], "dismissed": 0}
    assert client.get("/api/feeds").json()["rules_off"] == ["roundup"]
    one_feed(web, client, [{"title": "Weekly roundup", "link": "https://blog.example/r", "date": recent(1)},
                           {"title": "Big giveaway", "link": "https://blog.example/g", "date": recent(2)}])
    got = by_title(items(client))
    assert "Weekly roundup" in got and "Big giveaway" not in got          # off: not applied at refresh
    # On again: new posts it matches are dismissed, as on any save.
    r = put(["roundup", "giveaway"], [])
    assert r.json()["dismissed"] == 1 and "Weekly roundup" not in by_title(items(client))
    # A feed's own list too.
    fid = client.get("/api/feeds").json()["feeds"][0]["id"]
    r = put(["pans"], ["pans"], fid)
    assert r.json()["off"] == ["pans"]
    assert client.get("/api/feeds").json()["feeds"][0]["rules_off"] == ["pans"]
    from app import feeds
    from app.database import SessionLocal
    with SessionLocal() as db:
        assert feeds.feed_rules(db, fid) == ["roundup", "giveaway"]
    put([], [], fid)


def test_off_rules_need_no_migration_for_old_bodies(client, no_rules):
    """A body without "off" (before 0308) switches every rule on."""
    assert _rules(client, ["roundup"]).json()["off"] == []
