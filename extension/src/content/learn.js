(function (ns) {
  "use strict";
  const { currentValue } = ns.scan;
  const { cleanLearned } = ns.messages;

  const KINDS = new Set(["text", "select", "radio", "multiselect", "checkbox"]);
  const PRIVATE_AUTOCOMPLETE = /(?:^|\s)(?:cc-|one-time-code|current-password|new-password|username)/i;
  const SUBMIT_LABEL = /\b(?:submit|apply|send)\b/i;

  const touchedBy = (entry, touched) =>
    [...touched].some((t) => entry.members.some((el) => el === t || el.contains(t)) || Boolean(entry.container?.contains(t)));

  // The fields the user answered with their own input (never the helper's writes) and that hold a value now.
  function collectAnswers(scan, touched) {
    const out = [];
    for (const record of scan.records) {
      if (!KINDS.has(record.kind) || PRIVATE_AUTOCOMPLETE.test(record.signals?.autocomplete ?? "")) continue;
      const entry = scan.lookup.get(record.ref);
      if (!entry || !touchedBy(entry, touched)) continue;
      const textOf = new Map(record.options.map((o) => [o.value, o.text]));
      const values = currentValue(entry).map((v) => (record.kind === "text" ? v : textOf.get(v) ?? v));
      if (values.length) out.push({ label: record.label, kind: record.kind, options: record.options.map((o) => o.text), values });
    }
    return cleanLearned(out);
  }

  function isSubmitControl(el) {
    const control = el?.closest?.('button, input[type="submit"], input[type="button"], [role="button"]');
    if (!control) return false;
    const type = String(control.getAttribute("type") ?? "").toLowerCase();
    const text = control.tagName === "INPUT" ? control.value : control.textContent;
    return type === "submit" || SUBMIT_LABEL.test(String(text ?? ""));
  }

  // Sends what the user answered when they press Submit, submit the form, or leave the page. The background worker accepts it only
  // for a tab whose application was handed back to the user, and Jobwatch only queues it for the user's approval.
  function arm({ root, win, rpc, dom, watch }) {
    let sent = "";
    const flush = () => {
      const answers = collectAnswers(ns.scan.scanFields(root, dom), watch.touched);
      const key = JSON.stringify(answers);
      if (!answers.length || key === sent) return;
      sent = key;
      Promise.resolve(rpc.learn(answers)).catch(() => {});
    };
    const onClick = (e) => {
      if (e.isTrusted === true && isSubmitControl(e.target)) flush();
    };
    const listeners = [[root, "click", onClick], [root, "submit", flush], [win, "pagehide", flush]];
    for (const [target, type, fn] of listeners) target?.addEventListener?.(type, fn, true);
    return () => {
      for (const [target, type, fn] of listeners) target?.removeEventListener?.(type, fn, true);
    };
  }

  ns.learn = Object.freeze({ collectAnswers, isSubmitControl, arm });
})((globalThis.JobwatchHelper ??= {}));
