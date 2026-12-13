/* palette.js: command palette (Cmd/Ctrl+K) in a native <dialog>.

   Exports: scoreMatch, rank, dedupeItems, BUILTIN_PAGES, collectItems, initPalette, openPalette, togglePalette.
   Hooks:
     dialog#palette            the overlay. JS sets role="combobox" (input) / role="listbox" (list) and aria-activedescendant for screen readers.
       input[data-palette-input]   query box
       ul[data-palette-list]       results; rows are li[role=option].palette__item > span.palette__label + span.palette__hint (+ .palette__group)
     [data-palette="Label"]    ANY element (link or button). Choosing it calls element.click(), so data-enhance / data-confirm behaviour still applies.
     [data-palette-hint]       optional hint text on such an element (shown right-aligned, searched at low priority)
     [data-palette-group]      optional group name on such an element (default "Actions")
   Built-ins come from main.js (theme, shortcuts, sound) plus BUILTIN_PAGES ("Go to ..."); elements with the same href are not duplicated.
   Keys inside: ArrowUp/ArrowDown (wraps), Enter runs, Escape closes (native), click or tap runs. Focus returns to where it was.
   Hook additions: [data-palette-hint], [data-palette-group]; row classes above. */

import { $, closeDialog, lightDismiss, openDialog } from "./dom.js";
import { stepIndex } from "./keys.js";

export const BUILTIN_PAGES = [
  { label: "Go to Dashboard", href: "/" },
  { label: "Go to Jobs", href: "/jobs" },
  { label: "Go to Needs you", href: "/needs-you" },
  { label: "Go to Applications", href: "/applications" },
  { label: "Go to Companies", href: "/companies" },
  { label: "Go to Search", href: "/search" },
  { label: "Go to Profile and answers", href: "/profile" },
  { label: "Go to Settings", href: "/settings" },
];

const norm = (s) => String(s ?? "").toLowerCase().replace(/\s+/g, " ").trim();

/** In-order subsequence match; returns a small score (higher = tighter) or -1. */
function subsequence(q, text) {
  let pos = -1;
  let gaps = 0;
  for (const ch of q.replace(/ /g, "")) {
    const next = text.indexOf(ch, pos + 1);
    if (next < 0) return -1;
    if (pos >= 0) gaps += next - pos - 1;
    pos = next;
  }
  return Math.max(1, 100 - gaps);
}

/** Score one entry for a query. -1 = no match. Empty query matches everything with 1. Pure. */
export function scoreMatch(query, label, hint = "") {
  const q = norm(query);
  if (!q) return 1;
  const l = norm(label);
  if (l === q) return 1000;
  if (l.startsWith(q)) return 800;
  const words = l.split(/[\s/_-]+/);
  const wordIdx = words.findIndex((w) => w.startsWith(q));
  if (wordIdx >= 0) return 650 - wordIdx;
  const at = l.indexOf(q);
  if (at >= 0) return 500 - Math.min(at, 100);
  const tokens = q.split(" ");
  if (tokens.length > 1 && tokens.every((t) => l.includes(t))) return 300;
  const fuzzy = subsequence(q, l);
  if (fuzzy > 0) return 100 + fuzzy / 10;
  if (norm(hint).includes(q)) return 50;
  return -1;
}

/** Filter and order entries ({label, hint}) for a query; stable for ties. Pure. */
export function rank(items, query, limit = 12) {
  const scored = [];
  items.forEach((item, index) => {
    const score = scoreMatch(query, item.label, item.hint);
    if (score >= 0) scored.push({ item, score, index });
  });
  scored.sort((a, b) => b.score - a.score || a.index - b.index);
  return scored.slice(0, limit).map((s) => s.item);
}

/** Keep the first entry per href (or per label when there is no href). Pure. */
export function dedupeItems(items) {
  const seen = new Set();
  return items.filter((item) => {
    const key = item.href ? `h:${item.href}` : `l:${norm(item.label)}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function collectItems(doc = globalThis.document) {
  const items = [];
  for (const node of doc.querySelectorAll("[data-palette]")) {
    const label = (node.dataset.palette || node.textContent || "").trim();
    if (!label) continue;
    const href = node.matches("a[href]") ? node.getAttribute("href") : "";
    items.push({ label, hint: node.dataset.paletteHint || "", group: node.dataset.paletteGroup || "Actions", href, run: () => node.click() });
  }
  return items;
}

let builtins = [];
let shown = [];
let active = 0;
let query = "";

function dialog() { return $("#palette"); }

function paint() {
  const dlg = dialog();
  const list = $("[data-palette-list]", dlg);
  const input = $("[data-palette-input]", dlg);
  list.replaceChildren();
  if (!shown.length) {
    const none = document.createElement("li");
    none.className = "palette__empty";
    none.textContent = "Nothing matches. Try a page name or an action.";
    list.append(none);
    input.removeAttribute("aria-activedescendant");
    return;
  }
  shown.forEach((item, i) => {
    const li = document.createElement("li");
    li.id = `palette-opt-${i}`;
    li.className = "palette__item";
    li.setAttribute("role", "option");
    li.setAttribute("aria-selected", String(i === active));
    const label = document.createElement("span");
    label.className = "palette__label";
    label.textContent = item.label;
    li.append(label);
    if (item.hint) {
      const hint = document.createElement("span");
      hint.className = "palette__hint";
      hint.textContent = item.hint;
      li.append(hint);
    }
    li.addEventListener("click", () => run(i));
    li.addEventListener("pointermove", () => { if (active !== i) select(i); });
    list.append(li);
  });
  input.setAttribute("aria-activedescendant", `palette-opt-${active}`);
}

function select(i) {
  active = i;
  const dlg = dialog();
  const rows = dlg.querySelectorAll("[data-palette-list] [role=option]");
  rows.forEach((row, n) => row.setAttribute("aria-selected", String(n === i)));
  $("[data-palette-input]", dlg).setAttribute("aria-activedescendant", `palette-opt-${i}`);
  rows[i]?.scrollIntoView({ block: "nearest" });
}

function refresh(all) {
  shown = rank(all, query, query ? 12 : 30);
  active = 0;
  paint();
}

function run(i) {
  const item = shown[i];
  if (!item) return;
  closeDialog(dialog());
  setTimeout(() => {   // after the dialog closed and focus went back, so what we run starts from a clean state
    if (typeof item.run === "function") item.run();
    else if (item.href) globalThis.location.assign(item.href);
  }, 0);
}

export function openPalette() {
  const dlg = dialog();
  if (!dlg || dlg.open) return;
  const all = dedupeItems([...collectItems(), ...builtins, ...BUILTIN_PAGES]);
  const input = $("[data-palette-input]", dlg);
  query = "";
  input.value = "";
  dlg._all = all;
  openDialog(dlg);
  refresh(all);
  input.focus();
}

export function togglePalette() {
  const dlg = dialog();
  if (!dlg) return;
  if (dlg.open) closeDialog(dlg);
  else if (!document.querySelector("dialog[open]")) openPalette();
}

/** extra: [{label, hint?, run}] built-ins from main.js. */
export function initPalette(extra = []) {
  builtins = extra;
  const dlg = dialog();
  if (!dlg || dlg.dataset.paletteBound) return;
  dlg.dataset.paletteBound = "1";
  lightDismiss(dlg);
  const input = $("[data-palette-input]", dlg);
  const list = $("[data-palette-list]", dlg);
  if (!input || !list) return;
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-expanded", "true");
  input.setAttribute("aria-autocomplete", "list");
  if (list.id) input.setAttribute("aria-controls", list.id);
  list.setAttribute("role", "listbox");
  input.addEventListener("input", () => { query = input.value; refresh(dlg._all ?? []); });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!shown.length) return;
      select(stepIndex(active, event.key === "ArrowDown" ? 1 : -1, shown.length, true));
    } else if (event.key === "Enter") {
      event.preventDefault();
      run(active);
    }
  });
}
