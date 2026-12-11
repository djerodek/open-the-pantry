// The Feeds page (0256; specs/rss-feeds-spec.md): recipe blogs' RSS and
// Atom feeds, each item added as a recipe to review with one tap. Not a
// feed reader: refreshed when the page opens and on Refresh, items kept 30
// days (backend: app/feeds.py, routes/feeds.py).
//
// A full page at #feeds, in place of the library (the first hash route;
// recipes stay in their dialog). Its chrome: back to the library (a new
// history entry, so the browser's Back comes back here), Refresh, and the
// feed settings dialog. Two tabs, Feed and Dismissed, 100 items at a time.
// A title opens the recipe on the item's page in the recipe dialog, read
// by the URL import; the feed's own HTML is never shown.
//
// All feed text (titles, summaries, names, links, errors) goes in as text.
// Thumbnails load straight from each blog, only while Settings -> Recipe
// list shows photos: with Titles, no <img> is made at all.
//
// As in add_recipe.js: app.js imports this module and this module imports
// app.js, so this one runs first. At the top level: only function
// declarations, element lookups and constants; the rest in initFeeds().
import {
  API, tx, txn, el, $, $$, announce, announceError, openModal, closeModal, jsonBody, state, openRecipeDetail,
  detailOverlay, apiErrorText, refreshLibrary, saveBlob, filenameFromResponse,
} from "./app.js";
import { icon } from "./icons.js";

const page = $("#feeds-page");
const pageBody = $("#feeds-body");
const refreshButton = $("#feeds-refresh");
const settingsOverlay = $("#feed-settings-overlay");
const addForm = $("#feed-add-form");
const addInput = $("#feed-add-url");
const addStatus = $("#feed-add-status");
const settingsList = $("#feed-settings-list");
const FEEDS_HASH = "#feeds";
// One post: the Feeds page with that post's preview open (What to eat?'s
// "Add it from the Feeds page"; owner, 2026-12-06).
const ITEM_HASH = /^#feeds-item-(\d+)$/;
// Pinned out of sight and made inert while the page is shown, never
// hidden: on the owner's iPhone, showing them again after display:none laid
// the library out for a moment as if the screen were wide (the tag drawer
// sliding over a blank list, the Feeds link in the top bar). Left laid out,
// they keep their scroll position (pinLibrary).
const LIBRARY_PARTS = [".topbar", ".app-shell", "#add-recipe-fab", "#batch-bar"];

const view = {
  feeds: [],
  tab: "feed",
  items: { feed: [], dismissed: [] },
  total: { feed: 0, dismissed: 0 },
  hasMore: { feed: false, dismissed: false },
  loaded: { feed: false, dismissed: false },
  dismissedCount: 0,
  openItem: null,        // a post's id from #feeds-item-<id>, opened once the page has loaded
  maxId: 0,              // the newest item stored when the Feed tab was read (Mark all seen)
  refreshing: false,
  lastRefresh: null,     // the latest refresh's answer, when there was one this visit
  libraryChanged: false, // a recipe was added: the library is reloaded on the way back
  inertBefore: new Map(),
  libraryY: 0,
  generation: 0,         // a page shown again: answers for the last visit are dropped
  rules: [],             // keyword rules for every feed (0275); each feed has its own in feeds[i].rules
  rulesOff: [],          // of those, the ones switched off (0308)
  maxRules: 50,
  ruleChars: 60,
  query: "",             // the search box (0274): both tabs, cleared on leaving the page
  seasonOnly: false,     // In season only (0276), while Settings' season filter is on; cleared likewise
  searchTicket: 0,
  requests: { feed: 0, dismissed: 0 },   // each tab's latest list request (GPT review of 0283)
};

function feedsPageShown() {
  return !page.hidden;
}

function noNetwork() {
  return tx("Couldn't reach Open the Pantry. Check your connection and try again.");
}

// A request's JSON and status; never rejects. json: false for an answer
// that isn't the app's (a proxy's error page).
async function call(url, options) {
  let res;
  try { res = await fetch(url, options); } catch { return { ok: false, status: 0, data: {}, json: false }; }
  const data = await res.json().catch(() => null);
  const json = data !== null && typeof data === "object";
  return { ok: res.ok, status: res.status, data: json ? data : {}, json };
}

function failureText(r) {
  return r.status ? apiErrorText(r.data, r.status) : noNetwork();
}

function fmtDate(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  try {
    return d.toLocaleDateString(window.OTP_I18N.lang === "fr" ? "fr-CA" : undefined, { dateStyle: "medium" });
  } catch { return d.toLocaleDateString(); }
}

// Settings -> Recipe list: Titles shows no photos, here too.
function showThumbnails() {
  return state.listStyle !== "titles";
}

// "View original ↗": only an http(s) address becomes a link.
function originalLink(url, cls = "feed-original") {
  let u;
  try { u = new URL(url); } catch { return null; }
  if (u.protocol !== "http:" && u.protocol !== "https:") return null;
  return el("a", { class: cls, href: u.href, target: "_blank", rel: "noopener noreferrer" },
    [el("span", { text: tx("View original") }), el("span", { "aria-hidden": "true", text: " ↗" })]);
}

// -------------------------------------------------------------------
// The page: shown for #feeds, hidden for anything else
// -------------------------------------------------------------------
function route() {
  const linked = ITEM_HASH.exec(location.hash);
  if (linked) {
    view.openItem = Number(linked[1]);
    history.replaceState(null, "", FEEDS_HASH);      // Back leaves the page, as from #feeds
    if (feedsPageShown()) openLinkedItem(view.generation);
    else showPage();
    return;
  }
  if (location.hash === FEEDS_HASH) showPage();
  else if (feedsPageShown()) hidePage();
}

function showPage() {
  if (feedsPageShown()) return;
  // Dialogs over the library don't stay open over the page (a recipe
  // through its own close button, which also lets the screen sleep again).
  for (const o of $$(".modal-overlay").filter((x) => !x.hidden).reverse()) {
    if (o === detailOverlay) $("#recipe-detail-close").click();
    else closeModal(o);
  }
  view.inertBefore.clear();
  for (const sel of LIBRARY_PARTS) {
    const node = $(sel);
    if (!node) continue;
    view.inertBefore.set(sel, node.inert);
    node.inert = true;
  }
  pinLibrary();
  page.hidden = false;
  window.scrollTo(0, 0);
  document.title = `${tx("Feeds")} — Open the Pantry`;
  $("#feeds-heading").focus({ preventScroll: true });
  view.generation += 1;
  view.lastRefresh = null;
  view.tab = "feed";
  view.loaded = { feed: false, dismissed: false };
  openPage(view.generation);
}

// The library fixed where it is on the screen (html.feeds-open: position
// fixed, out of sight), so the document scrolls only the page and iOS's
// status-bar tap reaches it; put back, then scrolled to where it was.
function pinLibrary() {
  view.libraryY = window.scrollY;
  for (const sel of [".topbar", ".app-shell"]) {
    const node = $(sel);
    if (node) node.style.top = `${node.getBoundingClientRect().top}px`;
  }
  document.documentElement.classList.add("feeds-open");
}

function unpinLibrary() {
  document.documentElement.classList.remove("feeds-open");
  for (const sel of [".topbar", ".app-shell"]) {
    const node = $(sel);
    if (node) node.style.top = "";
  }
  window.scrollTo(0, view.libraryY || 0);
}

function hidePage() {
  page.hidden = true;
  unpinLibrary();
  for (const [sel, wasInert] of view.inertBefore) {
    const node = $(sel);
    if (node) node.inert = wasInert;
  }
  document.title = "Open the Pantry";
  view.generation += 1;
  setQuery("");
  view.seasonOnly = false;
  if (!settingsOverlay.hidden) closeModal(settingsOverlay);
  if (view.libraryChanged) {
    view.libraryChanged = false;
    refreshLibrary();
  }
  const main = $("#main-content");
  if (main) main.focus({ preventScroll: true });
}

// refresh: page open (yes) or back from feed settings (no: a feed just
// added came with its items).
async function openPage(generation, refresh = true) {
  if (refresh) pageBody.replaceChildren(el("p", { class: "feeds-loading", role: "status", text: tx("Loading...") }));
  const keep = focusedItem();
  await loadFeeds();
  if (generation !== view.generation) return;
  view.loaded = { feed: false, dismissed: false };
  await loadTab(view.tab);
  if (view.tab !== "feed") await loadTab("feed");
  if (generation !== view.generation) return;
  render(keep);
  if (view.openItem) openLinkedItem(generation);
  if (refresh && view.feeds.length) refreshFeeds(true);
}

// The post a link named: from the list if it's there, else asked for.
async function openLinkedItem(generation) {
  const id = view.openItem;
  view.openItem = null;
  let item = view.items.feed.find((i) => i.id === id) || view.items.dismissed.find((i) => i.id === id);
  if (!item) {
    const r = await call(`${API}/feed-items/${id}`);
    if (generation !== view.generation) return;
    if (!r.ok) {
      announce(tx("That post is no longer in your feeds."));
      return;
    }
    item = r.data;
  }
  const row = rowFor(id);
  openPreview(item, (row && row.querySelector(".feed-item-open")) || $("#feeds-heading"));
}

async function loadFeeds() {
  const r = await call(`${API}/feeds`);
  if (r.ok) {
    view.feeds = r.data.feeds || [];
    view.rules = r.data.rules || [];
    view.rulesOff = r.data.rules_off || [];
    view.maxRules = r.data.max_rules || view.maxRules;
    view.ruleChars = r.data.rule_chars || view.ruleChars;
  }
  return r.ok;
}

// What a tab's list depends on besides the tab: the search, In season and
// the page's opening. An answer read under other ones is dropped unwritten
// (GPT review of 0280: a slow "soup" answer landing after "salad" left its
// items, total and Show more offset behind); the newer request writes.
// Each tab's requests are numbered too, and only the latest one writes:
// "soup", "salad", "soup" again gives the first and third the same key,
// and the first can be older than an item changed in between.
function listKey() {
  return JSON.stringify([view.query, view.seasonOnly, !!state.seasonFilter, view.generation]);
}

async function loadTab(tab, more = false) {
  const key = listKey();
  const request = ++view.requests[tab];
  const offset = more ? view.items[tab].length : 0;
  let q = view.query ? `&q=${encodeURIComponent(view.query)}` : "";
  // In season (0276): the device's month, only while its season setting is on.
  if (state.seasonFilter) q += `&month=${new Date().getMonth() + 1}${view.seasonOnly ? "&in_season=true" : ""}`;
  const r = await call(`${API}/feed-items?tab=${tab}&offset=${offset}${q}`);
  if (key !== listKey() || request !== view.requests[tab]) return false;
  if (more && offset !== view.items[tab].length) return false;   // the list was read again meanwhile
  if (!r.ok) {
    if (!more) view.items[tab] = [];
    announceError(failureText(r));
    return false;
  }
  view.items[tab] = more ? view.items[tab].concat(r.data.items) : r.data.items;
  view.total[tab] = r.data.total;
  view.hasMore[tab] = r.data.has_more;
  view.loaded[tab] = true;
  view.dismissedCount = r.data.dismissed;
  if (tab === "feed" && !more) view.maxId = r.data.max_id || 0;
  return true;
}

// -------------------------------------------------------------------
// Refresh: page open and the Refresh button
// -------------------------------------------------------------------
// The button stays focusable while it runs (aria-busy, not disabled), so a
// keyboard user's focus isn't dropped; a second press does nothing. Busy
// until the list has been read again and drawn. pageOpen: feeds refreshed
// in the last 15 minutes are left out (the Refresh button does them all).
async function refreshFeeds(pageOpen = false) {
  if (view.refreshing) return;
  view.refreshing = true;
  refreshButton.setAttribute("aria-busy", "true");
  try {
    await runRefresh(pageOpen);
  } finally {
    view.refreshing = false;
    refreshButton.removeAttribute("aria-busy");
  }
}

// The refresh runs in the app on its own; a request waits up to 20 s for
// it, then the page asks every few seconds (review-0258 #4).
const POLL_MS = 3000;
const POLL_LIMIT_MS = 150000;   // the refresh's own 2 minutes, and room

async function waitForRefresh() {
  const until = Date.now() + POLL_LIMIT_MS;
  while (Date.now() < until && feedsPageShown()) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    const r = await call(`${API}/feeds/refresh`);
    if (!r.ok || r.data.status !== "running") return r;
  }
  return null;
}

function slowRefresh() {
  const text = tx("Refreshing is taking a while: new items will show on your next visit.");
  setProgress(text);
  announce(text);
}

async function runRefresh(pageOpen) {
  const generation = view.generation;
  setProgress(tx("Refreshing your feeds…"));
  let r = await call(`${API}/feeds/refresh`, jsonBody("POST", { skip_recent: pageOpen }));
  if (r.ok && r.data.status === "already_refreshing") {
    setProgress(r.data.message || "");
    announce(r.data.message || "");
  }
  if (r.ok && (r.data.status === "running" || r.data.status === "already_refreshing")) r = await waitForRefresh();
  if (generation !== view.generation) {
    // Left and opened again meanwhile: that visit's list, read again.
    if (feedsPageShown() && r && r.ok && r.data.status === "done") await openPage(view.generation, false);
    return;
  }
  // No answer in time, or a proxy's error page: the refresh goes on in
  // the app, and what it finds shows on the next visit.
  if (!r || (!r.ok && r.status && !r.json)) { slowRefresh(); return; }
  if (!r.ok) {
    setProgress("");
    announceError(failureText(r));
    return;
  }
  setProgress("");
  if (r.data.status !== "done") return;
  view.lastRefresh = r.data.feeds || [];
  if (!view.lastRefresh.length && r.data.skipped) return;   // every feed refreshed a moment ago
  await loadFeeds();
  const keep = focusedItem();
  await loadTab(view.tab);
  if (view.tab !== "feed") await loadTab("feed");
  if (generation !== view.generation) return;
  render(keep, false);
  const added = view.lastRefresh.reduce((n, f) => n + (f.new || 0), 0);
  const failed = view.lastRefresh.filter((f) => f.status === "failed").length;
  let message = added ? txn(added, "Feeds refreshed: {n} new item.", "Feeds refreshed: {n} new items.")
    : tx("Feeds refreshed: nothing new.");
  if (failed) message += " " + txn(failed, "{n} feed couldn't be read.", "{n} feeds couldn't be read.");
  announce(message);
}

function setProgress(text) {
  const line = $("#feeds-progress");
  if (!line) return;
  line.textContent = text;
  line.hidden = !text;
}

// -------------------------------------------------------------------
// Rendering
// -------------------------------------------------------------------
function statusText(f) {
  let text;
  switch (f.status) {
    case "refreshed":
      text = f.new ? txn(f.new, "Refreshed: {n} new item", "Refreshed: {n} new items") : tx("Refreshed: nothing new");
      break;
    case "not_changed": text = tx("Not changed"); break;
    case "empty": text = tx("Empty: the feed has no items"); break;
    case "nothing_recent": text = tx("Nothing in the last 30 days"); break;
    case "failed": text = tx("Failed: {1}", { 1: f.error || "" }); break;
    case "not_reached": text = tx("Not refreshed: the refresh ran out of time"); break;
    default: text = tx("Not refreshed yet");
  }
  if (f.ruled) text += `. ${txn(f.ruled, "{n} item dismissed by your rules", "{n} items dismissed by your rules")}`;
  return f.trimmed ? `${text}. ${tx("Showing the newest 50.")}` : text;
}

function statusSection() {
  const rows = view.lastRefresh || view.feeds;
  if (!rows.length) return null;
  const failed = rows.filter((f) => f.status === "failed").length;
  const late = rows.filter((f) => f.status === "not_reached").length;
  const parts = [txn(rows.length, "{n} feed", "{n} feeds")];
  if (failed) parts.push(txn(failed, "{n} failed", "{n} failed"));
  if (late) parts.push(txn(late, "{n} not refreshed", "{n} not refreshed"));
  const details = el("details", { class: "feeds-status" }, [
    el("summary", { text: parts.join(", ") }),
    el("ul", { class: "feeds-status-list" }, rows.map((f) => el("li", { class: `feed-status feed-status-${f.status || "none"}` }, [
      el("strong", { text: f.name }), document.createTextNode(` — ${statusText(f)}`),
    ]))),
  ]);
  if (failed) details.open = true;
  return details;
}

function emptyState() {
  return el("div", { class: "empty-state feeds-empty" }, [
    el("p", { text: tx("Follow recipe blogs here: their new posts, ready to add in one tap.") }),
    el("button", { type: "button", class: "btn-primary", id: "feeds-first", text: tx("Add your first feed"),
      onclick: () => openSettings(true) }),
  ]);
}

function tabLabel(tab) {
  return tab === "feed" ? tx("Feed") : tx("Dismissed ({1})", { 1: view.dismissedCount });
}

function tabButton(tab) {
  const selected = view.tab === tab;
  return el("button", {
    type: "button", role: "tab", id: `feeds-tab-${tab}`, class: "feeds-tab", "aria-controls": `feeds-panel-${tab}`,
    "aria-selected": String(selected), tabindex: selected ? "0" : "-1", text: tabLabel(tab),
    onclick: () => selectTab(tab),
    onkeydown: onTabKey,
  });
}

// Arrow keys move between the tabs (and choose them), Home and End too.
function onTabKey(e) {
  const tabs = $$(".feeds-tab", pageBody);
  const i = tabs.indexOf(e.currentTarget);
  let next = null;
  if (e.key === "ArrowRight" || e.key === "ArrowDown") next = tabs[(i + 1) % tabs.length];
  else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = tabs[(i - 1 + tabs.length) % tabs.length];
  else if (e.key === "Home") next = tabs[0];
  else if (e.key === "End") next = tabs[tabs.length - 1];
  if (!next) return;
  e.preventDefault();
  selectTab(next.id.replace("feeds-tab-", ""), true);
}

async function selectTab(tab, focusTab = false) {
  if (view.tab === tab && view.loaded[tab]) {
    if (focusTab) $(`#feeds-tab-${tab}`).focus();
    return;
  }
  view.tab = tab;
  updateTabs();
  if (focusTab) $(`#feeds-tab-${tab}`).focus();
  if (!view.loaded[tab]) {
    const generation = view.generation;
    await loadTab(tab);
    if (generation !== view.generation || view.tab !== tab) return;
  }
  renderPanel(tab);
}

function updateTabs() {
  for (const tab of ["feed", "dismissed"]) {
    const button = $(`#feeds-tab-${tab}`);
    const panel = $(`#feeds-panel-${tab}`);
    if (!button || !panel) continue;
    const selected = view.tab === tab;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    button.textContent = tabLabel(tab);
    panel.hidden = !selected;
  }
}

// busy: show "Refreshing…" if a refresh is under way (not for the redraw
// that ends one).
function render(keep = null, busy = view.refreshing) {
  if (!view.feeds.length) {
    pageBody.replaceChildren(emptyState());
    return;
  }
  const typing = searchForm && searchForm.contains(document.activeElement);
  pageBody.replaceChildren(...[
    el("p", { class: "field-hint feeds-progress", id: "feeds-progress", hidden: "" }),
    statusSection(),
    el("div", { class: "feeds-tabs", role: "tablist", "aria-label": tx("Feed items") }, [tabButton("feed"), tabButton("dismissed")]),
    el("div", { class: "feeds-filters" }, [searchBox(), seasonToggle()]),
    el("div", { class: "feeds-panel", id: "feeds-panel-feed", role: "tabpanel", "aria-labelledby": "feeds-tab-feed",
      tabindex: "0", hidden: view.tab === "feed" ? null : "" }),
    el("div", { class: "feeds-panel", id: "feeds-panel-dismissed", role: "tabpanel", "aria-labelledby": "feeds-tab-dismissed",
      tabindex: "0", hidden: view.tab === "dismissed" ? null : "" }),
  ].filter(Boolean));
  if (busy) setProgress(tx("Refreshing your feeds…"));
  for (const tab of ["feed", "dismissed"]) if (view.loaded[tab]) renderPanel(tab);
  if (typing) searchInput().focus({ preventScroll: true });
  else if (keep) restoreFocus(keep);
}

// -------------------------------------------------------------------
// Search (0274; specs/rss-feeds-2-spec.md): the open tab's items whose
// title, summary or feed name have every word (-word leaves out), as the
// server matches them. One box for both tabs, kept across redraws (a
// refresh ending redraws the page while someone types).
// -------------------------------------------------------------------
let searchForm = null;
let searchTimer = 0;
const SEARCH_DELAY_MS = 300;

function searchInput() {
  return searchForm.querySelector("input");
}

function searchBox() {
  if (!searchForm) {
    const input = el("input", { type: "search", id: "feeds-search-input", maxlength: "500",
      placeholder: tx("Search these items…"), title: tx("Search these items (-word leaves it out)") });
    const clear = el("button", { type: "button", class: "feeds-search-clear", "aria-label": tx("Clear search"), hidden: "" },
      [icon("clear")]);
    searchForm = el("form", { class: "feeds-search", role: "search" }, [
      el("label", { class: "visually-hidden", for: "feeds-search-input", text: tx("Search these items") }),
      input, clear,
    ]);
    input.addEventListener("input", () => {
      clear.hidden = input.value === "";
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => runSearch(input.value), SEARCH_DELAY_MS);
    });
    // Escape empties the box (on its own the browser would empty it and
    // leave the list filtered), as in the library's search.
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && input.value !== "") { e.preventDefault(); clearBox(); }
    });
    clear.addEventListener("click", clearBox);
    searchForm.addEventListener("submit", (e) => {
      e.preventDefault();
      clearTimeout(searchTimer);
      runSearch(input.value);
    });
  }
  return searchForm;
}

// In season only (0276): shown while Settings' season filter is on.
function seasonToggle() {
  if (!state.seasonFilter) return null;
  return el("button", { type: "button", class: "btn-secondary btn-small feeds-season", id: "feeds-season",
    "aria-pressed": String(view.seasonOnly), text: tx("In season only"),
    title: tx("Posts whose title or summary names produce in season in Quebec this month"),
    onclick: async (e) => {
      view.seasonOnly = !view.seasonOnly;
      e.currentTarget.setAttribute("aria-pressed", String(view.seasonOnly));
      await reloadFiltered();
    } });
}

function clearBox() {
  const input = searchInput();
  input.value = "";
  searchForm.querySelector(".feeds-search-clear").hidden = true;
  input.focus();
  clearTimeout(searchTimer);
  runSearch("");
}

// The box and the query, without reading the list (leaving the page).
function setQuery(q) {
  clearTimeout(searchTimer);
  view.query = q;
  if (searchForm) {
    searchInput().value = q;
    searchForm.querySelector(".feeds-search-clear").hidden = q === "";
  }
}

async function runSearch(text) {
  const q = text.trim();
  if (q === view.query) return;
  view.query = q;
  await reloadFiltered();
}

// The search or In season changed: the open tab read again (the other when
// next opened).
async function reloadFiltered() {
  const ticket = ++view.searchTicket;
  const generation = view.generation;
  const tab = view.tab;
  view.loaded = { feed: false, dismissed: false };
  if (!await loadTab(tab)) return;
  if (ticket !== view.searchTicket || generation !== view.generation || view.tab !== tab) return;
  renderPanel(tab);
  announce(searchSummary(tab));
}

function noMatch() {
  return view.query ? tx("No item matches your search.") : tx("Nothing in season here.");
}

function filtered() {
  return !!view.query || view.seasonOnly;
}

function searchSummary(tab) {
  if (!filtered()) return tx("Showing every item");
  return view.total[tab] ? txn(view.total[tab], "{n} item matches", "{n} items match") : noMatch();
}

function renderPanel(tab) {
  const panel = $(`#feeds-panel-${tab}`);
  if (!panel) return;
  const list = el("ul", { class: "feed-items" }, view.items[tab].map((item) => itemRow(item, tab)));
  const newCount = view.items.feed.filter((i) => i.state === "new").length;
  panel.replaceChildren(...[
    tab === "feed" && view.items.feed.length ? el("div", { class: "feeds-tools" }, [
      el("button", { type: "button", class: "btn-secondary btn-small", id: "feeds-mark-seen", text: tx("Mark all seen"),
        disabled: newCount ? null : "", onclick: markAllSeen }),
      el("button", { type: "button", class: "btn-secondary btn-small", id: "feeds-dismiss-all", text: tx("Dismiss all"),
        onclick: dismissAll }),
    ]) : null,
    // How long dismissed items stay, and clearing them now (owner, 2026-12-04).
    tab === "dismissed" ? el("p", { class: "field-hint feeds-retention",
      text: tx("Dismissed items are kept, so they don't come back, until 30 days after they were posted (one without a date, while its feed still lists it).") }) : null,
    filtered() && view.items[tab].length ? el("p", { class: "field-hint feeds-matches", text: searchSummary(tab) }) : null,
    tab === "dismissed" && view.items.dismissed.length ? el("div", { class: "feeds-tools" }, [
      el("button", { type: "button", class: "btn-secondary btn-small", id: "feeds-clear-dismissed",
        text: tx("Clear dismissed"), onclick: clearDismissed }),
    ]) : null,
    view.items[tab].length ? list : el("p", { class: "empty-state feeds-none", text: filtered()
      ? noMatch() : tab === "feed"
      ? tx("Nothing from your feeds in the last 30 days.") : tx("Nothing dismissed.") }),
    view.hasMore[tab] ? el("button", { type: "button", class: "btn-secondary feeds-more", text: tx("Show more"),
      onclick: (e) => showMore(tab, e.currentTarget) }) : null,
  ].filter(Boolean));
}

function syncMarkSeen() {
  const button = $("#feeds-mark-seen");
  if (button) button.disabled = !view.items.feed.some((i) => i.state === "new");
}

async function showMore(tab, button) {
  button.disabled = true;
  const before = view.items[tab].length;
  const generation = view.generation;
  await loadTab(tab, true);
  if (generation !== view.generation) return;
  renderPanel(tab);
  // On to the first of the new ones.
  const rows = $$(`#feeds-panel-${tab} .feed-item`);
  const first = rows[before] && rows[before].querySelector(".feed-item-open");
  if (first) first.focus();
}

// One item. Its parts are updated in place (updateRow), so the title button
// that opened a dialog is still there to take the focus back.
function itemRow(item, tab) {
  const li = el("li", { class: "feed-item", "data-id": String(item.id) });
  if (item.thumbnail_url && showThumbnails()) {
    const img = el("img", { class: "feed-thumb", src: item.thumbnail_url, alt: "", loading: "lazy",
      decoding: "async", referrerpolicy: "no-referrer" });
    // A failed load leaves no broken box behind.
    img.addEventListener("error", () => { img.remove(); li.classList.remove("has-thumb"); });
    li.classList.add("has-thumb");
    li.appendChild(img);
  }
  const open = el("button", { type: "button", class: "feed-item-open", text: item.title,
    onclick: (e) => openPreview(item, e.currentTarget) });
  const meta = [item.feed_name, fmtDate(item.date)].filter(Boolean).join(" · ");
  // Produce in season this month named in the title or summary (0276).
  const season = item.in_season ? el("span", { class: "feed-item-season", text: tx("In season") }) : null;
  li.appendChild(el("div", { class: "feed-item-main" }, [
    // Title, source and date stay beside the photo (head: its own block,
    // as wide as what's left of the row); the summary wraps around it and
    // under (owner, 2026-12-04).
    el("div", { class: "feed-item-head" }, [
      el("h2", { class: "feed-item-title" }, [el("span", { class: "feed-item-marker" }), open]),
      meta || season ? el("p", { class: "feed-item-meta" }, [meta ? document.createTextNode(meta) : null, season]) : null,
    ]),
    item.summary ? el("p", { class: "feed-item-summary", text: item.summary }) : null,
    el("div", { class: "feed-item-actions" }),
    el("p", { class: "feed-item-error", hidden: "" }),
  ]));
  li._item = item;
  li._tab = tab;
  updateRow(li);
  return li;
}

function rowFor(id) {
  return $(`.feed-item[data-id="${id}"]`, pageBody);
}

function updateRow(li) {
  const item = li._item;
  const marker = li.querySelector(".feed-item-marker");
  marker.replaceChildren(...(item.state === "new"
    ? [el("span", { class: "badge badge-new", text: tx("New") }), document.createTextNode(" ")] : []),
    ...(item.unreadable !== null && item.unreadable !== undefined ? [unreadableMark(item), document.createTextNode(" ")] : []));
  li.classList.toggle("is-new", item.state === "new");
  li.querySelector(".feed-item-actions").replaceChildren(...itemActions(item, li));
}

// Its page gave no recipe when checked (0303; owner, 2026-12-07): a
// yellow warning sign before the title. A button, so the reason can be read
// on a phone too: it shows under the row, with the link to the original.
// What to eat? leaves these posts out.
function unreadableMark(item) {
  const label = tx("This post's recipe couldn't be read");
  const button = el("button", { type: "button", class: "feed-item-unreadable", title: label,
    "aria-label": tx("Why this post's recipe couldn't be read"),
    onclick: () => showRowError(item, item.unreadable ? `${label}: ${item.unreadable}` : `${label}.`) });
  button.appendChild(icon("warning"));
  return button;
}

// What a recipe already saved shows: a button that opens it, or (in
// Recently deleted, where it can't be opened) the words alone.
function savedState(recipe, label, deletedLabel) {
  if (!recipe) return null;
  if (recipe.deleted) return el("span", { class: "feed-item-state", text: deletedLabel });
  return el("button", { type: "button", class: "feed-item-state feed-item-recipe", text: label,
    title: recipe.title || null, onclick: () => openSaved(recipe.id) });
}

function itemActions(item, li) {
  const out = [];
  if (item.recipe) {
    // Added (dismissed or not): the recipe it was saved as.
    out.push(savedState(item.recipe, tx("Added"), tx("Added (in Recently deleted)")));
  } else if (item.in_library) {
    out.push(savedState(item.in_library, tx("In library"), tx("In library (in Recently deleted)")));
  } else {
    out.push(el("button", { type: "button", class: "btn-secondary btn-small feed-item-add", text: tx("Add"),
      "aria-label": tx("Add {1}", { 1: item.title }), onclick: (e) => addItem(item, e.currentTarget) }));
    // A title alone is a warning, not a block (review-0258 #1).
    out.push(savedState(item.same_title, tx("Same title in your library"), tx("Same title in Recently deleted")));
  }
  // Added items can be dismissed too, keeping their recipe (owner, 2026-12-04).
  if (li._tab === "dismissed") {
    // Dismissed when it was first stored, by a keyword rule (0275).
    if (item.dismissed_by) out.push(el("span", { class: "feed-item-rule", text: tx("Dismissed by your rule “{1}”", { 1: item.dismissed_by }) }));
    out.push(el("button", { type: "button", class: "btn-secondary btn-small feed-item-restore", text: tx("Restore"),
      "aria-label": tx("Restore {1}", { 1: item.title }), onclick: () => moveItem(item, "restore") }));
  } else {
    out.push(el("button", { type: "button", class: "btn-secondary btn-small feed-item-dismiss", text: tx("Dismiss"),
      "aria-label": tx("Dismiss {1}", { 1: item.title }), onclick: () => moveItem(item, "dismiss") }));
  }
  return out.filter(Boolean);
}

function showRowError(item, message) {
  const li = rowFor(item.id);
  if (!li) return;
  const line = li.querySelector(".feed-item-error");
  line.replaceChildren(document.createTextNode(message + " "), ...[originalLink(item.link)].filter(Boolean));
  line.hidden = false;
}

function clearRowError(item) {
  const li = rowFor(item.id);
  const line = li && li.querySelector(".feed-item-error");
  if (line) { line.hidden = true; line.replaceChildren(); }
}

function focusedItem() {
  const active = document.activeElement;
  const li = active && active.closest && active.closest(".feed-item");
  if (!li) return null;
  const control = ["feed-item-open", "feed-item-add", "feed-item-dismiss", "feed-item-restore", "feed-item-recipe"]
    .find((c) => active.classList.contains(c));
  return { id: li.dataset.id, control };
}

function restoreFocus(keep) {
  const li = rowFor(keep.id);
  const target = li && (li.querySelector(`.${keep.control}`) || li.querySelector(".feed-item-open"));
  if (target) target.focus({ preventScroll: true });
}

// -------------------------------------------------------------------
// Item actions
// -------------------------------------------------------------------
// Every new item in the Feed tab, those past "Show more" too, but none a
// refresh stored after the list was read.
async function markAllSeen() {
  const shown = view.items.feed;
  if (!shown.length) return;
  // The whole tab, not only the items the search shows (spec 2, part 1).
  if (filtered() && !confirm(tx("Mark every new item in the Feed tab as seen, not only the ones shown?"))) return;
  const upTo = view.maxId || Math.max(...shown.map((i) => i.id));
  const r = await call(`${API}/feed-items/mark-seen`, jsonBody("POST", { up_to_id: upTo }));
  if (!r.ok) { announceError(failureText(r)); return; }
  for (const item of shown) {
    if (item.state === "new" && item.id <= upTo) {
      item.state = "seen";
      const li = rowFor(item.id);
      if (li) updateRow(li);
    }
  }
  syncMarkSeen();
  announce(txn(r.data.count, "Marked {n} item as seen", "Marked {n} items as seen"));
}

// Every item in the Feed tab (Show more's too, added ones included), up to
// the newest stored when the list was read, as Mark all seen counts them.
async function dismissAll() {
  const shown = view.items.feed;
  if (!shown.length) return;
  if (!confirm(filtered()
    ? tx("Dismiss every item in the Feed tab, not only the ones shown? Each can be restored from Dismissed.")
    : tx("Dismiss every item in the Feed tab? Each can be restored from Dismissed."))) return;
  const upTo = view.maxId || Math.max(...shown.map((i) => i.id));
  const r = await call(`${API}/feed-items/dismiss-all`, jsonBody("POST", { up_to_id: upTo }));
  if (!r.ok) { announceError(failureText(r)); return; }
  view.loaded.dismissed = false;
  const generation = view.generation;
  await loadTab("feed");
  if (generation !== view.generation) return;
  renderPanel("feed");
  updateTabs();
  const panel = $("#feeds-panel-feed");
  if (panel) panel.focus({ preventScroll: true });
  announce(txn(r.data.count, "Dismissed {n} item", "Dismissed {n} items"));
}

// Out of the Dismissed tab for good, not deleted: kept out of sight until
// the usual purge, so a feed still listing them doesn't bring them back.
async function clearDismissed() {
  if (!confirm(tx("Clear every dismissed item? They won't come back, and can't be restored."))) return;
  const r = await call(`${API}/feed-items/clear-dismissed`, { method: "POST" });
  if (!r.ok) { announceError(failureText(r)); return; }
  view.items.dismissed = [];
  view.total.dismissed = 0;
  view.hasMore.dismissed = false;
  view.dismissedCount = 0;
  renderPanel("dismissed");
  updateTabs();
  const panel = $("#feeds-panel-dismissed");
  if (panel) panel.focus({ preventScroll: true });
  announce(txn(r.data.count, "Cleared {n} dismissed item", "Cleared {n} dismissed items"));
}

async function moveItem(item, action) {
  const r = await call(`${API}/feed-items/${item.id}/${action}`, { method: "POST" });
  if (!r.ok) {
    if (r.status === 404) { dropItem(item); announceError(failureText(r)); return; }
    showRowError(item, failureText(r));
    announce(failureText(r));
    return;
  }
  const from = action === "dismiss" ? "feed" : "dismissed";
  item.state = r.data.state;
  view.dismissedCount = Math.max(0, view.dismissedCount + (action === "dismiss" ? 1 : -1));
  // The other tab is read again when it is next opened.
  view.loaded[from === "feed" ? "dismissed" : "feed"] = false;
  dropItem(item, from);
  updateTabs();
  announce(action === "dismiss" ? tx("Dismissed") : tx("Restored"));
}

// Out of a tab's list; the focus moves to the next item (or the one
// before, or the panel), not lost with the row.
function dropItem(item, tab = view.tab, moveFocus = false) {
  const list = view.items[tab];
  const index = list.findIndex((i) => i.id === item.id);
  if (index >= 0) list.splice(index, 1);
  view.total[tab] = Math.max(0, view.total[tab] - 1);
  const li = rowFor(item.id);
  if (!li) return;
  const hadFocus = li.contains(document.activeElement);
  const next = li.nextElementSibling || li.previousElementSibling;
  li.remove();
  if (!list.length) renderPanel(tab);
  syncMarkSeen();
  if (hadFocus || moveFocus) {
    const target = next && next.querySelector(".feed-item-open");
    (target || $(`#feeds-panel-${tab}`)).focus();
  }
}

// Add, from the list or from a preview. Never opens the original site.
async function addItem(item, button) {
  // The row's own Add (not the preview's): disabled while it runs, it
  // loses the focus, which still belongs on the next row if this one goes.
  const rowButton = !!rowFor(item.id)?.contains(button);
  button.disabled = true;
  const label = button.textContent;
  button.textContent = tx("Adding…");
  clearRowError(item);
  const r = await call(`${API}/feed-items/${item.id}/add`, { method: "POST" });
  button.disabled = false;
  button.textContent = label;
  if (!r.ok) {
    if (r.status === 404) { dropItem(item); announceError(failureText(r)); return null; }
    showRowError(item, failureText(r));
    announce(failureText(r));
    return { error: failureText(r) };
  }
  const result = r.data;
  if (result.result === "added" || result.result === "already_added") {
    if (item.state === "dismissed") {
      // Out of Dismissed and into the Feed tab (read again when opened).
      // From a preview, the row goes once the dialog closes: it holds the
      // title the focus would go back to (GPT review of 0259).
      view.dismissedCount = Math.max(0, view.dismissedCount - 1);
      view.loaded.feed = false;
      if (detailOverlay.hidden) dropItem(item, "dismissed", rowButton);
      else {
        const before = detailOverlay._onClose;
        detailOverlay._onClose = () => { if (before) before(); dropItem(item, "dismissed", true); };
      }
      updateTabs();
    }
    item.state = "added";
    item.recipe = result.recipe;
    item.in_library = null;
    item.same_title = null;
    if (result.result === "added") view.libraryChanged = true;
  } else if (result.result === "in_library") {
    item.in_library = result.recipe;
  }
  const li = rowFor(item.id);
  if (li) updateRow(li);
  syncMarkSeen();
  announce(result.message || tx("Added to your recipes"));
  return result;
}

// A saved recipe, in the recipe dialog; the list is read again once it
// closes (it may have been deleted, or edited).
function openSaved(recipeId) {
  detailOverlay._onClose = () => { if (feedsPageShown()) reloadCurrentTab(); };
  openRecipeDetail(recipeId);
}

async function reloadCurrentTab() {
  const generation = view.generation;
  const keep = focusedItem();
  await loadTab(view.tab);
  if (generation !== view.generation) return;
  updateTabs();
  renderPanel(view.tab);
  if (keep) restoreFocus(keep);
}

// -------------------------------------------------------------------
// Preview: the item's page through the URL import, in the recipe dialog
// -------------------------------------------------------------------
let previewTicket = 0;

async function openPreview(item, opener) {
  const ticket = ++previewTicket;
  const body = $("#recipe-detail-body");
  body.replaceChildren(el("p", { class: "detail-loading", role: "status", text: tx("Loading the recipe…") }));
  $("#recipe-detail-modal").scrollTop = 0;
  if (detailOverlay.hidden) {
    opener.focus();               // what the dialog gives the focus back to
    openModal(detailOverlay);
  }
  // Closed before the answer came: it is dropped.
  detailOverlay._onClose = () => { previewTicket += 1; };
  if (item.state === "new") {     // opening the preview marks it seen
    item.state = "seen";
    const li = rowFor(item.id);
    if (li) updateRow(li);
    syncMarkSeen();
  }
  const r = await call(`${API}/feed-items/${item.id}/preview`, { method: "POST" });
  if (ticket !== previewTicket || detailOverlay.hidden) return;
  if (!r.ok) {
    if (r.status === 404) dropItem(item);
    body.replaceChildren(el("div", { class: "recipe-detail feed-preview" }, [
      el("h1", { id: "recipe-detail-heading", class: "recipe-title", text: item.title }),
      el("p", { class: "feed-preview-error", role: "alert", text: failureText(r) }),
      originalLink(item.link, "badge badge-link"),
    ].filter(Boolean)));
    return;
  }
  // Read now: the warning sign goes (the server stored it too).
  if (item.unreadable !== null && item.unreadable !== undefined) {
    item.unreadable = null;
    const li = rowFor(item.id);
    if (li) { updateRow(li); clearRowError(item); }
  }
  renderPreview(item, r.data);
}

function previewAction(item, data, errorLine) {
  // Saved, whatever its state (an added item can be dismissed).
  if (item.recipe) {
    return savedState(item.recipe, tx("Added"), tx("Added (in Recently deleted)"));
  }
  if (data.in_library) return savedState(data.in_library, tx("In library"), tx("In library (in Recently deleted)"));
  return el("button", {
    type: "button", class: "btn-primary feed-preview-add", text: tx("Add recipe"),
    onclick: async (e) => {
      const button = e.currentTarget;
      errorLine.textContent = "";
      const result = await addItem(item, button);
      if (!result || !button.isConnected) return;
      if (result.error) { errorLine.textContent = result.error; return; }
      if (result.result === "in_library") data.in_library = result.recipe;
      const action = previewAction(item, data, errorLine);
      button.replaceWith(action);
      if (action) action.focus();
    },
  });
}

function renderPreview(item, data) {
  const isPartName = window.OTP_AMOUNTS.isPartName;
  const errorLine = el("p", { class: "feed-preview-error", role: "status" });
  const facts = [
    data.servings ? tx("Servings: {1}", { 1: data.servings }) : null,
    data.prep_time ? tx("Prep: {1}", { 1: window.OTP_AMOUNTS.readableTime(data.prep_time) }) : null,
    data.cook_time ? tx("Cook: {1}", { 1: window.OTP_AMOUNTS.readableTime(data.cook_time) }) : null,
    data.total_time ? tx("Total: {1}", { 1: window.OTP_AMOUNTS.readableTime(data.total_time) }) : null,
  ].filter(Boolean);
  if (data.state) item.state = data.state;
  if (data.recipe) item.recipe = data.recipe;
  let n = 0;
  $("#recipe-detail-body").replaceChildren(el("div", { class: "recipe-detail feed-preview" }, [
    el("div", { class: "recipe-detail-header" }, [
      el("div", { class: "recipe-detail-header-main" }, [
        el("h1", { id: "recipe-detail-heading", class: "recipe-title", text: data.title }),
        el("div", { class: "recipe-detail-badges" }, [
          el("span", { class: "badge badge-source-feed", text: tx("Feed") }),
          originalLink(data.source_url, "badge badge-link"),
        ].filter(Boolean)),
      ]),
      el("div", { class: "feed-preview-action" }, [previewAction(item, data, errorLine)].filter(Boolean)),
    ]),
    errorLine,
    el("p", { class: "field-hint feed-preview-note", text: tx("A preview from {1}: nothing is saved until you add it.", { 1: item.feed_name }) }),
    data.same_title && !data.in_library && item.state !== "added"
      ? el("p", { class: "field-hint feed-preview-note", text: tx("A recipe with this title is already in your library.") }) : null,
    facts.length ? el("div", { class: "recipe-meta" }, facts.map((f) => el("span", { text: f }))) : null,
    el("div", { class: "recipe-body" }, [
      el("section", { class: "recipe-ingredients" }, [
        el("h2", { text: tx("Ingredients") }),
        el("ul", { class: "ingredients-list" }, (data.ingredients || []).map((t) => isPartName(t)
          ? el("li", { class: "list-part", text: t }) : el("li", { text: t }))),
      ]),
      el("section", { class: "recipe-steps" }, [
        el("h2", { text: tx("Instructions") }),
        el("ol", { class: "steps-list" }, (data.steps || []).map((t) => isPartName(t)
          ? el("li", { class: "list-part", text: t }) : el("li", { value: String(++n), text: t }))),
      ]),
    ]),
  ].filter(Boolean)));
  const li = rowFor(item.id);
  if (li) updateRow(li);
}

// -------------------------------------------------------------------
// Feed settings: add, rename, remove
// -------------------------------------------------------------------
let settingsChanged = false;

function openSettings(focusAdd = false) {
  renderSettingsList();
  addStatus.textContent = "";
  settingsChanged = false;
  settingsOverlay._onClose = () => { if (settingsChanged && feedsPageShown()) openPage(view.generation, false); };
  openModal(settingsOverlay);
  if (focusAdd || !view.feeds.length) addInput.focus();
}

// -------------------------------------------------------------------
// Keyword rules (0275; specs/rss-feeds-2-spec.md, part 2): a new item whose
// title has one is stored dismissed. One list for every feed, and each
// feed's own. Typed in a box of their own; each saved rule is a row with a
// switch to turn it off or on and an × to delete it (owner, 2026-12-11:
// 0306 and 0308). Every change saves at once. Commas add several.
// -------------------------------------------------------------------
// collapsed: the rows in a closed "Your rules (n)" disclosure, opened by
// its arrow (owner, 2026-12-11), for the list for every feed; a feed's own
// are already inside its "Rules for this feed".
function rulesEditor(id, name, rules, off, save, onSaved, collapsed = false) {
  let current = rules.slice();
  let paused = new Set(off);
  let busy = false;
  const list = el("ul", { class: "feed-rule-list", role: "list", "aria-label": name });
  const input = el("input", { type: "text", id, class: "feed-rules-input", autocomplete: "off", spellcheck: "false",
    enterkeyhint: "done", placeholder: tx("roundup, giveaway…"), maxlength: "500" });
  const addButton = el("button", { type: "button", class: "btn-secondary btn-small feed-rules-add", text: tx("Add") });
  const status = el("p", { class: "field-hint feed-rules-status", role: "status" });
  const summary = collapsed ? el("summary") : null;
  const holder = collapsed ? el("details", { class: "feed-rule-details" }, [summary, list]) : list;

  const draw = () => {
    list.replaceChildren(...current.map((rule) => {
      const on = !paused.has(rule);
      const toggle = el("input", { type: "checkbox", role: "switch", class: "switch feed-rule-switch",
        "aria-label": tx("Use the rule {1}", { 1: rule }) });
      toggle.checked = on;
      toggle.addEventListener("change", () => setOn(rule, toggle.checked, toggle));
      return el("li", { class: on ? "feed-rule" : "feed-rule feed-rule-off" }, [
        toggle,
        el("span", { class: "feed-rule-text", text: rule }),
        el("button", { type: "button", class: "have-chip-remove feed-rule-remove",
          "aria-label": tx("Delete the rule {1}", { 1: rule }), onclick: () => remove(rule) }, [icon("clear")]),
      ]);
    }));
    holder.hidden = !current.length;
    if (summary) summary.textContent = tx("Your rules ({1})", { 1: current.length });
  };

  const send = async (nextRules, nextOff) => {
    busy = true;
    addButton.disabled = true;
    const r = await save(nextRules, [...nextOff]);
    busy = false;
    addButton.disabled = false;
    if (!r.ok) { status.textContent = failureText(r); draw(); return null; }
    current = r.data.rules.slice();
    paused = new Set(r.data.off);
    draw();
    settingsChanged = true;
    if (onSaved) onSaved(current);
    return r;
  };

  const report = (said) => { status.textContent = said; announce(said); };
  const withDismissed = (r, said) => (r.data.dismissed
    ? `${said} ${txn(r.data.dismissed, "{n} new item dismissed.", "{n} new items dismissed.")}` : said);

  async function add() {
    if (busy) return;
    const typed = input.value.split(",").map((w) => w.trim()).filter(Boolean);
    if (!typed.length) { input.focus(); return; }
    if (typed.some((w) => w.length > view.ruleChars)) {
      status.textContent = tx("A rule is at most {1} characters.", { 1: view.ruleChars });
      input.focus();
      return;
    }
    const before = current.length;
    const r = await send([...current, ...typed], paused);
    input.focus();
    if (!r) return;
    input.value = "";
    report(current.length === before ? tx("Already in your rules.") : withDismissed(r, tx("Rule saved.")));
  }

  async function setOn(rule, on, toggle) {
    if (busy) { toggle.checked = !on; return; }
    const next = new Set(paused);
    if (on) next.delete(rule); else next.add(rule);
    const r = await send(current, next);
    const again = list.querySelector(`.feed-rule-switch[aria-label="${CSS.escape(tx("Use the rule {1}", { 1: rule }))}"]`);
    if (again) again.focus();
    if (!r) return;
    report(on ? withDismissed(r, tx("Rule {1} on.", { 1: rule })) : tx("Rule {1} off.", { 1: rule }));
  }

  async function remove(rule) {
    if (busy) return;
    const next = new Set(paused);
    next.delete(rule);
    const r = await send(current.filter((x) => x !== rule), next);
    input.focus();
    if (!r) return;
    report(tx("Deleted the rule {1}.", { 1: rule }));
  }

  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } });
  addButton.addEventListener("click", add);
  draw();
  return [
    el("label", { class: "visually-hidden", for: id, text: tx("Add a rule to {1}", { 1: name }) }),
    el("div", { class: "feed-rules-row" }, [input, addButton]),
    status,
    holder,
  ];
}

function renderRulesSection() {
  const section = $("#feed-rules-all-section");
  section.hidden = !view.feeds.length;
  section.replaceChildren(
    el("h3", { class: "settings-group-title feed-settings-title", id: "feed-rules-all-title", text: tx("Rules") }),
    el("p", { class: "field-hint", id: "feed-rules-all-hint",
      text: tx("New posts whose title has a rule that's on go straight to Dismissed. Separate several with commas.") }),
    ...rulesEditor("feed-rules-all", tx("Rules for every feed"), view.rules, view.rulesOff, async (rules, off) => {
      const r = await call(`${API}/feed-rules`, jsonBody("PUT", { rules, off }));
      if (r.ok) { view.rules = r.data.rules; view.rulesOff = r.data.off; }
      return r;
    }, null, true),
  );
}

function feedRules(f) {
  f.rules = f.rules || [];
  f.rules_off = f.rules_off || [];
  const summary = () => (f.rules.length ? tx("Rules for this feed ({1})", { 1: f.rules.length }) : tx("Rules for this feed"));
  const details = el("details", { class: "feed-setting-rules" }, [
    el("summary", { text: summary() }),
    ...rulesEditor(`feed-rules-${f.id}`, tx("Rules for {1}", { 1: f.name }), f.rules, f.rules_off, async (rules, off) => {
      const r = await call(`${API}/feeds/${f.id}/rules`, jsonBody("PUT", { rules, off }));
      if (r.ok) { f.rules = r.data.rules; f.rules_off = r.data.off; }
      return r;
    }, () => { details.querySelector("summary").textContent = summary(); }),
  ]);
  return details;
}

// -------------------------------------------------------------------
// OPML (0277; specs/rss-feeds-2-spec.md, part 4): the feeds out as a file
// other readers take, and in from one. Imported feeds aren't fetched until
// the refresh started right after.
// -------------------------------------------------------------------
function renderOpmlSection() {
  const existing = $("#feed-opml-export");
  if (existing) { existing.disabled = !view.feeds.length; return; }   // its status kept
  const section = $("#feed-opml-section");
  const status = el("p", { class: "field-hint feed-opml-status", id: "feed-opml-status", role: "status" });
  const file = el("input", { type: "file", id: "feed-opml-file", class: "visually-hidden",
    accept: ".opml,.xml,text/x-opml,text/xml,application/xml" });
  file.addEventListener("change", () => importOpml(file, status));
  section.replaceChildren(
    el("h3", { class: "settings-group-title feed-settings-title", id: "feed-opml-title", text: tx("Import and export") }),
    el("div", { class: "feed-opml-row" }, [
      el("button", { type: "button", class: "btn-secondary btn-small", id: "feed-opml-export", text: tx("Export feeds (OPML)"),
        disabled: view.feeds.length ? null : "", onclick: (e) => exportOpml(e.currentTarget, status) }),
      el("label", { class: "btn-secondary btn-small feed-opml-import", for: "feed-opml-file", text: tx("Import feeds (OPML)") }),
      file,
    ]),
    el("p", { class: "field-hint", text: tx("OPML is the feed list other readers use. Rules aren't in it; backups keep them.") }),
    status,
  );
}

async function exportOpml(button, status) {
  button.disabled = true;
  try {
    const res = await fetch(`${API}/feeds/opml`);
    if (!res.ok) { status.textContent = tx("The server couldn't build the file (error {1}). Nothing was downloaded.", { 1: res.status }); return; }
    saveBlob(await res.blob(), filenameFromResponse(res) || "open-the-pantry-feeds.opml");
    status.textContent = tx("Exported {1}.", { 1: txn(view.feeds.length, "{n} feed", "{n} feeds") });
  } catch {
    status.textContent = noNetwork();
  } finally {
    button.disabled = false;
  }
}

async function importOpml(input, status) {
  const chosen = input.files && input.files[0];
  if (!chosen) return;
  const fd = new FormData();
  fd.append("file", chosen);
  input.value = "";
  status.replaceChildren(tx("Importing…"));
  const r = await call(`${API}/feeds/opml`, { method: "POST", body: fd });
  if (!r.ok) { status.replaceChildren(failureText(r)); return; }
  const { imported, skipped } = r.data;
  const more = r.data.skipped_more || 0;
  const said = `${txn(imported.length, "{n} feed imported", "{n} feeds imported")}, ${txn(skipped.length + more, "{n} feed left out", "{n} feeds left out")}.`;
  status.replaceChildren(said, skipped.length ? el("ul", { class: "feed-opml-skipped" }, [
    ...skipped.map((s) => el("li", { text: `${s.name || s.url} — ${s.error}` })),
    more ? el("li", { text: tx("and {1} more", { 1: more }) }) : null,
  ]) : "");
  announce(said);
  if (!imported.length) return;
  settingsChanged = true;
  await loadFeeds();
  renderSettingsList();
  // The new feeds, fetched now (page-open rules: the others refreshed in
  // the last 15 minutes are left alone).
  refreshFeeds(true);
}

function renderSettingsList() {
  renderRulesSection();
  renderOpmlSection();
  settingsList.replaceChildren(...view.feeds.map((f) => {
    const input = el("input", { type: "text", id: `feed-name-${f.id}`, class: "feed-name-input", value: f.name,
      maxlength: "200", autocomplete: "off" });
    const rename = async () => {
      const name = input.value.trim();
      if (!name || name === f.name) { input.value = f.name; return; }
      const r = await call(`${API}/feeds/${f.id}`, jsonBody("PATCH", { name }));
      if (!r.ok) { announceError(failureText(r)); return; }
      f.name = r.data.name;
      input.value = f.name;
      settingsChanged = true;
      announce(tx("Renamed {1}.", { 1: f.name }));
    };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); rename(); } });
    return el("li", { class: "feed-setting" }, [
      el("label", { class: "visually-hidden", for: input.id, text: tx("Name of the feed {1}", { 1: f.url }) }),
      el("div", { class: "feed-setting-row" }, [
        input,
        el("button", { type: "button", class: "btn-secondary btn-small", text: tx("Rename"),
          "aria-label": tx("Rename {1}", { 1: f.name }), onclick: rename }),
        el("button", { type: "button", class: "btn-secondary btn-small btn-danger", text: tx("Remove"),
          "aria-label": tx("Remove {1}", { 1: f.name }), onclick: (e) => removeFeed(f, e.currentTarget) }),
      ]),
      el("p", { class: "field-hint feed-setting-url", text: f.url }),
      f.status ? el("p", { class: "field-hint feed-setting-status", text: statusText(f) }) : null,
      feedRules(f),
    ]);
  }));
}

async function removeFeed(f, button) {
  if (!confirm(tx("Remove {1}? Its items go too.", { 1: f.name }))) return;
  button.disabled = true;
  const r = await call(`${API}/feeds/${f.id}`, { method: "DELETE" });
  if (!r.ok && r.status !== 404) { button.disabled = false; announceError(failureText(r)); return; }
  view.feeds = view.feeds.filter((x) => x.id !== f.id);
  settingsChanged = true;
  renderSettingsList();
  addInput.focus();
  announce(tx("Removed {1}.", { 1: f.name }));
}

async function onAddFeed(e) {
  e.preventDefault();
  const url = addInput.value.trim();
  if (!url) { addStatus.textContent = tx("Enter a blog's or a feed's address."); addInput.focus(); return; }
  const button = $("#feed-add-submit");
  button.disabled = true;
  addStatus.textContent = tx("Looking for the feed…");
  const r = await call(`${API}/feeds`, jsonBody("POST", { url }));
  button.disabled = false;
  if (!r.ok) {
    addStatus.textContent = failureText(r);
    addInput.focus();
    return;
  }
  addInput.value = "";
  settingsChanged = true;
  await loadFeeds();
  renderSettingsList();
  addStatus.textContent = tx("Added {1}.", { 1: r.data.name });
  announce(tx("Added {1}.", { 1: r.data.name }));
}

// -------------------------------------------------------------------
// Init
// -------------------------------------------------------------------
export function initFeeds() {
  $("#feeds-back").addEventListener("click", () => {
    // A new history entry: Back returns to this page. pushState, not
    // location.hash = "": going to "#" scrolls to the top, and the library
    // under the page is where it was left.
    history.pushState(null, "", location.pathname + location.search);
    route();
  });
  refreshButton.addEventListener("click", () => refreshFeeds(false));
  $("#feeds-settings").addEventListener("click", () => openSettings(false));
  $("#feed-settings-close").addEventListener("click", () => closeModal(settingsOverlay));
  settingsOverlay.addEventListener("click", (e) => { if (e.target === settingsOverlay) closeModal(settingsOverlay); });
  addForm.addEventListener("submit", onAddFeed);
  window.addEventListener("hashchange", route);
  route();
}

export { feedsPageShown };
