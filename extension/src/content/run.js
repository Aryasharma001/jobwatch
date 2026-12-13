(function (ns) {
  "use strict";
  const { isDeniedHost } = ns.denylist;
  const { orderActions, pickFileInput } = ns.fields;
  const { collectResults } = ns.harvest;
  const { isEmpty, requiredEmpty, scanFields } = ns.scan;
  const { applyAction } = ns.fill;
  const { awaitOutcome, decideSubmit, findNext, findSubmit, formScope, pageChallenge, snapshot } = ns.gate;

  const MAX_ROUNDS = 3;
  const MAX_STEPS = 5;
  const USER_EVENTS = ["input", "change", "click"];

  function summarize({ results, missing, empty, blockers }) {
    const all = [...results.values()];
    const filled = all.filter((r) => r.status === "filled").length;
    const unconfirmed = all.filter((r) => r.status === "unconfirmed").map((r) => r.label || r.ref);
    const missingLabels = [...new Set([...missing.values()].map((m) => m.label || m.ref).concat(empty.map((r) => r.label || r.ref)))];
    const parts = [`Filled ${filled} field(s).`];
    if (unconfirmed.length) parts.push(`Did not stick: ${unconfirmed.join("; ")}.`);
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
    let scan = scanFields(root, dom);
    if (!scan.records.length) return stop("empty", "No form fields in this frame.");

    let filePromise = null;
    const getFile = () => (filePromise ??= rpc.resumeFile().catch(() => null));
    const planned = new Set();
    const act = async (fn) => {
      watch.acting = true;
      try {
        return await fn();
      } finally {
        watch.acting = false;
      }
    };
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
          results.set(entry.record.ref, await act(() => applyAction(action, entry, { env, dom, getFile })));
        }
        await wait.settle();
        challenge = pageChallenge(root, dom);
        if (challenge.hit) return stopHuman(challenge.note);
        scan = scanFields(root, dom);
      }

      const empty = requiredEmpty(scan);
      const unconfirmed = [...results.values()].filter((r) => r.status === "unconfirmed");
      const stillMissing = [...missing.values()].filter((m) => !userAnswered(m));
      const decision = decideSubmit({ submitAllowed: allowed, verdict, requiredEmpty: empty, unconfirmed, missing: stillMissing, captcha: challenge.captcha, codeGate: challenge.codeGate });
      const summary = summarize({ results, missing, empty, blockers: decision.blockers });
      await rpc.report({ stage: "filled", note: summary.note, confirmation: false, detail: summary.detail });
      if (!decision.submit) return stop("needs_human", summary.note, { detail: summary.detail });

      const anchors = new Set([...scan.records.filter((r) => r.required).map((r) => r.ref), ...[...results.values()].filter((r) => r.status === "filled").map((r) => r.ref)]);
      const form = formScope([...anchors].flatMap((ref) => scan.lookup.get(ref)?.members ?? []));
      if (!form.scope) return stop("needs_human", `${summary.note} Not submitted because ${form.reason}.`, { detail: summary.detail });
      const submit = findSubmit(form.scope, dom);
      if (!submit) {
        const next = findNext(form.scope, dom);
        if (!next) return stop("needs_human", `${summary.note} No submit button was found.`, { detail: summary.detail });
        await act(() => env.click(next));
        await wait.settle();
        challenge = pageChallenge(root, dom);
        if (challenge.hit) return stopHuman(challenge.note);
        scan = scanFields(root, dom);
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

  ns.run = Object.freeze({ MAX_ROUNDS, MAX_STEPS, runApply, runHarvest });
})((globalThis.JobwatchHelper ??= {}));
