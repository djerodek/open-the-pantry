import base64
import mimetypes
import os

from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML, URLFetcher

from . import i18n
from .text_rules import is_part_name


def cook_time_label(total_minutes: int | None, lang: str) -> str | None:
    """The logged real-world cook time as the recipe page shows it:
    "1 d 4 h 15 min" ("1 j ..." in French), zero parts left out."""
    if not total_minutes:
        return None
    days, rem = divmod(int(total_minutes), 24 * 60)
    hours, minutes = divmod(rem, 60)
    nbsp = "\u00a0"
    parts = []
    if days:
        parts.append(f"{days}{nbsp}{'j' if lang == 'fr' else 'd'}")
    if hours:
        parts.append(f"{hours}{nbsp}h")
    if minutes:
        parts.append(f"{minutes}{nbsp}min")
    return " ".join(parts)

TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")
_env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)
_env.globals["is_part_name"] = is_part_name


def _image_to_data_uri(image_path: str) -> str | None:
    if not image_path or not os.path.exists(image_path):
        return None
    mime, _ = mimetypes.guess_type(image_path)
    mime = mime or "image/jpeg"
    with open(image_path, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def render_recipe_html(recipe, absolute_image_path: str | None = None, include_notes: bool = False,
                        include_image: bool = True) -> str:
    """Render the shared export template. Used for both the standalone .html
    download (self-contained, image inlined as base64) and as the input to the
    PDF conversion step -- one template, two outputs.

    include_notes controls whether the recipe's notes (if any) are appended
    as a separate section -- notes are personal annotations, not part of
    the recipe itself, so they're opt-in per export rather than always
    included.

    include_image controls whether the showcase image is embedded --
    defaults to True (HTML export keeps the image), but the PDF export
    endpoint always passes False: the showcase image isn't meant to be
    part of the shared PDF."""
    template = _env.get_template("recipe_export.html")
    # The recipe's own language (set, or guessed from its text as What to
    # eat? does), so a French recipe exported from the English interface is
    # marked French (screen readers, translation); the labels stay in the
    # interface's (Claude review of 0138).
    from .language import recipe_language
    content_lang = recipe_language(getattr(recipe, "language", None), recipe.title,
                                   getattr(recipe, "content_text", None))
    image_data_uri = _image_to_data_uri(absolute_image_path) if (absolute_image_path and include_image) else None
    show_notes = include_notes and bool(recipe.notes)
    # Labels in the language of the request that asked for the export.
    lang = i18n.current_lang.get()
    return template.render(recipe=recipe, image_data_uri=image_data_uri, show_notes=show_notes,
                           cook_time_label=cook_time_label(getattr(recipe, "actual_cook_time_minutes", None), lang),
                           lang=lang, t=lambda text: i18n.t(text, lang),
                           content_lang=content_lang,
                           source_label=SOURCE_LABELS.get(recipe.source_type, recipe.source_type),
                           colon="\u00a0:" if lang == "fr" else ":")


# The recipe page's labels (frontend sourceBadge), not the stored codes.
SOURCE_LABELS = {"url": "Web", "pdf": "PDF", "document": "Document", "screenshot": "Screenshot", "email": "Email",
                 "feed": "Feed", "import": "Imported"}


def render_recipe_pdf(recipe, absolute_image_path: str | None = None, include_notes: bool = False,
                       include_image: bool = True) -> bytes:
    html_str = render_recipe_html(recipe, absolute_image_path, include_notes=include_notes, include_image=include_image)
    # Only data: URLs (the embedded photo): the template escapes recipe text,
    # and this keeps file:// and http(s) out even if it someday doesn't
    # (Claude security audit of 0140).
    return HTML(string=html_str, url_fetcher=URLFetcher(allowed_protocols=["data"])).write_pdf()
