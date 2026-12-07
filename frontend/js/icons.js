// Line icons for the main app (owner, 2026-11-28: no emoji until the
// mockups come). Emoji were drawn by each platform in its own style and
// colours beside the app's line icons (review-0248 N4). These follow the
// heart, share and note icons: 24-unit box, round 1.8 strokes in the text
// colour. Built as SVG elements, no markup strings.

const PATHS = {
  // Rating, cook time and difficulty buttons.
  star: ["M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"],
  clock: ["M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18z", "M12 7.5V12l3 2"],
  gauge: ["M4 7h9", "M17 7h3", "M4 17h3", "M11 17h9",
          "M15 5a2 2 0 1 0 0 4a2 2 0 1 0 0-4z", "M9 15a2 2 0 1 0 0 4a2 2 0 1 0 0-4z"],
  note: ["M6 3h9l4 4v14H6z", "M14 3v5h5", "M9 12h7", "M9 15.5h7", "M9 19h4"],
  // The Add dialog's sources.
  link: ["M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1", "M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"],
  document: ["M6 3h8l4 4v14H6z", "M14 3v4h4", "M9 12h6", "M9 16h6"],
  camera: ["M4 8h3l2-3h6l2 3h3v11H4z", "M12 10a3.5 3.5 0 1 0 0 7a3.5 3.5 0 1 0 0-7z"],
  pen: ["M4 20l4-1 11-11-3-3L5 16z", "M14 6l3 3"],
  inbox: ["M4 13l2.5-8h11l2.5 8v6H4z", "M4 13h5l1 2h4l1-2h5"],
  // Browse feeds (0256): a dot and two arcs.
  // The Feeds page's search box (0274): clear.
  clear: ["M6 6l12 12", "M18 6L6 18"],
  feed: ["M6 16.5a1.5 1.5 0 1 0 0 3a1.5 1.5 0 1 0 0-3z", "M4.5 11a8.5 8.5 0 0 1 8.5 8.5", "M4.5 4.5a15 15 0 0 1 15 15"],
  // A feed post whose recipe couldn't be read (0303): a triangle (filled
  // yellow by the stylesheet) and an exclamation point.
  warning: ["M12 3L2 20.5h20z", "M12 9.5v5", "M12 17.6v.1"],
};

const NS = "http://www.w3.org/2000/svg";

function icon(name) {
  const svg = document.createElementNS(NS, "svg");
  for (const [k, v] of Object.entries({
    class: `line-icon icon-${name}`, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round",
    "aria-hidden": "true", focusable: "false",
  })) svg.setAttribute(k, v);
  for (const d of PATHS[name]) {
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", d);
    svg.appendChild(path);
  }
  return svg;
}

// The icon, then the text: what an emoji and its label were.
function withIcon(name, text) {
  return [icon(name), document.createTextNode(text ? ` ${text}` : "")];
}

export { icon, withIcon };
