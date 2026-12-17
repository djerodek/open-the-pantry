import codecs
import os
import re
import uuid
from email.utils import parseaddr
from urllib.parse import urlsplit

from .completeness import missing_parts as missing_sections
from .pdf_read import PdfTooLargeError, extract_pdf_text
from .document_read import DocumentError, document_kind, extract_document_text
from .segment import segment_raw_text
from .image_ingest import ingest_image
from .url_ingest import ingest_url, log_url, redact_urls, require_complete, UrlValidationError, NoRecipeFoundError, IncompleteRecipeError, SiteRefusedError, \
    SiteUnreachableError
from .ingredient_parser import parse_ingredient_block
from .tagger import suggest_tags
from ..file_validation import MAX_UPLOAD_BYTES, validate_and_save_pdf_bytes, validate_and_save_image_bytes
from ..logging_setup import get_logger
from .. import originals

log = get_logger("email")

URL_RE = re.compile(r'https?://[^\s<>"\')]+')
MAX_URL_CHARS = 2_000

# Footers that mail apps add to every message. Outlook's carries a link
# ("Get Outlook for iOS<https://aka.ms/o0ukef>"), so an email that is just
# a recipe link arrived with two links and the link step was skipped.
CLIENT_FOOTER_RE = re.compile(
    r"^\s*(get outlook for (ios|android)|sent from (my |outlook|yahoo|mail for windows|gmail|samsung|proton)).*$",
    re.IGNORECASE | re.MULTILINE,
)

# Links never followed (owner, 2026-11-25): social profiles, mail-app and
# short-link hosts, newsletter senders' tracking hosts, and unsubscribe /
# view-in-browser / preference links. Signatures without a "-- " line and
# newsletter footers are otherwise just text with links in it; these are
# the links they carry. A personal site in a signature isn't on the list:
# it's tried, and fails as "no recipe" in the reply.
FOOTER_HOSTS = (
    "facebook.com", "fb.com", "instagram.com", "x.com", "twitter.com", "linkedin.com", "tiktok.com",
    "threads.net", "aka.ms", "list-manage.com", "mailchi.mp", "mcusercontent.com", "sendgrid.net",
    "rs6.net", "klclick.com", "klclick1.com", "klclick2.com", "klclick3.com",
)
FOOTER_WORDS = ("unsubscribe", "optout", "opt-out", "view-in-browser", "viewinbrowser", "view_in_browser",
                "email-preferences", "email_preferences", "manage-preferences")


def _same_site(host: str, domain: str) -> bool:
    """One is the other or a subdomain of it: mail.example.com and
    www.example.com both go with example.com. Never a bare suffix such as
    co.uk, since neither side is one."""
    return host == domain or host.endswith("." + domain) or domain.endswith("." + host)


def sender_domain(msg) -> str:
    """The From address's domain, lower case; "" when there's none."""
    address = parseaddr(str(msg.get("From", "")))[1]
    return address.rpartition("@")[2].lower().rstrip(".").removeprefix("www.") if "@" in address else ""


def is_footer_link(url: str, sender: str = "") -> bool:
    """`sender`: the From address's domain. A link to the sender's own site
    is their signature's (owner, 2026-11-25: a work signature's company link
    was tried as a recipe in every email). The From line can be forged; the
    worst it does is leave one link out."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    host = host.removeprefix("www.")
    if any(host == h or host.endswith("." + h) for h in FOOTER_HOSTS):
        return True
    if sender and host and _same_site(host, sender):
        return True
    if host in ("youtube.com", "m.youtube.com") and re.match(r"/(@|channel/|c/|user/)", parsed.path):
        return True      # a channel page, not a video
    return any(w in f"{parsed.path}?{parsed.query}".lower() for w in FOOTER_WORDS)


# At most this many links are tried, in order, stopping at the first that
# yields a recipe. A newsletter with dozens of links shouldn't trigger
# dozens of fetches. With more, none is tried (the body is still read as a
# recipe): such an email is usually a newsletter, whose first links are
# "view in browser" and tracking links. Fetching those tells the sender the
# email was opened, and uses up the tries on pages without a recipe. (A
# review of 0180 proposed trying the first 3; kept as it is.)
MAX_LINKS_TRIED = 3


def strip_client_boilerplate(text: str) -> str:
    """Drop mail-app footers and anything after a standard "-- " signature
    delimiter, so neither contributes links or stray "ingredient" lines."""
    text = re.split(r"(?m)^-- ?$", text, maxsplit=1)[0]
    return CLIENT_FOOTER_RE.sub("", text)


# An inline image (one without an explicit "attachment" disposition) must
# be at least this long on its longer side to count as a recipe photo.
# Apple Mail -- iPhone and Mac -- marks every photo and PDF it sends as
# "inline", so inline parts can't simply be skipped; this is what separates
# a photo from a signature logo or newsletter banner. 640 px is iOS Mail's
# "Medium" size, the smallest that OCRs usefully; signature graphics sit
# well under it, and email templates are 600 px wide.
MIN_INLINE_PHOTO_EDGE = 640

SUPPORTED_IMAGE_NOTE = "JPEG, PNG, GIF or WebP"


def _decode(payload: bytes, charset: str | None) -> str:
    """A text part's bytes as text. A charset Python doesn't know
    ("unknown-8bit", "x-user-defined", both seen in real mail) is read as
    UTF-8 rather than failing the whole email (Claude review round 13)."""
    try:
        codecs.lookup(charset or "utf-8")
        return payload.decode(charset or "utf-8", errors="replace")
    except LookupError:
        # Unknown, or a codec that isn't a text encoding ("base64", "hex",
        # "rot13": codecs.lookup knows them, bytes.decode refuses them;
        # Claude review round 14).
        log.info("Email: charset %r isn't a text encoding Python knows, read as UTF-8", charset)
        return payload.decode("utf-8", errors="replace")


def _leaf_parts(msg):
    """Yield every non-multipart part of a message."""
    if msg.is_multipart():
        for sub in msg.get_payload():
            yield from _leaf_parts(sub)
    else:
        yield msg


def _image_size(payload: bytes):
    """(width, height) from the image header, or None if Pillow can't read
    it. Header only -- no pixel decode, so a huge photo costs nothing."""
    # Magic bytes first, and only the four formats the app accepts: this
    # runs on images from inbound email before any other validation, and a
    # bare Image.open() would hand them to every decoder Pillow has.
    from ..file_validation import IMAGE_FORMATS, detect_image_ext
    if detect_image_ext(payload[:16]) is None:
        return None
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(payload), formats=IMAGE_FORMATS) as im:
            return im.size
    except Exception:
        log.debug("_image_size: caught error, continuing", exc_info=True)
        return None


def _html_to_text(html: str) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "head"]):
        tag.decompose()
    for br in soup.find_all(["br"]):
        br.replace_with("\n")
    for block in soup.find_all(["p", "div", "li", "tr", "h1", "h2", "h3", "h4"]):
        block.append("\n")
    # Links whose visible text isn't the URL (a "Share -> Mail" from an app
    # often looks like this) would otherwise lose the address entirely.
    for a in soup.find_all("a", href=True):
        if a["href"].startswith(("http://", "https://")) and a["href"] not in a.get_text():
            a.append(f" {a['href']}")
    text = soup.get_text()
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.strip() for line in text.splitlines()))


def extract_email_parts(msg) -> dict:
    """Pulls out a PDF, an image, the body text, and any http(s) URLs in
    that body from a parsed email.message.Message.

    Which parts count as attachments:
      * anything with Content-Disposition: attachment;
      * a PDF with a filename, whatever its disposition;
      * an inline image with a filename, if it is photo-sized
        (MIN_INLINE_PHOTO_EDGE).
    The previous rule accepted only "attachment". Apple Mail marks photos and
    PDFs "inline", so everything sent from an iPhone was silently ignored.
    That rule came from a real problem -- signature logos being OCR'd -- and
    the size floor still covers it: a logo is small, a recipe photo isn't.

    One PDF and one image are used. Explicit attachments win; among inline
    images the largest wins, so a banner that clears the size floor can't
    beat the actual photo.

    `skipped` lists what was seen and not used, with the reason, so a
    failure notice can say "ignored IMG_0412.HEIC: not JPEG, PNG..." instead
    of "no attachment found".
    """
    pdf_bytes = None
    pdf_name = None
    doc_bytes = None
    doc_name = None
    image_bytes = None
    image_name = None
    inline_images = []  # (pixels, name, payload)
    body_text = ""
    html_text = ""
    skipped = []

    for part in _leaf_parts(msg):
        content_type = part.get_content_type()
        disposition = str(part.get("Content-Disposition") or "").lower()
        explicit = disposition.startswith("attachment") or "attachment" in disposition.split(";")[0]
        filename = _filename(part)
        is_file = explicit or bool(filename)

        is_pdf = content_type == "application/pdf" or (
            content_type == "application/octet-stream" and (filename or "").lower().endswith(".pdf")
        )

        if is_file and is_pdf:
            payload = part.get_payload(decode=True)
            if payload and pdf_bytes is None:
                pdf_bytes, pdf_name = payload, filename or "PDF"
            continue

        # A Word, text or Markdown attachment (owner, 2026-11-18: the Document
        # button's files by email too). What it really is comes from its
        # bytes when it's read; the type or name only picks it out here.
        if is_file and _is_document_part(content_type, filename):
            payload = part.get_payload(decode=True)
            if payload and doc_bytes is None:
                doc_bytes, doc_name = payload, filename or content_type
            continue

        if is_file and content_type.startswith("image/"):
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            label = filename or content_type
            if explicit:
                if image_bytes is None:
                    image_bytes, image_name = payload, label
                continue
            size = _image_size(payload)
            if size is None:
                skipped.append(f"{label}: not a supported image ({SUPPORTED_IMAGE_NOTE})")
                continue
            if max(size) < MIN_INLINE_PHOTO_EDGE:
                skipped.append(f"{label}: {size[0]}x{size[1]}, too small to be a recipe photo")
                continue
            inline_images.append((size[0] * size[1], label, payload))
            continue

        if is_file:
            skipped.append(f"{filename or content_type}: {content_type} isn't a PDF, Word, text or Markdown file, or an image")
            continue

        if content_type == "text/plain" and not body_text:
            payload = part.get_payload(decode=True)
            if payload:
                body_text = _decode(payload, part.get_content_charset())
        elif content_type == "text/html" and not html_text:
            payload = part.get_payload(decode=True)
            if payload:
                html_text = _decode(payload, part.get_content_charset())

    if image_bytes is None and inline_images:
        inline_images.sort(key=lambda t: t[0], reverse=True)
        _, image_name, image_bytes = inline_images[0]
        skipped.extend(f"{name}: a larger photo was used instead" for _, name, _ in inline_images[1:])

    # HTML-only mail (some apps' "Share -> Mail") has no text/plain part at all.
    if not body_text.strip() and html_text:
        try:
            body_text = _html_to_text(html_text)
        except Exception:
            log.exception("HTML-to-text conversion failed")
            body_text = ""

    body_text = strip_client_boilerplate(body_text).strip()
    # Deduplicated: the same link often appears twice (as text and as the
    # link target).
    # At most 2,000 characters, as a batch of links takes (review of 0169).
    found = list(dict.fromkeys(u.rstrip(".,;:!?") for u in URL_RE.findall(body_text) if len(u) <= MAX_URL_CHARS))
    sender = sender_domain(msg)
    footer_links = [u for u in found if is_footer_link(u, sender)]
    urls = [u for u in found if u not in footer_links]
    # Left out only for being on the sender's own domain: named apart in
    # the reply, so a blog's own recipe sent from the blog's address isn't
    # called a footer link (review-0248 N3).
    own_links = [u for u in footer_links if not is_footer_link(u)]

    return {
        "pdf_bytes": pdf_bytes, "pdf_name": pdf_name,
        "doc_bytes": doc_bytes, "doc_name": doc_name,
        "image_bytes": image_bytes, "image_name": image_name,
        "body_text": body_text, "urls": urls, "footer_links": footer_links, "own_links": own_links,
        "skipped": skipped,
    }


def _build_result(title, ingredients_raw, steps, raw_text, image_path=None, ocr_confidence=None, source_detail="",
                  source_url=None, servings=None, times=None, kept=None):
    parsed_ingredients = parse_ingredient_block(ingredients_raw)
    tag_suggestions = suggest_tags(
        title, [i["name"] or i["raw_line"] for i in parsed_ingredients], raw_text
    )
    return {
        "success": True,
        "title": title or "Untitled Recipe",
        "ingredients": parsed_ingredients,
        "steps": steps,
        "tags": [{"name": n, "category": c, "subgroup": s} for n, c, s in tag_suggestions],
        "image_path": image_path,
        "raw_text": raw_text,
        "ocr_confidence": ocr_confidence,
        "source_detail": source_detail,
        # Only a recipe read from a link in the body has one; the recipe page
        # shows it as a "View original" link.
        "source_url": source_url,
        "servings": servings,
        # Prep, cook and total time, from a link's recipe data only (DeepSeek
        # review of 0096: they were read, then dropped).
        **{k: (times or {}).get(k) for k in ("prep_time", "cook_time", "total_time")},
        # The attachment it was read from, kept with it (originals.py).
        "originals": [kept] if kept else [],
    }


def _filename(part) -> str | None:
    """The attachment's file name, decoded. Apple Mail sends non-ASCII names
    as RFC 2047 encoded words ("=?utf-8?B?...?="), which the message
    parser used here leaves as-is: the name in the log and in failure
    messages came out as that encoded string."""
    name = part.get_filename()
    if name and "=?" in name:
        try:
            from email.header import decode_header, make_header
            name = str(make_header(decode_header(name)))
        except Exception:
            log.debug("Couldn't decode attachment name %r", name, exc_info=True)
    return name


# Email has no review screen, so OCR this unsure is refused rather than
# saved as a recipe of garbled words (a photo at an angle, handwriting).
# The app's "OCR quality: low" badge starts at 55; this is below that.
MIN_EMAIL_OCR_CONFIDENCE = 50


def _ocr_too_poor(confidence) -> bool:
    return confidence is not None and confidence < MIN_EMAIL_OCR_CONFIDENCE


_DOCUMENT_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/markdown", "text/x-markdown",
}
_DOCUMENT_NAME = re.compile(r"\.(?:docx|txt|md|markdown)$", re.I)


def _is_document_part(content_type: str, filename: str | None) -> bool:
    """An attachment that may be a Word, text or Markdown file: by its type,
    or a plain-text or untyped one by its name. A text/plain attachment
    without a name is one too (Content-Disposition: attachment)."""
    if content_type in _DOCUMENT_TYPES:
        return True
    if content_type == "text/plain":
        return not filename or bool(_DOCUMENT_NAME.search(filename))
    return content_type == "application/octet-stream" and bool(_DOCUMENT_NAME.search(filename or ""))


def _read_document_bytes(data: bytes, tmp_dir: str, name_prefix: str) -> tuple[str, str | None]:
    """(text, None), or ("", the reason it can't be read). The bytes go to a
    temporary file for document_read and are removed after; same size limit
    as any upload."""
    if len(data) > MAX_UPLOAD_BYTES:
        return "", f"over the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"
    path = os.path.join(tmp_dir, f"{name_prefix}-doc")
    try:
        with open(path, "wb") as f:
            f.write(data)
        kind = document_kind(path, data[:16])
        if kind is None:
            return "", "not a Word, text or Markdown file"
        return extract_document_text(path, kind), None
    except DocumentError as e:
        log.info("Document attachment refused: %s", e)
        return "", str(e)
    except OSError:
        log.warning("Document attachment couldn't be read", exc_info=True)
        return "", "couldn't be read"
    finally:
        try:
            os.remove(path)
        except OSError:
            log.debug("Document attachment: no temporary file to remove", exc_info=True)


def _file_label(label: str | None) -> str | None:
    """An attachment's file name for its kept original; not the stand-ins
    an unnamed one is listed under ("PDF", "text/plain")."""
    return label if label and "." in label and "/" not in label else None


def _failure(reason: str) -> dict:
    return {"success": False, "error": reason}


def try_link(url: str):
    """One link through the URL pipeline: (result, None, False) when it gave
    a complete recipe, else (None, why, whether saving the page as a PDF
    would help). Shared by single and batch emails."""
    try:
        url_result = require_complete(ingest_url(url))
        # Inside the try too (GPT review of 0239): a recipe that breaks the
        # ingredient parser or the tagger is this link's failure, not the
        # whole email's (which would leave it unread, retried every scan).
        return _build_result(
            url_result.title, url_result.ingredients, url_result.steps,
            url_result.raw_text, source_detail=f"the link {url} in the body",
            source_url=getattr(url_result, "final_url", None) or url, servings=getattr(url_result, "servings", None),
            times={k: getattr(url_result, k, None) for k in ("prep_time", "cook_time", "total_time")},
        ), None, False
    except Exception as e:
        # Full traceback for the unexpected; the URL checks and a site's
        # refusal are already explained in one line.
        log.warning("Link %s failed: %s", log_url(url), e, exc_info=not isinstance(e, UrlValidationError))
        if isinstance(e, (NoRecipeFoundError, IncompleteRecipeError, SiteRefusedError, SiteUnreachableError)):
            # The "add that instead" advice is for the app's own screens;
            # the email gets its own version. Two forms: a site's refusal
            # says "Sites with a bot check do this; save the page as a
            # PDF…", the other errors start that advice at "Save the page".
            return None, re.sub(r"\s*(?:Sites with a bot check do this; s|S)ave the page as a PDF.*$", "", str(e)), True
        return None, str(e), False


def batch_parts(msg) -> dict:
    """What a batch email ([RECIPES]) holds: its links (footer links left
    out), the footer links, and whether it has an attachment to read as a
    recipe of its own. Raises if the email can't be parsed."""
    parts = extract_email_parts(msg)
    return {"urls": parts["urls"], "footer_links": parts["footer_links"], "own_links": parts["own_links"],
            "attachment": bool(parts["pdf_bytes"] or parts.get("doc_bytes") or parts["image_bytes"])}


def process_tagged_email(msg, tmp_dir: str, links: bool = True, body: bool = True) -> dict:
    """Attempts extraction in order: PDF attachment, Word/text/Markdown
    attachment, image attachment, a single clear URL in the body, then the
    body text itself. Each path
    reuses the same ingestion pipeline as its manual-entry equivalent.
    Never raises for an ordinary parse failure -- returns a result dict
    with success=False and a reason instead, so one bad email in a scan
    doesn't take down the rest.

    The failure reason lists every path tried and why each gave up. It
    used to be one fixed sentence ("no attachment, link, or recognizable
    body text") even when there WAS a link that failed to load or a photo
    that OCR'd to nothing -- which made a real problem look like a user
    error."""
    try:
        parts = extract_email_parts(msg)
    except Exception as e:
        log.exception("Could not parse email structure")
        return _failure(f"Could not read email content: {e}")

    # The MIME layout as the app saw it. Most "why wasn't this picked up"
    # questions are answered by this one line.
    layout = []
    for part in _leaf_parts(msg):
        payload = part.get_payload(decode=True) or b""
        disp = str(part.get("Content-Disposition") or "-").split(";")[0]
        layout.append(f"{part.get_content_type()}[{disp}"
                      f"{', ' + _filename(part) if _filename(part) else ''}, {len(payload)}B]")
    log.info("Parts: %s", " ".join(layout) or "(none)")
    log.info("Found: pdf=%s image=%s urls=%s body=%d chars; footer links=%d; skipped=%s",
             parts["pdf_name"], parts["image_name"], [log_url(u) for u in parts["urls"]], len(parts["body_text"]),
             len(parts["footer_links"]), parts["skipped"])

    name_prefix = f"email-{uuid.uuid4().hex}"
    tried = list(parts["skipped"])
    # A PDF or photo that gave only ingredients or only steps (a page cut off
    # before its recipe card, one screenshot of several).
    incomplete_hint = False

    # 1. PDF attachment
    if parts["pdf_bytes"]:
        label = parts["pdf_name"]
        pdf_name = validate_and_save_pdf_bytes(parts["pdf_bytes"], tmp_dir, name_prefix)
        if not pdf_name:
            tried.append(f"{label}: not a valid PDF, or over the size limit")
        else:
            pdf_path = os.path.join(tmp_dir, pdf_name)
            try:
                pdf_result = extract_pdf_text(pdf_path)
            except PdfTooLargeError as e:
                if os.path.isfile(pdf_path):
                    os.remove(pdf_path)
                return _failure(str(e))
            except Exception as e:
                log.exception("PDF attachment %s: extraction failed", label)
                if os.path.isfile(pdf_path):
                    os.remove(pdf_path)
                return _failure(f"Could not read PDF attachment: {e}")

            # Kept as the recipe's original if it gives the recipe (below);
            # moved out of the way now so every other path removes nothing.
            kept_pdf = originals.stash(pdf_path, _file_label(label), move=True, dest_dir=tmp_dir)
            if kept_pdf is None and os.path.isfile(pdf_path):
                os.remove(pdf_path)
            try:
                segmented = segment_raw_text(pdf_result.raw_text)
            except Exception as e:
                log.exception("PDF attachment %s: reading the text failed", label)
                originals.discard([kept_pdf], tmp_dir)
                return _failure(f"Could not read PDF attachment: {e}")
            if pdf_result.avg_ocr_confidence is not None:
                log.info("PDF %s: OCR confidence %.0f", label, pdf_result.avg_ocr_confidence)
            # Only a fully scanned PDF is judged on its OCR: a page with a
            # real text layer is reliable however the scanned pages went.
            fully_scanned = pdf_result.page_count and len(pdf_result.ocr_used_on_pages) == pdf_result.page_count
            if fully_scanned and _ocr_too_poor(pdf_result.avg_ocr_confidence):
                tried.append(f"{label}: the scan couldn't be read reliably "
                             f"(text recognition confidence {pdf_result.avg_ocr_confidence:.0f}%)")
            elif not missing_sections(segmented["ingredients"], segmented["steps"]):
                return _build_result(
                    segmented["title_guess"], segmented["ingredients"], segmented["steps"],
                    pdf_result.raw_text, ocr_confidence=pdf_result.avg_ocr_confidence,
                    source_detail="PDF attachment", servings=segmented.get("servings"), kept=kept_pdf,
                )
            elif segmented["ingredients"] or segmented["steps"]:
                incomplete_hint = True
                tried.append(f"{label}: only part of a recipe "
                             f"(no {' or '.join(missing_sections(segmented['ingredients'], segmented['steps']))} found)")
            else:
                tried.append(f"{label}: no ingredient or step lines found in its text")
            originals.discard([kept_pdf], tmp_dir)       # it didn't give the recipe

    # 2. Word, text or Markdown attachment: document_read, as the Document
    # button reads them.
    if parts.get("doc_bytes"):
        label = parts["doc_name"]
        text, problem = _read_document_bytes(parts["doc_bytes"], tmp_dir, name_prefix)
        if problem:
            tried.append(f"{label}: {problem}")
        else:
            try:
                segmented = segment_raw_text(text)
            except Exception as e:
                log.exception("Document attachment %s: reading the text failed", label)
                return _failure(f"Could not read document attachment: {e}")
            if not missing_sections(segmented["ingredients"], segmented["steps"]):
                # Read as a Word file or as text above (document_kind).
                ext = ".docx" if parts["doc_bytes"].startswith(b"PK\x03\x04") else ".txt"
                return _build_result(
                    segmented["title_guess"], segmented["ingredients"], segmented["steps"],
                    text, source_detail="document attachment", servings=segmented.get("servings"),
                    kept=originals.stash_bytes(parts["doc_bytes"], ext, _file_label(label), dest_dir=tmp_dir),
                )
            elif segmented["ingredients"] or segmented["steps"]:
                incomplete_hint = True
                tried.append(f"{label}: only part of a recipe "
                             f"(no {' or '.join(missing_sections(segmented['ingredients'], segmented['steps']))} found)")
            else:
                tried.append(f"{label}: no ingredient or step lines found in its text")

    # 3. Image attachment
    if parts["image_bytes"]:
        label = parts["image_name"]
        image_name = validate_and_save_image_bytes(parts["image_bytes"], tmp_dir, name_prefix)
        if not image_name:
            tried.append(f"{label}: not a supported image ({SUPPORTED_IMAGE_NOTE}), or over the size limit")
        else:
            image_path = os.path.join(tmp_dir, image_name)
            try:
                ocr_result = ingest_image(image_path)
            except Exception as e:
                log.exception("Image %s: OCR failed", label)
                os.remove(image_path)
                return _failure(f"Could not read image attachment: {e}")

            try:
                segmented = segment_raw_text(ocr_result.raw_text)
            except Exception as e:
                log.exception("Image %s: reading the text failed", label)
                os.remove(image_path)
                return _failure(f"Could not read image attachment: {e}")
            if ocr_result.ocr_confidence is not None:
                log.info("Image %s: OCR confidence %.0f", label, ocr_result.ocr_confidence)
            if _ocr_too_poor(ocr_result.ocr_confidence):
                os.remove(image_path)
                tried.append(f"{label}: the photo couldn't be read reliably "
                             f"(text recognition confidence {ocr_result.ocr_confidence:.0f}%); "
                             "a sharper, straight-on photo or the typed text works better")
            elif not missing_sections(segmented["ingredients"], segmented["steps"]):
                return _build_result(
                    segmented["title_guess"], segmented["ingredients"], segmented["steps"],
                    ocr_result.raw_text, image_path=image_name, ocr_confidence=ocr_result.ocr_confidence,
                    source_detail="image attachment", servings=segmented.get("servings"),
                    kept=originals.stash(image_path, _file_label(label), dest_dir=tmp_dir),
                )
            elif segmented["ingredients"] or segmented["steps"]:
                os.remove(image_path)
                incomplete_hint = True
                tried.append(f"{label}: only part of a recipe "
                             f"(no {' or '.join(missing_sections(segmented['ingredients'], segmented['steps']))} found)")
            else:
                os.remove(image_path)  # nothing usable came from it; don't leave it as an orphaned draft file
                tried.append(f"{label}: text recognition found no ingredient or step lines")

    # 4. A single clear URL in the body -- hand off to the existing,
    # SSRF-guarded URL ingestion pipeline rather than trying to parse
    # marketing/newsletter HTML directly.
    # Reaching here means no attachment produced a usable recipe -- both
    # attachment branches above return on success. Gating on whether
    # attachment *bytes* existed (rather than whether they worked) would
    # let an unparseable PDF or a decorative signature image block the
    # documented "attachment -> link -> body" fallback chain at step one.
    # Links are tried in order, first success wins. This used to require
    # exactly one link and skip the step otherwise -- which, with Outlook's
    # footer link, meant any email sent from Outlook for iOS.
    # Footer and social links (is_footer_link) were left out of the links.
    pdf_hint = False
    if not links:
        pass
    elif len(parts["urls"]) > MAX_LINKS_TRIED:
        tried.append(f"{len(parts['urls'])} links in the body; at most {MAX_LINKS_TRIED} are followed")
    else:
        for url in parts["urls"]:
            result, why, hint = try_link(url)
            if result:
                return result
            pdf_hint = pdf_hint or hint
            # Nothing right after the address: mail apps took a ":" or ")" as
            # part of the link, and it no longer opened (owner, 2026-11-25).
            tried.append(f"link {url} — {why}")
    if links and parts["footer_links"]:
        own = len(parts.get("own_links", []))
        if len(parts["footer_links"]) > own:
            tried.append(f"{len(parts['footer_links']) - own} footer or social link(s) not followed")
        if own:
            tried.append(f"{own} link(s) to your own email domain not followed")

    # 5. Last resort: treat the body text itself as the recipe.
    if not body:
        pass
    elif parts["body_text"]:
        segmented = segment_raw_text(parts["body_text"])
        if not missing_sections(segmented["ingredients"], segmented["steps"]):
            return _build_result(
                segmented["title_guess"], segmented["ingredients"], segmented["steps"],
                parts["body_text"], source_detail="email body text", servings=segmented.get("servings"),
            )
        if segmented["ingredients"] or segmented["steps"]:
            tried.append("body text: only part of a recipe "
                         f"(no {' or '.join(missing_sections(segmented['ingredients'], segmented['steps']))} found)")
        else:
            tried.append("body text: no ingredient or step lines")
    else:
        tried.append("body: empty")

    if not (parts["pdf_bytes"] or parts.get("doc_bytes") or parts["image_bytes"] or parts["urls"]):
        tried.insert(0, "no PDF, document, photo or link in the email")
    reason = "No recipe found. Tried: " + "; ".join(tried) + "."
    if pdf_hint:
        reason += (" To add it, save the page as a PDF and email that as an attachment, "
                   "with the same word in the subject.")
    elif incomplete_hint:
        reason += (" If the PDF or photo stops before the recipe card, send one that includes it. "
                   "Otherwise add the recipe in the app, from screenshots or by hand.")
    log.warning(redact_urls(reason))
    return _failure(reason)
