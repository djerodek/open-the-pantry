// Sharing a recipe, shared by the main app (app.js) and What to eat?
// (picker.js): the recipe image (Share -> Image (JPG), 0113/0114), Copy as
// text, saving a file, and whether printing can work. No build step: a
// plain script after i18n.js and amounts.js, read through
// window.OTP_SHARE.
(() => {
  "use strict";

  const { tx } = window.OTP_I18N;
  const { isPartName, readableTime } = window.OTP_AMOUNTS;

  // A web app opened from an iPhone's or iPad's Home Screen. window.print()
  // does nothing there (iOS), so neither app offers Print in it (owner,
  // 2026-11-28). navigator.standalone is iOS's own flag. An iPad asking for
  // desktop sites (iPadOS 13+) passes for a Mac, so it is also recognised
  // as a standalone window on a Mac-like platform with a touch screen; a
  // Mac's own installed web app (no touch) and Android's still print
  // (DeepSeek review of 0244).
  const iosHomeScreen = navigator.standalone === true
    || (window.matchMedia("(display-mode: standalone)").matches
        && /^Mac/.test(navigator.platform || "") && navigator.maxTouchPoints > 1);

  // The main app gives ingredients as objects and steps as {text}; the
  // picker gives both as the lines shown.
  const ingredientLine = (i) => (typeof i === "string" ? i
    : (i.raw_line || [i.quantity, i.unit, i.name].filter(Boolean).join(" "))).trim();
  const stepLine = (s) => (typeof s === "string" ? s : s.text);

  // Saves a file without navigating the window.
  //
  // In an installed web app on iOS, a plain link to a download (even with
  // the download attribute) navigates the standalone window to the file's
  // preview, which has no back button, and the only way out was to
  // force-quit the app. A blob URL keeps the page where it is. The cost is
  // memory: the file is held in full before it is saved.
  function saveBlob(blob, filename) {
    const objectUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
    // Revoke late: Safari can still be reading the blob as the click is
    // handled, and revoking immediately produces an empty file.
    setTimeout(() => URL.revokeObjectURL(objectUrl), 60000);
  }

  function safeFilename(title, ext) {
    const base = String(title || "recipe").replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "");
    return `${base || "recipe"}.${ext}`;
  }

  function recipeText(recipe) {
    return `${recipe.title}\n\n${tx("Ingredients:")}\n` +
      (recipe.ingredients || []).map((i) => `- ${ingredientLine(i)}`).join("\n") +
      `\n\n${tx("Instructions:")}\n` + (recipe.steps || []).map((s, idx) => `${idx + 1}. ${stepLine(s)}`).join("\n");
  }

  // The clipboard API is only offered to secure pages (HTTPS or
  // localhost); What to eat? is plain http, so the older copy command is
  // the fallback there, and where the API refuses. Rejects if neither
  // copies.
  //
  // content can be a promise of the text (a recipe still loading, GPT
  // review of 0246). Safari lets a page write to the clipboard only during
  // the tap, and a load in between would lose that: on a secure page the
  // write is started in the tap with the text to come (a ClipboardItem
  // takes a promise). Must be called in the tap itself, before any await.
  async function copyText(content) {
    const api = window.isSecureContext ? navigator.clipboard : null;
    if (api && typeof content !== "string" && api.write && window.ClipboardItem) {
      const blob = Promise.resolve(content).then((t) => new Blob([t], { type: "text/plain" }));
      await api.write([new window.ClipboardItem({ "text/plain": blob })]);
      return;
    }
    // A string is written without an await first, so the write stays in
    // the tap itself (DeepSeek review of 0247).
    const text = typeof content === "string" ? content : await content;
    if (api && api.writeText) {
      try { await api.writeText(text); return; } catch { /* the older copy command, below */ }
    }
    const back = document.activeElement;   // selecting the text moves focus; put it back after
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "0";
    area.style.left = "0";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    area.setSelectionRange(0, text.length);   // iOS selects only this way
    let copied = false;
    try { copied = document.execCommand("copy"); } finally {
      area.remove();
      if (back && back.focus) back.focus({ preventScroll: true });
    }
    if (!copied) throw new Error("copy refused");
  }

  // -------------------------------------------------------------------
  // The recipe image (0113). Drawn on a canvas in the browser from the
  // recipe as saved (1x): photo, title, servings and times, ingredients,
  // instructions, your notes if you tick them in (0114; off by default),
  // and where it came from. No server work and nothing to install. JPEG: a
  // fraction of a PNG's size once there's a photo, and fine for text at
  // quality 0.9.
  // -------------------------------------------------------------------
  const IMAGE_WIDTH = 1080;
  const IMAGE_MAX_PIXELS = 16_000_000;     // under iOS Safari's canvas limit

  function loadImage(src) {
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => resolve(null);
      img.src = src;
    });
  }

  // Lines of text no wider than maxWidth; a word too long for a line is cut.
  function wrapText(ctx, text, maxWidth) {
    const lines = [];
    for (const para of String(text || "").split(/\n/)) {
      let line = "";
      for (let word of para.split(/\s+/).filter(Boolean)) {
        while (ctx.measureText(word).width > maxWidth) {
          let cut = word.length - 1;
          while (cut > 1 && ctx.measureText(word.slice(0, cut)).width > maxWidth) cut -= 1;
          if (line) { lines.push(line); line = ""; }
          lines.push(word.slice(0, cut));
          word = word.slice(cut);
        }
        const next = line ? `${line} ${word}` : word;
        if (line && ctx.measureText(next).width > maxWidth) { lines.push(line); line = word; } else line = next;
      }
      lines.push(line);
    }
    return lines;
  }

  async function recipeImageBlob(recipe, { includeNotes = false } = {}) {
    const css = getComputedStyle(document.documentElement);
    const display = css.getPropertyValue("--font-display").trim() || "serif";
    const body = css.getPropertyValue("--font-body").trim() || "sans-serif";
    const C = { bg: "#FFFFFF", ink: "#22201B", muted: "#6B675C", accent: "#8F6218", rule: "#E4DFD3" };
    const W = IMAGE_WIDTH, PAD = 72, TEXT_W = W - 2 * PAD;
    const photo = recipe.image_path ? await loadImage(`/uploads/${recipe.image_path}`) : null;
    if (document.fonts && document.fonts.ready) await document.fonts.ready;

    // Pass 1 lays out every line on a scratch canvas (for measuring); pass
    // 2 draws them once the height is known.
    const ops = [];
    const measure = document.createElement("canvas").getContext("2d");
    let y = 0;
    const photoH = photo ? Math.round(W * 0.62) : 0;
    if (photo) ops.push({ photo: true, y: 0, h: photoH });
    y = photoH + PAD;
    const block = (text, font, color, size, opts = {}) => {
      measure.font = font;
      const indent = opts.indent || 0;
      wrapText(measure, text, TEXT_W - indent).forEach((line, i) => {
        y += size * (opts.lead || 1.32);
        ops.push({ text: line, font, color, x: PAD + indent, y });
        if (i === 0 && opts.marker) ops.push({ text: opts.marker, font, color: opts.markerColor || color, x: PAD, y });
      });
      y += opts.after || 0;
    };
    block(recipe.title, `bold 64px ${display}`, C.ink, 64, { lead: 1.18, after: 18 });
    const facts = [recipe.servings ? tx("Servings: {1}", { 1: recipe.servings }) : null,
      recipe.prep_time ? `${tx("Prep time")}: ${readableTime(recipe.prep_time)}` : null,
      recipe.cook_time ? `${tx("Cook time")}: ${readableTime(recipe.cook_time)}` : null,
      recipe.total_time ? `${tx("Total time")}: ${readableTime(recipe.total_time)}` : null].filter(Boolean);
    if (facts.length) block(facts.join("  ·  "), `30px ${body}`, C.muted, 30, { after: 10 });

    const heading = (text) => { y += 34; block(text, `bold 42px ${display}`, C.accent, 42, { after: 8 }); };
    const ingredients = recipe.ingredients || [];
    const steps = recipe.steps || [];
    if (ingredients.length) {
      heading(tx("Ingredients"));
      for (const ing of ingredients) {
        const t = ingredientLine(ing);
        if (isPartName(t)) block(t, `bold 32px ${body}`, C.ink, 32, { after: 4 });
        else block(t, `32px ${body}`, C.ink, 32, { indent: 40, marker: "•", markerColor: C.accent, after: 6 });
      }
    }
    if (steps.length) {
      heading(tx("Instructions"));
      let n = 0;
      for (const step of steps) {
        const t = stepLine(step);
        if (isPartName(t)) { block(t, `bold 32px ${body}`, C.ink, 32, { after: 4 }); continue; }
        n += 1;
        block(t, `32px ${body}`, C.ink, 32, { indent: 58, marker: `${n}.`, markerColor: C.accent, after: 14 });
      }
    }
    const notes = includeNotes ? (recipe.notes || "").trim() : "";
    if (notes) {
      heading(tx("Notes"));
      block(notes, `italic 30px ${body}`, C.ink, 30, { after: 6 });
    }
    let source = null;
    try { source = recipe.source_url ? new URL(recipe.source_url).host.replace(/^www\./, "") : null; } catch { source = null; }
    y += 40;
    ops.push({ rule: true, y });
    y += 8;
    block(source ? `Open the Pantry · ${source}` : "Open the Pantry", `26px ${body}`, C.muted, 26);
    const H = Math.ceil(y + PAD * 0.75);

    // A very long recipe is drawn smaller rather than not at all.
    const scale = Math.min(1, Math.sqrt(IMAGE_MAX_PIXELS / (W * H)));
    const canvas = document.createElement("canvas");
    canvas.width = Math.floor(W * scale);
    canvas.height = Math.floor(H * scale);
    const ctx = canvas.getContext("2d");
    ctx.scale(scale, scale);
    ctx.fillStyle = C.bg;
    ctx.fillRect(0, 0, W, H);
    ctx.textBaseline = "alphabetic";
    for (const op of ops) {
      if (op.photo) {
        // Cover: fill the band, cropping the photo's longer side.
        const r = Math.max(W / photo.naturalWidth, op.h / photo.naturalHeight);
        const sw = W / r, sh = op.h / r;
        ctx.drawImage(photo, (photo.naturalWidth - sw) / 2, (photo.naturalHeight - sh) / 2, sw, sh, 0, 0, W, op.h);
      } else if (op.rule) {
        ctx.fillStyle = C.rule;
        ctx.fillRect(PAD, op.y, TEXT_W, 2);
      } else {
        ctx.font = op.font;
        ctx.fillStyle = op.color;
        ctx.fillText(op.text, op.x, op.y);
      }
    }
    return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.9));
  }

  function hint(text) {
    const p = document.createElement("p");
    p.className = "field-hint";
    p.textContent = text;
    return p;
  }

  // The image sheet's contents, once its dialog is open: the preview,
  // Download, Share… where the browser can share files (on a phone, over
  // HTTPS), and "Include my notes" when the recipe has notes. parts holds
  // the sheet's elements and isOpen(); filename(recipe) names the file.
  // Returns stop(), for the dialog's close: a drawing still under way is
  // dropped and the preview's blob released.
  function startImageSheet(recipe, parts, filename) {
    const { preview, status, shareBtn, saveBtn, notesRow, notesBox, isOpen } = parts;
    notesRow.hidden = true;
    notesBox.checked = false;
    notesBox.onchange = null;
    status.textContent = "";
    let url = null;
    let ticket = 0;

    function failed() {
      preview.replaceChildren();
      notesBox.disabled = false;
      status.textContent = tx("Couldn't make the image.");
    }

    // Drawn again when "Include my notes" changes; only the latest drawing
    // is shown.
    async function draw() {
      const mine = ++ticket;
      preview.replaceChildren(hint(tx("Preparing…")));
      shareBtn.hidden = true;
      saveBtn.disabled = true;
      notesBox.disabled = true;
      const blob = await recipeImageBlob(recipe, { includeNotes: notesBox.checked });
      notesBox.disabled = false;
      if (mine !== ticket || !isOpen()) return;
      if (!blob) throw new Error("no image");
      const name = filename(recipe);
      const file = new File([blob], name, { type: "image/jpeg" });
      if (url) URL.revokeObjectURL(url);
      url = URL.createObjectURL(blob);
      const img = document.createElement("img");
      img.src = url;
      img.alt = tx("Image of {1}", { 1: recipe.title });
      preview.replaceChildren(img);
      saveBtn.disabled = false;
      saveBtn.onclick = () => {
        const a = document.createElement("a");
        a.href = url;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        a.remove();
        status.textContent = tx("Download started.");
      };
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        shareBtn.hidden = false;
        shareBtn.onclick = async () => {
          try { await navigator.share({ files: [file], title: recipe.title }); }
          catch (err) { if (!err || err.name !== "AbortError") status.textContent = tx("Couldn't open the share sheet; use Download."); }
        };
      }
    }

    if ((recipe.notes || "").trim()) {
      notesRow.hidden = false;
      notesBox.onchange = () => { status.textContent = ""; draw().catch(failed); };
    }
    draw().catch(failed);
    return () => { ticket += 1; if (url) URL.revokeObjectURL(url); url = null; };
  }

  window.OTP_SHARE = { iosHomeScreen, saveBlob, safeFilename, recipeText, copyText, recipeImageBlob, startImageSheet };
})();
