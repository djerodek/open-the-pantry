// Cooking mode (0313; specs/cooking-mode-spec.md): the recipe at the stove,
// ingredients beside the steps, readable at a distance, nothing else on
// screen. Landscape only; in portrait it asks to turn the device.
//
// app.js owns entering and leaving (the #recipe-<id>/cook address, history,
// the wake lock and drawing the recipe view again on the way out); this
// file draws the view and handles what happens inside it:
// - rows: a short tap ticks a row when checkboxes are on (Settings ->
//   Recipe view), a long press (500 ms, held within 10 px) shows the row
//   full screen; Space and Enter do the same from the keyboard. Pointer
//   Events only, one press at a time, so a touch can't count twice: the
//   checkbox label's own click is cancelled after a press handled here.
// - the split between the columns: a grip, moved only after it's held
//   300 ms (at once with a mouse), 25-75 %, double tap for 35/65, arrows
//   from the keyboard; kept in localStorage recipe-app-cook-split.
// - fullscreen and a landscape lock where the browser allows them; refused
//   or missing, the view fills the window anyway.
import { tx, el, storageGet, storageSet } from "./app.js";

const SPLIT_KEY = "recipe-app-cook-split";
const SPLIT_DEFAULT = 35, SPLIT_MIN = 25, SPLIT_MAX = 75, SPLIT_STEP = 5;
const LONG_PRESS_MS = 500, GRIP_HOLD_MS = 300, DOUBLE_TAP_MS = 350, MOVE_PX = 10;
const PORTRAIT = window.matchMedia("(orientation: portrait)");

let view = null;   // the open view's parts and state; null when closed

export function cookViewOpen() { return view !== null; }
export function cookZoomOpen() { return !!(view && view.zoom); }
export function closeCookZoom() { if (view && view.zoom) closeZoom(); }

// The Ingredients column's share of the width, in %. Missing, not a number
// or outside 25-75: 35.
export function savedSplit() {
  const raw = storageGet(SPLIT_KEY);
  const n = raw === null || raw.trim() === "" ? NaN : Number(raw);
  return Number.isFinite(n) && n >= SPLIT_MIN && n <= SPLIT_MAX ? n : SPLIT_DEFAULT;
}
const clampSplit = (n) => Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, n));
const factorLabel = (f) => (f === 0.5 ? "×½" : `×${f}`);

// Best effort (spec, GPT review 4): any refusal is caught and ignored.
function lockLandscape() {
  try {
    const p = screen.orientation && screen.orientation.lock && screen.orientation.lock("landscape");
    if (p && p.catch) p.catch(() => {});
  } catch { /* not supported */ }
}
function enterFullscreen() {
  try {
    const root = document.documentElement;
    if (!root.requestFullscreen || document.fullscreenElement) { lockLandscape(); return; }
    const p = root.requestFullscreen({ navigationUI: "hide" });
    if (p && p.then) p.then(lockLandscape, () => {});
  } catch { /* not allowed here */ }
}
function leaveFullscreen() {
  try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch { /* not locked */ }
  try {
    if (document.fullscreenElement && document.exitFullscreen) {
      const p = document.exitFullscreen();
      if (p && p.catch) p.catch(() => {});
    }
  } catch { /* already out */ }
}
function buzz() {
  try { if (navigator.vibrate) navigator.vibrate(10); } catch { /* no vibration */ }
}

// recipe: the recipe as the API gives it; lines: its ingredient lines as
// written; ticks: recipeTicks(id) or null (checkboxes off); factor: the
// recipe view's scale; onFactor(f): a scale change, to carry back;
// onExit(): Exit or Escape.
export function openCookView({ recipe, lines, ticks, factor, onFactor, onExit }) {
  if (view) closeCookView();
  const { isPartName, tickRow, ingredientControls } = window.OTP_AMOUNTS;

  const hint = el("p", { id: "cook-row-hint", class: "visually-hidden",
    text: tx("Press and hold, or press Enter, to show this large.") });

  // ---- Ingredients, with the scale behind a small "×1 ▾" ----
  const scaleToggle = el("button", {
    type: "button", class: "cook-scale-toggle", "aria-expanded": "false", "aria-controls": "cook-scale-menu",
  });
  const scaleMenu = el("div", { id: "cook-scale-menu", class: "cook-scale-menu", hidden: "" });
  const amounts = ingredientControls({
    lines, servings: recipe.servings, language: recipe.language || recipe.detected_language,
    ticks: ticks && ticks.ingredients, listClass: "ingredients-list cook-list", factor,
    onRender: (f) => {
      scaleToggle.textContent = `${factorLabel(f)} ▾`;
      scaleToggle.setAttribute("aria-label", tx("Quantities: {1}", { 1: factorLabel(f) }));
      decorateRows(amounts.list);
      if (onFactor) onFactor(f);
    },
  });
  // In the view itself, not the column: the column's scrolling would clip it.
  scaleMenu.append(amounts.scale, amounts.units);
  const ingredients = el("section", { class: "cook-col cook-ingredients", "aria-labelledby": "cook-ingredients-heading" }, [
    el("div", { class: "cook-col-head" }, [
      el("h2", { id: "cook-ingredients-heading", text: tx("Ingredients") }),
      scaleToggle,
    ]),
    amounts.note,
    amounts.list,
  ]);

  // ---- Steps (numbered as in the recipe view), then the notes ----
  let n = 0;
  const steps = el("ol", ticks ? { class: "steps-list cook-list has-ticks", role: "list" } : { class: "steps-list cook-list" },
    recipe.steps.map((s, index) => {
      if (isPartName(s.text)) return el("li", { class: "list-part", text: s.text });
      const number = ++n;
      if (!ticks) return el("li", { value: String(number), "data-number": String(number), text: s.text });
      const on = ticks.steps.isTicked(index, s.text);
      return el("li", { value: String(number), "data-number": String(number), class: on ? "is-ticked" : null }, [
        tickRow([document.createTextNode(s.text)], on, (checked) => ticks.steps.toggle(index, s.text, checked),
          el("span", { class: "step-number", text: `${number}.` })),
      ]);
    }));
  decorateRows(steps);
  const exitButton = el("button", { type: "button", class: "btn-secondary cook-exit", text: tx("Exit"), onclick: () => onExit() });
  const stepsCol = el("section", { class: "cook-col cook-steps", "aria-labelledby": "cook-steps-heading" }, [
    el("div", { class: "cook-col-head" }, [el("h2", { id: "cook-steps-heading", text: tx("Steps") }), exitButton]),
    steps,
    recipe.notes ? el("div", { class: "cook-notes" }, [
      el("h2", { text: tx("Notes") }),
      el("div", { class: "notes-view-text", text: recipe.notes }),
    ]) : null,
  ]);

  // ---- The grip between them ----
  const grip = el("div", {
    class: "cook-grip", role: "separator", tabindex: "0", "aria-orientation": "vertical",
    "aria-valuemin": String(SPLIT_MIN), "aria-valuemax": String(SPLIT_MAX), "aria-label": tx("Resize columns"),
  }, [el("span", { class: "cook-grip-bar", "aria-hidden": "true" })]);

  const main = el("div", { class: "cook-main" }, [ingredients, grip, stepsCol]);
  const turn = el("div", { class: "cook-turn" }, [
    el("p", { text: tx("Turn your device sideways to cook.") }),
    el("button", { type: "button", class: "btn-secondary cook-exit", text: tx("Exit"), onclick: () => onExit() }),
  ]);
  const root = el("div", {
    id: "cook-mode", class: "cook-mode", role: "dialog", "aria-modal": "true",
    "aria-label": `${tx("Cooking mode")}: ${recipe.title}`,
  }, [main, turn, hint, scaleMenu]);

  view = { root, main, grip, ticks, onExit, zoom: null, press: null, turned: PORTRAIT.matches, pointers: new Set(), suppressUntil: 0,
           scroll: new Map(), split: savedSplit(), listeners: [], scaleToggle, scaleMenu };
  setSplit(view.split, false);
  document.body.appendChild(root);
  wireRows();
  wireGrip();
  wireScaleMenu();
  wireWindow();
  enterFullscreen();
  // First focus: the first row, so Space/Enter work at once (after the
  // ingredients are drawn, in ingredientControls' microtask).
  queueMicrotask(() => {
    if (!view || view.root !== root) return;
    const first = root.querySelector(".cook-row") || exitButton;
    (PORTRAIT.matches ? turn.querySelector("button") : first).focus({ preventScroll: true });
  });
}

export function closeCookView() {
  if (!view) return;
  const v = view;
  clearTimeout(v.press && v.press.timer);
  clearTimeout(v.grip._hold);
  for (const [target, type, fn, opts] of v.listeners) target.removeEventListener(type, fn, opts);
  v.root.remove();
  view = null;
  leaveFullscreen();
}

function listen(target, type, fn, opts) {
  target.addEventListener(type, fn, opts);
  view.listeners.push([target, type, fn, opts]);
}

// Each row (not a part name) focusable, with the hint; its checkbox out of
// the tab order, the row standing for it.
function decorateRows(list) {
  for (const li of list.children) {
    if (li.classList.contains("list-part")) continue;
    li.classList.add("cook-row");
    li.tabIndex = 0;
    li.setAttribute("aria-describedby", "cook-row-hint");
    const box = li.querySelector(".tick-box");
    if (box) box.tabIndex = -1;
  }
}

function toggleRow(row) {
  const box = row.querySelector(".tick-box");
  if (!box) return;
  box.checked = !box.checked;
  box.dispatchEvent(new Event("change", { bubbles: true }));   // tickRow marks the row and saves
}

// ---- Rows: tap, long press, keyboard ----
function wireRows() {
  const { root, main } = view;
  const cancelPress = () => {
    const p = view && view.press;
    if (p && p.state === "pressed") { clearTimeout(p.timer); p.state = "cancelled"; }
  };
  // Pointers are counted on the whole view: a release over the large view
  // (a mouse, no implicit capture) still ends its pointer.
  listen(root, "pointerdown", (e) => { view.pointers.add(e.pointerId); }, true);
  const ended = (e) => { if (view) view.pointers.delete(e.pointerId); };
  listen(root, "pointerup", ended, true);
  listen(root, "pointercancel", ended, true);

  listen(main, "pointerdown", (e) => {
    if (view.pointers.size > 1) { cancelPress(); return; }   // a second finger: a pinch or a palm
    const row = e.target.closest(".cook-row");
    if (!row || e.button !== 0) return;
    const press = { row, id: e.pointerId, x: e.clientX, y: e.clientY, state: "pressed", timer: 0 };
    press.timer = setTimeout(() => {
      if (view && view.press === press && press.state === "pressed") {
        press.state = "fired";
        buzz();
        openZoom(row);
      }
    }, LONG_PRESS_MS);
    view.press = press;
  });
  listen(main, "pointermove", (e) => {
    const p = view.press;
    if (p && p.id === e.pointerId && p.state === "pressed"
        && Math.hypot(e.clientX - p.x, e.clientY - p.y) > MOVE_PX) cancelPress();
  });
  listen(main, "pointerout", (e) => {
    const p = view.press;
    if (p && p.id === e.pointerId && !(e.relatedTarget && p.row.contains(e.relatedTarget))) cancelPress();
  });
  listen(main, "pointercancel", () => { cancelPress(); if (view) view.press = null; });
  listen(main, "pointerup", (e) => {
    const p = view.press;
    if (!p || p.id !== e.pointerId) return;
    view.press = null;
    clearTimeout(p.timer);
    // Whatever happened, the label's own click mustn't tick the box too.
    view.suppressUntil = performance.now() + 700;
    if (p.state !== "pressed") return;
    const r = p.row.getBoundingClientRect();
    const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
    if (inside && view.ticks) toggleRow(p.row);
  });
  // The label's click after a press handled above (a screen reader's own
  // activation, with no press before it, still works).
  listen(main, "click", (e) => {
    if (performance.now() < view.suppressUntil && e.target.closest(".cook-row")) {
      e.preventDefault();
      e.stopPropagation();
      view.suppressUntil = 0;
    }
  }, true);
  listen(main, "contextmenu", (e) => { if (e.target.closest(".cook-row")) e.preventDefault(); });
  for (const col of main.querySelectorAll(".cook-col")) {
    listen(col, "scroll", () => {
      cancelPress();
      // Not while turned (and turning back): the hidden column reads 0.
      if (!PORTRAIT.matches && !view.turned) view.scroll.set(col, col.scrollTop);
    }, { passive: true });
  }
  listen(main, "keydown", (e) => {
    const row = e.target;
    if (!(row instanceof HTMLElement) || !row.classList.contains("cook-row")) return;
    if (e.key === " " || e.key === "Spacebar") { e.preventDefault(); if (view.ticks) toggleRow(row); }
    else if (e.key === "Enter") { e.preventDefault(); openZoom(row); }
  });
}

// ---- The row full screen ----
function openZoom(row) {
  if (!view) return;
  if (view.zoom) closeZoom();
  const number = row.dataset.number;
  const text = (row.querySelector(".tick-text") || row).textContent;
  const close = el("button", { type: "button", class: "cook-zoom-close", "aria-label": tx("Close"), text: "×" });
  const body = el("div", { class: "cook-zoom-text" }, [
    number ? el("span", { class: "cook-zoom-number", text: `${number}.` }) : null,
    document.createTextNode(text),
  ]);
  const box = el("div", {
    class: "cook-zoom", role: "dialog", "aria-modal": "true",
    "aria-label": number ? tx("Step {1}", { 1: number }) : tx("Ingredient"),
  }, [close, body]);
  // Closed by a tap that starts on it: the release of the long press that
  // opened it (it lands here with a mouse) doesn't count. A click from the
  // keyboard (Enter or Space on ×) has no press before it.
  let armed = false;
  box.addEventListener("pointerdown", (e) => { armed = true; e.stopPropagation(); });
  box.addEventListener("pointerup", (e) => e.stopPropagation());
  box.addEventListener("contextmenu", (e) => e.preventDefault());
  box.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (armed || e.detail === 0) closeZoom();
  });
  view.zoom = { box, row };
  view.main.inert = true;
  view.root.appendChild(box);
  fitZoom(box, body);
  close.focus({ preventScroll: true });
}

// About twice the view's size, smaller until it fits (down to the view's
// own size); past that, the box scrolls.
function fitZoom(box, body) {
  let size = 2;
  body.style.fontSize = `${size}em`;
  while (size > 1 && box.scrollHeight > box.clientHeight + 1) {
    size = Math.round((size - 0.1) * 10) / 10;
    body.style.fontSize = `${size}em`;
  }
}

function closeZoom() {
  const { box, row } = view.zoom;
  view.zoom = null;
  box.remove();
  view.main.inert = false;
  if (document.contains(row)) {
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
  }
}

// ---- The split ----
function setSplit(pct, save) {
  const v = clampSplit(Math.round(pct));
  view.split = v;
  view.root.style.setProperty("--cook-split", String(v));   // of the width beside the grip
  view.grip.setAttribute("aria-valuenow", String(v));
  view.grip.setAttribute("aria-valuetext", tx("Ingredients {1}%", { 1: v }));
  if (save) storageSet(SPLIT_KEY, String(v));
}

function wireGrip() {
  const { grip, main } = view;
  let g = null, lastTap = 0;
  // The grip's middle under the pointer, as a share of the width beside it.
  const pctAt = (x) => {
    const r = main.getBoundingClientRect(), w = grip.getBoundingClientRect().width;
    return r.width > w ? ((x - r.left - w / 2) / (r.width - w)) * 100 : view.split;
  };
  const end = () => {
    if (!g) return;
    clearTimeout(grip._hold);
    if (g.dragging) setSplit(view.split, true);
    grip.classList.remove("is-grabbed");
    g = null;
  };
  listen(grip, "pointerdown", (e) => {
    if (g || e.button !== 0) return;
    e.preventDefault();   // no text selection while dragging with a mouse
    g = { id: e.pointerId, x: e.clientX, y: e.clientY, dragging: false, moved: false };
    try { grip.setPointerCapture(e.pointerId); } catch { /* the pointer is already gone */ }
    const start = () => { if (g) { g.dragging = true; grip.classList.add("is-grabbed"); if (e.pointerType !== "mouse") buzz(); } };
    // Obvious intent: with a finger or a pen, held still first.
    if (e.pointerType === "mouse") start();
    else grip._hold = setTimeout(start, GRIP_HOLD_MS);
  });
  listen(grip, "pointermove", (e) => {
    if (!g || e.pointerId !== g.id) return;
    if (Math.hypot(e.clientX - g.x, e.clientY - g.y) > MOVE_PX) g.moved = true;
    if (g.dragging) setSplit(pctAt(e.clientX), false);
    else if (g.moved) clearTimeout(grip._hold);   // a swipe: nothing moves
  });
  listen(grip, "pointerup", (e) => {
    if (!g || e.pointerId !== g.id) return;
    const tap = !g.moved;
    end();
    if (!tap) { lastTap = 0; return; }
    const now = performance.now();
    if (now - lastTap < DOUBLE_TAP_MS) { setSplit(SPLIT_DEFAULT, true); lastTap = 0; }
    else lastTap = now;
  });
  listen(grip, "pointercancel", end);
  listen(grip, "keydown", (e) => {
    const to = { ArrowLeft: view.split - SPLIT_STEP, ArrowRight: view.split + SPLIT_STEP,
                 Home: SPLIT_MIN, End: SPLIT_MAX }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    setSplit(to, true);
  });
}

// ---- The scale menu ----
function wireScaleMenu() {
  const { scaleToggle, scaleMenu, root } = view;
  const show = (open) => {
    if (open) {
      const b = scaleToggle.getBoundingClientRect();
      scaleMenu.style.top = `${Math.round(b.bottom)}px`;
      scaleMenu.style.left = `${Math.round(b.left)}px`;
    }
    scaleMenu.hidden = !open;
    scaleToggle.setAttribute("aria-expanded", String(open));
  };
  listen(scaleToggle, "click", () => show(scaleMenu.hidden));
  listen(window, "resize", () => show(false));
  // It stays under its button: closed when the column scrolls the button away.
  listen(root.querySelector(".cook-ingredients"), "scroll", () => { if (!scaleMenu.hidden) show(false); }, { passive: true });
  listen(root, "pointerdown", (e) => {
    if (!scaleMenu.hidden && !scaleMenu.contains(e.target) && !scaleToggle.contains(e.target)) show(false);
  }, true);
  view.closeScaleMenu = () => { show(false); scaleToggle.focus({ preventScroll: true }); };
}

// ---- Keys, rotation, resizing ----
function focusables(scope) {
  return [...scope.querySelectorAll("button, input, a[href], [tabindex]")]
    .filter((n) => n.tabIndex >= 0 && !n.disabled && !n.closest("[inert]") && n.getClientRects().length);
}

function wireWindow() {
  // Capture on window: runs before the dialogs' own key handler (app.js's
  // trapFocus, on document), which would otherwise close the recipe.
  listen(window, "keydown", (e) => {
    if (!view) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (view.zoom) closeZoom();                       // only that (spec, GPT review 7)
      else if (!view.scaleMenu.hidden) view.closeScaleMenu();
      else view.onExit();
      return;
    }
    if (e.key !== "Tab") return;
    e.stopImmediatePropagation();
    const scope = view.zoom ? view.zoom.box : view.root;
    const items = focusables(scope);
    if (!items.length) { e.preventDefault(); return; }
    const at = items.indexOf(document.activeElement);
    if (at === -1) { e.preventDefault(); items[0].focus(); return; }
    if (e.shiftKey && at === 0) { e.preventDefault(); items[items.length - 1].focus(); }
    else if (!e.shiftKey && at === items.length - 1) { e.preventDefault(); items[0].focus(); }
  }, true);

  // Back in landscape: each column where it was (a column that wasn't
  // laid out may come back at the top).
  const restore = () => {
    if (!view) return;
    if (PORTRAIT.matches) {
      view.turned = true;
      // Only the message and Exit (0314): a row shown large or the scale
      // menu would otherwise stay over them.
      if (view.zoom) closeZoom();
      if (!view.scaleMenu.hidden) view.closeScaleMenu();
      view.root.querySelector(".cook-turn button").focus();
      return;
    }
    requestAnimationFrame(() => {
      if (!view) return;
      for (const [col, top] of view.scroll) col.scrollTop = top;
      view.turned = false;
      if (!document.activeElement || !document.activeElement.getClientRects().length) {
        (view.root.querySelector(".cook-row") || view.grip).focus({ preventScroll: true });
      }
    });
  };
  listen(PORTRAIT, "change", restore);
  listen(window, "resize", () => { if (view) setSplit(view.split, false); });
}
