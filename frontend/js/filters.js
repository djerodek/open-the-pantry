// The tag drawer, filters, search and grouping (moved from app.js;
// review-0316 addendum A): the drawer's tag tree, the filter panel and its
// leave-out chips, the time filter, Clear filters, the search box and its
// tips, and the grouping tabs.
//
// As in settings.js and feeds.js: app.js imports this module and this
// module imports app.js, so this one runs first. At the top level: only
// function declarations, element lookups and constants; the rest in initFilters(),
// which app.js calls where this code was (so listeners keep their order).
import {
  $, $$, announce, announceError, API, currentRecipes, durationLabel, el, groupLabel, isDrawer, loadRecipes,
  monthName, openBin, renderRecipeList, setSidebar, sidebarOpen, state, tagLabel, tx, txn, valueLabel
} from "./app.js";
import { clearHave, haveActive } from "./have.js";
let uiTimeLevel1 = null;   // UI-only: which coarse hour bucket is expanded in the time filter

// -------------------------------------------------------------------
// Clearing filters
//
// One function, three entry points (toolbar, filter panel, sidebar) so
// they cannot drift apart. It clears the SEARCH BOX as well as the tag
// and time filters: all three narrow the list, they combine, and a
// forgotten search term is exactly the one people don't think to look
// for when the list seems wrong.
// -------------------------------------------------------------------
function activeFilterCount() {
  return state.filterTags.size + state.excludeTags.size
    + (state.maxMinutes != null ? 1 : 0)
    + (state.pace.size || state.excludePace.size ? 1 : 0)
    + (state.toReview || state.reviewExcluded ? 1 : 0)
    + (state.season ? 1 : 0)
    + (haveActive() ? 1 : 0)
    + (state.query ? 1 : 0);
}

function clearAllFilters() {
  state.filterTags.clear();
  state.excludeTags.clear();
  state.maxMinutes = null;
  state.timeExcluded = false;
  uiTimeLevel1 = null;
  state.pace.clear();
  state.excludePace.clear();
  state.toReview = false;
  state.reviewExcluded = false;
  state.season = null;
  clearHave({ reload: false });
  state.query = "";
  const searchInput = $("#search-input");
  if (searchInput) searchInput.value = "";
  syncSearchClear();
  renderSidebar();
  if (!$("#filter-panel").hidden) renderFilterPanel();
  syncClearFiltersButton();
  loadRecipes();
  announce(tx("Filters cleared."));
}

// The toolbar button carries the count and hides itself when nothing is
// active -- a permanently visible "Clear filters" that usually does
// nothing is just noise.
function syncClearFiltersButton() {
  const btn = $("#clear-filters-btn");
  if (!btn) return;
  const n = activeFilterCount();
  btn.hidden = n === 0;
  btn.textContent = tx("Clear filters ({1})", { 1: n });
}

// -------------------------------------------------------------------
// Tag sidebar
// -------------------------------------------------------------------

// Persisted set of open group keys. A missing/corrupt entry means "none
// open", which is the intended first-run state.
function loadExpandedGroups() {
  try {
    const raw = localStorage.getItem("recipe-app-expanded-groups");
    if (!raw) return new Set();
    const arr = JSON.parse(raw);
    return new Set(Array.isArray(arr) ? arr : []);
  } catch { return new Set(); }
}

function saveExpandedGroups() {
  try {
    localStorage.setItem("recipe-app-expanded-groups", JSON.stringify([...state.expandedGroups]));
  } catch { /* private mode / storage disabled -- collapsing still works for this session */ }
}

function toggleGroup(key) {
  if (state.expandedGroups.has(key)) state.expandedGroups.delete(key);
  else state.expandedGroups.add(key);
  saveExpandedGroups();
  renderSidebar();
}

// A collapsible section: a header button that owns its own body. The body
// is a sibling rather than a child so the header stays a single, simple
// hit target.
function collapsibleSection(key, label, opts, children) {
  const forced = opts.forceOpen;
  const open = forced || state.expandedGroups.has(key);
  const body = el("div", { class: "tag-group-body", id: `group-body-${key}` }, children);
  if (!open) body.hidden = true;

  const header = el("button", {
    type: "button",
    class: opts.sub ? "tag-group-toggle tag-group-toggle-sub" : "tag-group-toggle",
    "aria-expanded": String(open),
    "aria-controls": `group-body-${key}`,
    // Kept open while one of its filters is active: closing it would hide
    // a filter that's narrowing the list. The tap says so instead of
    // doing nothing.
    onclick: () => (forced ? announceError(tx("This group stays open while one of its filters is on.")) : toggleGroup(key)),
  }, [
    el("span", { class: "tag-group-chevron", "aria-hidden": "true", text: "›" }),
    el("span", { class: "tag-group-label", text: label }),
    // When a group is closed, its active filters are invisible. The count
    // keeps them discoverable so you can't forget a filter is narrowing
    // the list.
    opts.activeCount ? el("span", { class: "tag-group-count", text: String(opts.activeCount) }) : null,
  ]);
  if (forced) {
    header.setAttribute("data-forced-open", "true");
    header.setAttribute("aria-disabled", "true");
    header.title = tx("This group stays open while one of its filters is on.");
  }

  return el("div", { class: "tag-group" }, [header, body]);
}

// Tag groups (Meal Type, Cooking Style, Main Ingredient, Custom, and any
// added in Settings) come from the server; this list is only the
// fallback if that request fails. Built as this module loads, before
// app.js has run, so i18n.js's tx is read directly (app.js's isn't set yet).
const BUILTIN_GROUPS = [
  { key: "meal_type", label: window.OTP_I18N.tx("Meal Type"), builtin: true },
  { key: "cooking_style", label: window.OTP_I18N.tx("Cooking Style"), builtin: true },
  { key: "main_ingredient", label: window.OTP_I18N.tx("Main Ingredient"), builtin: true },
  { key: "custom", label: window.OTP_I18N.tx("Custom"), builtin: true },
];
function tagGroups() {
  return (state.tagGroups && state.tagGroups.length ? state.tagGroups : BUILTIN_GROUPS).map((g) => [g.key, groupLabel(g.key, g.label)]);
}

// A failure here (the NAS restarting, a dropped connection) leaves the
// tags as they were and lets the page carry on to the recipe list, which
// shows its own error with a retry. It used to stop the start-up there,
// with an empty page and no message.
async function loadTags() {
  try {
    const [res, gres] = await Promise.all([fetch(`${API}/tags`), fetch(`${API}/tag-groups`).catch(() => null)]);
    if (res.ok) {
      const tags = await res.json();
      if (Array.isArray(tags)) {
        state.allTags = tags;
        // A filter on a tag that's gone (its last recipe lost it) would
        // show nothing and couldn't be turned off from the side menu.
        const names = new Set(tags.map((t) => t.name));
        for (const set of [state.filterTags, state.excludeTags]) for (const n of [...set]) if (!names.has(n)) set.delete(n);
      }
    }
    if (gres && gres.ok) state.tagGroups = await gres.json();
  } catch { /* offline: keep what we have */ }
  renderGroupingToggle();
  renderSidebar();
}

// "All" plus one button per group that has tags ("Custom" stays in the
// sidebar and filter panel only, as before).
function renderGroupingToggle() {
  const wrap = $(".grouping-toggle");
  if (!wrap) return;
  const groups = tagGroups().filter(([k]) => k !== "custom" && state.allTags.some((t) => t.category === k));
  if (state.grouping !== "all" && !groups.some(([k]) => k === state.grouping)) state.grouping = "all";
  wrap.innerHTML = "";
  for (const [key, label] of [["all", tx("All")], ...groups]) {
    wrap.appendChild(el("button", { type: "button", "data-group": key, "aria-pressed": String(state.grouping === key), text: label }));
  }
}

async function loadTimeBuckets() {
  try {
    const res = await fetch(`${API}/time-buckets`);
    if (res.ok) {
      const buckets = await res.json();
      if (Array.isArray(buckets)) state.timeBuckets = buckets;
    }
  } catch { /* offline: keep what we have */ }
}

function renderSidebar() {
  const container = $("#tag-tree");
  container.innerHTML = "";
  const categories = tagGroups();

  // Expand/collapse everything at once -- with all groups closed by
  // default this is the one control that makes the whole tree browsable
  // without hunting through headers.
  const present = categories
    .filter(([k]) => state.allTags.some((t) => t.category === k))
    .map(([k]) => k);
  const anyOpen = present.some((k) => state.expandedGroups.has(k));

  // Clear filters sits in its own bordered region ABOVE the tag tree, not
  // among the categories: in a list of tappable tag names an identically
  // shaped button is easy to hit by accident while scanning.
  if (activeFilterCount()) {
    container.appendChild(el("div", { class: "sidebar-clear-region" }, [
      el("button", {
        type: "button", class: "btn-secondary btn-clear-filters",
        text: tx("Clear filters ({1})", { 1: activeFilterCount() }),
        onclick: clearAllFilters,
      }),
    ]));
  }

  // Recipes saved without review (batch links, batch PDFs, email). Shown
  // only while there are some, or while the filter is on.
  if (state.reviewCount || state.toReview || state.reviewExcluded) {
    const mode = state.toReview ? "in" : state.reviewExcluded ? "out" : null;
    container.appendChild(el("div", { class: "sidebar-review-region" }, [
      filterButton("tag-node review-filter", tx("To review ({1})", { 1: state.reviewCount }), mode, () => {
        const next = nextFilterMode(mode);
        state.toReview = next === "in";
        state.reviewExcluded = next === "out";
        renderSidebar();
        syncClearFiltersButton();
        loadRecipes();
      }),
    ]));
  }

  // Recently deleted: only while something is waiting there.
  if (state.binCount) {
    container.appendChild(el("div", { class: "sidebar-review-region" }, [
      el("button", {
        type: "button", class: "tag-node review-filter", "aria-haspopup": "dialog", "aria-controls": "bin-overlay",
        text: tx("Recently deleted ({1})", { 1: state.binCount }),
        onclick: openBin,
      }),
    ]));
  }

  container.appendChild(el("div", { class: "tag-tree-actions" }, [
    el("button", {
      type: "button", class: "tag-tree-expand-all",
      text: anyOpen ? tx("Collapse all") : tx("Expand all"),
      onclick: () => {
        if (anyOpen) state.expandedGroups.clear();
        else {
          present.forEach((k) => state.expandedGroups.add(k));
          // Sub-sections are keyed separately, so open them too.
          state.allTags.filter((t) => t.subgroup)
            .forEach((t) => state.expandedGroups.add(`${t.category}:${t.subgroup}`));
        }
        saveExpandedGroups();
        renderSidebar();
      },
    }),
  ]));

  for (const [catKey, catLabel] of categories) {
    const tagsInCat = state.allTags.filter((t) => t.category === catKey);
    if (!tagsInCat.length) continue;

    const activeCount = tagsInCat.filter((t) => tagMode(t.name)).length;
    const children = [];

    const mainTags = tagsInCat.filter((t) => !t.subgroup);
    for (const t of mainTags) children.push(makeTagButton(t));

    const subgroups = [...new Set(tagsInCat.filter((t) => t.subgroup).map((t) => t.subgroup))];
    for (const sg of subgroups) {
      const sgTags = tagsInCat.filter((t2) => t2.subgroup === sg);
      const sgKey = `${catKey}:${sg}`;
      const sgActive = sgTags.filter((t) => tagMode(t.name)).length;
      children.push(collapsibleSection(
        sgKey,
        sg === "cocktail" ? tx("Cocktail Prep") : sg,
        { sub: true, activeCount: sgActive, forceOpen: sgActive > 0 },
        sgTags.map(makeTagButton),
      ));
    }

    // A group holding an active filter is forced open regardless of the
    // saved state -- a filter you can't see is a filter you can't clear.
    container.appendChild(collapsibleSection(
      catKey, catLabel, { activeCount, forceOpen: activeCount > 0 }, children,
    ));
  }
}

// A filter is off, "in" (only these) or "out" (not these); each tap moves
// it on: off, in, out, off (owner, 2026-11-18).
function nextFilterMode(mode) {
  return mode === "in" ? "out" : mode === "out" ? null : "in";
}

// A filter's button in any of the three: pressed for in and out, and "out"
// marked with a cross and struck through (CSS [data-filter=out]), its
// accessible name saying so.
function filterButton(cls, label, mode, onclick) {
  return el("button", {
    class: cls, type: "button",
    "aria-pressed": String(Boolean(mode)), "data-filter": mode || "off",
    "aria-label": mode === "out" ? tx("{1}: left out", { 1: label }) : label,
    text: mode === "out" ? `\u2715 ${label}` : label,
    onclick,
  });
}

function tagMode(name) {
  return state.filterTags.has(name) ? "in" : state.excludeTags.has(name) ? "out" : null;
}

function toggleTagFilter(tagName) {
  const next = nextFilterMode(tagMode(tagName));
  state.filterTags.delete(tagName);
  state.excludeTags.delete(tagName);
  if (next === "in") state.filterTags.add(tagName);
  if (next === "out") state.excludeTags.add(tagName);
  renderSidebar();
  if (!$("#filter-panel").hidden) renderFilterPanel();
  syncClearFiltersButton();
  loadRecipes();
}

function makeTagButton(tag) {
  return filterButton("tag-node", tagLabel(tag), tagMode(tag.name), () => toggleTagFilter(tag.name));
}

// -------------------------------------------------------------------
// Filter panel (All tab): stacked tag filters (AND) + nested time filter
// -------------------------------------------------------------------
function makeFilterChip(tag) {
  return filterButton("filter-chip", tagLabel(tag), tagMode(tag.name), () => toggleTagFilter(tag.name));
}

function renderFilterPanel() {
  const panel = $("#filter-panel");
  panel.innerHTML = "";

  panel.appendChild(el("div", { class: "filter-panel-header" }, [
    el("h2", { class: "filter-panel-title", id: "filter-panel-title", text: tx("Filters") }),
    el("button", { class: "filter-panel-close", type: "button", "aria-label": tx("Close filters"), text: "\u00d7", onclick: closeFilterPanel }),
  ]));
  panel.appendChild(el("p", { class: "field-hint filter-modes-hint",
    text: tx("Tap a filter once to show only those recipes, twice to leave them out, a third time to turn it off.") }));

  const categories = tagGroups();
  for (const [catKey, catLabel] of categories) {
    const tagsInCat = state.allTags.filter((t) => t.category === catKey);
    if (!tagsInCat.length) continue;
    panel.appendChild(el("div", { class: "filter-section" }, [
      el("div", { class: "filter-section-title", text: catLabel }),
      el("div", { class: "filter-chip-row" }, tagsInCat.map(makeFilterChip)),
    ]));
  }

  // Pace: the quick / moderate / long rating set from the card or detail
  // view. Selecting more than one shows recipes with any of them.
  panel.appendChild(el("div", { class: "filter-section" }, [
    el("div", { class: "filter-section-title", text: tx("Pace") }),
    el("div", { class: "filter-chip-row" }, ["quick", "moderate", "long"].map((v) => {
      const mode = state.pace.has(v) ? "in" : state.excludePace.has(v) ? "out" : null;
      return filterButton("filter-chip", valueLabel(v), mode, () => {
        const next = nextFilterMode(mode);
        state.pace.delete(v);
        state.excludePace.delete(v);
        if (next === "in") state.pace.add(v);
        if (next === "out") state.excludePace.add(v);
        renderFilterPanel();
        syncClearFiltersButton();
        loadRecipes();
      });
    })),
  ]));

  // In season (owner, 2026-11-18): recipes with Quebec produce in high
  // season this month, from Mangez Québec's calendar; not greenhouse
  // produce, potatoes, garlic, onions or herbs (seasons.py).
  if (state.seasonFilter) panel.appendChild(el("div", { class: "filter-section" }, [
    el("div", { class: "filter-section-title", text: tx("Season (Quebec)") }),
    el("div", { class: "filter-chip-row" }, [
      filterButton("filter-chip season-filter", tx("In season in Quebec in {1}", { 1: monthName(new Date().getMonth()) }), state.season, () => {
        state.season = nextFilterMode(state.season);
        renderFilterPanel();
        syncClearFiltersButton();
        loadRecipes();
      }),
    ]),
    el("div", { class: "field-hint", text: tx("Quebec produce in high season (Mangez Québec's calendar), not greenhouse. Not for other regions.") }),
  ]));

  const timeSection = el("div", { class: "filter-section" });
  timeSection.appendChild(el("div", { class: "filter-section-title", text: tx("Cook Time") }));
  if (!state.timeBuckets.length) {
    timeSection.appendChild(el("div", { class: "field-hint", text: tx("No logged cook times yet \u2014 this filter appears once recipes have a real-world time logged.") }));
    // Set from the search box ("under 30 min") with nothing logged yet:
    // shown, so it can be turned off here too.
    if (state.maxMinutes != null) timeSection.appendChild(el("div", { class: "time-filter-row" }, [
      filterButton("filter-chip", `\u2264 ${durationLabel(state.maxMinutes)}`, state.timeExcluded ? "out" : "in", () => {
        clearTimeFilter();
        renderFilterPanel();
        syncClearFiltersButton();
        loadRecipes();
      }),
    ]));
  } else {
    // Each step's hour, the 20-minute ones rounded up: with every logged
    // time under an hour (20 and 40 minutes) there was no whole-hour step,
    // so no chip at all (found with review-0329).
    const hourBuckets = [...new Set(state.timeBuckets.map((b) => Math.ceil(b.minutes / 60) * 60))]
      .map((minutes) => ({ minutes }));
    // The hour chosen is in or out (state.timeExcluded). The finer steps
    // under it narrow "in" only: a change of mode goes back to the hour,
    // so "≤ 1h: left out" leaves out exactly that (DeepSeek review of 0215).
    timeSection.appendChild(el("div", { class: "time-filter-row" }, hourBuckets.map((b) => {
      const mode = uiTimeLevel1 !== b.minutes ? null : state.timeExcluded ? "out" : "in";
      return filterButton("filter-chip", `\u2264 ${durationLabel(b.minutes)}`, mode, () => {
        const next = nextFilterMode(mode);
        uiTimeLevel1 = next ? b.minutes : null;
        state.maxMinutes = next ? b.minutes : null;
        state.timeExcluded = next === "out";
        renderFilterPanel();
        syncClearFiltersButton();
        loadRecipes();
      });
    })));

    if (uiTimeLevel1 != null && !state.timeExcluded) {
      const subOptions = state.timeBuckets.filter((b) => b.minutes <= uiTimeLevel1);
      // A limit typed in the search box ("under 30 min") that isn't one of
      // the 20-minute steps gets its own chip among them.
      if (state.maxMinutes != null && !subOptions.some((b) => b.minutes === state.maxMinutes)) {
        subOptions.push({ minutes: state.maxMinutes });
        subOptions.sort((a, b) => a.minutes - b.minutes);
      }
      timeSection.appendChild(el("div", { class: "time-filter-row sub" }, subOptions.map((b) =>
        el("button", {
          class: "filter-chip", type: "button",
          "aria-pressed": String(state.maxMinutes === b.minutes),
          text: `\u2264 ${durationLabel(b.minutes)}`,
          onclick: () => {
            state.maxMinutes = state.maxMinutes === b.minutes ? uiTimeLevel1 : b.minutes;
            renderFilterPanel();
            syncClearFiltersButton();
            loadRecipes();
          },
        })
      )));
    }
  }
  panel.appendChild(timeSection);

  // Footer: filters apply as they're tapped, so "Done" only closes the
  // panel -- but it's the obvious way out, where a thumb reaches after
  // scrolling through the chips.
  const bits = [];
  const tagFilters = state.filterTags.size + state.excludeTags.size;
  if (tagFilters) bits.push(txn(tagFilters, "{n} tag filter", "{n} tag filters"));
  if (state.pace.size || state.excludePace.size) bits.push(tx("pace filter"));
  if (state.maxMinutes != null) bits.push(tx("time filter"));
  if (state.season) bits.push(tx("season filter"));
  if (state.query) bits.push(tx("search"));
  // Done on the left: the + button covers the bottom-right corner.
  panel.appendChild(el("div", { class: "filter-panel-footer" }, [
    el("button", { type: "button", class: "btn-primary", text: tx("Done"), onclick: closeFilterPanel }),
    activeFilterCount()
      ? el("button", { type: "button", class: "btn-secondary", text: tx("Clear filters"), onclick: clearAllFilters })
      : null,
    el("span", { class: "filter-panel-summary", text: bits.length ? tx("{1} active", { 1: bits.join(" + ") }) : tx("No filters active") }),
  ]));
}

function closeFilterPanel() {
  const panel = $("#filter-panel");
  if (panel.hidden) return;
  panel.hidden = true;
  const toggle = $("#filters-toggle");
  toggle.setAttribute("aria-expanded", "false");
  // In a closed drawer the button is off screen: the focus goes to ☰,
  // which opens it.
  (isDrawer() && !sidebarOpen() ? $("#sidebar-toggle") : toggle).focus();
}

// -------------------------------------------------------------------
// Search
// -------------------------------------------------------------------

// The X shows while the box has text. It empties the box, puts the cursor
// back in it, and, if a search was active, shows the full list again.
// Escape in the box does the same: on its own the browser would empty the
// box and leave the list filtered.
function syncSearchClear() {
  $("#search-clear").hidden = $("#search-input").value === "";
}
// "under 30 min" or « moins de 30 min » in the box (owner, 2026-12-17):
// taken out of the search and set as the Cook time filter, which counts
// the times you logged (owner's choice: recipes without one are left out,
// as with the filter's own buttons).
function takeTimeLimit() {
  const input = $("#search-input");
  const found = window.OTP_AMOUNTS.timeLimit(input.value);
  if (!found) return;
  state.maxMinutes = found.minutes;
  state.timeExcluded = false;
  uiTimeLevel1 = Math.ceil(found.minutes / 60) * 60;
  input.value = found.rest;
  syncSearchClear();
  if (!$("#filter-panel").hidden) renderFilterPanel();
  announce(tx("Cook time filter: {1} or less, from the times you logged.", { 1: durationLabel(found.minutes) }));
}

function clearTimeFilter() {
  state.maxMinutes = null;
  state.timeExcluded = false;
  uiTimeLevel1 = null;
}

function clearSearch() {
  const input = $("#search-input");
  input.value = "";
  syncSearchClear();
  input.focus();
  if (state.query) {
    state.query = "";
    syncClearFiltersButton();
    loadRecipes();
  }
}

// -------------------------------------------------------------------
// Listeners: tag drawer, search, grouping (app.js calls this where they
// were added before 0321, so they're added in the same order)
// -------------------------------------------------------------------
function initFilters() {
  // Escape closes the panel too, unless a dialog is open (it has its own).
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || $("#filter-panel").hidden) return;
    if ($$(".modal-overlay").some((o) => !o.hidden)) return;
    closeFilterPanel();
  });
  // The button is in the drawer (0268); the panel opens above the list, so on
  // a phone the drawer closes to show it.
  $("#filters-toggle").addEventListener("click", () => {
    const panel = $("#filter-panel");
    const willOpen = panel.hidden;
    panel.hidden = !willOpen;
    $("#filters-toggle").setAttribute("aria-expanded", String(willOpen));
    if (willOpen) {
      renderFilterPanel();
      if (isDrawer()) {
        setSidebar(false);
        const title = $("#filter-panel-title");
        if (title) { title.setAttribute("tabindex", "-1"); title.focus(); }
      }
    }
  });
  $("#search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    takeTimeLimit();
    state.query = $("#search-input").value.trim();
    syncClearFiltersButton();
    loadRecipes();
  });
  $("#search-input").addEventListener("input", syncSearchClear);
  $("#search-input").addEventListener("keydown", (e) => {
    if (e.key === "Escape" && e.target.value !== "") {
      e.preventDefault();
      clearSearch();
    }
  });
  $("#search-clear").addEventListener("click", clearSearch);
  // Search tips: what the box understands (search.py) and that filters can
  // leave recipes out too. Opens on hover with a mouse, and on a tap or
  // click, which keeps it open until a second tap, Escape or a tap elsewhere.
  (function searchHelp() {
    const toggle = $("#search-help-toggle");
    const box = $("#search-help");
    const code = (t) => el("code", { text: t });
    const tip = (...parts) => el("li", {}, parts.map((p) => (typeof p === "string" ? document.createTextNode(p) : p)));
    box.appendChild(el("h2", { text: tx("Search tips") }));
    box.appendChild(el("ul", {}, [
      tip(tx("Every word must match, from its start: "), code("chick"), tx(" finds chicken.")),
      tip(tx("It looks in titles, ingredients, steps, notes and tags, not the original imported text.")),
      tip(code("-word"), tx(" leaves out recipes with that word: "), code(tx("chicken -curry")), "."),
      tip(tx("Small typos are corrected, in words of four letters or more.")),
      tip(code(tx("under 30 min")), tx(" sets the Cook time filter, which counts the times you logged.")),
      tip(tx("Filters can leave recipes out too: tap a tag or filter twice.")),
    ]));
    let pinned = false;
    const show = (open) => {
      box.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      if (!open) return;
      // Under the box's left end, moved left as far as needed to stay on
      // screen (on a phone the box starts after the menu button).
      box.style.left = "";
      const r = box.getBoundingClientRect();
      const over = r.right - (document.documentElement.clientWidth - 8);
      // Never past the left edge either (DeepSeek review of 0215).
      if (over > 0) box.style.left = `${-Math.min(over, r.left - 8)}px`;
    };
    toggle.addEventListener("click", () => { pinned = !pinned || box.hidden; show(pinned); });
    toggle.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse" && !pinned) show(true); });
    toggle.addEventListener("pointerleave", (e) => {
      if (e.pointerType === "mouse" && !pinned && !box.matches(":hover")) show(false);
    });
    box.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse" && !pinned) show(false); });
    document.addEventListener("pointerdown", (e) => {
      if (!box.hidden && !box.contains(e.target) && !toggle.contains(e.target)) { pinned = false; show(false); }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !box.hidden) { pinned = false; show(false); toggle.focus(); }
    });
  })();
  // Going back to the page (and a reload in Firefox) can put the old text
  // back in the box without an input event.
  syncSearchClear();
  window.addEventListener("pageshow", syncSearchClear);
  // One listener on the container: the buttons are rebuilt when groups change.
  $(".grouping-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-group]");
    if (!btn) return;
    state.grouping = btn.dataset.group;
    $$(".grouping-toggle button").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
    const filtersToggle = $("#filters-toggle");
    filtersToggle.hidden = state.grouping !== "all";
    if (state.grouping !== "all") $("#filter-panel").hidden = true;
    renderRecipeList(currentRecipes);
  });
  $("#clear-filters-btn").addEventListener("click", clearAllFilters);
}

export {
  initFilters, BUILTIN_GROUPS, activeFilterCount, loadExpandedGroups, loadTags, loadTimeBuckets,
  renderFilterPanel, renderSidebar, syncClearFiltersButton, tagGroups,
};
