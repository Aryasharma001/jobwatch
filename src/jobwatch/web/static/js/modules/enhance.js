/* enhance.js: in-place form submits, confirm dialogs and master-detail preview. Everything degrades to plain navigation or a normal submit.

   Exports: sameOrigin, isPlainLeftClick, flashKind, extractUndo, extractRegions, buildGetUrl, describeFocus, nextItemIndex, initEnhance.
   Hooks:
     form[data-enhance]            submitted with fetch (+ X-CSRF-Token), redirects followed, the response page's main[data-region="main"] swapped into
                                   the current one. The response's first .flash becomes a toast (kind from its class: ok / info / warn); an Undo form
                                   inside it (.flash__undo form) goes into the toast. Scroll position
                                   and focus (matched by id, else by control name inside a form with the same action) survive when the page did not change;
                                   when it did, focus moves to main and the page scrolls to the top. When the focused row ([data-keynav-item]) is gone
                                   from the new page, focus moves to the row now at its place (the next one, else the last). The URL follows the redirect (history.pushState;
                                   Back reloads). Uses document.startViewTransition when present and motion is allowed. ANY failure before a good response
                                   falls back to a normal submit; if a good HTML response cannot be used, the browser navigates to the final URL with a
                                   GET (never a second POST).
     [data-confirm="text"]         on a submit button (or the form): asks through dialog#confirm first. Works with or without data-enhance.
       dialog#confirm  [data-confirm-text]  receives the text;  [data-confirm-yes]  confirms;  [data-confirm-cancel]  (optional) gets initial focus
                       (falls back to window.confirm when the dialog is missing).
     a[data-preview="#id"]         master-detail: fetches the link href, takes element #id from the response and puts it into [data-region="detail"],
                                   history.replaceState keeps the URL shareable, aria-current="true" moves to the row ([data-keynav-item] ancestor or the link).
                                   Only at viewport >= 1100px and for plain left clicks; otherwise the link navigates normally.
   Event: after every in-place swap, document receives CustomEvent "jw:swap" ({detail: {url}}) so other modules can re-initialise.
   Hook additions: [data-confirm-cancel] (optional), event jw:swap. */

import { $, $$, api, closeDialog, lightDismiss, openDialog, prefersReducedMotion } from "./dom.js";
import { showFlashToast } from "./toast.js";

export function sameOrigin(url, base) {
  try { return new URL(url, base).origin === new URL(base).origin; } catch { return false; }
}

export function isPlainLeftClick(event) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && !event.defaultPrevented;
}

/** "ok" | "info" | "warn" from an element's classes (duck-typed classList). Unknown or missing -> "info". */
export function flashKind(node) {
  for (const kind of ["warn", "ok", "info"]) if (node?.classList?.contains(kind)) return kind;
  return "info";
}

/** { action, fields: [[name, value], ...] } from the .flash__undo form of a flash node, or null. Duck-typed. */
export function extractUndo(flashNode) {
  const form = flashNode?.querySelector?.(".flash__undo form") ?? null;
  const action = String(form?.getAttribute?.("action") ?? "");
  if (!form || !action) return null;
  const inputs = [...(form.querySelectorAll?.("input[type=hidden]") ?? [])];
  return { action, fields: inputs.map((i) => [String(i.getAttribute?.("name") ?? ""), String(i.getAttribute?.("value") ?? "")]).filter(([n]) => n) };
}

/**
 * Pull the known regions out of a parsed document (DOMParser result or a stub with querySelector).
 * Returns { main, flashNode, flash: {text, kind, undo} | null, title }. main is null when the page has no main[data-region="main"].
 */
export function extractRegions(doc) {
  const main = doc?.querySelector?.('[data-region="main"]') ?? null;
  const flashNode = main?.querySelector?.(".flash") ?? null;
  const textNode = flashNode?.querySelector?.(".flash__text") ?? flashNode;
  const text = textNode ? String(textNode.textContent ?? "").trim() : "";
  const title = String(doc?.querySelector?.("title")?.textContent ?? "").trim();
  return { main, flashNode, flash: text ? { text, kind: flashKind(flashNode), undo: extractUndo(flashNode) } : null, title };
}

/** Which row of `hrefs` (the rows after a swap) should take focus when the row that had it, `href` at position `index`, is gone.
 *  -1 when that row is still there or there are no rows. Pure. */
export function nextItemIndex(hrefs, href, index) {
  if (!hrefs.length || (href && hrefs.includes(href))) return -1;
  return Math.min(Math.max(0, index), hrefs.length - 1);
}

/** action URL + query from [name, value] string pairs (any existing query on action is replaced, like a browser GET form). */
export function buildGetUrl(action, entries, base = "http://localhost/") {
  const url = new URL(action, base);
  url.search = new URLSearchParams(entries).toString();
  return url.pathname + url.search + url.hash;
}

/** What identifies a focused control across a swap. */
export function describeFocus(node) {
  if (!node) return null;
  return { id: node.id || "", name: node.getAttribute?.("name") || "", action: node.form?.getAttribute?.("action") || "" };
}

function focusedRow() {
  const row = globalThis.document.activeElement?.closest?.("[data-keynav-item]");
  const rows = row ? $$("[data-keynav-item]", row.closest("[data-keynav]") ?? globalThis.document) : [];
  return row ? { href: row.dataset?.href || "", index: rows.indexOf(row) } : null;
}

function findFocus(root, d) {
  if (!d) return null;
  if (d.id) return root.querySelector(`[id="${d.id.replace(/"/g, '\\"')}"]`);
  if (!d.name) return null;
  const sel = `[name="${d.name.replace(/"/g, '\\"')}"]`;
  return $$(sel, root).find((n) => (n.form?.getAttribute("action") || "") === d.action) ?? null;
}

/* ------------------------------------------------------------------------------------------ confirm */

function askConfirm(text) {
  const dlg = $("#confirm");
  if (!dlg || typeof dlg.showModal !== "function") return Promise.resolve(globalThis.confirm(text));
  lightDismiss(dlg);
  const label = $("[data-confirm-text]", dlg);
  if (label) label.textContent = text;
  return new Promise((resolve) => {
    const yes = $("[data-confirm-yes]", dlg);
    let accepted = false;
    const onYes = () => { accepted = true; closeDialog(dlg); };
    const onClose = () => {
      yes?.removeEventListener("click", onYes);
      dlg.removeEventListener("close", onClose);
      resolve(accepted);
    };
    yes?.addEventListener("click", onYes);
    dlg.addEventListener("close", onClose);
    openDialog(dlg);
    $("[data-confirm-cancel]", dlg)?.focus();
  });
}

/* ------------------------------------------------------------------------------------------ submit */

const bypass = new WeakSet();
const busy = new WeakSet();
let renderedKey = "";

function pathKey() { return globalThis.location.pathname + globalThis.location.search; }

function nativeSubmit(form, submitter) {
  bypass.add(form);
  try {
    try { form.requestSubmit(submitter ?? undefined); } catch { form.submit(); }
  } finally { bypass.delete(form); }
}

function syncNavCurrent(doc) {
  for (const link of $$("nav.rail a[href]")) {
    const twin = doc.querySelector(`nav.rail a[href="${link.getAttribute("href")}"]`);
    if (twin?.getAttribute("aria-current")) link.setAttribute("aria-current", twin.getAttribute("aria-current"));
    else link.removeAttribute("aria-current");
  }
}

async function applyPage(parts, doc, finalUrl, before) {
  const region = $('[data-region="main"]');
  if (!region || !parts.main) throw new Error("no main region");
  const incoming = document.importNode(parts.main, true);
  incoming.querySelector(".flash")?.remove();
  const swap = () => {
    region.replaceChildren(...incoming.childNodes);
    if (parts.title) document.title = parts.title;
    syncNavCurrent(doc);
  };
  if (typeof document.startViewTransition === "function" && !prefersReducedMotion()) {
    await document.startViewTransition(swap).updateCallbackDone;
  } else {
    swap();
  }
  const moved = new URL(finalUrl, globalThis.location.href);
  if (moved.pathname + moved.search !== pathKey()) {
    globalThis.history.pushState({}, "", moved.pathname + moved.search + moved.hash);
    renderedKey = pathKey();
  }
  const samePage = before.key === pathKey();
  let target = samePage ? findFocus(region, before.focus) : null;
  if (samePage && !target && before.row) {
    const rows = $$("[data-keynav] [data-keynav-item]", region);
    const at = nextItemIndex(rows.map((r) => r.dataset?.href || ""), before.row.href, before.row.index);
    if (at >= 0) {
      target = rows[at];
      if (!target.matches("a[href],button,input,select,textarea,[tabindex]")) target.tabIndex = -1;
    }
  }
  if (samePage) globalThis.scrollTo({ top: before.scrollY, behavior: "instant" });
  else globalThis.scrollTo({ top: 0, behavior: "instant" });
  if (target) {
    target.focus({ preventScroll: true });
  } else if (!samePage) {
    region.tabIndex = -1;
    region.focus({ preventScroll: true });
  }
  if (parts.flash) showFlashToast(parts.flash.text, parts.flash.kind, undefined, parts.flash.undo);
  document.dispatchEvent(new CustomEvent("jw:swap", { detail: { url: finalUrl } }));
}

async function submitEnhanced(form, submitter) {
  if (busy.has(form)) return;
  busy.add(form);
  form.setAttribute("aria-busy", "true");
  const before = { key: pathKey(), scrollY: globalThis.scrollY, focus: describeFocus(document.activeElement), row: focusedRow() };
  try {
    const method = String(submitter?.getAttribute("formmethod") || form.getAttribute("method") || "get").toUpperCase();
    const action = submitter?.hasAttribute("formaction") ? submitter.formAction : form.action;
    const data = new FormData(form, submitter ?? undefined);
    const pairs = [...data.entries()].filter(([, v]) => typeof v === "string");
    let url = action;
    let body;
    if (method === "GET") url = buildGetUrl(action, pairs, globalThis.location.href);
    else if ((submitter?.getAttribute("formenctype") || form.enctype) === "multipart/form-data") body = data;
    else body = new URLSearchParams(pairs);
    if (!sameOrigin(url, globalThis.location.href)) { nativeSubmit(form, submitter); return; }

    let res;
    try { res = await api(url, { method, body, timeoutMs: 30000 }); } catch { nativeSubmit(form, submitter); return; }
    const isHtml = (res.headers.get("content-type") || "").includes("text/html");
    if (!res.ok || !isHtml || !sameOrigin(res.url, globalThis.location.href)) { nativeSubmit(form, submitter); return; }

    try {
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const parts = extractRegions(doc);
      if (!parts.main) { globalThis.location.assign(res.url); return; }
      await applyPage(parts, doc, res.url, before);
    } catch {
      globalThis.location.assign(res.url);   // the action already happened: look at the result with a GET, never POST twice
    }
  } finally {
    busy.delete(form);
    form.removeAttribute("aria-busy");
  }
}

function onSubmit(event) {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  if (bypass.has(form) || event.defaultPrevented) return;
  const submitter = event.submitter ?? null;
  const confirmText = submitter?.dataset?.confirm ?? form.dataset.confirm;
  const enhance = form.hasAttribute("data-enhance");
  if (!confirmText && !enhance) return;
  event.preventDefault();
  (async () => {
    if (confirmText && !(await askConfirm(confirmText))) return;
    if (enhance) await submitEnhanced(form, submitter);
    else nativeSubmit(form, submitter);
  })().catch(() => nativeSubmit(form, submitter));
}

/* ------------------------------------------------------------------------------------------ preview */

let previewToken = 0;

async function preview(link, selector, region) {
  const token = ++previewToken;
  region.setAttribute("aria-busy", "true");
  try {
    const res = await api(link.href, { timeoutMs: 15000 });
    if (!res.ok || !(res.headers.get("content-type") || "").includes("text/html") || !sameOrigin(res.url, globalThis.location.href)) throw new Error("bad response");
    const doc = new DOMParser().parseFromString(await res.text(), "text/html");
    const node = doc.querySelector(selector);
    if (!node) throw new Error("no detail");
    if (token !== previewToken) return;
    region.replaceChildren(document.importNode(node, true));
    globalThis.history.replaceState(globalThis.history.state, "", new URL(link.href).pathname + new URL(link.href).search);
    renderedKey = pathKey();
    for (const row of $$("[data-keynav-item][aria-current], a[data-preview][aria-current]")) row.removeAttribute("aria-current");
    (link.closest("[data-keynav-item]") ?? link).setAttribute("aria-current", "true");
    document.dispatchEvent(new CustomEvent("jw:swap", { detail: { url: link.href, preview: true } }));
  } catch {
    if (token === previewToken) globalThis.location.assign(link.href);
  } finally {
    if (token === previewToken) region.removeAttribute("aria-busy");
  }
}

function onClick(event) {
  const link = event.target.closest?.("a[data-preview]");
  if (!link || !isPlainLeftClick(event) || (link.target && link.target !== "_self")) return;
  const selector = link.dataset.preview;
  const region = $('[data-region="detail"]');
  if (!/^#[\w-]+$/.test(selector) || !region || !globalThis.matchMedia?.("(min-width: 1100px)").matches) return;
  event.preventDefault();
  preview(link, selector, region);
}

let bound = false;
export function initEnhance() {
  if (bound) return;
  bound = true;
  renderedKey = pathKey();
  document.addEventListener("submit", onSubmit);
  document.addEventListener("click", onClick);
  globalThis.addEventListener("popstate", () => { if (pathKey() !== renderedKey) globalThis.location.reload(); });
}
