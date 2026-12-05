import ipaddress
import json
import os
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutureTimeout
from urllib.parse import urlparse
import requests
import urllib3.exceptions
from bs4 import BeautifulSoup

from ..logging_setup import get_logger
from ..tls import get as http_get   # chains through compromised CA keys refused (tls.py)

log = get_logger("url")

# A generic/custom UA gets blocked by some recipe sites' bot filtering, and
# so does an outdated browser version. This mirrors a current desktop Chrome
# UA for compatibility; it's still an honest identification of an HTTP
# client, not spoofing a browser's behavior. CI looks up Chrome's current
# stable major at each image build (.github/scripts/chrome_major.py) and
# passes it as RECIPE_APP_CHROME_MAJOR; without it, or if it is older,
# DEFAULT_CHROME_MAJOR (stable on 2026-11-01; raise it now and then for
# builds from source).
DEFAULT_CHROME_MAJOR = 156


def chrome_major() -> int:
    raw = os.environ.get("RECIPE_APP_CHROME_MAJOR", "").strip()
    if not raw:
        return DEFAULT_CHROME_MAJOR
    if not re.fullmatch(r"\d{3}", raw):
        log.warning("RECIPE_APP_CHROME_MAJOR=%r isn't a Chrome version (3 digits); using %d",
                    raw[:20], DEFAULT_CHROME_MAJOR)
        return DEFAULT_CHROME_MAJOR
    return max(int(raw), DEFAULT_CHROME_MAJOR)


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/{chrome_major()}.0.0.0 Safari/537.36"
)


class UrlValidationError(ValueError):
    pass


# A backslash or a control character: browsers and parsers disagree on
# where the host ends ("http://127.0.0.1:8099\\@example.com/": urlparse
# reads example.com, requests connects to 127.0.0.1). Claude security
# audit of 0140, confirmed against a local server.
_UNSAFE_URL_CHARS = re.compile(r"[\\\x00-\x1f\x7f]")


_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")


def log_url(url) -> str:
    """An address for the log and for messages: scheme://host[:port]/path,
    without user:password, query or fragment, which can hold tokens or
    signed parameters (GPT review of 0156). The recipe keeps the full
    address as its source."""
    text = str(url)
    try:
        p = urlparse(text)
        host = p.hostname
        port = f":{p.port}" if p.port else ""
    except ValueError:
        host = None
    if not host:
        return re.split(r"[?#]", text, maxsplit=1)[0][:200]
    tail = "?…" if p.query or p.fragment else ""
    return f"{p.scheme}://{host}{port}{p.path[:200]}{tail}"


_URL_IN_TEXT = re.compile(r"https?://[^\s'\"<>)]+", re.IGNORECASE)
_REQUESTS_URL = re.compile(r"(with url: )([^\s?#]*)[?#]\S*")


def redact_urls(text) -> str:
    """A message for the log with every address in it as log_url() gives
    it, and the query dropped from requests' "with url: /path?…" (review of
    0158: 0157 missed these). What the person is shown keeps the links."""
    text = _URL_IN_TEXT.sub(lambda m: log_url(m.group(0)), str(text))
    return _REQUESTS_URL.sub(r"\1\2?…", text)


def _request_host(url: str) -> str | None:
    """The host requests will connect to: read by urllib3 from the URL as
    requests prepares it, not by urlparse."""
    import urllib3
    try:
        return urllib3.util.parse_url(requests.Request("GET", url).prepare().url).host
    except Exception:
        log.info("URL not parsed by requests: %r", log_url(url), exc_info=True)
        return None


# Name lookups for link imports, so one can be given up on at the fetch's
# deadline (socket.getaddrinfo has no timeout of its own; the system
# resolver's can be much longer). A lookup given up on finishes in its
# thread; four threads at most (GPT review of 0156).
_DNS_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="url-dns")


def _resolve(host: str, deadline: float | None):
    future = _DNS_POOL.submit(socket.getaddrinfo, host, None)
    remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
    try:
        return future.result(timeout=remaining)
    except _FutureTimeout:
        future.cancel()
        log.warning("Looking up %s took longer than the fetch allows (%s seconds)", host, TOTAL_FETCH_SECONDS)
        raise SiteUnreachableError(f"Looking up {host} took too long. Check the address, or try again later.")


def validate_public_url(url: str, deadline: float | None = None) -> str:
    """Reject URLs that resolve to private/loopback/link-local/reserved
    addresses, and return the checked address to connect to. This endpoint
    has no auth in front of it, so without this check it could be used as
    an SSRF proxy against internal network services or cloud metadata
    endpoints (169.254.169.254 etc). Runs before any fetch is attempted.

    The host is the one requests will connect to (both parsers must agree),
    and safe_get connects to the address returned here rather than looking
    the name up again: a name that answers with a public address for the
    check and a private one for the connection (DNS rebinding) reaches
    nothing (Claude security audit of 0140; the gap had been accepted as
    a LAN-only risk, but the URLs come from emails and imported pages)."""
    if _UNSAFE_URL_CHARS.search(url):
        raise UrlValidationError("The address contains a backslash or a control character.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise UrlValidationError("Only http/https URLs are supported.")
    if not parsed.hostname:
        raise UrlValidationError("URL has no hostname.")
    host = (_request_host(url) or "").strip("[]").lower()
    # requests sends a Unicode name in its IDNA form ("café.example" as
    # xn--caf-dma.example), urlparse keeps it as typed: compared, and looked
    # up, in that form (review of 0158: such names were refused).
    expected = parsed.hostname.lower()
    if not expected.isascii():
        try:
            import idna
            expected = idna.encode(expected, uts46=True).decode("ascii")
        except (idna.IDNAError, UnicodeError):
            raise UrlValidationError("The address's host isn't a valid name.")
    if host != expected:
        raise UrlValidationError("The address's host is ambiguous.")

    try:
        addrinfo = _resolve(host, deadline)
    except socket.gaierror:
        raise UrlValidationError("Could not resolve host.")

    addresses = []
    for _family, _, _, _, sockaddr in addrinfo:
        ip = ipaddress.ip_address(sockaddr[0].split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        # is_global rather than a list of is_private / is_loopback / ...:
        # the list missed 100.64.0.0/10 (carrier-grade NAT, which Tailscale
        # uses, 100.100.100.100 included) and similar non-public ranges.
        # NAT64 (64:ff9b::/96, RFC 6052): Python counts it as global, but a
        # NAT64 gateway turns 64:ff9b::7f00:1 into 127.0.0.1. Judged by the
        # IPv4 address inside (DeepSeek audit of 0143). A network-specific
        # NAT64 prefix can't be recognised from the address alone; there,
        # the name's own A record is also answered (getaddrinfo returns
        # both), and any private answer refuses the link (GPT review of
        # 0147). An IPv6-only server behind such a prefix isn't covered.
        judged = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip.version == 6 and ip in _NAT64 else ip
        if not judged.is_global or judged.is_multicast:
            raise UrlValidationError("URLs resolving to private/internal network addresses aren't allowed.")
        addresses.append(str(ip))
    if not addresses:
        raise UrlValidationError("Could not resolve host.")
    return addresses[0]


MAX_REDIRECTS = 5


# A recipe page is well under 1 MB; photos are capped at 20 MB by the caller.
MAX_PAGE_BYTES = 10 * 1024 * 1024
# Whole-request budget. requests' timeout applies per read, so a server
# trickling one byte every 14 seconds could otherwise hold a worker forever.
TOTAL_FETCH_SECONDS = 30


class NoRecipeFoundError(UrlValidationError):
    """The page loaded but held no recipe the app could read. Already
    logged in detail (what was found on the page) where it's raised."""


class IncompleteRecipeError(UrlValidationError):
    """The page gave a recipe without ingredients or without steps. Carries
    the partial result, so the single-URL screen can still offer it."""

    def __init__(self, message: str, result=None):
        super().__init__(message)
        self.result = result


def missing_parts(result) -> list[str]:
    missing = []
    if not result.ingredients:
        missing.append("ingredients")
    if not result.steps:
        missing.append("steps")
    return missing


def require_complete(result):
    """Raises IncompleteRecipeError unless the result has both ingredients
    and steps. A half recipe is treated as a failed import: the way to get
    all of it is a PDF of the page, made in the browser."""
    missing = missing_parts(result)
    if missing:
        what = " or ".join(missing)
        raise IncompleteRecipeError(
            f"This page didn't give a complete recipe (no {what} found). "
            "Save the page as a PDF and add that instead.", result)
    return result


class SiteRefusedError(UrlValidationError):
    """The site answered with an error status (often a bot check). host,
    status, and challenge (a Cloudflare check page) for callers with their
    own wording (feeds.py)."""

    def __init__(self, message: str, host: str = "", status: int = 0, challenge: bool = False):
        super().__init__(message)
        self.host, self.status, self.challenge = host, status, challenge


class FetchTooLargeError(UrlValidationError):
    pass


class SiteUnreachableError(UrlValidationError):
    """The site couldn't be reached or didn't answer: a plain sentence for
    the screen, the requests error kept as __cause__ and in the log. Was
    requests' own text ("HTTPSConnectionPool(host=...): Read timed out.")."""


def _unreachable(host: str, e: Exception, timeout) -> SiteUnreachableError:
    # ConnectTimeout and ReadTimeout; urllib3's own when the body was being
    # read (those were not caught at all: the page showed a server error).
    if isinstance(e, (requests.Timeout, urllib3.exceptions.TimeoutError)):
        return SiteUnreachableError(
            f"{host} didn't answer within {timeout} seconds; some sites only answer web browsers. "
            "Save the page as a PDF or take a screenshot, and add that instead.")
    if isinstance(e, requests.exceptions.SSLError):
        return SiteUnreachableError(f"{host}'s security certificate couldn't be verified, so the page wasn't fetched.")
    if isinstance(e, requests.ConnectionError):
        return SiteUnreachableError(f"Couldn't connect to {host}. Check the address, or try again later.")
    return SiteUnreachableError(f"{host} couldn't be reached. Try again later.")


def _read_limited(resp, url: str, max_bytes: int, deadline: float) -> bytes:
    import time as _time
    declared = resp.headers.get("Content-Length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        resp.close()
        raise FetchTooLargeError(f"{log_url(url)} is {int(declared) // 1048576} MB; the limit is {max_bytes // 1048576} MB.")

    def _read_chunk():
        # iter_content(64 KB) blocks until a full 64 KB chunk has arrived,
        # so a server trickling a byte at a time defeats the deadline check
        # below by never completing one -- read1 returns as soon as any
        # data at all is available. decode_content=True matches what
        # iter_content did (transparent gzip/deflate); a plain file-like
        # object (as tests use) doesn't take that argument.
        try:
            return resp.raw.read1(64 * 1024, decode_content=True)
        except TypeError:
            return resp.raw.read1(64 * 1024)

    chunks, total = [], 0
    while True:
        if _time.monotonic() > deadline:
            resp.close()
            raise UrlValidationError(f"{log_url(url)} took longer than {TOTAL_FETCH_SECONDS} seconds to download.")
        chunk = _read_chunk()
        if not chunk:
            # The connection is shut down at the deadline (tls.py), which a
            # read sees as the end of the page: not a complete one.
            if _time.monotonic() >= deadline:
                resp.close()
                raise UrlValidationError(f"{log_url(url)} took longer than {TOTAL_FETCH_SECONDS} seconds to download.")
            break
        total += len(chunk)
        if total > max_bytes:
            resp.close()
            raise FetchTooLargeError(f"{log_url(url)} is larger than {max_bytes // 1048576} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def safe_get(url: str, timeout: int = 15, max_bytes: int = MAX_PAGE_BYTES,
             deadline: float | None = None, extra_headers: dict | None = None,
             user_agent: str | None = None) -> requests.Response:
    """requests.get()'s default (allow_redirects=True) follows redirects
    without re-validating them -- a page could return a 302 to
    169.254.169.254 or an internal address, completely bypassing
    validate_public_url's check on the *original* URL. This validates
    every hop before following it, not just the first one.

    Every page fetch in URL ingestion goes through here. recipe_scrapers
    used to be called with scrape_me(url), which fetches the page with its
    own HTTP client -- so the most common path skipped these checks, and a
    public URL redirecting to a LAN address would have been followed. It
    now gets the HTML this function already fetched (see ingest_url).

    Each hop connects to the address validate_public_url checked (tls.get's
    pin), so the name isn't looked up a second time (DNS rebinding).

    TOTAL_FETCH_SECONDS covers the whole fetch: every lookup, connection
    and wait for headers gets what's left of it, not a full `timeout` each
    (GPT review of 0156: they used to be outside it).

    extra_headers go with every hop beside the User-Agent: a feed's Accept
    and its conditional GET (feeds.py). A 304 comes back as the response,
    like any status under 400. user_agent: feeds name themselves (feeds.py
    FEED_USER_AGENT); pages are asked for as a browser (0153)."""
    if deadline is None:
        deadline = time.monotonic() + TOTAL_FETCH_SECONDS
    headers = {**(extra_headers or {}), "User-Agent": user_agent or USER_AGENT}
    current_url = url
    for _ in range(MAX_REDIRECTS + 1):
        host = requests.compat.urlparse(current_url).hostname or log_url(current_url)
        address = validate_public_url(current_url, deadline)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            log.warning("GET %s: the %s-second budget ran out", log_url(current_url), TOTAL_FETCH_SECONDS)
            raise SiteUnreachableError(
                f"{host} didn't answer within {TOTAL_FETCH_SECONDS} seconds; some sites only answer web browsers. "
                "Save the page as a PDF or take a screenshot, and add that instead.")
        hop_timeout = min(timeout, remaining)
        try:
            # stream=True: the body is read by _read_limited, which stops at
            # max_bytes and at the overall deadline, instead of requests
            # loading the whole response into memory first.
            resp = http_get(current_url, headers=headers, timeout=hop_timeout,
                            allow_redirects=False, stream=True, pin=address, deadline=deadline)
            # The body read so far becomes the response's content (requests
            # keeps it in _content; .text and .content read it from there).
            # Then the connection is closed here rather than left to garbage
            # collection (DeepSeek review of 0096).
            try:
                resp._content = _read_limited(resp, current_url, max_bytes, deadline)
            finally:
                resp.close()
        except (requests.RequestException, urllib3.exceptions.HTTPError) as e:
            log.warning("GET %s failed: %s: %s", log_url(current_url), type(e).__name__, redact_urls(e))
            # Whatever the error says, a connection shut down at the deadline
            # (tls.py) ended because the budget did.
            ran_out = time.monotonic() >= deadline
            raise _unreachable(host, requests.Timeout() if ran_out else e,
                               timeout if hop_timeout == timeout and not ran_out else TOTAL_FETCH_SECONDS) from e
        except UrlValidationError as e:
            log.warning("GET %s stopped: %s", log_url(current_url), e)
            raise
        log.info("GET %s -> %s (%s bytes, %s)", log_url(current_url), resp.status_code,
                 len(resp.content), resp.headers.get("Content-Type", "?"))
        if resp.is_redirect or resp.is_permanent_redirect:
            next_url = resp.headers.get("Location")
            if not next_url:
                break
            current_url = requests.compat.urljoin(current_url, next_url)
            log.info("  redirect -> %s", log_url(current_url))
            continue
        if resp.status_code >= 400:
            # Bot-protection pages (Cloudflare etc.) answer 403/503 with an
            # HTML challenge. Its <title> says which, so log it. One line:
            # it's the site's answer, not a fault in the app, so no traceback.
            title = _page_title(resp.text)
            log.warning("GET %s refused: HTTP %s, page title %r, server %r", log_url(current_url),
                        resp.status_code, title, resp.headers.get("Server"))
            # Cloudflare marks its check pages (cf-mitigated: challenge);
            # older ones only by their title.
            challenge = (resp.headers.get("cf-mitigated", "").lower() == "challenge"
                         or (title or "").strip().lower() in ("just a moment...", "attention required! | cloudflare"))
            if resp.status_code in (401, 403, 429, 503):
                raise SiteRefusedError(
                    f"{host} refused the request (HTTP {resp.status_code}). Sites with a bot check do this; "
                    "save the page as a PDF or take a screenshot, and add that instead.",
                    host=host, status=resp.status_code, challenge=challenge)
            raise SiteRefusedError(f"{host} answered with HTTP {resp.status_code}.",
                                   host=host, status=resp.status_code, challenge=challenge)
        return resp
    raise UrlValidationError("Too many redirects, or a redirect with no Location header.")


def _page_title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.IGNORECASE | re.DOTALL)
    return re.sub(r"\s+", " ", m.group(1)).strip()[:120] if m else ""


class UrlIngestResult:
    def __init__(self, title, ingredients, steps, servings=None, prep_time=None,
                 cook_time=None, total_time=None, image_url=None, raw_text="",
                 method=""):
        self.title = title
        self.ingredients = ingredients  # list[str] raw lines
        self.steps = steps  # list[str] raw lines
        # Capped like the Servings field (schemas.SERVINGS_MAX): a site's
        # long yield text would otherwise make the save fail.
        self.servings = (str(servings).strip()[:100].strip() or None) if servings else None
        self.prep_time = prep_time
        self.cook_time = cook_time
        self.total_time = total_time
        self.image_url = image_url
        self.raw_text = raw_text
        self.method = method  # which extraction path succeeded, for debugging/UI
        # The page's own address, after any redirects (set by ingest_url).
        # An emailed newsletter link is usually a click-tracking redirect
        # that can expire; this is the address worth keeping.
        self.final_url = None


def _try_recipe_scrapers(url: str, html: str):
    """recipe_scrapers over HTML that safe_get() already fetched -- never
    scrape_me(), which does its own unguarded fetch. supported_only=False
    keeps the old two-step behaviour in one call: the site-specific parser
    for domains the library knows, generic schema.org guessing for the
    rest."""
    try:
        from recipe_scrapers import scrape_html
    except ImportError:
        return None
    try:
        scraper = scrape_html(html, org_url=url, supported_only=False)
    except Exception as e:
        log.info("recipe-scrapers: no scraper for %s: %s: %s", log_url(url), type(e).__name__, redact_urls(e))
        return None

    try:
        ingredients = scraper.ingredients()
        instructions = scraper.instructions()
        steps = [s.strip() for s in instructions.split("\n") if s.strip()]
        image_url = None
        try:
            image_url = scraper.image()
        except Exception:
            log.debug("_try_recipe_scrapers: caught error, continuing", exc_info=True)
            pass
        servings = None
        try:
            # yields() returns None when the page has no yield; str() of
            # that stored the word "None", shown as "Servings: None".
            y = scraper.yields()
            servings = str(y).strip() if y else None
        except Exception:
            log.debug("_try_recipe_scrapers: caught error, continuing", exc_info=True)
            pass
        # Minutes, or None/0 when the page has none (str(None) stored
        # "None"). Prep and cook were dropped, only the total kept (import
        # corpus case p001).
        def minutes(name):
            try:
                v = getattr(scraper, name)()
            except Exception:
                log.debug("_try_recipe_scrapers: no %s, continuing", name, exc_info=True)
                return None
            return str(v) if v else None

        return UrlIngestResult(
            title=scraper.title(),
            ingredients=ingredients,
            steps=steps,
            servings=servings,
            prep_time=minutes("prep_time"),
            cook_time=minutes("cook_time"),
            total_time=minutes("total_time"),
            image_url=image_url,
            raw_text=instructions,
            method="recipe-scrapers",
        )
    except Exception as e:
        log.info("recipe-scrapers: parse failed for %s: %s: %s", log_url(url), type(e).__name__, redact_urls(e))
        return None


# Sections inside sections deeper than this are left out: a page nesting
# them thousands deep hit Python's recursion limit, and the whole JSON-LD
# tier was skipped (DeepSeek review of 0143; _recipe_items stops at 6).
MAX_INSTRUCTION_DEPTH = 20     # lists and objects each count: 20 is sections nested about 9 deep


_BLOCK_END = re.compile(r"<\s*(?:br|/p|/li|/div|/h[1-6])\b[^>]*>", re.IGNORECASE)


def _ld_text(value, numbers: bool = False):
    """A JSON-LD text field as plain text, or None: a string (or the first
    string of a list; a number only when `numbers`), with HTML tags and
    entities removed and spaces collapsed, as recipe-scrapers does. Pages
    put lists, numbers and markup where text belongs (Claude review of
    0155: a list as the name gave a 500)."""
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str) and v.strip()), None)
    if numbers and isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    if "<" in value or "&" in value:
        value = BeautifulSoup(_BLOCK_END.sub(" ", value), "html.parser").get_text()
    value = re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()
    return value or None


def _ld_lines(value) -> list[str]:
    """A text that may hold several lines (an instructions string)."""
    if not isinstance(value, str):
        return []
    return [t for t in (_ld_text(line) for line in value.split("\n")) if t]


def _flatten_instructions(node, depth: int = 0) -> list[str]:
    """recipeInstructions as a flat list of step texts.

    Sites group steps into HowToSection objects ("For the dough", "For the
    filling"), each holding its own HowToStep list in itemListElement. Only
    the section's name used to be kept, so the steps came back as
    ['For the dough'] with everything inside it dropped. Sections now keep
    their heading as a step ending in ":" -- the same way ingredient
    sub-headings read -- followed by their steps.
    """
    if depth > MAX_INSTRUCTION_DEPTH:
        return []
    if isinstance(node, str):
        return _ld_lines(node)
    if isinstance(node, list):
        out = []
        for item in node:
            out.extend(_flatten_instructions(item, depth + 1))
        return out
    if isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        children = node.get("itemListElement")
        if "HowToSection" in kinds or (children and not node.get("text")):
            heading = _ld_text(node.get("name")) or ""
            inner = _flatten_instructions(children if isinstance(children, (list, dict)) else [], depth + 1)
            return ([heading.rstrip(":") + ":"] if heading and inner else []) + inner
        return _ld_lines(node.get("text") if isinstance(node.get("text"), str) else node.get("name"))
    return []


def _try_json_ld(html: str):
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "{}")
        except (json.JSONDecodeError, TypeError):
            log.debug("_try_json_ld: caught error, continuing", exc_info=True)
            continue

        candidates = data if isinstance(data, list) else [data]
        # Some sites nest the Recipe inside an @graph array.
        expanded = []
        for c in candidates:
            if isinstance(c, dict) and isinstance(c.get("@graph"), list):
                expanded.extend(c["@graph"])
            else:
                expanded.append(c)
        # Or under a WebPage's mainEntity / mainEntityOfPage (some CMSes;
        # DeepSeek review of 0132).
        for c in list(expanded):
            if isinstance(c, dict):
                for key in ("mainEntity", "mainEntityOfPage"):
                    inner = c.get(key)
                    expanded.extend(inner if isinstance(inner, list) else [inner])

        for item in expanded:
            if not isinstance(item, dict):
                continue
            item_type = item.get("@type", "")
            types = item_type if isinstance(item_type, list) else [item_type]
            if "Recipe" not in types:
                continue

            title = _ld_text(item.get("name"), numbers=True) or "Untitled Recipe"

            raw_ingredients = item.get("recipeIngredient") or item.get("ingredients") or []
            if isinstance(raw_ingredients, str):
                raw_ingredients = [raw_ingredients]
            if not isinstance(raw_ingredients, list):
                raw_ingredients = []
            # Text items only: an empty or numeric one crashed the parser.
            ingredients = [t for t in (_ld_text(i) for i in raw_ingredients if isinstance(i, str)) if t]

            instructions = item.get("recipeInstructions", [])
            steps = []
            if isinstance(instructions, str):
                steps = _ld_lines(instructions)
            elif isinstance(instructions, (list, dict)):
                steps = _flatten_instructions(instructions)

            image = item.get("image")
            if isinstance(image, list):
                image = image[0] if image else None
            if isinstance(image, dict):
                image = image.get("url")
            image_url = image.strip() if isinstance(image, str) and image.strip() else None

            servings = item.get("recipeYield")
            if isinstance(servings, list):
                servings = servings[0] if servings else None

            def _time(key, item=item):      # this item's, bound now (ruff B023)
                return _ld_text(item.get(key))

            return UrlIngestResult(
                title=title,
                ingredients=ingredients,
                steps=steps,
                servings=_ld_text(servings, numbers=True),
                prep_time=_time("prepTime"),
                cook_time=_time("cookTime"),
                total_time=_time("totalTime"),
                image_url=image_url,
                raw_text="\n".join(steps),
                method="json-ld",
            )
    return None


def _try_heuristic_html(html: str):
    """Last-resort fallback for pages with no structured data. Strips boilerplate
    with a readability-style pass, then looks for headings matching
    'ingredients' / 'instructions' and grabs the following list/paragraph content."""
    soup = BeautifulSoup(html, "html.parser")

    title_tag = soup.find("h1") or soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else "Untitled Recipe"

    ingredients = _collect_after_heading(soup, HTML_INGREDIENTS_HEADING)
    steps = _collect_after_heading(soup, HTML_STEPS_HEADING)

    if not ingredients and not steps:
        return None

    og_image = soup.find("meta", property="og:image")
    image_url = og_image["content"] if og_image and og_image.get("content") else None

    return UrlIngestResult(
        title=title,
        ingredients=ingredients,
        steps=steps,
        image_url=image_url,
        raw_text="\n".join(steps),
        method="heuristic-html",
    )


# Section headings on a page without structured data, English and French
# (the same words the PDF/photo rules know, segment.HEADING_STEPS).
# "Ingrédients" and "Préparation" weren't recognised: a French page with
# no recipe markup gave nothing at all (import corpus case p002, 0123).
HTML_INGREDIENTS_HEADING = r"\bingr[eé]dients?\b"
HTML_STEPS_HEADING = (r"\b(?:instructions?|directions?|method|steps?|preparation|pr[eé]paration|[eé]tapes?|"
                      r"m[eé]thode|marche\s+[aà]\s+suivre|directives?|proc[eé]dure)\b")
# "Temps de préparation : 20 min", "Prep time 15 minutes": a time, not
# the section ("Ingredients (for 4)" still is one).
_NOT_A_SECTION = re.compile(r"\b(?:temps|times?|min|minutes?|h|hrs?|hours?|heures?)\b", re.IGNORECASE)


def _collect_after_heading(soup, pattern):
    heading_re = re.compile(pattern, re.IGNORECASE)
    results = []
    for heading in soup.find_all(re.compile("^h[1-6]$")):
        text = heading.get_text(" ", strip=True)
        if heading_re.search(text) and not _NOT_A_SECTION.search(text) and len(text) <= 60:
            sib = heading.find_next_sibling()
            while sib and sib.name in ("ul", "ol", "p", "div"):
                if sib.name in ("ul", "ol"):
                    results.extend(li.get_text(strip=True) for li in sib.find_all("li"))
                    sib = sib.find_next_sibling()
                    break
                elif sib.name == "p":
                    results.append(sib.get_text(strip=True))
                    sib = sib.find_next_sibling()
                else:
                    sib = sib.find_next_sibling()
            if results:
                break
    return [r for r in results if r]


def ingest_url(url: str, user_agent: str | None = None) -> UrlIngestResult:
    """
    Fetches the page through the guarded client, then parse_html().
    Raises NoRecipeFoundError if no tier finds a recipe. Doesn't check
    completeness: see require_complete(). user_agent: a feed item's page
    is asked for as the feed was (feeds.FEED_USER_AGENT); otherwise as a
    browser.
    """
    # One budget for the check's lookup and the whole fetch.
    deadline = time.monotonic() + TOTAL_FETCH_SECONDS
    validate_public_url(url, deadline)  # SSRF guard -- must run before any fetch, see above

    # One fetch, through the guarded client, shared by all three tiers.
    resp = safe_get(url, deadline=deadline, user_agent=user_agent)
    result = parse_html(resp.text, url, status=resp.status_code)
    result.final_url = resp.url or url
    # A page's photo given as "/img/x.jpg" is relative to the page: it
    # failed the link check ("Only http/https"), so no photo (review of
    # 0158).
    if isinstance(result.image_url, str) and result.image_url.strip():
        from urllib.parse import urljoin
        result.image_url = urljoin(result.final_url, result.image_url.strip())
    return result


def parse_html(html: str, url: str, status=None) -> UrlIngestResult:
    """
    The recipe in a page already fetched, three tiers, no LLM:
      1. recipe-scrapers (100+ site-specific parsers)
      2. schema.org JSON-LD (covers most other sites with structured data)
      3. heuristic HTML scrape (best-effort fallback, needs manual review)
    url is the page's address (recipe-scrapers picks its parser by domain);
    nothing is fetched. Separate from ingest_url so a saved page can be
    read again (the import corpus, app/corpus.py).
    """
    for name, attempt in (("recipe-scrapers", lambda: _try_recipe_scrapers(url, html)),
                          ("json-ld", lambda: _try_json_ld(html)),
                          ("heuristic", lambda: _try_heuristic_html(html))):
        try:
            result = attempt()
        except Exception:
            log.exception("%s: crashed on %s", name, log_url(url))
            result = None
        if result:
            log.info("%s: got %r from %s (%d ingredients, %d steps)", name, result.title, log_url(url),
                     len(result.ingredients or []), len(result.steps or []))
            return result
        log.info("%s: nothing usable on %s", name, log_url(url))

    # Enough about the page to tell "blocked" from "no recipe markup" from
    # "recipe markup we can't read", without logging the page itself.
    ld_types = re.findall(r'"@type"\s*:\s*"?\[?\s*"([A-Za-z]+)"', html)
    log.warning(
        "No recipe extracted from %s: HTTP %s, %d bytes, title %r, %d ld+json blocks, "
        "@types seen %s, 'Recipe' in page: %s",
        log_url(url), status, len(html), _page_title(html),
        html.count("application/ld+json"), sorted(set(ld_types))[:12], "Recipe" in html,
    )
    raise NoRecipeFoundError(
        "Couldn't find a recipe on this page. Save the page as a PDF and add that instead."
    )
