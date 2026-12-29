(function (ns) {
  "use strict";
  const { collapse } = ns.labels;
  const { confirmationSnippet, detectChallenge, isConfirmation } = ns.captcha;

  const SUBMIT_TEXT = /^(?:submit|send|apply|finish|complete)(?: (?:my |your |the )?(?:application|now))?!?$/i;
  const NEXT_TEXT = /^(?:next|continue|next step|save (?:and|&) continue|proceed)\b/i;
  const MAX_SHADOW_ROOTS = 50;
  const MAX_SHADOW_DEPTH = 4;
  const APPLY_TEXT = /^(?:apply|apply now|apply here|apply online|apply today|apply for (?:this|the) (?:job|position|role|opening)|apply to (?:this )?(?:job|position|role)|start (?:your |my )?application|i(?:'|’)?m interested)!?$/i;
  const APPLY_PATH = /^\/(?:apply|application|applications\/new|candidate\/apply)(?:[/?#]|$)/i;
  const APPLY_CONTROLS = 'a[href], button, input[type="button"], [role="button"], [role="link"]';
  const APPLY_CHROME = 'nav, footer, aside, [role="navigation"], [role="contentinfo"], [role="complementary"]';
  const MAX_SAME_BUTTONS = 2;
  const FORM_FRAME = { width: 300, height: 200 };
  // Greenhouse's emailed code step (its own job-board front end): the fieldset and the first of its eight code boxes.
  const CODE_STEP = ["fieldset#email-verification", "#security-input-0"];
  const CLOSED_TEXT = [
    /no longer (?:accepting|taking) (?:applications|applicants|candidates)/i,
    /(?:job|position|posting|role|vacancy|opening|requisition) (?:is|has been|was) (?:no longer (?:available|open|active)|closed|filled|removed|expired)\b/i,
    /(?:job|position|posting|role|vacancy) (?:is )?(?:not found|has expired|no longer exists)/i,
    /applications? (?:for this (?:job|position|role) )?(?:are|is|have been) (?:now )?closed/i,
  ];

  // CAPTCHA widgets are often custom elements, so open shadow roots are searched too, within a bound that keeps each check cheap.
  function openShadowRoots(root) {
    const found = [];
    let level = [root];
    for (let depth = 0; depth < MAX_SHADOW_DEPTH && level.length; depth++) {
      const next = [];
      for (const scope of level) {
        for (const el of scope.querySelectorAll("*")) {
          if (!el.shadowRoot) continue;
          if (found.length >= MAX_SHADOW_ROOTS) return found;
          found.push(el.shadowRoot);
          next.push(el.shadowRoot);
        }
      }
      level = next;
    }
    return found;
  }

  function pageChallenge(root, dom) {
    const shadows = openShadowRoots(root);
    const frames = [root, ...shadows].flatMap((scope) => [...scope.querySelectorAll("iframe")]).map((f) => {
      const r = dom.rect(f);
      return { src: f.getAttribute("src") ?? "", visible: dom.isVisible(f), width: r.width, height: r.height };
    });
    const text = [dom.visibleText(root), ...shadows.flatMap((s) => [...s.children].map((c) => dom.visibleText(c)))].join(" ");
    const found = detectChallenge({ frames, text });
    if (found.codeGate || !CODE_STEP.some((sel) => [...root.querySelectorAll(sel)].some((el) => dom.isVisible(el)))) return found;
    const note = `${found.note ? `${found.note} ` : ""}The page asks for a code sent to you.`;
    return { ...found, codeGate: true, hit: true, note };
  }

  function decideSubmit({ submitAllowed = false, verdict = "assist", requiredEmpty = [], unconfirmed = [], missing = [], captcha = false, codeGate = false } = {}) {
    const blockers = [];
    if (captcha) blockers.push("a CAPTCHA is on the page");
    if (codeGate) blockers.push("the page asks for a code sent to you");
    if (submitAllowed !== true) blockers.push("Jobwatch did not allow submitting this one");
    else if (verdict !== "auto") blockers.push(`the plan verdict is ${verdict}`);
    if (unconfirmed.length) blockers.push(`${unconfirmed.length} field(s) did not keep their value`);
    if (requiredEmpty.length) blockers.push(`${requiredEmpty.length} required field(s) are empty`);
    if (missing.length) blockers.push(`${missing.length} field(s) still need your answer`);
    return { submit: blockers.length === 0, blockers };
  }

  // Buttons are looked up only inside the form that holds the application's fields, so a second form on the page is never submitted.
  function formScope(elements) {
    if (!elements.length) return { scope: null, reason: "no filled field shows which form to submit" };
    const forms = new Set(elements.map((el) => el.closest("form")));
    if (forms.size > 1) return { scope: null, reason: "the filled fields span more than one form" };
    const [form] = forms;
    if (form) return { scope: form, reason: "" };
    let scope = elements[0].parentElement;
    while (scope && !elements.every((el) => scope.contains(el))) scope = scope.parentElement;
    return scope ? { scope, reason: "" } : { scope: null, reason: "the filled fields share no container" };
  }

  function buttonText(el) {
    const t = String(el.tagName).toLowerCase();
    return collapse(t === "input" ? el.getAttribute("value") ?? "" : el.textContent || el.getAttribute("aria-label") || "");
  }

  function usable(el, dom) {
    return dom.isVisible(el) && !el.hasAttribute("disabled") && el.getAttribute("aria-disabled") !== "true";
  }

  function findButton(root, dom, pattern) {
    const candidates = [...root.querySelectorAll('button, input[type="submit"], [role="button"]')].filter((el) => usable(el, dom));
    return candidates.find((el) => pattern.test(buttonText(el))) ?? null;
  }

  function findSubmit(root, dom) {
    return findButton(root, dom, SUBMIT_TEXT);
  }

  function findNext(root, dom) {
    return findButton(root, dom, NEXT_TEXT);
  }

  // Evidence of a form that is sent somewhere: a disabled or not yet visible Submit still counts.
  function hasSubmitControl(root) {
    return [...root.querySelectorAll('button, input[type="submit"], [role="button"]')].some((el) => {
      const text = buttonText(el);
      return SUBMIT_TEXT.test(text) || NEXT_TEXT.test(text) || String(el.getAttribute("type") ?? "").toLowerCase() === "submit";
    });
  }

  const isPassword = (el) => String(el.getAttribute?.("type") ?? "").toLowerCase() === "password";

  function visiblePassword(scope, dom) {
    return [...scope.querySelectorAll("input")].some((el) => isPassword(el) && dom.isVisible(el));
  }

  // A frame that may hold the application (an embedded ATS form) runs its own helper, so this page says nothing about it.
  function holdsFormFrame(root, dom) {
    return [...root.querySelectorAll("iframe")].some((f) => {
      const r = dom.rect(f);
      return dom.isVisible(f) && r.width >= FORM_FRAME.width && r.height >= FORM_FRAME.height;
    });
  }

  function postingClosed(root, dom) {
    const text = dom.visibleText(root);
    return CLOSED_TEXT.some((re) => re.test(text));
  }

  function applyTarget(el, location) {
    const tagName = String(el.tagName).toLowerCase();
    const href = tagName === "a" ? el.getAttribute("href") ?? "" : "";
    let url = null;
    try {
      url = href ? new URL(href, location.href) : null;
    } catch {
      return null;
    }
    const here = new URL(location.href);
    if (!url || !/^https?:$/.test(url.protocol) || (url.origin === here.origin && url.pathname === here.pathname && url.search === here.search)) {
      return { el, kind: "in_page", key: `button:${buttonText(el).toLowerCase()}` };
    }
    const key = `${url.origin}${url.pathname}${url.search}`;
    const base = here.pathname.replace(/\/+$/, "");
    const own = url.origin === here.origin && base !== "" && url.pathname.startsWith(base) && APPLY_PATH.test(url.pathname.slice(base.length) + url.search);
    // Another page of this site (a list's link to some other job) is never this posting's Apply.
    if (url.origin === here.origin && !own) return null;
    if (String(el.getAttribute("target") ?? "").toLowerCase() === "_blank") return { el, kind: "new_tab", url: url.href, key };
    return { el, kind: own ? "follow" : "elsewhere", url: url.href, host: url.hostname, key };
  }

  // The one Apply control of a posting page, outside navigation, footers and other forms; several different targets mean none.
  function findApply(root, dom, location) {
    const found = [];
    for (const el of root.querySelectorAll(APPLY_CONTROLS)) {
      if (!usable(el, dom) || !APPLY_TEXT.test(buttonText(el)) || el.closest(APPLY_CHROME)) continue;
      const form = el.closest("form");
      if (form && [...form.querySelectorAll("input, select, textarea")].some((c) => String(c.getAttribute("type") ?? "").toLowerCase() !== "hidden")) continue;
      const target = applyTarget(el, location);
      if (target) found.push(target);
    }
    const keys = new Set(found.map((t) => t.key));
    if (keys.size !== 1) return null;
    const first = found[0];
    return first.kind === "in_page" && found.length > MAX_SAME_BUTTONS ? null : first;
  }

  function stepSignature(root, dom, location, records) {
    const headings = [...root.querySelectorAll('h1, h2, h3, h4, legend, [role="heading"]')].filter((h) => dom.isVisible(h)).map((h) => collapse(h.textContent));
    return JSON.stringify([String(location.href), headings, records.map((r) => r.ref)]);
  }

  function snapshot(root, dom, location) {
    return { url: location.href, text: dom.visibleText(root) };
  }

  async function awaitOutcome({ root, dom, location, wait, before, timeoutMs = 20000 }) {
    const outcome = await wait.waitFor(() => {
      const challenge = pageChallenge(root, dom);
      if (challenge.hit) return { kind: "challenge", challenge };
      const now = snapshot(root, dom, location);
      if (isConfirmation({ beforeUrl: before.url, url: now.url, beforeText: before.text, text: now.text })) return { kind: "confirmed", text: confirmationSnippet(now.text), url: now.url };
      return null;
    }, timeoutMs);
    return outcome ?? { kind: "timeout" };
  }

  ns.gate = Object.freeze({
    pageChallenge, decideSubmit, formScope, findButton, findSubmit, findNext, hasSubmitControl, snapshot, awaitOutcome, visiblePassword, holdsFormFrame,
    postingClosed, findApply, stepSignature,
  });
})((globalThis.JobwatchHelper ??= {}));
