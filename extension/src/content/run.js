(function (ns) {
  "use strict";
  const { isDeniedHost } = ns.denylist;
  const { orderActions, pickFileInput } = ns.fields;
  const { collectResults } = ns.harvest;
  const { isEmpty, requiredEmpty, scanFields, scanForm } = ns.scan;
  const { applyAction } = ns.fill;
  const { awaitOutcome, decideSubmit, findApply, findNext, findSubmit, formScope, hasSubmitControl, holdsFormFrame, pageChallenge, postingClosed, snapshot, stepSignature,
    visiblePassword } = ns.gate;

  const MAX_ROUNDS = 3;
  const MAX_STEPS = 5;
  const USER_EVENTS = ["input", "change", "click"];
  const NO_FORM_NOTE = "No application form was found on the page. It may need you to click Apply first.";
  const REJECTED_FILL = "The page rejected the fill.";
  const CLEARED = "The page cleared the value after it was filled.";
  const LOGIN_NOTE = "No application form was found on the page: it asks you to sign in or create an account first.";
  const CLOSED_NOTE = "No application form was found on the page: the posting says it is closed.";
  const ACCOUNT_BLOCKER = "Not submitted because the form asks for a password, so sending it would create an account.";
  const STUCK_STEP = "The form did not move past this step after Next.";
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

  // Only the top frame of a page without an embedded form frame speaks for the page: sign-in walls, closed postings, Apply links.
  function understandPage({ root, dom, location, win }) {
    if ((win && win.top !== win) || holdsFormFrame(root, dom)) return null;
    if (visiblePassword(root, dom)) return { note: LOGIN_NOTE };
    if (postingClosed(root, dom)) return { note: CLOSED_NOTE };
    const apply = findApply(root, dom, location);
    if (!apply) return null;
    if (apply.kind === "in_page" || apply.kind === "follow") return { click: apply.el };
    if (apply.kind === "new_tab") return { note: `${NO_FORM_NOTE.split(". ")[0]}. Its Apply button opens a new tab: ${apply.url}. Open it to apply.` };
    if (isDeniedHost(apply.host)) return { note: `${NO_FORM_NOTE.split(". ")[0]}. Its Apply button leads to ${apply.host}, a site the helper never acts on.` };
    return { note: `${NO_FORM_NOTE.split(". ")[0]}. Its Apply button leads to ${apply.url}: open it to apply.` };
  }

  function summarize({ results, missing, empty, blockers }) {
    const all = [...results.values()];
    const filled = all.filter((r) => r.status === "filled").length;
    const stuck = all.filter((r) => r.status === "unconfirmed");
    const unconfirmed = stuck.map((r) => r.label || r.ref);
    const named = stuck.map((r) => (r.seen?.length ? `${r.label || r.ref} (suggestions: ${r.seen.slice(0, 5).join("; ")})` : r.label || r.ref));
    const missingLabels = [...new Set([...missing.values()].map((m) => m.label || m.ref).concat(empty.map((r) => r.label || r.ref)))];
    const parts = [`Filled ${filled} field(s).`];
    if (unconfirmed.length) parts.push(`Did not stick: ${named.join("; ")}.`);
    if (missingLabels.length) parts.push(`Needs your answer: ${missingLabels.join("; ")}.`);
    if (blockers?.length) parts.push(`Not submitted because ${blockers.join(", ")}.`);
    return { note: parts.join(" ").slice(0, 2000), detail: { filled, unconfirmed, missing: missingLabels } };
  }

  // Only trusted events outside the helper's own actions count as the user answering a field. After a hand-off the same record
  // feeds the learner, which reports the user's answers when they submit or leave.
  async function runApply(ctx) {
    const watch = { acting: false, touched: new Set() };
    const onUser = (e) => {
      if (e.isTrusted === true && !watch.acting && e.target) watch.touched.add(e.target);
    };
    for (const type of USER_EVENTS) ctx.root.addEventListener(type, onUser, true);
    let last = "";
    const rpc = { ...ctx.rpc, report: (r) => ((last = r.stage), ctx.rpc.report(r)) };
    let disarm = () => {};
    try {
      return await applyForm({ ...ctx, rpc }, watch);
    } finally {
      if (last === "needs_human" && typeof ctx.rpc.learn === "function") {
        disarm = ns.learn.arm({ root: ctx.root, win: ctx.win, rpc: ctx.rpc, dom: ctx.dom, watch });
        ctx.win?.addEventListener?.("pagehide", () => {
          for (const type of USER_EVENTS) ctx.root.removeEventListener(type, onUser, true);
          disarm();
        }, { once: true });
      } else {
        for (const type of USER_EVENTS) ctx.root.removeEventListener(type, onUser, true);
      }
    }
  }

  async function applyForm(ctx, watch) {
    const { root, dom, env, wait, rpc, location, job } = ctx;
    const results = new Map();
    const missing = new Map();
    const stop = (stage, note, extra = {}) => rpc.report({ stage, note, confirmation: false, ...extra });
    const stopHuman = (note) => stop("needs_human", note, { detail: summarize({ results, missing, empty: [] }).detail });

    if (isDeniedHost(location.hostname)) return stop("failed", "Refused: this site is on the helper's deny list.");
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
      // Clicked once: a link to this posting's apply page reloads the tab and the helper starts again there.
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
    // Each plan round covers only new fields, so permission to submit is the conjunction over every round of the run.
    let allowed = true;
    let verdict = "auto";
    const userAnswered = (m) => {
      const entry = scan.lookup.get(m.ref);
      return Boolean(entry) && !isEmpty(entry) && entry.members.some((el) => [...watch.touched].some((t) => el === t || el.contains(t)));
    };

    for (let step = 0; step < MAX_STEPS; step++) {
      for (let round = 0; round < MAX_ROUNDS; round++) {
        const fresh = scan.records.filter((r) => !planned.has(r.ref));
        if (!fresh.length) break;
        fresh.forEach((r) => planned.add(r.ref));
        const plan = await rpc.plan({ job_id: job.id, url: location.href, captcha: challenge.captcha, code_gate: challenge.codeGate, fields: fresh });
        plan.missing.forEach((m) => missing.set(m.ref, m));
        allowed = allowed && plan.submit_allowed === true && plan.missing.length === 0;
        if (verdict === "auto") verdict = plan.verdict;
        if (plan.verdict === "alert") return stopHuman(plan.reason || "Jobwatch flagged this application for you to handle.");
        for (const action of orderActions(plan.fills, scan.records)) {
          let entry = scan.lookup.get(action.ref);
          if (action.action === "upload" && entry.record.kind !== "file") {
            const pick = pickFileInput(scan.records, null);
            if (!pick.record) {
              results.set(action.ref, { ref: action.ref, label: "Resume upload", required: true, status: "unconfirmed", reason: pick.reason });
              continue;
            }
            entry = scan.lookup.get(pick.record.ref);
          } else if (entry.record.kind === "file" && action.action !== "upload") continue;
          const { record } = entry;
          const rejected = { ref: record.ref, label: record.label, required: record.required, status: "unconfirmed", reason: REJECTED_FILL };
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
      const unconfirmed = [...results.values()].filter((r) => r.status === "unconfirmed");
      const stillMissing = [...missing.values()].filter((m) => !userAnswered(m));
      const decision = decideSubmit({ submitAllowed: allowed, verdict, requiredEmpty: empty, unconfirmed, missing: stillMissing, captcha: challenge.captcha, codeGate: challenge.codeGate });
      const summary = summarize({ results, missing, empty, blockers: decision.blockers });
      await rpc.report({ stage: "filled", note: summary.note, confirmation: false, detail: summary.detail });
      if (!decision.submit) return stop("needs_human", summary.note, { detail: summary.detail });

      const anchors = new Set([...scan.records.filter((r) => r.required).map((r) => r.ref), ...[...results.values()].filter((r) => r.status === "filled").map((r) => r.ref)]);
      const form = formScope([...anchors].flatMap((ref) => scan.lookup.get(ref)?.members ?? []));
      if (!form.scope) return stop("needs_human", `${summary.note} Not submitted because ${form.reason}.`, { detail: summary.detail });
      if (visiblePassword(form.scope, dom)) return stop("needs_human", `${summary.note} ${ACCOUNT_BLOCKER}`, { detail: summary.detail });
      const submit = findSubmit(form.scope, dom);
      if (!submit) {
        const next = findNext(form.scope, dom);
        if (!next) return stop("needs_human", `${summary.note} No submit button was found.`, { detail: summary.detail });
        const before = stepSignature(root, dom, location, scan.records);
        await act(() => env.click(next));
        await wait.settle();
        challenge = pageChallenge(root, dom);
        if (challenge.hit) return stopHuman(challenge.note);
        scan = await scanForm(root, dom, { env, wait });
        if (stepSignature(root, dom, location, scan.records) === before) return stop("needs_human", `${summary.note} ${STUCK_STEP}`, { detail: summary.detail });
        continue;
      }

      const before = snapshot(root, dom, location);
      await act(() => env.click(submit));
      const outcome = await awaitOutcome({ root, dom, location, wait, before });
      if (outcome.kind === "challenge") return stopHuman(`Submitted, then ${outcome.challenge.note}`);
      const confirmed = outcome.kind === "confirmed";
      return rpc.report({
        stage: "submitted",
        confirmation: confirmed,
        proof: { text: confirmed ? outcome.text : "", url: confirmed ? outcome.url : location.href },
        note: confirmed ? "Submitted and the page confirmed it." : "Submitted, but the page showed no confirmation.",
        detail: summary.detail,
      });
    }
    return stop("needs_human", "The form had more steps than the helper handles.", { detail: summarize({ results, missing, empty: [] }).detail });
  }

  async function runHarvest({ root, dom, location, rpc }) {
    if (isDeniedHost(location.hostname)) return rpc.harvestHits({ engine: "", query: "", hits: [], error: "Refused: this site is on the helper's deny list." });
    const res = collectResults(root, dom, location.href);
    return rpc.harvestHits({ engine: res.engine ?? "", query: res.query ?? "", hits: res.hits, error: res.error ?? "" });
  }

  ns.run = Object.freeze({ MAX_ROUNDS, MAX_STEPS, hasApplicationForm, runApply, runHarvest });
})((globalThis.JobwatchHelper ??= {}));
