const CACHE_NAME = "open-the-pantry-shell-v181";
const SHELL_ASSETS = [
  "/",
  "/index.html",
  "/css/styles.css",
  "/js/i18n.js",
  "/js/weights.js", "/js/amounts.js", "/js/share.js", "/js/icons.js",
  "/js/app.js", "/js/settings.js", "/js/add_recipe.js", "/js/feeds.js", "/js/have.js", "/js/toggle_list.js", "/js/recipe.js", "/js/select.js", "/js/filters.js",
  "/js/cook.js",
  // The quick reference charts, so they open offline before ever being opened online.
  "/js/reference.js", "/js/reference-data.json",
  "/manifest.json",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

// Network-first for everything: correctness (always get the latest shell/
// API/upload content when online) matters more here than cache-first speed,
// and the cache fallback still covers offline use. This also avoids a real
// staleness trap: browsers only re-run this service worker's install event
// when service-worker.js's OWN bytes change -- shipping a new app.js or
// styles.css alone would never re-trigger caching under a cache-first
// strategy, so users could be stuck on stale JS/CSS indefinitely even
// after upgrading the image. CACHE_NAME is still bumped on release so the
// activate handler prunes the old cache promptly.
// What's worth keeping for offline use: the app itself, photos, and plain
// API reads. It used to cache every GET -- including backup zips of
// hundreds of MB, exports, error responses, and one entry per search URL,
// none of it ever pruned until CACHE_NAME changed.
// Logs hold email subjects, senders and links, and a downloaded log would
// otherwise sit in the Cache API; HTTPS and What to eat? status are live
// state with no use offline (a stale "on" would show a dead link). A kept
// original (a recipe's source photo or file) is opened rarely and can be
// large: not kept either.
const NEVER_CACHE = [/^\/api\/backup\//, /\/export\.(pdf|html|json)$/, /^\/api\/email-settings/, /^\/api\/client-error/, /^\/api\/version$/,
  /^\/api\/logs/, /^\/api\/https/, /^\/api\/picker/, /^\/api\/recipe-files\//];
function shouldCache(request, response) {
  if (!response || !response.ok || response.type !== "basic") return false;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return false;
  if (NEVER_CACHE.some((re) => re.test(url.pathname))) return false;
  // A page address with a query is a shared link arriving
  // (/?share_url=...): never kept.
  if (!url.pathname.startsWith("/api/") && url.search) return false;
  if (url.pathname.startsWith("/api/") && url.search) {
    // loadRecipes() always sends ?sort=&direction=, even with no search or
    // filter active -- excluding every querystring meant the plain
    // unfiltered list was never cached, so offline always showed "Couldn't
    // load recipes" instead of the last-seen list. An actual search or
    // filter (q, tags, max_minutes) is still excluded: those are
    // unbounded, one cache entry per search, and a stale result for a
    // search reads as a wrong answer in a way a stale full list doesn't.
    const plainListKeys = new Set(["sort", "direction"]);
    const isPlainList = url.pathname === "/api/recipes" &&
      [...url.searchParams.keys()].every((k) => plainListKeys.has(k));
    if (!isPlainList) return false;
  }
  const disposition = response.headers.get("Content-Disposition") || "";
  return !disposition.startsWith("attachment");
}

self.addEventListener("fetch", (event) => {
  // Other origins are the browser's business. Settings -> What to eat?
  // checks whether the picker's port answers with a request to it; caught
  // here, a refused connection came back as the "Offline" 503 below, which
  // reads as an answer.
  if (new URL(event.request.url).origin !== self.location.origin) return;
  if (event.request.method !== "GET") {
    // Passed through untouched: offline, a save fails as it would without
    // the worker. No cache fallback here, ever: a cached answer to a POST
    // would read as saved.
    event.respondWith(fetch(event.request));
    return;
  }
  // cache: "no-cache" makes the browser check with the server instead of
  // answering from its own HTTP cache -- otherwise "network first" could
  // still get yesterday's app.js. Photos are left to the normal cache:
  // their names never change.
  const url = new URL(event.request.url);
  const revalidate = url.origin === self.location.origin && !url.pathname.startsWith("/uploads/");
  event.respondWith(
    (revalidate ? fetch(event.request, { cache: "no-cache" }) : fetch(event.request))
      .then((response) => {
        if (shouldCache(event.request, response)) {
          const copy = response.clone();
          caches.open(CACHE_NAME)
            .then((cache) => cache.put(event.request, copy))
            .catch(() => {});  // storage full or private mode: caching is optional
        }
        return response;
      })
      .catch(() =>
        caches.match(event.request).then((cached) => {
          if (cached) return cached;
          // Offline and never cached: respondWith() can't resolve to
          // undefined, which is what an unmatched caches.match() returns --
          // that surfaces as a hard network error rather than a handled
          // response. Return an explicit fallback instead.
          const isApi = new URL(event.request.url).pathname.startsWith("/api/");
          return new Response(
            isApi ? JSON.stringify({ detail: "Offline and no cached response available." }) : "Offline",
            {
              status: 503,
              headers: { "Content-Type": isApi ? "application/json" : "text/plain" },
            }
          );
        })
      )
  );
});
