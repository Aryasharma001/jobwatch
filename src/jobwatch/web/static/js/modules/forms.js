/* forms.js: page-specific form helpers ported from the legacy app.js, bound by data-* hooks. All init is idempotent, so initForms()
   can run again after every in-place swap (main.js does this on "jw:swap").

   Exports: pathStatus, wizardView, journeyView, activeSection, openAround, hashId, initForms, stopForms.
   Hooks:
     Resume path check (POST /api/check-path {path}, debounced 400ms, stale answers dropped):
       input[data-check-path]            the text input
       [data-check-path-status]          output element in the same form (or anywhere on the page); gets aria-live="polite" and one child
                                         span.pathcheck.stamp.stamp--ok|stamp--signal|stamp--muted ("file found", "file NOT found at that path", "not set")
     Onboarding wizard (progressive: without JS every step shows and the form just submits):
       form[data-wizard]  [data-wizard-step] (fieldset per step)  [data-wizard-back]  [data-wizard-next]  [data-wizard-finish]
       [data-wizard-count]               optional; filled with "Step 2 of 5" (created at the top of the form when missing)
       Next validates the current step's fields first. Sets data-wizard-ready on the form when active.
     Section index (onboarding progress index, profile index): nav[data-spy] with links a[href="#section-id"]; the link of the section
       currently under the top of the viewport gets aria-current="location".
     Start page progress (GET /api/journey every 2s, reloads the page when the first sweep is done):
       [data-journey][data-poll]  containing  progress[data-sweep-bar]  and  [data-sweep-text]
     Mark-as-seen on outbound click (POST <url> {next: "/"}, keepalive):
       a[data-open][data-seen-url="/job/12/seen"]   (server only renders data-seen-url for jobs that are still new)
     Flash: .flash.ok and .flash.info inside main are hidden (hidden attribute) after 12s, as before.
     Disclosed targets: when the page's #hash (on load, on hashchange, or an in-page link click) points into a closed <details>
       (the Settings groups), every closed <details> around it is opened so the target shows.
   Domain chip tools (add / remove / re-detect) need no script: they are ordinary POST forms; mark them form[data-enhance] for in-place updates.
   Hook additions: all names above (data-check-path, data-check-path-status, data-wizard*, data-spy, data-journey, data-sweep-bar, data-sweep-text,
     data-seen-url). */

import { $, $$, api, debounce, isSafeLocalPath } from "./dom.js";

/** /api/check-path JSON -> {kind, text}. Pure. */
export function pathStatus(j) {
  if (j?.empty) return { kind: "muted", text: "not set" };
  if (j?.exists) return { kind: "ok", text: "file found" };
  return { kind: "signal", text: "file NOT found at that path" };
}

/** Wizard button visibility and counter text for step idx of total. Pure. */
export function wizardView(idx, total) {
  return { backHidden: idx === 0, nextHidden: idx >= total - 1, finishHidden: idx < total - 1, label: `Step ${idx + 1} of ${total}` };
}

/** /api/journey JSON -> what to paint. Pure. */
export function journeyView(j) {
  if (j?.sweep_done) return { done: true };
  const p = Array.isArray(j?.progress) ? j.progress : null;
  const known = Boolean(p && p[1] > 0);
  return {
    done: false,
    value: known ? p[0] : null,
    max: known ? p[1] : null,
    text: known ? `${p[0]} of ${p[1]} companies checked` : (j?.sweep_running ? "Sweep running..." : "Waiting for the sweep to start..."),
  };
}

/** Which section id is "current": the last whose top edge has reached `offset` px from the viewport top (else the first). Pure. */
export function activeSection(sections, offset = 120) {
  if (!sections.length) return "";
  let current = sections[0].id;
  for (const s of sections) if (s.top <= offset) current = s.id;
  return current;
}

const bound = (node) => {
  if (node.dataset.jwBound) return false;
  node.dataset.jwBound = "1";
  return true;
};

function initPathCheck(root) {
  for (const input of $$("input[data-check-path]", root)) {
    if (!bound(input)) continue;
    const out = (input.form && $("[data-check-path-status]", input.form)) || $("[data-check-path-status]");
    if (!out) continue;
    out.setAttribute("aria-live", "polite");
    let controller = null;
    const check = async () => {
      controller?.abort();
      controller = new AbortController();
      try {
        const body = new URLSearchParams({ path: input.value });
        const j = await api("/api/check-path", {
          method: "POST", body, timeoutMs: 8000, json: true, signal: controller.signal,
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
        });
        const s = pathStatus(j);
        let chip = $(".pathcheck", out);
        if (!chip) { chip = document.createElement("span"); out.prepend(chip); }
        chip.className = `pathcheck stamp stamp--${s.kind}`;
        chip.textContent = s.text;
      } catch { /* offline or superseded: leave the last answer */ }
    };
    input.addEventListener("input", debounce(check, 400));
  }
}

function initWizard(root) {
  for (const form of $$("form[data-wizard]", root)) {
    if (!bound(form)) continue;
    const steps = $$("[data-wizard-step]", form);
    const back = $("[data-wizard-back]", form);
    const next = $("[data-wizard-next]", form);
    const finish = $("[data-wizard-finish]", form);
    if (steps.length < 2 || !back || !next || !finish) continue;
    let counter = $("[data-wizard-count]", form);
    if (!counter) {
      counter = document.createElement("div");
      counter.className = "wizard__count";
      counter.setAttribute("data-wizard-count", "");
      form.prepend(counter);
    }
    let idx = 0;
    const show = (move) => {
      const v = wizardView(idx, steps.length);
      steps.forEach((s, i) => { s.hidden = i !== idx; });
      back.hidden = v.backHidden;
      next.hidden = v.nextHidden;
      finish.hidden = v.finishHidden;
      counter.textContent = v.label;
      if (move) {
        globalThis.scrollTo({ top: 0, behavior: "instant" });
        steps[idx].tabIndex = -1;
        steps[idx].focus({ preventScroll: true });
      }
    };
    next.addEventListener("click", () => {
      for (const field of $$("input,select,textarea", steps[idx])) {
        if (!field.checkValidity()) { field.reportValidity(); return; }
      }
      if (idx < steps.length - 1) { idx += 1; show(true); }
    });
    back.addEventListener("click", () => { if (idx > 0) { idx -= 1; show(true); } });
    form.setAttribute("data-wizard-ready", "");
    show(false);
  }
}

let spyCleanup = null;
function initSpy() {
  spyCleanup?.();
  spyCleanup = null;
  const nav = $("nav[data-spy]");
  if (!nav) return;
  const links = $$('a[href^="#"]', nav).filter((a) => a.getAttribute("href").length > 1);
  if (!links.length) return;
  let frame = 0;
  const update = () => {
    frame = 0;
    const sections = links
      .map((a) => ({ id: a.getAttribute("href").slice(1), node: document.getElementById(a.getAttribute("href").slice(1)) }))
      .filter((s) => s.node)
      .map((s) => ({ id: s.id, top: s.node.getBoundingClientRect().top }));
    const current = activeSection(sections);
    for (const a of links) {
      if (a.getAttribute("href") === `#${current}`) a.setAttribute("aria-current", "location");
      else a.removeAttribute("aria-current");
    }
  };
  const onScroll = () => { if (!frame) frame = requestAnimationFrame(update); };
  globalThis.addEventListener("scroll", onScroll, { passive: true });
  update();
  spyCleanup = () => { globalThis.removeEventListener("scroll", onScroll); cancelAnimationFrame(frame); };
}

let journeyTimer = null;
let journeyEl = null;
let journeyAbort = null;

function stopJourney() {
  clearTimeout(journeyTimer);
  journeyTimer = null;
  journeyAbort?.abort();
  journeyAbort = null;
  journeyEl = null;
}

function initJourney() {
  const box = $("[data-journey][data-poll]");
  if (!box) { stopJourney(); return; }
  if (box === journeyEl) return;
  stopJourney();
  journeyEl = box;
  const tick = async () => {
    if (journeyEl !== box) return;
    journeyAbort = new AbortController();
    let delay = 2000;
    try {
      const v = journeyView(await api("/api/journey", { json: true, timeoutMs: 8000, signal: journeyAbort.signal }));
      if (journeyEl !== box) return;
      if (v.done) { globalThis.location.reload(); return; }
      const bar = $("[data-sweep-bar]", box);
      if (bar && v.max !== null) { bar.max = v.max; bar.value = v.value; }
      const txt = $("[data-sweep-text]", box);
      if (txt) txt.textContent = v.text;
    } catch {
      delay = 4000;
    }
    if (journeyEl === box) journeyTimer = setTimeout(tick, delay);
  };
  journeyTimer = setTimeout(tick, 2000);
}

let flashTimers = [];
function initFlash() {
  for (const t of flashTimers) clearTimeout(t);
  flashTimers = $$('[data-region="main"] .flash.ok, [data-region="main"] .flash.info').map((node) => setTimeout(() => { node.hidden = true; }, 12000));
}

let seenBound = false;
function initSeen() {
  if (seenBound) return;
  seenBound = true;
  document.addEventListener("click", (event) => {
    const link = event.target.closest?.("a[data-open][data-seen-url]");
    const url = link?.dataset.seenUrl;
    if (!isSafeLocalPath(url)) return;
    api(url, { method: "POST", body: new URLSearchParams({ next: "/" }), keepalive: true, timeoutMs: 8000,
               headers: { "Content-Type": "application/x-www-form-urlencoded" } }).catch(() => {});
  });
}

/** Open every closed <details> that contains `node` (the node itself too, when it is one). Returns how many were opened. */
export function openAround(node) {
  let opened = 0;
  for (let d = node?.closest?.("details"); d; d = d.parentElement?.closest?.("details")) {
    if (!d.open) { d.open = true; opened += 1; }
  }
  return opened;
}

/** The element id a location hash names ("#a%20b" -> "a b"); "" for none or a malformed escape ("#%E0%A4%A"), never throws. */
export function hashId(hash) {
  try {
    return decodeURIComponent(String(hash || "").replace(/^#/, ""));
  } catch {
    return "";
  }
}

function revealHash(hash) {
  const id = hashId(hash);
  if (!id) return;
  let node = null;
  try { node = document.getElementById(id); } catch { return; }
  if (!node || !openAround(node)) return;
  // the panel eases open (disclosure.css), so scroll once now and once more after it has its full height
  requestAnimationFrame(() => node.scrollIntoView());
  setTimeout(() => node.scrollIntoView(), 260);
}

let hashBound = false;
function initHashTargets() {
  revealHash(globalThis.location?.hash);
  if (hashBound) return;
  hashBound = true;
  globalThis.addEventListener("hashchange", () => revealHash(globalThis.location?.hash));
  document.addEventListener("click", (event) => {
    const a = event.target.closest?.('a[href^="#"]');
    if (a) revealHash(a.getAttribute("href"));
  });
}

export function initForms(root = document) {
  initPathCheck(root);
  initWizard(root);
  initSpy();
  initJourney();
  initFlash();
  initSeen();
  initHashTargets();
}

export function stopForms() {
  stopJourney();
  spyCleanup?.();
  spyCleanup = null;
  for (const t of flashTimers) clearTimeout(t);
  flashTimers = [];
}
