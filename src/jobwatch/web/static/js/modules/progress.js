/* progress.js: instant feedback while the next page loads. A plain click on an internal page link (nav tabs, chips, pagination)
   or a GET form submit that the browser carries out itself shows a thin bar at the top at once and marks main[data-region="main"]
   aria-busy. Both go away on pageshow (a page restored from the back/forward cache), after an in-place swap (jw:swap) and at the
   latest after MAX_MS (a navigation the browser cancelled, or a link that turned out to be a download). Links and forms another
   module handled in place (defaultPrevented: previews, enhanced forms) are left alone; the listeners sit on window so those
   modules' document listeners run first. initProgress({onLeave}) also calls onLeave() then (main.js: live.js hands its shared
   stream on before this page's request goes out).

   Exports: MAX_MS, isPageHref, isPageLink, isPageForm, createProgress, initProgress.
   Hooks: main[data-region="main"] (gets aria-busy="true").
   Hook additions: div.page-progress (created here at the end of body, aria-hidden; class is-on while loading). */

import { isPlainLeftClick } from "./enhance.js";

export const MAX_MS = 30000;

/** True for an address that loads another jobwatch page: same origin, not a file (a CSV export), not /static or /api, not a
 *  jump to an anchor of the current page. */
export function isPageHref(href, base) {
  let url, here;
  try { url = new URL(href, base); here = new URL(base); } catch { return false; }
  if (url.origin !== here.origin || !/^https?:$/.test(url.protocol)) return false;
  if (url.hash && url.pathname === here.pathname && url.search === here.search) return false;
  if (/^\/(static|api)\//.test(url.pathname)) return false;
  return !/\.[A-Za-z0-9]+$/.test(url.pathname);
}

/** True when this click on `link` will make the browser load a jobwatch page in this tab. */
export function isPageLink(link, event, base) {
  if (!link || !isPlainLeftClick(event)) return false;
  if (link.hasAttribute?.("download")) return false;
  const target = link.getAttribute?.("target");
  if (target && target !== "_self") return false;
  return isPageHref(link.getAttribute?.("href") ?? "", base);
}

/** True when this submit event will make the browser load a jobwatch page with a GET in this tab. */
export function isPageForm(form, submitter, event, base) {
  if (!form || event?.defaultPrevented) return false;
  const method = String(submitter?.getAttribute?.("formmethod") || form.getAttribute?.("method") || "get").toLowerCase();
  if (method !== "get") return false;
  const target = submitter?.getAttribute?.("formtarget") || form.getAttribute?.("target");
  if (target && target !== "_self") return false;
  const action = (submitter?.hasAttribute?.("formaction") ? submitter.getAttribute("formaction")
    : form.getAttribute?.("action")) || base;
  return isPageHref(action, base);
}

/** start() shows the bar and marks main busy; done() undoes both; start() also arms a timer that calls done() after maxMs. */
export function createProgress({ doc = globalThis.document, maxMs = MAX_MS,
  timers = { setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis) } } = {}) {
  let timer = null;
  const main = () => doc.querySelector('[data-region="main"]');
  function bar() {
    let node = doc.querySelector(".page-progress");
    if (!node) {
      node = doc.createElement("div");
      node.className = "page-progress";
      node.setAttribute("aria-hidden", "true");
      doc.body.append(node);
    }
    return node;
  }
  function done() {
    if (timer !== null) timers.clearTimeout(timer);
    timer = null;
    doc.querySelector(".page-progress")?.classList.remove("is-on");
    main()?.removeAttribute("aria-busy");
  }
  function start() {
    bar().classList.add("is-on");
    main()?.setAttribute("aria-busy", "true");
    if (timer !== null) timers.clearTimeout(timer);
    timer = timers.setTimeout(done, maxMs);
  }
  return { start, done, active: () => timer !== null };
}

let bound = false;
export function initProgress({ onLeave = () => {} } = {}) {
  if (bound) return;
  bound = true;
  const progress = createProgress();
  const leaving = () => { progress.start(); onLeave(); };
  globalThis.addEventListener("click", (event) => {
    if (isPageLink(event.target?.closest?.("a[href]"), event, globalThis.location.href)) leaving();
  });
  globalThis.addEventListener("submit", (event) => {
    if (isPageForm(event.target, event.submitter ?? null, event, globalThis.location.href)) leaving();
  });
  globalThis.addEventListener("pageshow", () => progress.done());
  document.addEventListener("jw:swap", () => progress.done());
}
