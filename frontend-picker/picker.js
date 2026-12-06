// What to eat? / On mange quoi?: the picker page (backend: app/picker.py,
// design: specs/dinner-picker-spec.md). No build step, like app.js.
//
// The stage comes first: one big card, the shuffle rolling through titles
// in it, and the picked recipe landing there. The choices (meal types,
// cooking styles, main ingredients, paces, languages) sit below it, all visible but
// quieter. Tapping the card opens the recipe right here, read-only;
// editing stays in the main app. Something else picks another without
// repeating any recipe shown since the round started; Clear resets.
(() => {
  "use strict";

  const { lang: LANG, setLang, tx, txn, tagLabel, groupLabel, valueLabel, translateStatic, monthName } = window.OTP_I18N;
  translateStatic(document.body);
  document.title = tx("What to eat?");
  // The Home Screen name in the page's language (0282): the manifest is
  // read when the app is added, by the page's link; iOS takes this meta.
  if (LANG === "fr") {
    const manifest = document.querySelector('link[rel="manifest"]');
    if (manifest) manifest.href = "/picker-static/manifest.fr.json";
  }
  document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute("content", tx("What to eat?"));

  const $ = (sel) => document.querySelector(sel);
  const STORAGE_KEY = "otp-picker-choices";
  const HIDDEN_KEY = "otp-picker-hidden";   // "Not this one" (0282): [{id, title}], on this device
  const MAX_SHOWN = 500;            // the server ignores more exclusions than this
  const MAX_HIDDEN = 300;           // kept short: they travel in the address
  // The pick's address stays under 7,000 characters, below the 8 KB request
  // line of nginx's and Apache's defaults (Qwen review of 0282: shown and
  // hidden ids together could pass it behind a proxy). Hidden ids go first;
  // the oldest shown ones are left out past that, so in a long round an
  // early recipe can come back early, as past 500.
  // Hidden ids alone must fit, so MAX_HIDDEN and MAX_URL go together: 300
  // × "&hidden=" plus an id is 300 × 13 = 3,900 characters at 5-digit ids,
  // 300 × 22 = 6,600 at 14 digits (DeepSeek review of 0284). Raising
  // MAX_HIDDEN means checking that sum again.
  const MAX_URL = 7000;
  const MONTH = new Date().getMonth() + 1;
  // The reel slows down as it stops: about 0.8 s in all.
  const REEL_STEPS_MS = [45, 50, 55, 60, 70, 80, 95, 115, 140];

  // The chip groups. Tag names stay as stored (English) and are shown
  // through tagLabel(); pace values through the main app's pace strings.
  // Language shows only when the library has recipes in both: one chip
  // would choose nothing.
  const GROUPS = [
    { key: "meal_type", label: () => groupLabel("meal_type", "Meal type") },
    { key: "cooking_style", label: () => groupLabel("cooking_style", "Cooking style") },
    { key: "main_ingredient", label: () => groupLabel("main_ingredient", "Main ingredient") },
    { key: "pace", label: () => tx("Pace") },
    { key: "language", label: () => tx("Language") },
    // In season in Quebec this month (0282), when some recipe is.
    { key: "season", label: () => tx("Season (Quebec)") },
  ];
  // Chips that can also leave recipes out (0282, as in the library since
  // 0215): off → only these → leave out → off. Language only chooses: with
  // two languages, leaving one out is choosing the other.
  const CAN_LEAVE_OUT = new Set(["meal_type", "cooking_style", "main_ingredient", "pace", "season"]);
  // Each language in its own name, in both interfaces.
  const LANGUAGE_NAMES = { en: "English", fr: "Français" };

  // Library or Feeds (owner, 2026-12-06): pick a recipe, or a post from
  // the Feeds page not dismissed or added yet. Only In season applies to
  // posts, which have no tags.
  const SOURCES = ["library", "feeds"];

  const state = {
    options: null,
    source: "library",
    feedCount: 0,       // posts that can be picked (the switch shows when some can)
    chosen: Object.fromEntries(GROUPS.map((g) => [g.key, new Set()])),
    left: Object.fromEntries(GROUPS.map((g) => [g.key, new Set()])),    // left out
    hidden: loadHidden(),
    shown: [],          // recipe ids shown since the round started
    current: null,      // the recipe on screen
    busy: false,
    // Bumped by a chip change or Clear: a pick started before it is out of
    // date and never reaches the screen (its request or shuffle may still
    // be running). cleared: Clear was pressed since the pick started.
    generation: 0,
    cleared: false,
    // Until /api/picker/options says where the main app is.
    mainUrl: `http://${location.hostname}:8090`,
  };

  const reduceMotion = () => !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined) continue;
      if (k === "text") node.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v);
    }
    for (const c of [].concat(children)) if (c) node.appendChild(c);
    return node;
  }

  // localStorage throws when storage is blocked (some private modes); the
  // choices then last for this page only.
  function loadChoices() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
      return saved && typeof saved === "object" ? saved : {};
    } catch { return {}; }
  }
  function saveChoices() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        ...Object.fromEntries(GROUPS.map((g) => [g.key, [...state.chosen[g.key]]])),
        left: Object.fromEntries(GROUPS.map((g) => [g.key, [...state.left[g.key]]])),
        source: state.source,
      }));
    } catch { /* lasts this page only */ }
  }

  function loadHidden() {
    try {
      const saved = JSON.parse(localStorage.getItem(HIDDEN_KEY) || "[]");
      return Array.isArray(saved) ? saved.filter((h) => h && Number.isInteger(h.id) && typeof h.title === "string")
        .map((h) => (h.kind === "feed" ? { id: h.id, title: h.title, kind: "feed" } : { id: h.id, title: h.title }))
        .slice(-MAX_HIDDEN) : [];
    } catch { return []; }
  }
  function saveHidden() {
    try { localStorage.setItem(HIDDEN_KEY, JSON.stringify(state.hidden)); } catch { /* this page only */ }
  }

  // Only http(s) addresses become links; anything else falls back.
  function webAddress(value, fallback) {
    try {
      const u = new URL(value);
      if (u.protocol === "http:" || u.protocol === "https:") return String(value).replace(/\/+$/, "");
    } catch { /* not an address */ }
    return fallback;
  }

  async function api(path) {
    // X-Requested-With: a post's preview fetches its page, so that route
    // wants proof the request comes from this page (GPT review of 0296).
    const res = await fetch(path, { headers: { "X-App-Lang": LANG, "X-Requested-With": "XMLHttpRequest" },
      cache: "no-store" });
    if (!res.ok) {
      const err = new Error(String(res.status));
      err.status = res.status;
      // The server's reason, as the Feeds page shows it ("Could not
      // resolve host.", a blog's refusal); review-0300 N1.
      try {
        const body = await res.json();
        if (body && typeof body.detail === "string") err.detail = body.detail;
      } catch { /* not JSON */ }
      throw err;
    }
    return res.json();
  }

  function errorText(err) {
    if (err && err.status === 429) return tx("Too many requests just now. Wait a moment and try again.");
    if (err && err.status === 422 && err.detail) return err.detail;
    if (err && err.status) return tx("The server returned an error ({1}).", { 1: err.status });
    return tx("Couldn't reach Open the Pantry. Check your connection and try again.");
  }

  function photoUrl(name) {
    return `/uploads/${encodeURIComponent(name)}`;
  }

  // ---------------------------------------------------------------------
  // Language: different ports are different origins, so the main app's
  // choice isn't visible here. This page keeps its own.
  // ---------------------------------------------------------------------
  document.querySelectorAll("[data-lang-choice]").forEach((b) => {
    b.setAttribute("aria-pressed", String(b.dataset.langChoice === LANG));
    b.addEventListener("click", () => {
      if (b.dataset.langChoice === LANG) return;
      setLang(b.dataset.langChoice);
      location.reload();
    });
  });

  // ---------------------------------------------------------------------
  // Chips
  // ---------------------------------------------------------------------
  function groupItems(key) {
    const o = state.options;
    if (!o) return [];
    if (key === "pace") return (o.pace || []).map((p) => ({ value: p.value, label: valueLabel(p.value) }));
    if (key === "language") {
      const langs = (o.language || []).filter((l) => LANGUAGE_NAMES[l.value]);
      return langs.length > 1 ? langs.map((l) => ({ value: l.value, label: LANGUAGE_NAMES[l.value], lang: l.value })) : [];
    }
    if (key === "season") {
      return o.in_season ? [{ value: "in", label: tx("In season in Quebec in {1}", { 1: monthName(MONTH - 1) }) }] : [];
    }
    return (o[key] || []).map((t) => ({ value: t.id, label: tagLabel({ name: t.name, category: key }) }));
  }

  function renderChoices() {
    const wrap = $("#choices");
    wrap.replaceChildren();
    // The hint only while no In season chip says what applies: on a phone
    // it would push the chip below the screen (owner, 2026-12-06).
    $("#feeds-hint").hidden = state.source !== "feeds" || groupItems("season").length > 0;
    for (const g of GROUPS) {
      const items = groupItems(g.key);
      if (!items.length) continue;
      const labelId = `group-${g.key}-label`;
      const any = el("span", { class: "group-any", text: tx("Any") });
      any.hidden = state.chosen[g.key].size + state.left[g.key].size > 0;
      const chips = items.map((item) => {
        const chip = el("button", { type: "button", class: "chip", lang: item.lang,
          onclick: (e) => toggleChip(g.key, item, e.currentTarget, any) });
        drawChip(chip, g.key, item);
        return chip;
      });
      wrap.appendChild(el("div", { class: "chip-group", role: "group", "aria-labelledby": labelId }, [
        el("div", { class: "chip-group-head" }, [
          el("span", { class: "chip-group-label", id: labelId, text: g.label() }), any,
        ]),
        el("div", { class: "chip-row" }, chips),
      ]));
    }
  }

  function chipMode(key, value) {
    return state.chosen[key].has(value) ? "in" : state.left[key].has(value) ? "out" : null;
  }

  // Pressed for "only these" and "leave out"; "leave out" crossed and
  // struck through, its name saying so (the library's filterButton).
  function drawChip(chip, key, item) {
    const mode = chipMode(key, item.value);
    chip.setAttribute("aria-pressed", String(Boolean(mode)));
    chip.dataset.filter = mode || "off";
    chip.textContent = mode === "out" ? `\u2715 ${item.label}` : item.label;
    if (mode === "out") chip.setAttribute("aria-label", tx("{1}: left out", { 1: item.label }));
    else chip.removeAttribute("aria-label");
  }

  function toggleChip(key, item, button, anyHint) {
    const value = item.value;
    const mode = chipMode(key, value);
    const next = mode === "in" ? (CAN_LEAVE_OUT.has(key) ? "out" : null) : mode === "out" ? null : "in";
    state.chosen[key].delete(value);
    state.left[key].delete(value);
    if (next === "in") state.chosen[key].add(value);
    if (next === "out") state.left[key].add(value);
    drawChip(button, key, item);
    anyHint.hidden = state.chosen[key].size + state.left[key].size > 0;
    saveChoices();
    // New choices, new round. The recipe on screen stays until the next pick;
    // a pick still running was for the old choices and is dropped.
    state.shown = [];
    state.generation += 1;
  }

  // ---------------------------------------------------------------------
  // The stage card. One frame for every state (waiting, shuffling, the
  // pick, no match), with the photo area always the same size, so nothing
  // on the page jumps when the pick lands.
  // ---------------------------------------------------------------------
  // A feed post's thumbnail comes from its blog, https only (the server
  // checks; this page's img-src allows https:).
  function imageOf(recipe) {
    if (!recipe) return null;
    if (recipe.image_path) return photoUrl(recipe.image_path);
    return recipe.thumbnail_url && /^https:\/\//i.test(recipe.thumbnail_url) ? recipe.thumbnail_url : null;
  }

  function photoArea(recipe) {
    const area = el("span", { class: "stage-photo" });
    const src = imageOf(recipe);
    if (src) {
      area.appendChild(el("img", { src, alt: "", decoding: "async", referrerpolicy: "no-referrer" }));
    } else {
      area.classList.add("stage-photo--plate");
      area.appendChild(el("span", { class: "plate", "aria-hidden": "true" }));
    }
    return area;
  }

  function tagLine(recipe) {
    if (recipe.kind === "feed") return recipe.feed || "";
    const parts = (recipe.tags || []).map((t) => tagLabel(t));
    if (recipe.cook_time_rating) parts.push(valueLabel(recipe.cook_time_rating));
    return parts.join(" · ");
  }

  // Before any pick, after Clear, and when nothing matches.
  function idleCard(title, hint) {
    return el("div", { class: "stage-card stage-card--idle" }, [
      photoArea(null),
      el("span", { class: "stage-body" }, [
        el("span", { class: "stage-title", text: title }),
        hint ? el("span", { class: "stage-sub", text: hint }) : null,
      ]),
    ]);
  }

  function showIdle() {
    $("#result-card-slot").replaceChildren(idleCard(tx("Hungry?"), state.source === "feeds"
      ? tx("Press the button for a post from your feeds.")
      : tx("Press the button, or narrow it down with the choices first.")));
  }

  // The pick: the whole card is the way into the recipe.
  function resultCard(recipe) {
    const line = tagLine(recipe);
    return el("button", {
      type: "button", class: "stage-card stage-card--result",
      onclick: () => openReader(recipe.id, { kind: recipe.kind }),
    }, [
      photoArea(recipe),
      el("span", { class: "stage-body" }, [
        el("span", { class: "stage-title", text: recipe.title }),
        line ? el("span", { class: "stage-sub", text: line }) : null,
        el("span", { class: "stage-read" }, [
          el("span", { text: tx("Read the recipe") }), el("span", { "aria-hidden": "true", text: " →" }),
        ]),
      ]),
    ]);
  }

  // ---------------------------------------------------------------------
  // Picking
  // ---------------------------------------------------------------------
  const pickButton = $("#pick-button");
  const clearButton = $("#clear-button");

  function setBusy(on) {
    state.busy = on;
    // aria-disabled, not disabled: a disabled button drops the focus, and
    // focus stays on the button pressed (spec section 6).
    if (on) { pickButton.setAttribute("aria-busy", "true"); pickButton.setAttribute("aria-disabled", "true"); }
    else { pickButton.removeAttribute("aria-busy"); pickButton.removeAttribute("aria-disabled"); }
  }

  // "Pick one" until something is on the stage, then "Something else".
  function setButtonLabel() {
    pickButton.textContent = state.current ? tx("Something else") : tx("Pick one");
  }

  function query(exclude) {
    const p = new URLSearchParams();
    const feeds = state.source === "feeds";
    if (feeds) p.set("source", "feeds");
    for (const g of GROUPS) {
      // Posts have no tags, pace or language: only In season applies.
      if (g.key === "season" || feeds) continue;
      for (const v of state.chosen[g.key]) p.append(g.key, v);
      for (const v of state.left[g.key]) p.append(`not_${g.key}`, v);
    }
    if (state.chosen.season.size || state.left.season.size) {
      p.set("in_season", String(state.chosen.season.size > 0));
      p.set("month", String(MONTH));
    }
    for (const h of state.hidden) if ((h.kind === "feed") === feeds) p.append("hidden", h.id);
    let url = `/api/picker/random?${p}`;
    const kept = [];
    for (let i = exclude.length - 1, room = MAX_URL - url.length; i >= 0; i--) {
      room -= `&exclude=${exclude[i]}`.length;
      if (room < 0) break;
      kept.push(exclude[i]);
    }
    for (const id of kept.reverse()) url += `&exclude=${id}`;
    return url;
  }

  function matchText(n) {
    return txn(n, "{n} match", "{n} matches");
  }

  function showArea({ note = "", message = "", card = null, count = null }) {
    $("#result-note").textContent = note;
    $("#result-note").hidden = !note;
    $("#result-message").textContent = message;
    $("#result-message").hidden = !message;
    if (card) $("#result-card-slot").replaceChildren(card);
    $("#result-count").textContent = count === null ? "" : matchText(count);
    $("#result-count").hidden = count === null;
    setButtonLabel();
    $("#hide-button").hidden = !state.current;      // Not this one, with a recipe on screen
  }

  // The reel: titles roll up through the card, slowing to a stop, before
  // the pick lands. The pick is already decided; this only delays showing
  // it. Skipped with reduced motion, or when there's nothing to roll.
  function shuffle(titles) {
    if (reduceMotion() || !titles.length) return Promise.resolve();
    const reel = el("span", { class: "stage-reel" });
    const card = el("div", { class: "stage-card stage-card--shuffling", "aria-hidden": "true" }, [
      photoArea(null),
      el("span", { class: "stage-body" }, [reel]),
    ]);
    $("#result-card-slot").replaceChildren(card);
    return new Promise((resolve) => {
      let i = 0;
      const step = () => {
        const ms = REEL_STEPS_MS[i];
        const item = el("span", { class: "reel-item", text: titles[i % titles.length] });
        item.style.animationDuration = `${ms}ms`;
        reel.replaceChildren(item);
        i += 1;
        setTimeout(i < REEL_STEPS_MS.length ? step : resolve, ms);
      };
      step();
    });
  }

  function announce(text) {
    const region = $("#pick-status");
    region.textContent = "";
    // A fresh node each time, so the same text twice is read twice.
    setTimeout(() => { region.textContent = text; }, 50);
  }

  // What the stage showed before a pick's shuffle replaced it, put back if
  // that pick turns out to be out of date.
  function snapshotArea() {
    const ids = ["#result-note", "#result-message", "#result-count"];
    const shown = ids.map((id) => [id, $(id).hidden]);
    const card = [...$("#result-card-slot").childNodes];
    return () => {
      for (const [id, hidden] of shown) $(id).hidden = hidden;
      $("#result-card-slot").replaceChildren(...card);
      setButtonLabel();
    };
  }

  async function pick() {
    if (state.busy) return;
    setBusy(true);
    const generation = state.generation;
    state.cleared = false;
    // A chip change or Clear since the pick started: drop it.
    const stale = () => generation !== state.generation;
    let restore = null;
    try {
      let shown = state.shown;
      let data = await api(query(shown));
      if (stale()) return;
      let note = "";
      if (data.exhausted) {
        // Every match has been shown: say so and start a new round. The
        // recipe on screen counts as shown in it, so the new round doesn't
        // open with the same one (unless it's the only match).
        note = data.match_count === 1
          ? tx("That's the only one that matches.")
          : tx("That's all {1} — starting over.", { 1: data.match_count });
        shown = state.current && data.match_count > 1 ? [state.current.id] : [];
        data = await api(query(shown));
        if (stale()) return;
      }
      if (!data.recipe) {
        state.current = null;
        state.shown = [];
        showArea({ card: idleCard(tx("Nothing matches these choices."), tx("Try fewer choices.")) });
        announce(tx("Nothing matches these choices."));
        return;
      }
      const recipe = data.recipe;
      if (imageOf(recipe)) new Image().src = imageOf(recipe);   // load during the shuffle
      restore = snapshotArea();
      $("#result-note").hidden = true;
      $("#result-message").hidden = true;
      await shuffle(data.shuffle_titles || []);
      if (stale()) {
        // A chip change puts back what was on screen; Clear has already
        // reset the stage and it stays that way.
        if (!state.cleared) restore();
        return;
      }
      state.current = recipe;
      state.shown = shown.filter((id) => id !== recipe.id).concat(recipe.id).slice(-MAX_SHOWN);
      const card = resultCard(recipe);
      if (!reduceMotion()) card.classList.add("stage-card--landed");
      showArea({ note, card, count: data.match_count });
      announce([note, `${recipe.title}, ${matchText(data.match_count)}`].filter(Boolean).join(" "));
    } catch (err) {
      if (stale()) return;
      // The recipe on screen, if any, stays; the message goes above the button.
      if (restore) restore();
      $("#result-message").textContent = errorText(err);
      $("#result-message").hidden = false;
      announce(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  function clearAll() {
    // In Feeds mode, only what's shown: the tag chips wait for the library.
    for (const g of GROUPS) {
      if (state.source === "feeds" && g.key !== "season") continue;
      state.chosen[g.key].clear(); state.left[g.key].clear();
    }
    saveChoices();
    state.shown = [];
    state.current = null;
    state.generation += 1;      // a pick still running is dropped
    state.cleared = true;
    showArea({});
    showIdle();
    renderChoices();
    const first = document.querySelector("#choices .chip");
    (first || pickButton).focus();
  }

  pickButton.addEventListener("click", pick);
  clearButton.addEventListener("click", clearAll);

  // ---------------------------------------------------------------------
  // Not this one (0282): the recipe on screen is never picked again on this
  // device (the picker's port can't write to the server), until it's shown
  // again from the Hidden list under the choices.
  // ---------------------------------------------------------------------
  const hideButton = $("#hide-button");

  function renderHidden() {
    const box = $("#hidden-list");
    box.hidden = !state.hidden.length;
    $("#hidden-summary").textContent = tx("Hidden ({1})", { 1: state.hidden.length });
    $("#hidden-items").replaceChildren(...state.hidden.map((h) => el("li", { class: "hidden-item" }, [
      el("span", { class: "hidden-title", text: h.title },
        h.kind === "feed" ? [el("span", { class: "hidden-kind", text: ` · ${tx("Feeds")}` })] : []),
      el("button", { type: "button", class: "text-button", text: tx("Show again"),
        "aria-label": tx("Show {1} again", { 1: h.title }), onclick: () => unhide(h) }),
    ])));
  }

  const sameItem = (a, b) => a.id === b.id && (a.kind === "feed") === (b.kind === "feed");

  function unhide(entry) {
    const gone = state.hidden.find((h) => sameItem(h, entry));
    state.hidden = state.hidden.filter((h) => !sameItem(h, entry));
    saveHidden();
    renderHidden();
    if (gone) announce(tx("{1} can be picked again.", { 1: gone.title }));
    const next = document.querySelector("#hidden-items button");
    (next || $("#clear-button")).focus();
  }

  hideButton.addEventListener("click", () => {
    const recipe = state.current;
    if (!recipe || state.busy) return;
    const entry = recipe.kind === "feed" ? { id: recipe.id, title: recipe.title, kind: "feed" }
      : { id: recipe.id, title: recipe.title };
    state.hidden = state.hidden.filter((h) => !sameItem(h, entry)).concat(entry).slice(-MAX_HIDDEN);
    saveHidden();
    renderHidden();
    state.current = null;
    announce(tx("Hidden: {1}. It won't be picked on this device.", { 1: recipe.title }));
    pickButton.focus();
    pick();
  });

  // ---------------------------------------------------------------------
  // The recipe, read-only. Opens over the page; phone Back, Escape and the
  // close button all close it. Editing stays in the main app (a small link
  // at the end).
  // ---------------------------------------------------------------------
  const readerOverlay = $("#reader-overlay");
  const reader = $("#reader");
  const readerBody = $("#reader-body");
  // Share (owner, 2026-11-28): the main app's share options, from
  // share.js and this port's exports, but Email PDF (it sends from your
  // email account, behind the settings password). Print gives the recipe
  // only, on white (picker.css, @media print), like the main app's
  // printout: photo, facts, ratings, ingredients, steps, and the "View
  // original" address written out; notes and links to the app left off. Not
  // offered in a Home Screen web app on iOS, where printing does nothing.
  const SHARE = window.OTP_SHARE;
  const shareWrap = $("#reader-share-wrap");
  const shareToggle = $("#reader-share");
  const shareMenu = $("#reader-share-menu");
  let readerRecipe = null;

  function setShareMenu(open) {
    shareMenu.hidden = !open;
    shareToggle.setAttribute("aria-expanded", String(open));
    if (open) { const first = shareMenu.querySelector("button"); if (first) first.focus(); }
  }
  shareToggle.addEventListener("click", () => setShareMenu(shareMenu.hidden));
  document.addEventListener("click", (e) => { if (!shareMenu.hidden && !shareWrap.contains(e.target)) setShareMenu(false); });

  // Downloads through a blob, so an installed app stays on its page (share.js).
  async function download(kind, filename, includeNotes) {
    const url = `/api/picker/recipes/${readerRecipe.id}/export.${kind}${includeNotes ? "?include_notes=true" : ""}`;
    try {
      const res = await fetch(url, { headers: { "X-App-Lang": LANG } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      SHARE.saveBlob(await res.blob(), filename);
      announce(tx("Download started."));
    } catch {
      announce(tx("Could not prepare the download; opening it instead."));
      window.open(`${url}${url.includes("?") ? "&" : "?"}lang=${LANG}`, "_blank", "noopener");
    }
  }

  function shareButtons(recipe) {
    // Focus goes back to Share, not left on a hidden item where Tab could
    // leave the reader (GPT review of 0244); the image sheet returns there.
    const item = (label, run) => el("button", { type: "button", text: tx(label),
      onclick: () => { setShareMenu(false); shareToggle.focus(); run(); } });
    return [
      SHARE.iosHomeScreen ? null : item("Print", () => window.print()),
      item("Download PDF", () => {
        const includeNotes = recipe.notes ? confirm(tx("Include your notes in the PDF?")) : false;
        download("pdf", SHARE.safeFilename(recipe.title, "pdf"), includeNotes);
      }),
      item("Download HTML", () => download("html", SHARE.safeFilename(recipe.title, "html"), false)),
      item("Download JSON (schema.org)", () => download("json", SHARE.safeFilename(recipe.title, "json"), false)),
      item("Image (JPG)", () => openImageSheet(recipe)),
      item("Copy as text", async () => {
        try { await SHARE.copyText(SHARE.recipeText(recipe)); announce(tx("Recipe copied as text.")); }
        catch { announce(tx("Could not copy to clipboard.")); }
      }),
    ];
  }

  // The image sheet, over the recipe. Escape and the close button close it,
  // back to the Share button.
  const imageOverlay = $("#image-sheet-overlay");
  let stopImage = null;
  function openImageSheet(recipe) {
    imageOverlay.hidden = false;
    $("#image-sheet-close").focus();
    stopImage = SHARE.startImageSheet(recipe, {
      preview: $("#image-sheet-preview"), status: $("#image-sheet-status"),
      shareBtn: $("#image-sheet-share"), saveBtn: $("#image-sheet-download"),
      notesRow: $(".image-sheet-notes"), notesBox: $("#image-sheet-notes"),
      isOpen: () => !imageOverlay.hidden,
    }, (r) => SHARE.safeFilename(r.title, "jpg"));
  }
  function closeImageSheet({ refocus = true } = {}) {
    if (imageOverlay.hidden) return;
    imageOverlay.hidden = true;
    if (stopImage) stopImage();
    stopImage = null;
    $("#image-sheet-preview").replaceChildren();
    if (refocus) shareToggle.focus();
  }
  $("#image-sheet-close").addEventListener("click", () => closeImageSheet());
  imageOverlay.addEventListener("click", (e) => { if (e.target === imageOverlay) closeImageSheet(); });

  function showShare(recipe) {
    readerRecipe = recipe;
    shareMenu.replaceChildren(...shareButtons(recipe).filter(Boolean));
    setShareMenu(false);
    shareWrap.hidden = false;
  }
  function hideShare() {
    readerRecipe = null;
    setShareMenu(false);
    closeImageSheet({ refocus: false });
    shareWrap.hidden = true;
  }
  const RECIPE_HASH = /^#recipe-(\d+)$/;
  const POST_HASH = /^#post-(\d+)$/;       // a feed post (Feeds mode)
  let readerTicket = 0;
  let readerOpener = null;
  let readerPushed = false;   // opened with a history entry of its own (Back closes it)

  function ddhhmmLabel(v) {
    const [d, h, m] = String(v || "").split(":").map((p) => parseInt(p, 10) || 0);
    const parts = [];
    if (d) parts.push(`${d} ${tx("d")}`);
    if (h) parts.push(`${h} h`);
    if (m) parts.push(`${m} min`);
    return parts.join(" ") || "0 min";
  }

  // "Sauce tartare:" names a part of the recipe; scaling, Weights and
  // Volumes: the main app's own code (amounts.js).
  const { isPartName, ingredientControls } = window.OTP_AMOUNTS;

  function sourceLink(recipe) {
    let url;
    try { url = new URL(recipe.source_url); } catch { return null; }
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    return el("a", { class: "reader-link reader-source", href: url.href, target: "_blank", rel: "noopener noreferrer" },
      [el("span", { text: tx("View original") }), el("span", { "aria-hidden": "true", text: " ↗" })]);
  }

  // Ratings as text: nothing here can be changed.
  function ratingsList(recipe) {
    const rows = [];
    if (recipe.tastiness_rating) {
      const n = recipe.tastiness_rating;
      rows.push([tx("Rating"), el("span", { "aria-label": `${n}/5` }, [
        el("span", { class: "stars", "aria-hidden": "true", text: "★".repeat(n) + "☆".repeat(5 - n) }),
      ])]);
    }
    if (recipe.cook_time_rating) rows.push([tx("Pace"), valueLabel(recipe.cook_time_rating)]);
    if (recipe.difficulty_rating) rows.push([tx("Difficulty"), valueLabel(recipe.difficulty_rating)]);
    if (recipe.favorite) rows.push([tx("Favorite"), el("span", {}, [
      el("span", { class: "heart", "aria-hidden": "true", text: "♥ " }), document.createTextNode(tx("Yes")),
    ])]);
    if (!rows.length) return null;
    return el("dl", { class: "reader-ratings" }, rows.map(([label, value]) => el("div", {}, [
      el("dt", { text: label }), el("dd", {}, [typeof value === "string" ? document.createTextNode(value) : value]),
    ])));
  }

  function renderReader(recipe) {
    const facts = [
      recipe.servings ? tx("Servings: {1}", { 1: recipe.servings }) : null,
      recipe.prep_time ? tx("Prep: {1}", { 1: window.OTP_AMOUNTS.readableTime(recipe.prep_time) }) : null,
      recipe.cook_time ? tx("Cook: {1}", { 1: window.OTP_AMOUNTS.readableTime(recipe.cook_time) }) : null,
      recipe.total_time ? tx("Total: {1}", { 1: window.OTP_AMOUNTS.readableTime(recipe.total_time) }) : null,
      recipe.actual_cook_time ? tx("Real-world cook time: {1}", { 1: ddhhmmLabel(recipe.actual_cook_time) }) : null,
    ].filter(Boolean);
    const line = tagLine({ tags: recipe.tags });
    // ½ / 1× / 2× and As written / Weights / Volumes, as in the main app.
    const amounts = ingredientControls({ lines: recipe.ingredients || [], servings: recipe.servings,
                                         language: recipe.language, listClass: "reader-ingredient-list" });
    let n = 0;
    // replaceChildren() writes a null argument out as the text "null" (a
    // recipe without a photo showed it above the title), unlike el(), which
    // skips nulls: hence the filter.
    readerBody.replaceChildren(...[
      recipe.image_path ? el("img", { class: "reader-photo", src: photoUrl(recipe.image_path), alt: "" }) : null,
      !recipe.image_path && imageOf(recipe)
        ? el("img", { class: "reader-photo", src: imageOf(recipe), alt: "", referrerpolicy: "no-referrer" }) : null,
      el("div", { class: "reader-content" }, [
        el("h2", { id: "reader-title", class: "reader-title", text: recipe.title }),
        line ? el("p", { class: "reader-tags", text: line }) : null,
        facts.length ? el("p", { class: "reader-facts" }, facts.map((f) => el("span", { text: f }))) : null,
        ratingsList(recipe),
        recipe.notes ? el("section", { class: "reader-notes" }, [
          el("h3", { text: tx("Notes") }), el("p", { text: recipe.notes }),
        ]) : null,
        el("div", { class: "reader-columns" }, [
          el("section", { class: "reader-ingredients" }, [
            el("div", { class: "ingredients-head" }, [el("h3", { text: tx("Ingredients") }), amounts.scale, amounts.units]),
            amounts.note,
            amounts.list,
          ]),
          el("section", { class: "reader-steps" }, [
            el("h3", { text: tx("Instructions") }),
            // Part names aren't numbered; the steps after them carry on.
            el("ol", {}, (recipe.steps || []).map((t) => isPartName(t)
              ? el("li", { class: "list-part", text: t })
              : el("li", { value: String(++n), text: t }))),
          ]),
        ]),
        el("div", { class: "reader-footer" }, [
          sourceLink(recipe),
          // A post is added from the Feeds page (this port can't write).
          recipe.kind === "feed"
            ? el("a", { class: "reader-link reader-edit", href: `${state.mainUrl}/#feeds-item-${recipe.id}` },
              [el("span", { text: tx("Add it from the Feeds page") })])
            : el("a", { class: "reader-link reader-edit", href: `${state.mainUrl}/#recipe-${recipe.id}` },
              [el("span", { text: tx("Edit in Open the Pantry") })]),
        ]),
      ]),
    ].filter(Boolean));
    if (recipe.kind !== "feed") showShare(recipe);   // a recipe of the library's, once it's here
  }

  function readerFocusables() {
    const box = imageOverlay.hidden ? reader : imageOverlay;
    return [...box.querySelectorAll("button, a[href], input")].filter((n) => n.offsetParent !== null);
  }

  function onReaderKey(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      if (!imageOverlay.hidden) closeImageSheet();
      else if (!shareMenu.hidden) { setShareMenu(false); shareToggle.focus(); }
      else closeReader();
      return;
    }
    if (e.key !== "Tab") return;
    const f = readerFocusables();
    if (!f.length) return;
    const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }

  async function openReader(id, { fromHash = false, kind = null } = {}) {
    const ticket = ++readerTicket;
    const post = kind === "feed";
    const hash = post ? `#post-${id}` : `#recipe-${id}`;
    if (readerOverlay.hidden) {
      readerOpener = document.activeElement;
      readerOverlay.hidden = false;
      document.documentElement.classList.add("reader-open");
      document.addEventListener("keydown", onReaderKey);
      if (!fromHash) {
        history.pushState({ pickerReader: id }, "", hash);
        readerPushed = true;
      }
    }
    hideShare();
    readerBody.replaceChildren(el("p", { class: "reader-loading", role: "status", text: tx("Loading...") }));
    $("#reader-close").focus();
    let recipe = null, failure = null;
    try {
      recipe = await api(post ? `/api/picker/feed-items/${id}` : `/api/picker/recipes/${id}`);
    } catch (err) { failure = err; }
    if (ticket !== readerTicket || readerOverlay.hidden) return;   // superseded or closed
    if (!recipe) {
      readerBody.replaceChildren(el("p", { class: "reader-loading", role: "alert",
        text: failure && failure.status === 404 ? tx("Could not load recipe.") : errorText(failure) }));
      if (post) readerBody.appendChild(postFallback(id));
      return;
    }
    renderReader(recipe);
    reader.scrollTop = 0;
  }

  // A post whose recipe can't be read here: its page, and the Feeds page.
  function postFallback(id) {
    const shown = state.current && state.current.kind === "feed" && state.current.id === id ? state.current : null;
    return el("div", { class: "reader-footer reader-footer--post" }, [
      shown ? sourceLink({ source_url: shown.link }) : null,
      el("a", { class: "reader-link reader-edit", href: `${state.mainUrl}/#feeds` },
        [el("span", { text: tx("Open the Feeds page") })]),
    ]);
  }

  // Closes the sheet. With its own history entry, going back closes it
  // (popstate below), so Back and the close button do the same thing.
  function closeReader() {
    if (readerOverlay.hidden) return;
    if (readerPushed && history.state && history.state.pickerReader) { history.back(); return; }
    hideReader();
    if (RECIPE_HASH.test(location.hash) || POST_HASH.test(location.hash)) {
      history.replaceState(null, "", location.pathname + location.search);
    }
  }

  function hideReader() {
    readerTicket += 1;
    readerPushed = false;
    readerOverlay.hidden = true;
    hideShare();
    document.documentElement.classList.remove("reader-open");
    document.removeEventListener("keydown", onReaderKey);
    readerBody.replaceChildren();
    const back = readerOpener;
    readerOpener = null;
    if (back && document.contains(back)) back.focus();
    else pickButton.focus();
  }

  window.addEventListener("popstate", () => {
    const m = RECIPE_HASH.exec(location.hash);
    const p = POST_HASH.exec(location.hash);
    if (m) openReader(Number(m[1]), { fromHash: true });
    else if (p) openReader(Number(p[1]), { fromHash: true, kind: "feed" });
    else if (!readerOverlay.hidden) hideReader();
  });
  $("#reader-close").addEventListener("click", closeReader);
  readerOverlay.addEventListener("click", (e) => { if (e.target === readerOverlay) closeReader(); });

  // ---------------------------------------------------------------------
  // Start
  // ---------------------------------------------------------------------
  function setMainLinks() {
    $("#pantry-link").href = `${state.mainUrl}/`;
    $("#empty-library-link").href = `${state.mainUrl}/`;
  }

  // The Library / Feeds switch: shown while some feed post can be picked.
  function renderSourceSwitch() {
    const box = $("#source-switch");
    box.hidden = !state.feedCount;
    box.querySelectorAll("[data-source]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.source === state.source));
    });
  }

  $("#source-switch").querySelectorAll("[data-source]").forEach((b) => {
    b.addEventListener("click", () => {
      if (b.dataset.source === state.source || !SOURCES.includes(b.dataset.source)) return;
      state.source = b.dataset.source;
      saveChoices();
      // Another pool, another round. A pick still running is dropped and,
      // as after Clear, doesn't put its screen back (GPT review of 0296):
      // the waiting card stays.
      state.shown = [];
      state.current = null;
      state.generation += 1;
      state.cleared = true;
      showArea({});
      showIdle();
      start();
    });
  });

  // Only the latest start() writes: switching twice quickly leaves the
  // first one's options unused (GPT review of 0296).
  let startTicket = 0;

  async function start() {
    const ticket = ++startTicket;
    const stale = () => ticket !== startTicket;
    $("#load-error").hidden = true;
    $("#choices-loading").hidden = false;
    const saved = loadChoices();
    if (!start.ran) {
      state.source = SOURCES.includes(saved.source) ? saved.source : "library";
      start.ran = true;
    }
    let options;
    try {
      options = await api(`/api/picker/options?month=${MONTH}${state.source === "feeds" ? "&source=feeds" : ""}`);
      if (stale()) return;
      if (state.source === "feeds" && !options.total) {
        // The posts have been dismissed or added since: back to the library.
        state.source = "library";
        options = await api(`/api/picker/options?month=${MONTH}`);
        if (stale()) return;
      }
    } catch (err) {
      if (stale()) return;
      $("#choices-loading").hidden = true;
      $("#load-error-text").textContent = errorText(err);
      $("#load-error").hidden = false;
      return;
    }
    $("#choices-loading").hidden = true;
    state.options = options;
    state.feedCount = options.feeds || 0;
    state.mainUrl = webAddress(options.main_url, state.mainUrl);
    setMainLinks();
    renderSourceSwitch();
    if (!options.total && state.feedCount) {
      // No recipes yet, but posts: pick from those.
      state.source = "feeds";
      return start();
    }
    if (!options.total) {
      $("#choices-panel").hidden = true;
      $("#action").hidden = true;
      $("#empty-library").hidden = false;
      return;
    }
    // Remembered choices, minus any that no longer exist. In Feeds mode
    // only In season is checked: the tag chips wait for the library.
    for (const g of GROUPS) {
      if (state.source === "feeds" && g.key !== "season") continue;
      const valid = new Set(groupItems(g.key).map((i) => i.value));
      state.chosen[g.key] = new Set((Array.isArray(saved[g.key]) ? saved[g.key] : []).filter((v) => valid.has(v)));
      const left = saved.left && Array.isArray(saved.left[g.key]) ? saved.left[g.key] : [];
      state.left[g.key] = CAN_LEAVE_OUT.has(g.key) ? new Set(left.filter((v) => valid.has(v) && !state.chosen[g.key].has(v)))
        : new Set();
    }
    renderHidden();
    renderChoices();
    if (!state.current) showIdle();
    setButtonLabel();
    $("#empty-library").hidden = true;
    $("#choices-panel").hidden = false;
    $("#action").hidden = false;
  }

  $("#load-retry").addEventListener("click", start);
  setMainLinks();
  start();
  // Opened at /#recipe-<id> (a shared or reloaded link): that recipe; at
  // /#post-<id>, that feed post.
  const linked = RECIPE_HASH.exec(location.hash);
  const linkedPost = POST_HASH.exec(location.hash);
  if (linked) openReader(Number(linked[1]), { fromHash: true });
  else if (linkedPost) openReader(Number(linkedPost[1]), { fromHash: true, kind: "feed" });
})();
