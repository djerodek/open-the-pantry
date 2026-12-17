import os
import sys

import pytest


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("recipe-app-test-data")
    os.environ["RECIPE_APP_DATA_DIR"] = str(d)
    # The suite fires far more requests per minute from a single client
    # than any real user would, so the production rate-limit default
    # (120/min per IP) would throttle later tests with 429s that have
    # nothing to do with what they're actually testing. Raised here
    # rather than weakened in the app itself. Must be set before
    # app.main is imported -- the limit is read at import time.
    os.environ.setdefault("RECIPE_APP_RATE_LIMIT", "100000")
    # No background retraining mid-suite: it would change what other
    # tests' imports return. Learning tests train explicitly.
    os.environ["RECIPE_APP_LEARNING_AUTOTRAIN"] = "0"
    # No post checks after a refresh: they'd fetch the test feeds' links in
    # the background. test_feeds.py runs feeds.check_posts itself.
    os.environ["RECIPE_APP_FEED_CHECKS"] = "0"
    return d


@pytest.fixture(scope="session", autouse=True)
def _data_dir_first(data_dir):
    """The app reads its data folder when first imported: every test sets it
    first, so a test runs the same alone or in any file."""


@pytest.fixture(scope="session")
def client(data_dir):
    """Session-scoped: app.main's single-instance lock and DB init are
    process-wide side effects at import time, so all tests in this session
    share one app instance and one (isolated, temp-dir) database. Tests
    should use distinctive titles/tags or clean up what they create rather
    than assume a pristine DB per test."""
    from fastapi.testclient import TestClient

    from app.main import app

    # X-Requested-With: every write from the app's own pages carries it (see
    # cross_site_guard); tests act as the app.
    with TestClient(app, headers={"X-Requested-With": "OpenThePantry"}) as c:  # context-manager form actually runs lifespan
        # Email, HTTPS, Logs and Email PDF need the settings password. This
        # client acts as the owner: it creates the password and stays
        # unlocked. test_settings_password.py checks the lock with clients
        # that don't carry this cookie.
        r = c.post("/api/admin/password", json={"password": TEST_SETTINGS_PASSWORD})
        assert r.status_code == 200, r.text
        yield c


TEST_SETTINGS_PASSWORD = "test-settings-password"


@pytest.fixture
def sample_recipe_payload():
    return {
        "title": "Pytest Sample Recipe",
        "source_type": "manual",
        "ingredients": [
            {"raw_line": "2 cups flour", "quantity": "2", "unit": "cup", "name": "flour"},
            {"raw_line": "1 tsp salt", "quantity": "1", "unit": "tsp", "name": "salt"},
        ],
        "steps": ["Mix ingredients", "Bake at 350F"],
        "tags": [],
    }


def text_font(size, bold=False):
    """A TrueType font for drawing test images that OCR reads back.

    The tests used to hard-code the DejaVu path, which only exists on
    Debian/Ubuntu with fonts-dejavu installed (Gemini review). Tries the
    common Linux and macOS locations, then Pillow's built-in scalable font
    (Pillow 10.1+), so the suite runs anywhere."""
    from PIL import ImageFont
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
    "53de0000000c4944415478da6360000002000155075ce9c30000000049454e44ae426082"
)


def app_routes(app):
    """Every route of the app, including those of included routers (app.routes
    holds an included router as one entry in this FastAPI; the API's routes
    are in routers from 0140, app/routes/)."""
    for route in app.routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from app_routes(inner)
        else:
            yield route


# The main page's own scripts, in the order they are listed here: app.js
# and the modules split out of it (0188 on). A source check over "the app's
# code" reads them all, so a rule still covers code that moved.
APP_MODULES = ("app.js", "settings.js", "add_recipe.js", "share.js", "feeds.js", "reference.js", "toggle_list.js", "cook.js",
               "recipe.js", "select.js", "filters.js", "have.js", "icons.js")


def app_source() -> str:
    from pathlib import Path
    js = Path(__file__).resolve().parents[2] / "frontend" / "js"
    return "\n".join((js / name).read_text(encoding="utf-8") for name in APP_MODULES)
