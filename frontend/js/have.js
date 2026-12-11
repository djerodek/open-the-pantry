// What can I make with… (0278; specs/what-can-i-make-spec.md): a few
// ingredients you want to use, as chips; the library ranked by how many of
// them each recipe uses, then by the share of the recipe they make up
// (app/have.py). Opened from the ☰ drawer; the panel sits above the list.
// The chips are kept per device. Suggestions come from the library's own
// ingredient names. Also Settings → Recipes → Staples, which count as on
// hand unless switched off.
//
// As in feeds.js: app.js imports this module and this module imports
// app.js, so this one runs first. At the top level: only function
// declarations, element lookups and constants; the rest in initHave().
import {
  API, tx, txn, el, $, announce, announceError, jsonBody, storageGet, storageSet, apiErrorText,
  loadRecipes, syncClearFiltersButton, isDrawer, setSidebar,
} from "./app.js";
import { icon } from "./icons.js";
import { toggleList } from "./toggle_list.js";

const STORE = "recipe-app-have";
const COLON = window.OTP_I18N.lang === "fr" ? "\u00a0: " : ": ";
const MAX_ITEMS = 12;
const ITEM_CHARS = 60;
const SUGGEST_DELAY_MS = 150;

const panel = $("#have-panel");
const toggle = $("#have-toggle");

const have = {
  items: loadItems(),
  suggestions: [],
  active: -1,            // the highlighted suggestion
  ticket: 0,
  timer: 0,
};

function loadItems() {
  try {
    const value = JSON.parse(storageGet(STORE) || "[]");
    return Array.isArray(value) ? value.filter((v) => typeof v === "string" && v.trim()).slice(0, MAX_ITEMS) : [];
  } catch {
    return [];
  }
}

function saveItems() {
  storageSet(STORE, JSON.stringify(have.items));
}

function haveActive() {
  return have.items.length > 0;
}

function haveParams(params) {
  for (const item of have.items) params.append("have", item);
}

// "Uses 4 of your 6: chicken, rice, garlic, lime · 5 other ingredients".
// Tiles show the count alone (the rest is hidden by the stylesheet).
function haveCardLine(recipe) {
  const h = recipe.have;
  if (!h) return null;
  const others = h.others ? txn(h.others, "{n} other ingredient", "{n} other ingredients") : tx("nothing else");
  // The share orders recipes using as many (owner, with review-0278 #5),
  // so the card shows it beside the count it could seem to contradict.
  const share = tx("{1}% of the recipe", { 1: Math.round((h.share || 0) * 100) });
  return el("p", { class: "card-have" }, [
    el("span", { class: "card-have-count", text: tx("Uses {1} of your {2}", { 1: h.uses.length, 2: h.of }) }),
    // French puts a no-break space before the colon (review-0280 N1).
    el("span", { class: "card-have-detail", text: `${COLON}${h.uses.join(", ")} · ${share} · ${others}` }),
  ]);
}

// Which items match is the server's business (stems, plurals, accents);
// here only repeats typed exactly the same way are dropped.
function addItem(text) {
  const item = text.replace(/\s+/g, " ").trim().slice(0, ITEM_CHARS);
  if (!item) return false;
  // Nothing to match ("&", "%"): not a chip (review-0278 #6).
  if (!/[\p{L}\p{N}]/u.test(item)) {
    announce(tx("Type an ingredient's name."));
    return false;
  }
  if (have.items.some((i) => i.toLowerCase() === item.toLowerCase())) return true;
  if (have.items.length >= MAX_ITEMS) {
    announce(tx("At most {1} ingredients.", { 1: MAX_ITEMS }));
    return false;
  }
  have.items.push(item);
  changed();
  return true;
}

function removeItem(index) {
  const [gone] = have.items.splice(index, 1);
  changed();
  announce(tx("Removed {1}", { 1: gone }));
}

function changed() {
  saveItems();
  renderChips();
  syncClearFiltersButton();
  loadRecipes();
}

// Clear filters, and the panel's Clear.
function clearHave({ reload = true, close = true } = {}) {
  if (!have.items.length && panel.hidden) return;
  have.items = [];
  saveItems();
  if (close) closePanel(false);
  else renderChips();
  if (reload) { syncClearFiltersButton(); loadRecipes(); }
}

// -------------------------------------------------------------------
// The panel
// -------------------------------------------------------------------
function input() {
  return $("#have-input");
}

function renderPanel() {
  const box = el("input", {
    type: "text", id: "have-input", class: "have-input", autocomplete: "off", spellcheck: "false",
    maxlength: String(ITEM_CHARS), role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false",
    "aria-controls": "have-suggestions", "aria-describedby": "have-hint",
    placeholder: tx("chicken, rice, broccoli…"),
  });
  box.addEventListener("input", onInput);
  box.addEventListener("keydown", onKey);
  box.addEventListener("blur", () => setTimeout(hideSuggestions, 150));
  panel.replaceChildren(
    el("div", { class: "have-head" }, [
      el("h2", { id: "have-title", class: "have-title", text: tx("What can I make with…") }),
      el("button", { type: "button", class: "btn-secondary btn-small", id: "have-clear", text: tx("Clear"),
        onclick: () => { clearHave(); announce(tx("Cleared: every recipe shows again.")); } }),
    ]),
    el("label", { for: "have-input", class: "have-label", text: tx("Ingredients to use") }),
    el("div", { class: "have-field" }, [
      // role="list": Safari drops a list's role with display: contents (review-0278 N7).
      el("ul", { class: "have-chips", id: "have-chips", role: "list", "aria-label": tx("Ingredients to use") }),
      el("div", { class: "have-combo" }, [
        box,
        el("ul", { id: "have-suggestions", class: "have-suggestions", role: "listbox",
          "aria-label": tx("Ingredients in your recipes"), hidden: "" }),
      ]),
    ]),
    el("p", { class: "field-hint", id: "have-hint",
      text: tx("Enter or a comma adds one. Recipes using the most of them come first. Staples such as salt and oil count as on hand (Settings → Recipes → Staples). No synonyms: “scallion” isn't “green onion”.") }),
  );
  renderChips();
}

function renderChips() {
  const list = $("#have-chips");
  if (!list) return;
  list.replaceChildren(...have.items.map((item, i) => el("li", { class: "have-chip" }, [
    el("span", { text: item }),
    el("button", { type: "button", class: "have-chip-remove", "aria-label": tx("Remove {1}", { 1: item }),
      onclick: () => { removeItem(i); input().focus(); } }, [icon("clear")]),
  ])));
  list.hidden = !have.items.length;
}

function openPanel(focus = true) {
  if (panel.hidden) {
    renderPanel();
    panel.hidden = false;
  }
  toggle.setAttribute("aria-expanded", "true");
  if (focus) input().focus();
}

function closePanel(focusToggle = true) {
  panel.hidden = true;
  panel.replaceChildren();
  toggle.setAttribute("aria-expanded", "false");
  // In a closed drawer the button can't take the focus (inert): ☰ does.
  if (focusToggle) (toggle.closest("[inert]") ? $("#sidebar-toggle") : toggle).focus();
}

// -------------------------------------------------------------------
// Typing: chips and suggestions
// -------------------------------------------------------------------
function onInput(e) {
  const box = e.currentTarget;
  // A comma (typed or pasted) adds what comes before it.
  if (box.value.includes(",")) {
    const parts = box.value.split(",");
    const rest = parts.pop();
    for (const p of parts) addItem(p);
    box.value = rest.trimStart();
  }
  clearTimeout(have.timer);
  const prefix = box.value.trim();
  if (!prefix) { hideSuggestions(); return; }
  have.timer = setTimeout(() => suggest(prefix), SUGGEST_DELAY_MS);
}

async function suggest(prefix) {
  const ticket = ++have.ticket;
  let names = [];
  try {
    const res = await fetch(`${API}/ingredient-names?prefix=${encodeURIComponent(prefix)}`);
    if (res.ok) names = (await res.json()).names || [];
  } catch { /* no suggestions: typing still works */ }
  if (ticket !== have.ticket || !input() || input().value.trim() !== prefix) return;
  const chosen = new Set(have.items.map((i) => i.toLowerCase()));
  showSuggestions(names.filter((n) => !chosen.has(n.toLowerCase())));
}

function showSuggestions(names) {
  const list = $("#have-suggestions");
  have.suggestions = names;
  have.active = -1;
  list.replaceChildren(...names.map((name, i) => el("li", {
    id: `have-suggestion-${i}`, role: "option", class: "have-suggestion", "aria-selected": "false", text: name,
    // mousedown, not click: the box keeps the focus.
    onmousedown: (e) => { e.preventDefault(); pick(name); },
  })));
  list.hidden = !names.length;
  input().setAttribute("aria-expanded", String(!!names.length));
  input().removeAttribute("aria-activedescendant");
}

function hideSuggestions() {
  const list = $("#have-suggestions");
  if (!list) return;
  list.hidden = true;
  have.suggestions = [];
  have.active = -1;
  const box = input();
  if (box) {
    box.setAttribute("aria-expanded", "false");
    box.removeAttribute("aria-activedescendant");
  }
}

function highlight(index) {
  const options = [...$("#have-suggestions").children];
  have.active = index;
  options.forEach((o, i) => o.setAttribute("aria-selected", String(i === index)));
  if (index >= 0) input().setAttribute("aria-activedescendant", options[index].id);
  else input().removeAttribute("aria-activedescendant");
}

function pick(name) {
  addItem(name);
  input().value = "";
  hideSuggestions();
  input().focus();
}

function onKey(e) {
  const box = e.currentTarget;
  const open = have.suggestions.length > 0;
  if (e.key === "ArrowDown" && open) {
    e.preventDefault();
    highlight((have.active + 1) % have.suggestions.length);
  } else if (e.key === "ArrowUp" && open) {
    e.preventDefault();
    highlight(have.active <= 0 ? have.suggestions.length - 1 : have.active - 1);
  } else if (e.key === "Enter") {
    e.preventDefault();
    if (open && have.active >= 0) pick(have.suggestions[have.active]);
    else if (box.value.trim()) { addItem(box.value); box.value = ""; hideSuggestions(); }
  } else if (e.key === "Escape") {
    if (open) { e.preventDefault(); e.stopPropagation(); hideSuggestions(); }
  } else if (e.key === "Backspace" && !box.value && have.items.length) {
    removeItem(have.items.length - 1);
  }
}

// -------------------------------------------------------------------
// Settings → Recipes → Staples
// -------------------------------------------------------------------
// The staples (0310; owner, 2026-12-11): each a row with a switch to stop
// counting it as on hand without deleting it, and an ×, as the feed rules
// (js/toggle_list.js). "Count staples as on hand" still switches them all.
const STAPLE_WORDS = {
  tooLong: "A staple is at most {1} characters.", already: "Already in your staples.", saved: "Staple saved.",
  on: "{1} counts as on hand.", off: "{1} counts like any ingredient.", deleted: "Deleted the staple {1}.",
  use: "Count {1} as on hand", del: "Delete the staple {1}",
};
let staplesList = null;

async function putStaples(payload) {
  let res, body;
  try {
    res = await fetch(`${API}/staples`, jsonBody("PUT", payload));
    body = await res.json().catch(() => ({}));
  } catch {
    return { ok: false, error: tx("Couldn't reach Open the Pantry. Check your connection and try again.") };
  }
  if (!res.ok) return { ok: false, error: apiErrorText(body, res.status) };
  if (haveActive()) loadRecipes({ quiet: true });
  return { ok: true, items: body.items, off: body.off || [], enabled: body.enabled, extra: "" };
}

async function refreshStaples() {
  let body;
  try {
    const res = await fetch(`${API}/staples`);
    if (!res.ok) return;
    body = await res.json();
  } catch { return; }
  $("#staples-enabled").checked = body.enabled;
  if (staplesList) { staplesList.set(body.items, body.off || []); return; }
  staplesList = toggleList({
    id: "staples-input", name: tx("Staples"), label: tx("Add a staple"), items: body.items, off: body.off || [],
    maxChars: body.chars, placeholder: tx("salt, olive oil…"), collapsed: true, words: STAPLE_WORDS,
    summary: (n) => tx("Your staples ({1})", { 1: n }),
    save: (items, off) => putStaples({ items, off }),
  });
  $("#staples-editor").replaceChildren(...staplesList.parts);
}

async function saveStaples(payload, said) {
  const r = await putStaples(payload);
  if (!r.ok) { if (staplesList) staplesList.say(r.error); return; }
  $("#staples-enabled").checked = r.enabled;
  if (staplesList) { staplesList.set(r.items, r.off); staplesList.say(said); } else announce(said);
}

// -------------------------------------------------------------------
// Init
// -------------------------------------------------------------------
function initHave() {
  toggle.addEventListener("click", () => {
    // With chips the panel stays: it says why the list is ranked.
    if (!panel.hidden && !haveActive()) { closePanel(); return; }
    // Above the list: on a phone the drawer closes to show it.
    if (isDrawer()) setSidebar(false);
    openPanel();
  });
  // Escape in the panel (the suggestions closed) closes it when empty.
  panel.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented && !haveActive()) closePanel();
  });
  if (haveActive()) openPanel(false);
  $("#settings-toggle").addEventListener("click", refreshStaples);
  $("#staples-reset").addEventListener("click", () => {
    if (!confirm(tx("Replace your staples with the default list?"))) return;      // review-0278 N5
    saveStaples({ reset: true }, tx("The default staples are back."));
  });
  $("#staples-enabled").addEventListener("change", (e) => saveStaples({ enabled: e.currentTarget.checked },
    e.currentTarget.checked ? tx("Staples count as on hand.") : tx("Staples count like any ingredient.")));
}

export { initHave, haveActive, haveParams, haveCardLine, clearHave };
