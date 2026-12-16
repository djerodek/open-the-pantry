// Select mode and the batch actions (moved from app.js; review-0316
// addendum A): the selection bar, Tags…, Merge… and Delete for the
// selected recipes.
//
// As in settings.js and feeds.js: app.js imports this module and this
// module imports app.js, so this one runs first. At the top level: only
// function declarations, element lookups and constants; the rest in initSelectMode(),
// which app.js calls where this code was (so listeners keep their order).
import {
  $, API, LANG, announce, announceError, closeModal, cookTimeLabel, currentRecipes, el,
  fetchWithTimeout, forgetTicks, ingredientText, jsonBody, loadRecipes, loadTags, loadTimeBuckets,
  openModal, readableTime, renderRecipeList, state, tagGroups, tagLabel, tx, txn, valueLabel,
  writeFailureMessage
} from "./app.js";
// -------------------------------------------------------------------
// Select mode / batch delete
// -------------------------------------------------------------------
function updateBatchBar() {
  $("#batch-count").textContent = tx("{1} selected", { 1: state.selectedIds.size });
  const barVisible = state.selectMode && state.selectedIds.size > 0;
  $("#batch-bar").hidden = !barVisible;
  $("#batch-merge-btn").hidden = state.selectedIds.size !== 2;
  // The bar and the + button share the bottom edge; on a phone the bar is
  // wide enough to run underneath it. Adding a recipe mid-selection isn't
  // a thing anyone needs, so the + steps aside while the bar is up.
  $("#add-recipe-fab").hidden = barVisible;
}

function toggleSelect(id) {
  if (state.selectedIds.has(id)) state.selectedIds.delete(id);
  else state.selectedIds.add(id);
  updateBatchBar();
  renderRecipeList(currentRecipes);
}



// Select mode -> Tags: one existing tag on or off every selected recipe
// (POST /api/recipes/batch-tags). The selection stays, so another tag
// can follow; the list reloads to show the change.
const batchTagsOverlay = $("#batch-tags-overlay");


async function batchTags(action) {
  const select = $("#batch-tags-select");
  const tag = state.allTags.find((t) => String(t.id) === select.value);
  if (!tag || !state.selectedIds.size) return;
  const buttons = [$("#batch-tags-add"), $("#batch-tags-remove")];
  buttons.forEach((b) => { b.disabled = true; });
  const status = $("#batch-tags-status");
  status.textContent = tx("Working...");
  const result = await fetchWithTimeout(`${API}/recipes/batch-tags`, jsonBody("POST", { ids: [...state.selectedIds], tag_id: tag.id, action }));
  buttons.forEach((b) => { b.disabled = false; });
  if (!result.ok) {
    status.textContent = result.status === 404 ? tx("That tag no longer exists.") : writeFailureMessage(result, tx("The selected recipes"));
    if (result.status === 404) loadTags();
    return;
  }
  const body = await result.res.json();
  const name = tagLabel(tag);
  const parts = [action === "add"
    ? txn(body.changed.length, "“{1}” added to {n} recipe.", "“{1}” added to {n} recipes.", { 1: name })
    : txn(body.changed.length, "“{1}” removed from {n} recipe.", "“{1}” removed from {n} recipes.", { 1: name })];
  if (body.unchanged.length) {
    parts.push(action === "add"
      ? txn(body.unchanged.length, "{n} recipe already had it.", "{n} recipes already had it.")
      : txn(body.unchanged.length, "{n} recipe didn't have it.", "{n} recipes didn't have it."));
  }
  if (body.full.length) parts.push(txn(body.full.length, "{n} recipe already has 50 tags.", "{n} recipes already have 50 tags."));
  // Vegetarian isn't kept beside a meat or fish tag (0280).
  if (body.meat && body.meat.length) parts.push(txn(body.meat.length, "Not added to {n} recipe with a meat or fish tag.", "Not added to {n} recipes with a meat or fish tag."));
  if (body.vegetarian_removed) parts.push(txn(body.vegetarian_removed, "Vegetarian taken off {n} recipe.", "Vegetarian taken off {n} recipes."));
  if (body.missing.length) parts.push(txn(body.missing.length, "{n} recipe no longer exists.", "{n} recipes no longer exist."));
  status.textContent = parts.join(" ");
  announce(parts.join(" "));
  if (action === "remove") await loadTags();   // a typed tag taken off its last recipe is gone
  loadRecipes({ quiet: true });
}

// Select mode -> Merge… (exactly two selected): each part of the merged
// recipe from one or the other (POST /api/recipes/merge). The recipe
// whose ingredients and steps are kept stays; the other goes to
// Recently deleted. A part both have the same is not asked about.
const mergeOverlay = $("#merge-overlay");
let mergePair = null;

function mergeSummaries(r) {
  const stars = r.tastiness_rating ? "★".repeat(r.tastiness_rating) + "☆".repeat(5 - r.tastiness_rating) : null;
  const ratings = [r.favorite ? tx("Favorite") : null, stars,
    r.cook_time_rating ? valueLabel(r.cook_time_rating) : null, r.difficulty_rating ? valueLabel(r.difficulty_rating) : null,
    r.actual_cook_time ? tx("Real-world cook time: {1}", { 1: cookTimeLabel(r.actual_cook_time) }) : null].filter(Boolean);
  const details = [r.servings ? tx("Servings: {1}", { 1: r.servings }) : null,
    r.prep_time ? `${tx("Prep time")}: ${readableTime(r.prep_time)}` : null, r.cook_time ? `${tx("Cook time")}: ${readableTime(r.cook_time)}` : null,
    r.total_time ? `${tx("Total time")}: ${readableTime(r.total_time)}` : null].filter(Boolean);
  let host = null;
  try { host = r.source_url ? new URL(r.source_url).host.replace(/^www\./, "") : null; } catch { host = r.source_url; }
  const first = r.ingredients.length ? ingredientText(r.ingredients[0]) : "";
  return {
    title: r.title,
    photo: r.image_path,
    content: `${txn(r.ingredients.length, "{n} ingredient", "{n} ingredients")}, ${txn(r.steps.length, "{n} step", "{n} steps")}`
      + (first ? ` (${first.length > 40 ? first.slice(0, 40) + "…" : first}…)` : ""),
    contentSize: r.ingredients.length + r.steps.length,
    details: details.join(" · "), detailsSize: details.length,
    source: host, ratings: ratings.join(" · "), ratingsSize: ratings.length,
    notes: (r.notes || "").trim(),
  };
}

function mergeRow(name, legend, options, chosen) {
  return el("fieldset", { class: "merge-row" }, [
    el("legend", { text: legend }),
    ...options.map(([value, content]) => el("label", { class: "merge-option" }, [
      el("input", { type: "radio", name: `merge-${name}`, value, ...(value === chosen ? { checked: "" } : {}) }),
      el("span", { class: "merge-option-text" },
        [].concat(content).map((c) => (typeof c === "string" ? document.createTextNode(c) : c))),
    ])),
  ]);
}





function initSelectMode() {
  $("#select-mode-toggle").addEventListener("click", () => {
    state.selectMode = !state.selectMode;
    state.selectedIds.clear();
    $("#select-mode-toggle").setAttribute("aria-pressed", String(state.selectMode));
    updateBatchBar();
    renderRecipeList(currentRecipes);
  });
  $("#batch-cancel-btn").addEventListener("click", () => {
    state.selectMode = false;
    state.selectedIds.clear();
    $("#select-mode-toggle").setAttribute("aria-pressed", "false");
    updateBatchBar();
    renderRecipeList(currentRecipes);
  });
  $("#batch-tags-close").addEventListener("click", () => closeModal(batchTagsOverlay));
  batchTagsOverlay.addEventListener("click", (e) => { if (e.target === batchTagsOverlay) closeModal(batchTagsOverlay); });
  $("#batch-tags-btn").addEventListener("click", () => {
    if (!state.selectedIds.size) return;
    const select = $("#batch-tags-select");
    const previous = select.value;
    select.replaceChildren(...tagGroups().map(([key, label]) => {
      const tags = state.allTags.filter((t) => t.category === key)
        .sort((a, b) => tagLabel(a).localeCompare(tagLabel(b), LANG));
      return tags.length ? el("optgroup", { label }, tags.map((t) => el("option", { value: String(t.id), text: tagLabel(t) }))) : null;
    }).filter(Boolean));
    if (previous && select.querySelector(`option[value="${CSS.escape(previous)}"]`)) select.value = previous;
    const none = !select.options.length;
    $("#batch-tags-add").disabled = none;
    $("#batch-tags-remove").disabled = none;
    $("#batch-tags-count").textContent = txn(state.selectedIds.size, "{n} recipe selected", "{n} recipes selected");
    $("#batch-tags-status").textContent = none ? tx("There are no tags yet.") : "";
    openModal(batchTagsOverlay);
  });
  $("#batch-tags-add").addEventListener("click", () => batchTags("add"));
  $("#batch-tags-remove").addEventListener("click", () => batchTags("remove"));
  $("#merge-close").addEventListener("click", () => closeModal(mergeOverlay));
  mergeOverlay.addEventListener("click", (e) => { if (e.target === mergeOverlay) closeModal(mergeOverlay); });
  $("#batch-merge-btn").addEventListener("click", async () => {
    if (state.selectedIds.size !== 2) return;
    const ids = [...state.selectedIds];
    let recipes;
    try {
      recipes = await Promise.all(ids.map(async (id) => {
        const res = await fetch(`${API}/recipes/${id}`);
        if (!res.ok) throw new Error(String(res.status));
        return res.json();
      }));
    } catch {
      announceError(tx("Couldn't load the two recipes. The list has been refreshed."));
      loadRecipes();
      return;
    }
    mergePair = recipes;
    const [s1, s2] = recipes.map(mergeSummaries);
    const pickBigger = (a, b, tie) => (a > b ? "1" : b > a ? "2" : tie);
    const content = pickBigger(s1.contentSize, s2.contentSize, "1");
    const other = content === "1" ? "2" : "1";
    const has = (s, k) => !!s[k];
    const prefer = (k) => (has(content === "1" ? s1 : s2, k) ? content : has(content === "1" ? s2 : s1, k) ? other : content);
    const opt = (n, text) => [n, [el("strong", { text: `${n}. ` }), document.createTextNode(text || tx("None"))]];
    const rows = [
      el("ol", { class: "merge-pair" }, recipes.map((r) => el("li", { text: r.title }))),
    ];
    if (s1.title !== s2.title) rows.push(mergeRow("title", tx("Title"), [opt("1", s1.title), opt("2", s2.title)], content));
    if (s1.photo || s2.photo) {
      // Only a recipe that has one is offered, then "No photo".
      const photo = (n, s) => [n, [el("strong", { text: `${n}. ` }),
        el("img", { class: "merge-thumb", src: `/uploads/${s.photo}`, alt: tx("Photo of recipe {1}", { 1: n }) })]];
      const options = [s1.photo ? photo("1", s1) : null, s2.photo ? photo("2", s2) : null, ["none", tx("No photo")]].filter(Boolean);
      rows.push(mergeRow("photo", tx("Photo"), options, prefer("photo")));
    }
    rows.push(mergeRow("content", tx("Ingredients and steps"), [opt("1", s1.content), opt("2", s2.content)], content));
    if (s1.details !== s2.details) {
      rows.push(mergeRow("details", tx("Servings and times"), [opt("1", s1.details), opt("2", s2.details)],
        pickBigger(s1.detailsSize, s2.detailsSize, content)));
    }
    if (s1.source !== s2.source) rows.push(mergeRow("source", tx("Link"), [opt("1", s1.source), opt("2", s2.source)], prefer("source")));
    if (s1.ratings !== s2.ratings) {
      rows.push(mergeRow("ratings", tx("Favorite, ratings and real-world time"), [opt("1", s1.ratings), opt("2", s2.ratings)],
        pickBigger(s1.ratingsSize, s2.ratingsSize, content)));
    }
    if (s1.notes && s2.notes && s1.notes !== s2.notes) {
      const cut = (t) => (t.length > 80 ? t.slice(0, 80) + "…" : t);
      rows.push(mergeRow("notes", tx("Notes"), [["both", tx("Both, one after the other")], opt("1", cut(s1.notes)), opt("2", cut(s2.notes))], "both"));
    }
    $("#merge-body").replaceChildren(...rows);
    $("#merge-status").textContent = "";
    $("#merge-submit").disabled = false;
    openModal(mergeOverlay);
  });
  $("#merge-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!mergePair) return;
    const form = $("#merge-form");
    const val = (name, fallback) => (form.querySelector(`input[name="merge-${name}"]:checked`) || {}).value || fallback;
    const keepN = val("content", "1");
    const [keep, other] = keepN === "1" ? mergePair : [mergePair[1], mergePair[0]];
    const rel = (n) => (n === keepN ? "keep" : "other");
    const pickOr = (name, fallback) => { const v = val(name, null); return v === null ? fallback : rel(v); };
    const photoChoice = val("photo", null);
    const notesChoice = val("notes", null);
    const take = {
      title: pickOr("title", "keep"),
      photo: photoChoice === "none" ? "none" : photoChoice ? rel(photoChoice) : "keep",
      content: "keep",
      details: pickOr("details", "keep"),
      source: pickOr("source", "keep"),
      ratings: pickOr("ratings", "keep"),
      // Not asked (only one has notes, or both the same): those notes.
      notes: notesChoice === "both" ? "both" : notesChoice ? rel(notesChoice) : ((keep.notes || "").trim() ? "keep" : "other"),
    };
    const btn = $("#merge-submit");
    btn.disabled = true;
    $("#merge-status").textContent = tx("Working...");
    const result = await fetchWithTimeout(`${API}/recipes/merge`, jsonBody("POST", { keep_id: keep.id, other_id: other.id, take }));
    btn.disabled = false;
    if (!result.ok) {
      // A 400 says why (notes or tags over a recipe's limits); show it.
      const err = result.status === 400 ? await result.res.json().catch(() => ({})) : {};
      $("#merge-status").textContent = typeof err.detail === "string" ? err.detail
        : writeFailureMessage(result, tx("The selected recipes"));
      if (result.status === 404) loadRecipes();
      return;
    }
    const merged = await result.res.json();
    closeModal(mergeOverlay);
    mergePair = null;
    state.selectedIds.clear();
    state.selectMode = false;
    $("#select-mode-toggle").setAttribute("aria-pressed", "false");
    updateBatchBar();
    announce(tx("Merged into “{1}”. The other recipe is in Recently deleted.", { 1: merged.title }));
    await loadTags();
    await loadTimeBuckets();
    loadRecipes({ quiet: true });
  });
  $("#batch-delete-btn").addEventListener("click", async () => {
    if (!state.selectedIds.size) return;
    if (!confirm(txn(state.selectedIds.size, "Delete {n} recipe? You can put it back from Recently deleted for 30 days.",
      "Delete {n} recipes? You can put them back from Recently deleted for 30 days."))) return;
    const ids = [...state.selectedIds];
    const btn = $("#batch-delete-btn");
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = tx("Deleting…");

    const result = await fetchWithTimeout(`${API}/recipes/batch-delete`, jsonBody("POST", { ids }));

    btn.disabled = false;
    btn.textContent = label;

    if (!result.ok) {
      // Keep the selection on failure. It used to be cleared unconditionally
      // alongside an unconditional "deleted" message, so a failed batch told
      // you it had worked AND threw away the selection you would need to
      // retry with.
      announceError(writeFailureMessage(result, tx("The selected recipes")));
      if (result.timedOut) loadRecipes();
      return;
    }

    // The endpoint reports per-item outcomes (deleted / missing / failed).
    // Those were being discarded, so a batch where half the items failed
    // still announced complete success.
    let summary;
    try {
      const body = await result.res.json();
      // Only the deleted and missing ones lose their ticks, not one the
      // server failed to delete (review of 0179).
      [...(body.deleted || []), ...(body.missing || [])].forEach(forgetTicks);
      const parts = [txn(body.deleted.length, "{n} recipe moved to Recently deleted (in the side menu) for 30 days",
        "{n} recipes moved to Recently deleted (in the side menu) for 30 days")];
      if (body.missing.length) parts.push(tx("{1} already gone", { 1: body.missing.length }));
      if (body.failed.length) parts.push(tx("{1} failed", { 1: body.failed.length }));
      summary = parts.join(", ") + ".";
      if (!body.failed.length) {
        state.selectedIds.clear();
        state.selectMode = false;
        $("#select-mode-toggle").setAttribute("aria-pressed", "false");
      } else {
        // Leave the failures selected so a retry is one tap.
        state.selectedIds = new Set(body.failed.map((f) => f.id));
      }
    } catch {
      summary = `${ids.length} recipe(s) deleted.`;
      state.selectedIds.clear();
      state.selectMode = false;
      $("#select-mode-toggle").setAttribute("aria-pressed", "false");
    }

    announce(summary);
    updateBatchBar();
    await loadTimeBuckets();
    loadRecipes({ quiet: true });
  });
}

export {
  initSelectMode, toggleSelect,
};
