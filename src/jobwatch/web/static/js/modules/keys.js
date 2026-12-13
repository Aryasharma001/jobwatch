/* keys.js: global keyboard shortcuts and list navigation.

   Exports: stepIndex, isTypingTarget, keyAction, initKeys.
   Keys (ignored while typing in an input/textarea/select/contenteditable, while a modal dialog is open, and with Ctrl/Meta/Alt held):
     j or ArrowDown   next item        k or ArrowUp   previous item       Enter   open the focused item (only when the item itself has focus)
     s                submit form[data-key-action="save"] inside the focused item
     d                submit form[data-key-action="dismiss"] inside the focused item
     /                focus the first [data-search]       ?   open dialog#shortcuts
     Ctrl/Cmd+K       toggle the command palette (works everywhere, also while typing)
   Hooks:
     [data-keynav]            container (first one on the page is used)
     [data-keynav-item]       items inside it: an <a>, or any element that either contains an a[href] or has data-href="/local/path".
                              Items that are not natively focusable get tabindex="-1"; navigation moves real focus (css :focus-visible styles it).
     form[data-key-action="save|dismiss"]   inside an item
     [data-search]            search input
     dialog#shortcuts         help overlay
   Hook additions: none. */

import { $, $$, isSafeLocalPath, openDialog } from "./dom.js";

/** New index after moving `delta` in a list of `len`. cur < 0 means nothing selected (any move lands on the first item). Pure. */
export function stepIndex(cur, delta, len, wrap = false) {
  if (len <= 0) return -1;
  if (cur < 0 || cur >= len) return 0;
  const next = cur + delta;
  if (wrap) return ((next % len) + len) % len;
  return Math.min(len - 1, Math.max(0, next));
}

const NON_TEXT_INPUTS = new Set(["button", "submit", "reset", "checkbox", "radio", "range", "color", "file", "image"]);

/** True when key presses belong to the user's text entry. Duck-typed so it works on stubs. */
export function isTypingTarget(el) {
  if (!el) return false;
  const tag = String(el.tagName || "").toUpperCase();
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag === "INPUT") return !NON_TEXT_INPUTS.has(String(el.type || "text").toLowerCase());
  return Boolean(el.isContentEditable);
}

const PLAIN = { j: "next", ArrowDown: "next", k: "prev", ArrowUp: "prev", Enter: "open", s: "save", d: "dismiss", "/": "search", "?": "help" };

/** Map a keydown to an action name or null. state: { typing, modalOpen }. Pure. */
export function keyAction(event, { typing = false, modalOpen = false } = {}) {
  const key = event.key;
  if ((event.ctrlKey || event.metaKey) && !event.altKey && typeof key === "string" && key.toLowerCase() === "k") return "palette";
  if (typing || modalOpen || event.ctrlKey || event.metaKey || event.altKey) return null;
  return PLAIN[key] ?? PLAIN[typeof key === "string" ? key.toLowerCase() : key] ?? null;
}

const visible = (node) => !node.hidden && !node.closest("[hidden]");

function listItems() {
  const container = $("[data-keynav]");
  return container ? $$("[data-keynav-item]", container).filter(visible) : [];
}

let lastItem = null;

function currentIndex(items) {
  const active = globalThis.document.activeElement;
  const from = active?.closest?.("[data-keynav-item]");
  const found = from ? items.indexOf(from) : -1;
  if (found >= 0) return found;
  return lastItem ? items.indexOf(lastItem) : -1;
}

function focusItem(item) {
  if (!item.matches("a[href],button,input,select,textarea,[tabindex]")) item.tabIndex = -1;
  item.focus({ preventScroll: true });
  item.scrollIntoView({ block: "nearest" });
  lastItem = item;
}

function openItem(item) {
  const link = item.matches("a[href]") ? item : item.querySelector("a[href]");
  if (link) { link.click(); return; }
  const href = item.dataset.href;
  if (isSafeLocalPath(href)) globalThis.location.assign(href);
}

function submitIn(item, action) {
  const form = item?.querySelector(`form[data-key-action="${action}"]`);
  if (form) form.requestSubmit();
}

export function initKeys({ onPalette = () => {} } = {}) {
  const doc = globalThis.document;
  doc.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.isComposing) return;
    const modalOpen = Boolean(doc.querySelector("dialog[open]"));
    const action = keyAction(event, { typing: isTypingTarget(doc.activeElement), modalOpen });
    if (!action) return;
    if (action === "palette") { event.preventDefault(); onPalette(); return; }
    if (action === "help") { event.preventDefault(); openDialog($("#shortcuts")); return; }
    if (action === "search") {
      const search = $("[data-search]");
      if (search) { event.preventDefault(); search.focus(); search.select?.(); }
      return;
    }
    const items = listItems();
    if (!items.length) return;
    const active = doc.activeElement;
    const inList = active === doc.body || active === doc.documentElement || Boolean(active?.closest?.("[data-keynav]"));
    const idx = currentIndex(items);
    if (action === "next" || action === "prev") {
      if (!inList && event.key.startsWith("Arrow")) return;   // leave arrows alone outside the list (page scroll, widgets)
      event.preventDefault();
      focusItem(items[stepIndex(idx, action === "next" ? 1 : -1, items.length)]);
    } else if (action === "open") {
      if (idx >= 0 && active === items[idx] && !active.matches("a,button")) { event.preventDefault(); openItem(items[idx]); }
    } else if (idx >= 0 && inList) {
      event.preventDefault();
      submitIn(items[idx], action);
    }
  });
}
