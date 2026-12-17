// The recipe view and its editing (moved from app.js; review-0316 addendum A):
// the detail dialog, cooking mode's address, Keep screen on, notes, the
// photo, Edit and the post-save form.
//
// As in settings.js and feeds.js: app.js imports this module and this
// module imports app.js, so this one runs first. At the top level: only
// function declarations, element lookups and constants; the rest in initRecipeView(),
// which app.js calls where this code was (so listeners keep their order).
import {
  $, announce, announceError, API, cardQuickControls, closeModal, confidenceBadge, cookTimeLabel,
  deleteRecipe, discardDraftFile, duplicateRecipe, el, findTagByLabel, getWakeLockDefault,
  ingredientsOf, ingredientText, jsonBody, linesOf, loadRecipes, loadTags, loadTimeBuckets,
  makeDurationInput, markReviewed, openModal, patchNotes, readableTime, releaseWakeLock, renderListIfStale,
  responseErrorText, reviewBanner, reviewChecklist, setWakeLockWanted, shareMenu,
  sourceBadge, sourceLink, state, storageGet, storageSet, tagLabel, tagsFromInput, tagSourcesNote, tx,
  wakeLockActive, wakeLockListeners, wakeLockSupported, wakeLockWanted
} from "./app.js";
import { closeCookView, closeCookZoom, cookZoomOpen, openCookView } from "./cook.js";
import { recipeReferenceMenu } from "./reference.js";
import { withIcon } from "./icons.js";
// -------------------------------------------------------------------
// Recipe detail view
// -------------------------------------------------------------------
const detailOverlay = $("#recipe-detail-overlay");

function closeRecipeDetail() {
  // Always release on close -- otherwise the screen stays on
  // indefinitely after you've walked away from the recipe.
  releaseWakeLock();
  detailRecipeId = null;
  detailRecipe = null;
  closeModal(detailOverlay);
  renderListIfStale();
  // Cooking mode (0313) goes with it; reopened, a recipe starts at 1×.
  if (cooking) { cooking = null; closeCookView(); detailOverlay.inert = false; }
  detailFactor = { id: null, factor: 1 };
}

// The dialog opens on the tap itself and fills in when the recipe
// arrives. It used to open only after the download, so on a slow
// connection (the NAS busy, or the list's photos still downloading) a
// tap seemed to do nothing and people tapped again. Only the latest tap
// counts, and closing the dialog while it loads cancels the open.
let detailTicket = 0;
// The recipe the dialog shows, for Print (null while loading or closed).
let detailRecipeId = null;
// Its data, to draw it again when the checkboxes setting changes.
let detailRecipe = null;
// The scale chosen for it (½, 1×, 2×), shared with cooking mode (0313).
let detailFactor = { id: null, factor: 1 };
const factorFor = (id) => (detailFactor.id === id ? detailFactor.factor : 1);

// What's ticked in a recipe, on this device: the place and text of each
// line (an edited recipe drops the ticks of lines that changed). Kept
// until cleared, so a tick outlasts the app being closed mid-recipe.
// A deleted recipe's ticks go with it (review of 0177); put back from
// Recently deleted, it starts unticked.
function forgetTicks(id) {
  try { localStorage.removeItem(`recipe-app-ticks-${id}`); } catch { /* private mode */ }
}

function recipeTicks(id) {
  const key = `recipe-app-ticks-${id}`;
  let saved = {};
  try { saved = JSON.parse(storageGet(key) || "{}") || {}; } catch { saved = {}; }
  const sets = { i: new Set(saved.i || []), s: new Set(saved.s || []) };
  const save = () => {
    if (!sets.i.size && !sets.s.size) { try { localStorage.removeItem(key); } catch { /* private mode */ } return; }
    storageSet(key, JSON.stringify({ i: [...sets.i], s: [...sets.s] }));
  };
  const of = (kind) => ({
    isTicked: (index, text) => sets[kind].has(`${index}\u0000${text}`),
    toggle: (index, text, on) => { sets[kind][on ? "add" : "delete"](`${index}\u0000${text}`); save(); },
  });
  return { ingredients: of("i"), steps: of("s"), clear: () => { sets.i.clear(); sets.s.clear(); save(); } };
}
async function openRecipeDetail(id) {
  const ticket = ++detailTicket;
  detailRecipeId = null;
  const body = $("#recipe-detail-body");
  wakeLockListeners.clear();
  body.replaceChildren(el("p", { class: "detail-loading", role: "status", text: tx("Loading...") }));
  $("#recipe-detail-modal").scrollTop = 0;
  if (detailOverlay.hidden) openModal(detailOverlay);
  let recipe = null;
  try {
    const res = await fetch(`${API}/recipes/${id}`, { priority: "high" });
    if (res.ok) recipe = await res.json();
  } catch { /* offline with nothing cached: handled below */ }
  if (ticket !== detailTicket || detailOverlay.hidden) return false;   // superseded or closed
  if (!recipe) {
    closeRecipeDetail();   // also releases the wake lock, if one is held
    announceError(tx("Could not load recipe."));
    return false;
  }
  renderRecipeDetail(recipe);
  if (wakeLockSupported && getWakeLockDefault()) await setWakeLockWanted(true);
  return ticket === detailTicket && !detailOverlay.hidden;
}

// An address ending in #recipe-<id> opens that recipe, on load and when
// the hash changes: the What to eat? page links to recipes this way. The
// cards' own #recipe-<id> links don't set it (they open the dialog
// directly), so only an address from outside does.
const RECIPE_HASH = /^#recipe-(\d+)$/;
function openRecipeFromHash() {
  const m = RECIPE_HASH.exec(location.hash);
  // Already showing it (Back from cooking mode to #recipe-<id>): left as is.
  if (m && !(detailRecipeId === Number(m[1]) && !detailOverlay.hidden)) openRecipeDetail(Number(m[1]));
}
function clearRecipeHash() {
  // replaceState: no history entry and no hashchange, so Back still goes
  // to the page that linked here.
  if (RECIPE_HASH.test(location.hash)) history.replaceState(history.state, "", location.pathname + location.search);
}

// -------------------------------------------------------------------
// Cooking mode (cook.js, 0313). The address is what says it's on:
// #recipe-<id>/cook, a history entry of its own, so Back leaves it (not the
// recipe), Forward comes back to it and a reload stays in it. Fullscreen
// is only a nicety on top (leaving it with the browser's control leaves
// cooking mode on). Keep screen on is turned on inside, and put back as it
// was on the way out.
// -------------------------------------------------------------------
const COOK_HASH = /^#recipe-(\d+)\/cook$/;
let cooking = null;   // { id, wakeBefore, scrollTop } while it's on
const cookAddress = (id) => `${location.pathname}${location.search}#recipe-${id}/cook`;

async function enterCookMode(recipe, push) {
  if (cooking) return;
  if (push) history.pushState({ otpCook: recipe.id }, "", cookAddress(recipe.id));
  cooking = { id: recipe.id, wakeBefore: wakeLockWanted, scrollTop: $("#recipe-detail-modal").scrollTop };
  detailOverlay.inert = true;
  openCookView({
    recipe, lines: recipe.ingredients.map(ingredientText),
    ticks: state.showTicks ? recipeTicks(recipe.id) : null,
    factor: factorFor(recipe.id),
    onFactor: (f) => { detailFactor = { id: recipe.id, factor: f }; },
    onExit: leaveCookMode,
  });
  if (wakeLockSupported) await setWakeLockWanted(true);
}

// Exit and Escape: back through the entry pushed on the way in.
function leaveCookMode() {
  if (!cooking) return;
  if (history.state && history.state.otpCook === cooking.id) { history.back(); return; }   // popstate closes it
  closeCookMode();
  if (COOK_HASH.test(location.hash)) history.replaceState(null, "", location.pathname + location.search);
}

function closeCookMode() {
  if (!cooking) return;
  const { id, wakeBefore, scrollTop } = cooking;
  cooking = null;
  closeCookView();
  detailOverlay.inert = false;
  if (detailRecipe && detailRecipe.id === id && !detailOverlay.hidden) {
    // Drawn again: ticks, scale and units as cooking mode left them.
    renderRecipeDetail(detailRecipe);
    $("#recipe-detail-modal").scrollTop = scrollTop;
    const button = $("#cook-mode-enter");
    if (button) button.focus({ preventScroll: true });
  }
  if (wakeLockSupported) setWakeLockWanted(wakeBefore);
}

// The address decides: on at #recipe-<id>/cook (opening the recipe first
// if it isn't open), off anywhere else.
async function syncCookMode() {
  const m = COOK_HASH.exec(location.hash);
  if (!m) { closeCookMode(); return; }
  const id = Number(m[1]);
  if (cooking) return;
  if (!(detailRecipeId === id && !detailOverlay.hidden)) {
    if (!(await openRecipeDetail(id))) return;   // couldn't load: the recipe closed, its wake lock released
  }
  if (COOK_HASH.test(location.hash) && detailRecipe && detailRecipe.id === id) enterCookMode(detailRecipe, false);
}

// Opened at #recipe-<id>/cook (a reload): the recipe's own entry under the
// cooking one, so Back still leaves cooking mode rather than the app.
function openCookFromLoad() {
  const m = COOK_HASH.exec(location.hash);
  if (!m) return false;
  history.replaceState(null, "", `${location.pathname}${location.search}#recipe-${m[1]}`);
  history.pushState({ otpCook: Number(m[1]) }, "", cookAddress(m[1]));
  syncCookMode();
  return true;
}

function cookModeButton(recipe) {
  return el("button", {
    type: "button", class: "btn-secondary cook-mode-enter", id: "cook-mode-enter", text: tx("Cooking mode"),
    onclick: () => enterCookMode(recipe, true),
  });
}

// -------------------------------------------------------------------
// Per-recipe wake lock toggle. Reflects the ACTUAL lock state rather
// than what was requested -- if the browser denies or silently revokes
// it, the button shows off, because a wake lock that looks on but
// isn't is worse than no button at all.
// -------------------------------------------------------------------
function wakeLockToggle() {
  if (!wakeLockSupported) return null;

  const input = el("input", { type: "checkbox", role: "switch", class: "switch", id: "wakelock-recipe" });
  const row = el("label", { class: "switch-row wakelock-row", for: "wakelock-recipe" }, [
    el("span", { text: tx("Keep screen on") }),
    input,
  ]);

  function sync() {
    input.checked = wakeLockActive();
  }

  input.addEventListener("change", async () => {
    await setWakeLockWanted(input.checked);
    if (input.checked && !wakeLockActive()) {
      announce(tx("The browser wouldn't keep the screen awake \u2014 it may be blocked on low battery."));
    }
    sync();
  });

  wakeLockListeners.add(sync);
  sync();
  return row;
}

// -------------------------------------------------------------------
// Notes: a toggle button (visually distinct once notes exist). Once saved
// (owner, 2026-11-21), it shows them as text with an Edit button, and only
// that opens the editor, so reading them while cooking can't change them
// by a stray tap; without notes, "Add notes" opens the editor directly.
// Saved through the notes endpoint, not the whole recipe.
// -------------------------------------------------------------------
function notesSection(recipe) {
  const hasNotes = () => !!recipe.notes;

  const textarea = el("textarea", {
    id: `notes-textarea-${recipe.id}`,
    placeholder: tx("Substitutions, timing tweaks, how it turned out..."),
    style: "min-height:6rem;",
  });
  textarea.value = recipe.notes || "";

  const viewText = el("div", { class: "notes-view-text" });
  const viewWrap = el("div", { class: "notes-view", id: `notes-view-${recipe.id}`, hidden: "" });
  const editorWrap = el("div", { class: "notes-editor", id: `notes-editor-${recipe.id}`, hidden: "" });

  // One of: nothing open, the notes as text, the editor. focus moves
  // with it when asked (from Save or Cancel, whose button disappears):
  // to Edit in the text, to the Notes button when it all closes (DeepSeek
  // review of 0227: it fell to the page).
  const show = (what, moveFocus = false) => {
    viewWrap.hidden = what !== "view";
    editorWrap.hidden = what !== "edit";
    toggleBtn.setAttribute("aria-expanded", String(what !== null));
    if (what === "view") viewText.textContent = recipe.notes || "";
    if (what === "edit") {
      textarea.focus();
    } else if (moveFocus) {
      (what === "view" ? editBtn : toggleBtn).focus();
    }
  };

  const toggleBtn = el("button", {
    class: "btn-secondary notes-toggle-btn", type: "button",
    "aria-expanded": "false",
    onclick: () => {
      if (!viewWrap.hidden || !editorWrap.hidden) show(null);
      // Text typed and not saved stays (Claude review of 0228: closing with
      // this button threw it away): the editor reopens with it.
      else if (textarea.value !== (recipe.notes || "")) show("edit");
      else show(hasNotes() ? "view" : "edit");
    },
  });

  const syncButtonState = () => {
    toggleBtn.setAttribute("data-has-notes", String(hasNotes()));
    toggleBtn.replaceChildren(...withIcon("note", hasNotes() ? tx("Notes") : tx("Add notes")));
    toggleBtn.setAttribute("aria-label", hasNotes() ? tx("Show notes") : tx("Add notes"));
    toggleBtn.setAttribute("aria-controls", hasNotes() ? viewWrap.id : editorWrap.id);
  };
  syncButtonState();

  const editBtn = el("button", { class: "btn-secondary notes-edit-btn", type: "button", text: tx("Edit notes"),
    onclick: () => show("edit") });
  viewWrap.append(viewText, el("div", { class: "notes-actions" }, [editBtn]));

  const saveBtn = el("button", {
    class: "btn-primary", type: "button", text: tx("Save notes"),
    onclick: async () => {
      const newNotes = textarea.value.trim();
      const ok = await patchNotes(recipe.id, newNotes);
      if (ok) {
        recipe.notes = newNotes || null;
        textarea.value = newNotes;
        syncButtonState();
        show(hasNotes() ? "view" : null, true);
        announce(tx("Notes saved."));
      } else {
        announceError(tx("Could not save notes."));
      }
    },
  });

  const cancelBtn = el("button", {
    class: "btn-secondary", type: "button", text: tx("Cancel"),
    onclick: () => {
      textarea.value = recipe.notes || "";       // only Cancel puts the saved notes back
      show(hasNotes() ? "view" : null, true);
    },
  });

  editorWrap.appendChild(el("div", { class: "field" }, [
    el("label", { for: `notes-textarea-${recipe.id}`, text: tx("Notes") }),
    textarea,
    el("div", { class: "notes-actions" }, [saveBtn, cancelBtn]),
  ]));

  return el("div", { class: "notes-section" }, [toggleBtn, viewWrap, editorWrap]);
}

// -------------------------------------------------------------------
// Showcase image: upload/replace/remove, shown directly below the title.
// -------------------------------------------------------------------
function showcaseImageSection(recipe) {
  const container = el("div", { class: "showcase-image-section" });

  function render() {
    container.innerHTML = "";
    if (recipe.image_path) {
      container.appendChild(el("img", { class: "hero", src: `/uploads/${recipe.image_path}`, alt: "" }));
    }

    const fileInput = el("input", { type: "file", accept: "image/*", style: "display:none;" });
    fileInput.addEventListener("change", async () => {
      if (!fileInput.files.length) return;
      announce(tx("Uploading photo..."));
      const fd = new FormData(); fd.append("file", fileInput.files[0]);
      const upRes = await fetch(`${API}/upload-image`, { method: "POST", body: fd });
      if (!upRes.ok) { announceError(tx("Could not upload photo.")); return; }
      const { stored_file } = await upRes.json();
      const patchRes = await fetch(`${API}/recipes/${recipe.id}/image`, jsonBody("PATCH", { image_path: stored_file }));
      if (patchRes.ok) {
        recipe.image_path = (await patchRes.json()).image_path;
        announce(tx("Photo updated."));
        render();
        loadRecipes({ quiet: true });  // keep the list thumbnail in sync
      } else {
        discardDraftFile(stored_file);
        announceError(tx("Could not save photo."));
      }
    });

    const changeBtn = el("button", {
      class: "btn-secondary", type: "button",
      text: recipe.image_path ? tx("Change photo") : tx("Add photo"),
      onclick: () => fileInput.click(),
    });

    const controls = [changeBtn, fileInput];
    if (recipe.image_path) {
      controls.push(el("button", {
        class: "btn-secondary", type: "button", text: tx("Remove photo"),
        onclick: async () => {
          if (!confirm(tx("Remove this recipe's photo?"))) return;
          const res = await fetch(`${API}/recipes/${recipe.id}/image`, jsonBody("PATCH", { image_path: null }));
          if (res.ok) {
            recipe.image_path = null;
            announce(tx("Photo removed."));
            render();
            loadRecipes({ quiet: true });
          } else {
            announceError(tx("Could not remove photo."));
          }
        },
      }));
    }
    container.appendChild(el("div", { class: "photo-controls", style: "display:flex;gap:0.5rem;margin-top:0.5rem;flex-wrap:wrap;" }, controls));
  }

  render();
  return container;
}

// -------------------------------------------------------------------
// Post-save editing. Necessary because three ingestion paths (batch
// URL, batch PDF, email) auto-save with no review screen at all, and
// even reviewed ones can turn out to have OCR garbage you only notice
// later. Shows the stored raw extracted text alongside the editable
// fields -- the same affordance as the pre-save review screen, since
// fixing bad OCR means comparing against what was actually read.
//
// PUT /api/recipes/{id} is a FULL REPLACE: every field it touches must
// be sent back or it's silently cleared. That includes ones this form
// doesn't expose (ratings, favorite, logged cook time) and, critically,
// image_path -- omitting it would delete the showcase image file.
// -------------------------------------------------------------------
function renderRecipeEditForm(recipe) {
  const body = $("#recipe-detail-body");
  body.innerHTML = "";
  wakeLockListeners.clear();

  const titleInput = el("input", { type: "text", id: "edit-title", value: recipe.title || "" });
  const servingsInput = el("input", { type: "text", id: "edit-servings", maxlength: "100", value: recipe.servings || "" });
  const prepInput = el("input", { type: "text", id: "edit-prep", value: recipe.prep_time || "" });
  const cookInput = el("input", { type: "text", id: "edit-cook", value: recipe.cook_time || "" });
  const totalInput = el("input", { type: "text", id: "edit-total", value: recipe.total_time || "" });

  const ingredientsArea = el("textarea", { id: "edit-ingredients", class: "recipe-lines" });
  ingredientsArea.value = recipe.ingredients
    .map((i) => ingredientText(i))
    .join("\n");

  const stepsArea = el("textarea", { id: "edit-steps", class: "recipe-lines" });
  stepsArea.value = recipe.steps.map((s) => s.text).join("\n");

  const tagsInput = el("input", {
    type: "text", id: "edit-tags",
    value: recipe.tags.map((t) => tagLabel(t)).join(", "),
  });
  // Suggested tags keep the tagger's category (Oven is a cooking style),
  // not "custom", when saved -- including ones that don't exist yet.
  const suggestedCats = new Map();
  const currentTagNames = () => tagsInput.value.split(/[,;]/).map((s) => s.trim()).filter(Boolean);
  // The field shows labels ("Bœuf" in French); the server knows stored
  // names (Beef). Sent as stored names, so it can skip tags already there
  // and hold back Vegetarian when a meat tag is present.
  const currentStoredTagNames = () => currentTagNames().map((label) =>
    (findTagByLabel(label) || suggestedCats.get(label.toLowerCase()) || { name: label }).name);
  const suggestHint = el("div", { class: "field-hint", role: "status" });
  const suggestBtn = el("button", {
    type: "button", class: "btn-secondary btn-small", text: tx("Suggest tags"),
    onclick: async () => {
      suggestBtn.disabled = true;
      try {
        const res = await fetch(`${API}/tags/suggest`, jsonBody("POST", {
          title: titleInput.value, current_tags: currentStoredTagNames(),
          ingredients: linesOf(ingredientsArea), steps: linesOf(stepsArea),
        }));
        if (!res.ok) throw new Error(`error ${res.status}`);
        const found = await res.json();
        found.forEach((t) => suggestedCats.set(tagLabel(t).toLowerCase(), t));
        if (found.length) tagsInput.value = [...currentTagNames(), ...found.map((t) => tagLabel(t))].join(", ");
        if (found.length) {
          suggestHint.replaceChildren(document.createTextNode(tx("Added. Remove any that don't fit, then save.") + " "),
            tagSourcesNote(found));
        } else {
          suggestHint.textContent = tx("No new suggestions.");
        }
      } catch (e) {
        suggestHint.textContent = tx("Couldn't get suggestions ({1}).", { 1: e.message });
      }
      suggestBtn.disabled = false;
    },
  });
  const includeScan = el("input", { type: "checkbox", id: "edit-autotag-include" });
  includeScan.checked = !recipe.autotag_ignored;

  // Language (0125), for What to eat?'s Language choice. Automatic is the
  // guess from the text as last saved; each language is named in itself.
  const LANGUAGE_NAMES = { en: "English", fr: "Français" };
  const languageSelect = el("select", { id: "edit-language", "aria-describedby": "edit-language-hint" }, [
    el("option", { value: "", text: tx("Automatic ({1})", { 1: LANGUAGE_NAMES[recipe.detected_language] || LANGUAGE_NAMES.en }) }),
    ...Object.entries(LANGUAGE_NAMES).map(([code, name]) => el("option", { value: code, lang: code, text: name })),
  ]);
  languageSelect.value = LANGUAGE_NAMES[recipe.language] ? recipe.language : "";

  // pre-line: the test result puts sending and reading on separate lines.
  const statusLine = el("div", { class: "field-hint", role: "status", style: "margin-top:0.5rem;white-space:pre-line;" });

  const saveBtn = el("button", {
    class: "btn-primary", type: "button", text: tx("Save changes"),
    onclick: async () => {
      statusLine.textContent = tx("Saving...");
      const tagObjs = tagsFromInput(tagsInput.value, suggestedCats);

      const payload = {
        title: titleInput.value.trim() || tx("Untitled Recipe"),
        source_type: recipe.source_type,
        source_url: recipe.source_url || null,
        servings: servingsInput.value.trim() || null,
        prep_time: prepInput.value.trim() || null,
        cook_time: cookInput.value.trim() || null,
        total_time: totalInput.value.trim() || null,
        // Round-tripped, not edited here -- PUT would clear them otherwise.
        image_path: recipe.image_path || null,
        raw_text: recipe.raw_text || null,
        ocr_confidence: recipe.ocr_confidence != null ? recipe.ocr_confidence : null,
        favorite: !!recipe.favorite,
        tastiness_rating: recipe.tastiness_rating != null ? recipe.tastiness_rating : null,
        cook_time_rating: recipe.cook_time_rating || null,
        difficulty_rating: recipe.difficulty_rating || null,
        language: languageSelect.value || null,
        actual_cook_time: recipe.actual_cook_time || null,
        ingredients: ingredientsOf(ingredientsArea),
        steps: linesOf(stepsArea),
        tags: tagObjs,
      };

      try {
        const res = await fetch(`${API}/recipes/${recipe.id}`, jsonBody("PUT", payload));
        if (!res.ok) throw new Error(tx("Could not save changes."));
        let updated = await res.json();
        if (includeScan.checked === !!recipe.autotag_ignored) {
          const r2 = await fetch(`${API}/recipes/${recipe.id}/autotag-ignore`, jsonBody("PATCH", { ignored: !includeScan.checked }));
          if (r2.ok) updated = await r2.json();
          else announceError(tx("Saved, but the tag-scan setting couldn't be changed."));
        }
        announce(tx("Recipe updated."));
        renderRecipeDetail(updated);
        await loadTags();
        loadRecipes({ quiet: true });
      } catch (err) {
        statusLine.textContent = err.message;
      }
    },
  });

  const cancelBtn = el("button", {
    class: "btn-secondary", type: "button", text: tx("Cancel"),
    onclick: () => renderRecipeDetail(recipe),
  });

  // A recipe saved without review opens as a review: what to check, and
  // "Looks right" / "Delete this import" beside Save.
  const reviewing = !!recipe.needs_review;
  const checklist = el("div", { class: "review-checklist-slot" });
  if (reviewing) {
    fetch(`${API}/recipes/${recipe.id}/review-hints`).then((r) => (r.ok ? r.json() : null)).then((hints) => {
      if (hints && checklist.isConnected) checklist.replaceChildren(reviewChecklist(hints,
        { title: titleInput, servings: servingsInput, ingredients: ingredientsArea, steps: stepsArea }));
    }).catch(() => {});
  }
  const reviewButtons = reviewing ? [
    el("button", { class: "btn-secondary", type: "button", text: tx("Looks right"), onclick: () => markReviewed(recipe) }),
    el("button", { class: "btn-secondary btn-danger", type: "button", text: tx("Delete this import"),
      onclick: (e) => deleteRecipe(recipe.id, e.currentTarget, tx("Delete this import")) }),
  ] : [];

  const fields = el("div", {}, [
    el("div", { class: "field" }, [el("label", { for: "edit-title", text: tx("Title") }), titleInput]),
    el("div", { class: "field" }, [
      el("label", { for: "edit-ingredients", text: tx("Ingredients (one per line)") }),
      ingredientsArea,
      partHint(ingredientsArea),
    ]),
    el("div", { class: "field" }, [
      el("label", { for: "edit-steps", text: tx("Steps (one per line)") }),
      stepsArea,
      partHint(stepsArea),
    ]),
    el("div", { class: "field" }, [
      el("label", { for: "edit-tags", text: tx("Tags (comma or semicolon separated)") }),
      el("div", { class: "tags-with-button" }, [tagsInput, suggestBtn]),
      suggestHint,
      el("label", { class: "inline-check", for: "edit-autotag-include" }, [
        includeScan, el("span", { text: tx("Include in Settings \u2192 Tags scans") }),
      ]),
    ]),
    el("div", { class: "field" }, [el("label", { for: "edit-servings", text: tx("Servings") }), servingsInput]),
    el("div", { class: "field" }, [el("label", { for: "edit-prep", text: tx("Prep time") }), prepInput]),
    el("div", { class: "field" }, [el("label", { for: "edit-cook", text: tx("Cook time") }), cookInput]),
    el("div", { class: "field" }, [el("label", { for: "edit-total", text: tx("Total time") }), totalInput]),
    el("div", { class: "field" }, [
      el("label", { for: "edit-language", text: tx("Language") }), languageSelect,
      el("div", { class: "field-hint", id: "edit-language-hint",
        text: tx("Automatic guesses from the ingredients and steps. Used by What to eat?") }),
    ]),
  ]);

  // Raw source text as a read-only reference pane. For a low-confidence
  // OCR scrape this is the whole point of the screen: compare the
  // parsed fields against what was actually extracted.
  const referencePane = recipe.raw_text
    ? el("div", {}, [
        el("h4", { text: tx("Original extracted text (reference)") }),
        el("div", { class: "review-raw", text: recipe.raw_text }),
        el("div", { class: "field-hint", text: tx("Read-only. What the scraper or OCR actually produced.") }),
      ])
    : el("div", { class: "field-hint", text: tx("No original extracted text stored for this recipe.") });

  body.appendChild(el("div", { class: "recipe-detail" }, [
    el("h1", { id: "recipe-detail-heading", class: "recipe-title", text: reviewing ? tx("Review import") : tx("Edit recipe") }),
    confidenceBadge(recipe),
    checklist,
    el("div", { class: "review-columns", style: "margin-top:0.75rem;" }, [referencePane, fields]),
    el("div", { style: "display:flex;gap:0.5rem;margin-top:1rem;flex-wrap:wrap;" }, [saveBtn, ...reviewButtons, cancelBtn]),
    statusLine,
  ]));
  // The form replaces the recipe: start at its top, with focus on its
  // heading, not where the recipe was scrolled (review-0248 #6). The
  // heading, not the title field, so a phone's keyboard doesn't pop up.
  $("#recipe-detail-modal").scrollTop = 0;
  const heading = $("#recipe-detail-heading");
  heading.setAttribute("tabindex", "-1");
  heading.focus({ preventScroll: true });
}

// Under the ingredient and step boxes: how to start a part of the recipe
// (shown as a heading; see isPartName). Linked to its box for screen readers.
function partHint(area) {
  const id = `${area.id}-hint`;
  area.setAttribute("aria-describedby", id);
  return el("div", { class: "field-hint", id, text: tx("A short line ending in “:” starts a section, e.g. “Sauce:”.") });
}

function renderRecipeDetail(recipe) {
  const body = $("#recipe-detail-body");
  body.innerHTML = "";
  detailRecipeId = recipe.id;
  detailRecipe = recipe;
  const ticks = state.showTicks ? recipeTicks(recipe.id) : null;
  // The previous detail view's toggle is about to be destroyed; drop
  // its listener so callbacks don't accumulate one per recipe opened.
  wakeLockListeners.clear();

  // Servings and the real-world cook time are typed in by hand. Once
  // either is set they read like the rest of the recipe's facts (the
  // line under the photo) with a small Edit button; the boxes only show
  // while nothing is set, or after Edit. One Save sends both.
  const meta = el("div", { class: "recipe-meta" });
  const factsEditor = el("div", { class: "recipe-facts-editor" });
  const hasFacts = () => !!(recipe.servings || recipe.actual_cook_time);

  function renderMeta() {
    const editing = !factsEditor.hidden;
    meta.replaceChildren(...[
      recipe.servings ? el("span", { text: tx("Servings: {1}", { 1: recipe.servings }) }) : null,
      recipe.prep_time ? el("span", { text: tx("Prep: {1}", { 1: readableTime(recipe.prep_time) }) }) : null,
      recipe.cook_time ? el("span", { text: tx("Cook: {1}", { 1: readableTime(recipe.cook_time) }) }) : null,
      recipe.total_time ? el("span", { text: tx("Total: {1}", { 1: readableTime(recipe.total_time) }) }) : null,
      recipe.actual_cook_time
        ? el("span", { text: tx("Real-world cook time: {1}", { 1: cookTimeLabel(recipe.actual_cook_time) }) }) : null,
      editing ? null : el("button", {
        type: "button", class: "meta-edit",
        "aria-label": tx("Edit servings and cook time"),
        text: hasFacts() ? tx("Edit") : tx("Add servings or cook time"),
        onclick: () => openFactsEditor(true),
      }),
    ].filter(Boolean));
  }

  function openFactsEditor(focus) {
    const servingsInput = el("input", {
      type: "text", id: `detail-servings-${recipe.id}`, class: "servings-input",
      maxlength: "100", placeholder: tx("e.g. 4"), value: recipe.servings || "",
    });
    const duration = makeDurationInput(`detail-time-${recipe.id}`, recipe.actual_cook_time);
    const save = async () => {
      const res = await fetch(`${API}/recipes/${recipe.id}/rating`, jsonBody("PATCH", { servings: servingsInput.value.trim(), actual_cook_time: duration.getValue() || "" })).catch(() => null);
      if (res && res.ok) {
        const saved = await res.json();
        recipe.servings = saved.servings;
        recipe.actual_cook_time = saved.actual_cook_time;
        announce(tx("Saved."));
        closeFactsEditor();
        await loadTimeBuckets();
        return;
      }
      // The server's message (a 422's validation list, translated
      // server-side) says what's wrong.
      announceError(await responseErrorText(res));
    };
    servingsInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save(); } });
    factsEditor.replaceChildren(
      el("div", { class: "field" }, [
        el("label", { for: servingsInput.id, text: tx("Servings") }), servingsInput,
      ]),
      el("div", { class: "field" }, [
        el("label", { text: tx("Real-world cook time") }), duration.element,
      ]),
      el("div", { class: "recipe-facts-actions" }, [
        el("button", { class: "btn-secondary", type: "button", text: tx("Save"), onclick: save }),
        hasFacts() ? el("button", { class: "btn-secondary", type: "button", text: tx("Cancel"), onclick: closeFactsEditor }) : null,
      ]),
    );
    factsEditor.hidden = false;
    renderMeta();
    if (focus) servingsInput.focus();
  }

  // Nothing set: the boxes stay open (there is nothing to read yet).
  function closeFactsEditor() {
    if (!hasFacts()) { openFactsEditor(false); return; }
    factsEditor.hidden = true;
    factsEditor.replaceChildren();
    renderMeta();
  }
  closeFactsEditor();

  // ½ / 1× / 2× and As written / Weights / Volumes (amounts.js, shared
  // with What to eat?).
  const amounts = window.OTP_AMOUNTS.ingredientControls({
    lines: recipe.ingredients.map(ingredientText), servings: recipe.servings,
    language: recipe.language || recipe.detected_language,
    ticks: ticks && ticks.ingredients,
    factor: factorFor(recipe.id),
    onRender: (f) => { detailFactor = { id: recipe.id, factor: f }; },
  });

  body.appendChild(el("div", { class: "recipe-detail" }, [
    // Share lives at the top right of the recipe card; the source/OCR
    // badges move under the title so the corner stays a single action.
    el("div", { class: "recipe-detail-header" }, [
      el("div", { class: "recipe-detail-header-main" }, [
        el("h1", { id: "recipe-detail-heading", class: "recipe-title", text: recipe.title }),
        el("div", { class: "recipe-detail-badges" }, [
          sourceBadge(recipe), sourceLink(recipe), ...originalLinks(recipe), confidenceBadge(recipe),
        ]),
      ]),
      shareMenu(recipe),
    ]),
    reviewBanner(recipe),
    showcaseImageSection(recipe),
    meta,
    cardQuickControls(recipe, true),
    // Things to have at hand while cooking: Keep screen on, Cooking mode
    // (0313) and the quick reference charts (reference.js), side by side
    // when they fit.
    el("div", { class: "recipe-aids" }, [wakeLockToggle(), cookModeButton(recipe), recipeReferenceMenu()]),
    factsEditor,
    notesSection(recipe),
    // Side by side on a wide screen (ingredients stay in view while the
    // steps scroll), one after the other on a narrow one.
    el("div", { class: "recipe-body" }, [
      el("section", { class: "recipe-ingredients" }, [
        el("div", { class: "ingredients-head" }, [el("h2", { text: tx("Ingredients") }), amounts.scale, amounts.units]),
        amounts.note,
        amounts.list,
      ]),
      el("section", { class: "recipe-steps" }, [
        el("h2", { text: tx("Instructions") }),
        // Numbered, part names not, ticks with the number after the box:
        // amounts.js stepsList, shared with cooking mode and the readers.
        window.OTP_AMOUNTS.stepsList(recipe.steps, { className: "steps-list", ticks: ticks && ticks.steps }),
      ]),
    ]),
    ticks ? el("div", { class: "clear-ticks-row" }, [
      el("button", {
        class: "btn-secondary", type: "button", text: tx("Clear checkboxes"),
        onclick: () => {
          ticks.clear();
          body.querySelectorAll(".tick-box").forEach((b) => { b.checked = false; });
          body.querySelectorAll("li.is-ticked").forEach((li) => li.classList.remove("is-ticked"));
          announce(tx("Checkboxes cleared."));
        },
      }),
    ]) : null,
    // Edit and Delete are grouped at the foot of the recipe: both are
    // operations on the record rather than part of reading it, and Edit
    // was previously orphaned between the ratings row and the cook-time
    // form, where it read as part of the time-logging block. Delete gets
    // btn-danger so the pair don't look like two equivalent safe actions.
    el("div", { class: "recipe-record-actions" }, [
      el("button", {
        class: "btn-secondary", type: "button", text: tx("✎ Edit recipe"),
        onclick: () => renderRecipeEditForm(recipe),
      }),
      el("button", {
        class: "btn-secondary", type: "button", text: tx("⧉ Duplicate"),
        onclick: (e) => duplicateRecipe(recipe, e.currentTarget),
      }),
      el("button", {
        class: "btn-secondary btn-danger", type: "button", text: tx("Delete recipe"),
        onclick: (e) => deleteRecipe(recipe.id, e.currentTarget),
      }),
    ]),
  ]));
  loadMoreLikeThis(recipe.id);
}

// The files the recipe was read from (owner, 2026-12-17; originals.py),
// beside "View original" for a link: a photo opens in a tab, a PDF, Word or
// text file is downloaded under its own name (the server sends it so).
const ORIGINAL_LABELS = {
  image: "Original photo", pdf: "Original PDF", docx: "Original Word file", text: "Original text file",
};
function originalLinks(recipe) {
  const files = recipe.originals || [];
  const counts = {};
  files.forEach((f) => { counts[f.kind] = (counts[f.kind] || 0) + 1; });
  const seen = {};
  return files.map((f) => {
    seen[f.kind] = (seen[f.kind] || 0) + 1;
    const label = tx(ORIGINAL_LABELS[f.kind] || "Original file") + (counts[f.kind] > 1 ? ` ${seen[f.kind]}` : "");
    const photo = f.kind === "image";
    return el("a", {
      class: "badge badge-link badge-original", href: `${API}/recipe-files/${f.id}`,
      title: f.name || "", ...(photo ? { target: "_blank", rel: "noopener" } : {}),
    }, [el("span", { text: label }), el("span", { "aria-hidden": "true", text: photo ? " \u2197" : " \u2193" })]);
  });
}

// More like this (owner, 2026-12-17; similar.py): up to six recipes that
// share this one's ingredients, tags or title words, with what they share.
// Last in the view, after the recipe; nothing shown when none is alike.
// A title opens that recipe in place (no history entry, as a card does).
async function loadMoreLikeThis(id) {
  let found = [];
  try {
    const res = await fetch(`${API}/recipes/${id}/similar`);
    if (res.ok) found = (await res.json()).similar || [];
  } catch { /* offline: the section is left out */ }
  const view = $("#recipe-detail-body .recipe-detail");
  if (!found.length || detailRecipeId !== id || !view || view.querySelector(".more-like-this")) return;
  view.appendChild(el("section", { class: "more-like-this", "aria-labelledby": "more-like-this-heading" }, [
    el("h2", { id: "more-like-this-heading", text: tx("More like this") }),
    el("ul", {}, found.map((s) => {
      const shared = [...s.ingredients, ...s.tags.map((t) => tagLabel(t))];
      return el("li", {}, [
        el("a", {
          href: `#recipe-${s.id}`, text: s.title,
          onclick: (e) => {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;   // a new tab or window
            e.preventDefault();
            openRecipeDetail(s.id);
          },
        }),
        shared.length ? el("span", { class: "field-hint", text: tx("Shares: {1}", { 1: shared.join(", ") }) }) : null,
      ]);
    })),
  ]));
}

function initRecipeView() {
  $("#recipe-detail-close").addEventListener("click", closeRecipeDetail);
  detailOverlay.addEventListener("click", (e) => { if (e.target === detailOverlay) closeRecipeDetail(); });
  window.addEventListener("hashchange", openRecipeFromHash);
  window.addEventListener("popstate", () => {
    // Back with a row shown large closes only that, and stays in cooking
    // mode (the entry it left is put back).
    if (cookZoomOpen()) {
      closeCookZoom();
      if (cooking && !COOK_HASH.test(location.hash)) history.pushState({ otpCook: cooking.id }, "", cookAddress(cooking.id));
      return;
    }
    syncCookMode();
  });
  // Back to the page from the browser's cache: the view is still there, the
  // wake lock isn't.
  window.addEventListener("pageshow", (e) => {
    if (!e.persisted) return;
    if (cooking) { if (wakeLockSupported) setWakeLockWanted(true); }
    else syncCookMode();
  });
}

export {
  initRecipeView, clearRecipeHash, closeRecipeDetail, detailOverlay, detailRecipe, detailRecipeId,
  forgetTicks, openCookFromLoad, openRecipeDetail, openRecipeFromHash, partHint, renderRecipeDetail,
  renderRecipeEditForm,
};
