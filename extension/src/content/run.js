(function (ns) {
  "use strict";
  const { isDeniedHost } = ns.denylist;
  const { orderActions, pickFileInput } = ns.fields;
  const { collectResults } = ns.harvest;
  const { confirmationSnippet, isConfirmation } = ns.captcha;
  const { requiredEmpty, scanFields, scanForm, isEmpty } = ns.scan;
  const { applyAction } = ns.fill;
  const { awaitOutcome, findApply, formScope, hasSubmitControl, holdsFormFrame, pageChallenge, postingClosed, sendControl,
    snapshot, visiblePassword } = ns.gate;

  const MAX_ROUNDS = 3;
  // After the person's own Submit press the page has this long to confirm it before the extension stops looking.
  const PRESS_WAIT_MS = 60000;
  const USER_EVENTS = ["input", "change", "click"];
  const NO_FORM_NOTE = "No application form was found on the page. It may need you to click Apply first.";
  const REJECTED_FILL = "The page rejected the fill.";
  const CLEARED = "The page cleared the value after it was filled.";
  const LOGIN_NOTE = "No application form was found on the page: it asks you to log in or create an account first.";
  const CLOSED_NOTE = "No application form was found on the page: the posting says it is closed.";
  const PAGE_CHROME = 'header, footer, nav, aside, [role="banner"], [role="contentinfo"], [role="navigation"], [role="complementary"], [role="search"]';
  const NOISE = /newsletter|subscri|(?<![a-z])search|cookie|log[\s_-]?in|sign[\s_-]?(?:in|up)|password|username|promo/i;
  const RESUME = /resume|résumé|curriculum vitae|(?<![a-z])cv(?![a-z])/i;
  const NOT_A_PERSON = /company|employer|user|school|universit|refer/i;
  const IDENTITY = [
    ["first", (ac) => ac === "given-name", /first[\s_-]?name|given[\s_-]?name|(?<![a-z])fname/i],
    ["last", (ac) => ac === "family-name", /last[\s_-]?name|family[\s_-]?name|surname|(?<![a-z])lname/i],
    ["full", (ac) => ac === "name", /full[\s_-]?name|(?<![a-z])name(?![a-z])/i],
    ["email", (ac) => ac === "email", /e-?mail/i],
    ["phone", (ac) => ac.startsWith("tel"), /phone|mobile/i],
  ];

  const textOf = (record) => [record.label, record.signals?.aria, record.signals?.placeholder, record.signals?.name, record.signals?.id].join(" ");

  function identityOf(record) {
    if (record.kind !== "text") return "";
    if (record.type === "email") return "email";
    if (record.type === "tel") return "phone";
    const ac = String(record.signals?.autocomplete ?? "").toLowerCase().split(/\s+/).pop();
    const text = textOf(record);
    const hit = IDENTITY.find(([, byAc, re]) => byAc(ac) || re.test(text));
    return hit && !(hit[0] === "full" && NOT_A_PERSON.test(text)) ? hit[0] : "";
  }

  function isNoise({ record, el }) {
    const text = `${textOf(record)} ${record.signals?.autocomplete ?? ""} ${record.signals?.automation ?? ""} ${el.getAttribute?.("class") ?? ""}`;
    return record.type === "search" || NOISE.test(text) || Boolean(el.closest?.(PAGE_CHROME)) || Boolean(el.closest?.("form")?.querySelector('input[type="password"]'));
  }

  // A page counts as an application only when one form (or container) holds a resume input or two identity fields, outside the
  // page's header, footer and navigation, next to a control that sends it. Newsletter, search, cookie and login fields never count.
  function hasApplicationForm(scan, dom = null) {
    const groups = new Map();
    for (const record of scan.records) {
      const entry = scan.lookup.get(record.ref);
      if (!entry || isNoise(entry)) continue;
      const form = entry.el.closest?.("form") ?? null;
      if (!groups.has(form)) groups.set(form, { els: [], identity: new Set(), resume: false });
      const g = groups.get(form);
      g.els.push(entry.el);
      g.resume ||= record.kind === "file" || (["text", "textarea"].includes(record.kind) && RESUME.test(textOf(record)));
      const who = identityOf(record);
      if (who) g.identity.add(who);
    }
    for (const [form, g] of groups) {
      if (!g.resume && g.identity.size < 2) continue;
      const scope = form ?? formScope(g.els).scope;
      // A form kept hidden behind an Apply button is not on show yet; a visible one with styled (hidden) file inputs is.
      if (dom && scope && !dom.isVisible(scope) && !g.els.some((el) => dom.isVisible(el))) continue;
      if (scope && hasSubmitControl(scope)) return true;
    }
    return false;
  }

  // A value the helper confirmed can still be undone by the page (a re-render, a later answer): it counts only if it is still there.
  function recheck(results, scan) {
    for (const [ref, r] of results) {
      const entry = r.status === "filled" ? scan.lookup.get(ref) : null;
      if (!entry || entry.record.kind === "file" || (entry.record.kind === "checkbox" && entry.members.length === 1)) continue;
      if (isEmpty(entry)) results.set(ref, { ...r, status: "unconfirmed", reason: CLEARED });
    }
  }

  // Only the top frame of a page without an embedded form frame speaks for the page: log-in walls, closed postings, Apply links.
  function understandPage({ root, dom, location, win }) {
    if ((win && win.top !== win) || holdsFormFrame(root, dom)) return null;
    if (visiblePassword(root, dom)) return { note: LOGIN_NOTE };
    if (postingClosed(root, dom)) return { note: CLOSED_NOTE };
    const apply = findApply(root, dom, location);
    if (!apply) return null;
    if (apply.kind === "in_page" || apply.kind === "follow") return { click: apply.el };
    if (apply.kind === "new_tab") return { note: `${NO_FORM_NOTE.split(". ")[0]}. Its Apply button opens a new tab: ${apply.url}. Open it to apply.` };
    if (isDeniedHost(apply.host)) {
      const lead = NO_FORM_NOTE.split(". ")[0];
      return { note: `${lead}. Its Apply button leads to ${apply.host}, a site the extension never fills.` };
    }
    return { note: `${NO_FORM_NOTE.split(". ")[0]}. Its Apply button leads to ${apply.url}: open it to apply.` };
  }

  function summarize({ results, missing, empty }) {
    const all = [...results.values()];
    const filled = all.filter((r) => r.status === "filled").length;
    const stuck = all.filter((r) => r.status === "unconfirmed");
    const unconfirmed = stuck.map((r) => r.label || r.ref);
    const named = stuck.map((r) => (r.seen?.length ? `${r.label || r.ref} (suggestions: ${r.seen.slice(0, 5).join("; ")})` : r.label || r.ref));
    const missingLabels = [...new Set([...missing.values()].map((m) => m.label || m.ref).concat(empty.map((r) => r.label || r.ref)))];
    const parts = [`Filled ${filled} field(s).`];
    if (unconfirmed.length) parts.push(`Did not stick: ${named.join("; ")}.`);
    if (missingLabels.length) parts.push(`Needs your answer: ${missingLabels.join("; ")}.`);
    return { note: parts.join(" ").slice(0, 2000), detail: { filled, unconfirmed, missing: missingLabels } };
  }

  // Does this press send the application? The control is inside the form (or, without a form element, the container) that holds
  // the page's application fields; a newsletter, search or log-in form never counts.
  function sendsApplication(control, scan) {
    const fields = scan.records.map((r) => scan.lookup.get(r.ref)).filter((e) => e && !isNoise(e)).map((e) => e.el);
    if (!control || !fields.length) return false;
    const form = control.closest("form");
    if (form) return fields.some((el) => form.contains(el));
    const scope = formScope(fields).scope;
    return Boolean(scope && scope.contains(control));
  }

  // The person's own Submit press in this document: reported once as submitted_by_you (unless a visible required field is still
  // empty, so the site would turn it down), then the page's confirmation, if one shows within PRESS_WAIT_MS, as confirmed.
  function watchPresses({ root, dom, location, wait, rpc }) {
    let pressed = false;
    let waiting = false;
    let confirmed = false;
    const report = (stage, extra = {}) => Promise.resolve(rpc.report({ stage, note: "", ...extra })).catch(() => {});
    return async (target) => {
      const control = sendControl(target);
      if (!control || confirmed) return;
      const scan = scanFields(root, dom);
      if (!sendsApplication(control, scan)) return;
      const before = snapshot(root, dom, location);
      const form = control.closest("form");
      const blocked = requiredEmpty(scan).some((r) => {
        const entry = scan.lookup.get(r.ref);
        return r.kind !== "file" && !isNoise(entry) && (!form || form.contains(entry.el)) && dom.isVisible(entry.el);
      });
      if (!pressed && !blocked) {
        pressed = true;
        await report("submitted_by_you");
      }
      if (waiting) return;
      waiting = true;
      try {
        const outcome = await awaitOutcome({ root, dom, location, wait, before, timeoutMs: PRESS_WAIT_MS });
        if (outcome.kind !== "confirmed" || confirmed) return;
        confirmed = true;
        if (!pressed) {
          pressed = true;
          await report("submitted_by_you");
        }
        await report("confirmed", { proof: { text: outcome.text, url: outcome.url } });
      } finally {
        waiting = false;
      }
    };
  }

  // The form is the person's from here: their answers feed the learner, and their own Submit press is recorded.
  function handOver(ctx, watch, cleanup = () => {}) {
    const disarm = ns.learn.arm({ root: ctx.root, win: ctx.win, rpc: ctx.rpc, dom: ctx.dom, watch, onPress: watchPresses(ctx) });
    ctx.win?.addEventListener?.("pagehide", () => {
      cleanup();
      disarm();
    }, { once: true });
    return disarm;
  }

  // Only trusted events outside the extension's own actions count as the user answering a field. The extension never presses
  // Submit or Next: it fills the step on show and hands the form over.
  async function runApply(ctx) {
    const watch = { acting: false, touched: new Set() };
    const onUser = (e) => {
      if (e.isTrusted === true && !watch.acting && e.target) watch.touched.add(e.target);
    };
    for (const type of USER_EVENTS) ctx.root.addEventListener(type, onUser, true);
    const stopWatching = () => {
      for (const type of USER_EVENTS) ctx.root.removeEventListener(type, onUser, true);
    };
    let last = "";
    const rpc = { ...ctx.rpc, report: (r) => ((last = r.stage), ctx.rpc.report(r)) };
    try {
      return await applyForm({ ...ctx, rpc }, watch);
    } finally {
      if (last !== "empty" && last !== "failed" && typeof ctx.rpc.learn === "function") handOver(ctx, watch, stopWatching);
      else stopWatching();
    }
  }

  // A page that loaded after the person pressed Submit: the confirmation, or the form again (the site sent it back).
  async function runOutcome(ctx) {
    const { root, dom, location, wait, rpc, before } = ctx;
    if (isDeniedHost(location.hostname)) return null;
    await wait.settle();
    const text = dom.visibleText(root);
    if (isConfirmation({ beforeUrl: String(before?.url ?? ""), url: location.href, beforeText: "", text })) {
      return rpc.report({ stage: "confirmed", note: "", proof: { text: confirmationSnippet(text), url: location.href } });
    }
    if (typeof rpc.learn === "function") handOver(ctx, { acting: false, touched: new Set() });
    return null;
  }

  async function applyForm(ctx, watch) {
    const { root, dom, env, wait, rpc, location, job } = ctx;
    const results = new Map();
    const missing = new Map();
    const stop = (stage, note, extra = {}) => rpc.report({ stage, note, ...extra });
    const stopHuman = (note) => stop("needs_human", note, { detail: summarize({ results, missing, empty: [] }).detail });

    if (isDeniedHost(location.hostname)) return stop("failed", "Refused: this site is on the extension's deny list.");
    await wait.settle();
    let challenge = pageChallenge(root, dom);
    if (challenge.hit) return stopHuman(challenge.note);
    const act = async (fn) => {
      watch.acting = true;
      try {
        return await fn();
      } finally {
        watch.acting = false;
      }
    };
    let scan = scanFields(root, dom);
    if (!scan.records.length || !hasApplicationForm(scan, dom)) {
      const page = understandPage(ctx);
      if (page?.note) return stop("needs_human", page.note);
      if (!page?.click) return stop("empty", scan.records.length ? NO_FORM_NOTE : "No form fields in this frame.");
      // Clicked once: a link to this posting's apply page reloads the tab and the extension starts again there.
      await act(() => env.click(page.click));
      await wait.settle();
      challenge = pageChallenge(root, dom);
      if (challenge.hit) return stopHuman(challenge.note);
      scan = scanFields(root, dom);
      if (!scan.records.length || !hasApplicationForm(scan, dom)) return stop("empty", NO_FORM_NOTE);
    }
    scan = await scanForm(root, dom, { env, wait });

    let filePromise = null;
    const getFile = () => (filePromise ??= rpc.resumeFile().catch(() => null));
    const planned = new Set();
    for (let round = 0; round < MAX_ROUNDS; round++) {
      const fresh = scan.records.filter((r) => !planned.has(r.ref));
      if (!fresh.length) break;
      fresh.forEach((r) => planned.add(r.ref));
      const plan = await rpc.plan({ job_id: job.id, url: location.href, captcha: challenge.captcha, code_gate: challenge.codeGate,
        fields: fresh });
      plan.missing.forEach((m) => missing.set(m.ref, m));
      if (plan.verdict === "alert") return stopHuman(plan.reason || "jobwatch left this application for you to fill in.");
      for (const action of orderActions(plan.fills, scan.records)) {
        let entry = scan.lookup.get(action.ref);
        if (action.action === "upload" && entry.record.kind !== "file") {
          const pick = pickFileInput(scan.records, null);
          if (!pick.record) {
            results.set(action.ref, { ref: action.ref, label: "Resume upload", required: true, status: "unconfirmed",
              reason: pick.reason });
            continue;
          }
          entry = scan.lookup.get(pick.record.ref);
        } else if (entry.record.kind === "file" && action.action !== "upload") continue;
        const { record } = entry;
        const rejected = { ref: record.ref, label: record.label, required: record.required, status: "unconfirmed",
          reason: REJECTED_FILL };
        results.set(record.ref, await act(() => applyAction(action, entry, { env, dom, getFile })).catch(() => rejected));
      }
      await wait.settle();
      challenge = pageChallenge(root, dom);
      if (challenge.hit) return stopHuman(challenge.note);
      scan = await scanForm(root, dom, { env, wait });
      recheck(results, scan);
    }

    const empty = requiredEmpty(scan);
    // Nothing planned, nothing asked and nothing required: the plan found no application here, whatever the page looked like.
    if (!results.size && !missing.size && !empty.length) return stop("empty", NO_FORM_NOTE);
    const summary = summarize({ results, missing, empty });
    return rpc.report({ stage: "filled", note: summary.note, detail: summary.detail });
  }

  async function runHarvest({ root, dom, location, rpc }) {
    if (isDeniedHost(location.hostname)) {
      return rpc.harvestHits({ engine: "", query: "", hits: [], error: "Refused: this site is on the extension's deny list." });
    }
    const res = collectResults(root, dom, location.href);
    return rpc.harvestHits({ engine: res.engine ?? "", query: res.query ?? "", hits: res.hits, error: res.error ?? "" });
  }

  ns.run = Object.freeze({ MAX_ROUNDS, PRESS_WAIT_MS, hasApplicationForm, sendsApplication, runApply, runOutcome, runHarvest });
})((globalThis.JobwatchHelper ??= {}));
