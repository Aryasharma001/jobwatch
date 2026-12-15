(function (ns) {
  "use strict";
  const { collapse } = ns.labels;
  const { confirmationSnippet, detectChallenge, isConfirmation } = ns.captcha;

  const SUBMIT_TEXT = /^(?:submit|send|apply|finish|complete)(?: (?:my |your |the )?(?:application|now))?!?$/i;
  const NEXT_TEXT = /^(?:next|continue|next step|save (?:and|&) continue|proceed)\b/i;
  const MAX_SHADOW_ROOTS = 50;
  const MAX_SHADOW_DEPTH = 4;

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
    return detectChallenge({ frames, text });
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

  ns.gate = Object.freeze({ pageChallenge, decideSubmit, formScope, findButton, findSubmit, findNext, hasSubmitControl, snapshot, awaitOutcome });
})((globalThis.JobwatchHelper ??= {}));
