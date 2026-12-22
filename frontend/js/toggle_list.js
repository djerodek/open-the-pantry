// A list of words or phrases, each one a row with a switch to turn it off
// without deleting it and an × to delete it, typed in a box of their own:
// the feed rules (0306, 0308, 0309) and the staples (0310; owner,
// 2026-12-11). Every change saves at once; commas add several.
//
// As in feeds.js: app.js imports the modules that import this one, and
// this one imports app.js. At the top level: only function declarations.
import { tx, el, announce } from "./app.js";
import { icon } from "./icons.js";

// opts:
//   id, name           the box's id; the list's accessible name
//   items, off         the saved list and, of it, the ones switched off
//   maxChars           longest item, checked before sending
//   placeholder        for the box
//   collapsed          the rows in a closed disclosure, summary(n) its text
//   words              { tooLong, already, saved, on, off, deleted, use, del }:
//                      tx() keys; {1} is the item in all but the first three
//   save(items, off)   resolves to { ok, items, off, extra, error }: extra is
//                      added to the announcement, error shown when not ok
//   onSaved(items)     after each save that went through
export function toggleList(opts) {
  const w = opts.words;
  let current = opts.items.slice();
  let paused = new Set(opts.off);
  let busy = false;
  const list = el("ul", { class: "toggle-list", role: "list", "aria-label": opts.name });
  const input = el("input", { type: "text", id: opts.id, class: "toggle-list-input", autocomplete: "off",
    // Long enough for a pasted list (500 rules of 60 characters, with
    // commas): at 500 the browser cut a paste of 60 rules to 25, without a
    // word (review-0329 #1). Each item's length is checked in add().
    spellcheck: "false", enterkeyhint: "done", placeholder: opts.placeholder, maxlength: "32000" });
  const addButton = el("button", { type: "button", class: "btn-secondary btn-small toggle-list-add", text: tx("Add") });
  const status = el("p", { class: "field-hint toggle-list-status", role: "status" });
  const summary = opts.collapsed ? el("summary") : null;
  const holder = opts.collapsed ? el("details", { class: "toggle-list-details" }, [summary, list]) : list;

  function draw() {
    list.replaceChildren(...current.map((item) => {
      const on = !paused.has(item);
      const toggle = el("input", { type: "checkbox", role: "switch", class: "switch toggle-list-switch",
        "aria-label": tx(w.use, { 1: item }) });
      toggle.checked = on;
      toggle.addEventListener("change", () => setOn(item, toggle.checked, toggle));
      return el("li", { class: on ? "toggle-list-row" : "toggle-list-row toggle-list-off" }, [
        toggle,
        el("span", { class: "toggle-list-text", text: item }),
        el("button", { type: "button", class: "have-chip-remove toggle-list-remove",
          "aria-label": tx(w.del, { 1: item }), onclick: () => remove(item) }, [icon("clear")]),
      ]);
    }));
    holder.hidden = !current.length;
    if (summary) summary.textContent = opts.summary(current.length);
  }

  async function send(nextItems, nextOff) {
    busy = true;
    addButton.disabled = true;
    const r = await opts.save(nextItems, [...nextOff]);
    busy = false;
    addButton.disabled = false;
    if (!r.ok) { status.textContent = r.error; draw(); return null; }
    current = r.items.slice();
    paused = new Set(r.off);
    draw();
    if (opts.onSaved) opts.onSaved(current);
    return r;
  }

  function report(said, r) {
    const text = r && r.extra ? `${said} ${r.extra}` : said;
    status.textContent = text;
    announce(text);
  }

  async function add() {
    if (busy) return;
    const typed = input.value.split(",").map((x) => x.trim()).filter(Boolean);
    if (!typed.length) { input.focus(); return; }
    if (typed.some((x) => x.length > opts.maxChars)) {
      status.textContent = tx(w.tooLong, { 1: opts.maxChars });
      input.focus();
      return;
    }
    const before = current.length;
    const r = await send([...current, ...typed], paused);
    input.focus();
    if (!r) return;
    input.value = "";
    const added = current.length - before;
    if (added <= 0) report(tx(w.already));
    else if (added === 1) report(tx(w.saved), r);
    // Several pasted: how many, so one lost or repeated shows.
    else report(tx("Added {1} of {2}.", { 1: added, 2: typed.length }), r);
  }

  async function setOn(item, on, toggle) {
    if (busy) { toggle.checked = !on; return; }
    const next = new Set(paused);
    if (on) next.delete(item); else next.add(item);
    const r = await send(current, next);
    const label = tx(w.use, { 1: item });
    const again = [...list.querySelectorAll(".toggle-list-switch")].find((s) => s.getAttribute("aria-label") === label);
    if (again) again.focus();
    if (!r) return;
    if (on) report(tx(w.on, { 1: item }), r);
    else report(tx(w.off, { 1: item }));
  }

  async function remove(item) {
    if (busy) return;
    const next = new Set(paused);
    next.delete(item);
    const r = await send(current.filter((x) => x !== item), next);
    input.focus();
    if (!r) return;
    report(tx(w.deleted, { 1: item }));
  }

  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } });
  addButton.addEventListener("click", add);
  draw();
  const parts = [
    el("label", { class: "visually-hidden", for: opts.id, text: opts.label }),
    el("div", { class: "toggle-list-row-input" }, [input, addButton]),
    status,
    holder,
  ];
  // set(items, off): shows lists saved elsewhere (staples' Restore the default list).
  return { parts, set(items, off) { current = items.slice(); paused = new Set(off); status.textContent = ""; draw(); },
    say(text) { report(text); } };
}
