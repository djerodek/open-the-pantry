# Contributing

*English · [Français](CONTRIBUTING.fr.md)*

The project is unmaintained (see the [README](README.md)), but forks are
welcome. This is how it's built and tested.

## Tests

```bash
cd backend
pip install -r requirements-test.txt
python -m pytest                       # server tests
pip install -r requirements-browser.txt
python -m playwright install --with-deps chromium
python -m pytest tests_browser         # the pages, in headless Chromium
```

The tests need the same system packages as the Docker image
(`tesseract-ocr` and WeasyPrint's libraries; see the `Dockerfile`), and each
run uses a temporary data folder.

- [`backend/tests/README.md`](backend/tests/README.md) lists which test files cover which feature, and
  describes the import corpus (`python -m app.corpus`), which re-reads real
  inputs after a change and reports any that come out worse.
- Every browser test also fails on a JavaScript error or a
  Content-Security-Policy violation. `test_accessibility.py` runs axe-core
  on every screen (English/light, French/dark); the zoom rule is off, since
  zoom is off on purpose.

## CI

CI (`.github/workflows/ci.yml`) runs on every push, every Sunday, and on
demand: both test suites; a Python lint (ruff: undefined names, unused
imports, loop-variable closures); an undefined-name check of the page
scripts (ESLint); an audit of the Python dependencies (the app's and the
tests') and of ESLint's npm packages (moderate advisories and worse); and
a Docker build that is started and checked. The image is published only
once those pass, so the weekly run refreshes it with the newest base
image, trusted roots and Chrome version (the browser name link imports
send). GitHub pauses scheduled runs after 60 days without a commit.

## Source layout

```
backend/app/        FastAPI app (main.py: start-up, middleware), models, backup, HTTPS, picker,
                    feeds.py (feed fetching, parsing, refresh, retention), have.py (What can I make with…),
                    seasons.py (In season in Quebec), similar.py (More like this),
                    originals.py (the files a recipe was read from),
                    db_helpers.py (settings rows, JSON lists, ingredient lines by recipe)
  routes/           the API by area: recipes, tags, have (What can I make with…), ingest, email,
                    settings (with Learning), backup, feeds; common.py shared
  ingestion/        link, PDF (pdf_read), OCR (ocr), segmentation into title, ingredients and
                    steps (segment), Word/text files (document_read), email reading; tagging
  ml/               Settings -> Learning (numpy only)
  templates/        the print/PDF/HTML template
backend/tests/      server tests; corpus/: import corpus cases
backend/tests_browser/  page tests (Playwright)
frontend/           the app: index.html, js/app.js (a JavaScript module, no build step),
                    js/settings.js (the Settings panels), js/add_recipe.js (the Add dialog),
                    js/feeds.js (the Feeds page, #feeds), js/icons.js (line icons), js/i18n.js, css/;
                    js/have.js (What can I make with… and Settings' staples); js/cook.js (Cooking mode);
                    js/recipe.js (the recipe view and its editing); js/select.js (Select mode and
                    its batch actions); js/filters.js (the tag drawer, filters, search, grouping);
                    js/toggle_list.js (rows with a switch and an ×: feed rules, staples);
                    js/amounts.js + js/weights.js: scaling, Weights, Volumes;
                    js/share.js: the Share menu (these three also used by What to eat?);
                    js/reference.js + js/reference-data.json: the Quick reference charts (content
                    and sources in the JSON, checked by backend/tests/test_reference_charts.py)
frontend-picker/    the What to eat? page (port 8091)
docker-compose*.yml published image, build from source, HTTPS via Traefik
```

### Moving code out of a large file

`app.js` and `routes/recipes.py` are split by area, and only when a change
touches that area. A move changes no code:

- **A new JavaScript module** imports what it needs from `app.js`, and `app.js`
  imports it, so the module runs first. Its top level holds only function
  declarations, element lookups with `$`, and constants that read nothing from
  `app.js`. Its listeners go in an `initX()` function that `app.js` calls where
  they used to be added, so they're added in the same order. A module can't
  assign a variable it imports; `app.js` exports a function for that (for
  example `renderListIfStale()`).
- **Add the file** to the service worker's list of files and bump its cache
  name, to `APP_MODULES` in `backend/tests/conftest.py` and to the files in
  `eslint.config.mjs`.
- **Comments move with the code** they explain, into `initX()` when that's where
  the code went.
- **Tests that read the source** or patch a moved function point at its new file
  in the same commit.
- **A new router** goes in `main.py`'s list of routers. A fixed path like
  `/api/recipes/duplicates` must come before a path with a parameter that
  also matches it, like `/api/recipes/{recipe_id}`.
- **Check:** the same top-level declarations before and after, and for the
  API, the same routes.

## Logs while debugging

Each entry is tagged by area, such as `otp.scan`, `otp.email`, `otp.url`,
`otp.ocr`, `otp.feeds` and `otp.client` (errors from the pages), e.g.
`docker logs open-the-pantry 2>&1 | grep otp.scan`. `RECIPE_APP_LOG_LEVEL`
is `DEBUG` for more detail, `WARNING` for less. The log file rotates at
1 MB, with 3 old files kept.
