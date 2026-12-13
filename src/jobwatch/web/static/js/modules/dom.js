/* dom.js: tiny DOM and network helpers shared by the other modules. No top-level DOM access, so it imports cleanly in node.

   Exports: $, $$, el, meta, csrfToken, debounce, prefersReducedMotion, api, openDialog, closeDialog, lightDismiss, isSafeLocalPath.
   Hooks read here: <meta name="csrf" content>, <meta name="last-alert" content> (via meta()).
   Hook additions: none.
   Rules: dynamic text only ever goes in through textContent / createTextNode, never innerHTML. */

export const $ = (selector, root) => (root ?? globalThis.document).querySelector(selector);
export const $$ = (selector, root) => Array.from((root ?? globalThis.document).querySelectorAll(selector));

/** Build an element. attrs: class, text, dataset {k: v}, any other key becomes an attribute (null/false skipped, true -> ""). */
export function el(tag, attrs = {}, ...children) {
  const node = globalThis.document.createElement(tag);
  for (const [key, value] of Object.entries(attrs ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(typeof child === "string" ? globalThis.document.createTextNode(child) : child);
  }
  return node;
}

export function meta(name) {
  return globalThis.document?.querySelector(`meta[name="${name}"]`)?.content ?? "";
}

export const csrfToken = () => meta("csrf");

export function debounce(fn, ms, timers = globalThis) {
  let handle = null;
  const wrapped = (...args) => {
    timers.clearTimeout(handle);
    handle = timers.setTimeout(() => { handle = null; fn(...args); }, ms);
  };
  wrapped.cancel = () => { timers.clearTimeout(handle); handle = null; };
  return wrapped;
}

export function prefersReducedMotion() {
  return Boolean(globalThis.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
}

/** Only same-site absolute paths ("/x", never "//host" or "/\\host"). */
export function isSafeLocalPath(path) {
  return typeof path === "string" && path.startsWith("/") && !path.startsWith("//") && !path.startsWith("/\\");
}

/**
 * fetch with a timeout and the CSRF header. Resolves to the Response; rejects on network failure or timeout.
 * Options: method, body, headers, timeoutMs (default 10000), signal (extra abort signal), json (parse and return JSON, throws on !ok).
 */
export async function api(url, { method = "GET", body, headers = {}, timeoutMs = 10000, signal, json = false, keepalive = false,
                                 fetchFn = globalThis.fetch.bind(globalThis) } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const relay = () => controller.abort();
  signal?.addEventListener("abort", relay, { once: true });
  if (signal?.aborted) controller.abort();
  try {
    const res = await fetchFn(url, {
      method, body, keepalive, signal: controller.signal, cache: "no-store", credentials: "same-origin",
      headers: { "X-CSRF-Token": csrfToken(), ...headers },
    });
    if (!json) return res;
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", relay);
  }
}

/** Open a native dialog modally and remember where focus was. Falls back to the open attribute without showModal. */
export function openDialog(dialog) {
  if (!dialog || dialog.open) return;
  dialog._returnFocus = globalThis.document.activeElement;
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

export function closeDialog(dialog) {
  if (!dialog?.open) return;
  if (typeof dialog.close === "function") dialog.close();
  else dialog.removeAttribute("open");
}

/** Close on backdrop click and restore focus when the dialog closes. Safe to call twice. */
export function lightDismiss(dialog) {
  if (!dialog || dialog.dataset.jwBound) return;
  dialog.dataset.jwBound = "1";
  dialog.addEventListener("click", (event) => { if (event.target === dialog) closeDialog(dialog); });
  dialog.addEventListener("close", () => {
    const back = dialog._returnFocus;
    dialog._returnFocus = null;
    if (back?.isConnected && typeof back.focus === "function") back.focus({ preventScroll: true });
  });
}
