(function (ns) {
  "use strict";
  const { currentValue, isEmpty } = ns.scan;
  const { cleanLearned } = ns.messages;

  const KINDS = new Set(["text", "select", "radio", "multiselect", "checkbox"]);
  const PRIVATE_AUTOCOMPLETE = /(?:^|\s)(?:cc-|one-time-code|current-password|new-password|username)/i;
  const SUBMIT_LABEL = /\b(?:submit|apply|send)\b/i;

  const CLICK_SETTLE_MS = 250;

  const touchedBy = (entry, touched) =>
    [...touched].some((t) => entry.members.some((el) => el === t || el.contains(t)) || Boolean(entry.container?.contains(t)));
  const learnable = (record) => KINDS.has(record.kind) && record.type !== "password" && !PRIVATE_AUTOCOMPLETE.test(record.signals?.autocomplete ?? "");
  const valueKey = (entry) => JSON.stringify(currentValue(entry));

  // The entry a trusted click landed in: its own controls or container, its listbox, or the smallest wrapper around a custom
  // select (up to four levels) that holds no other field.
  function clickOwner(scan, target) {
    const entries = [...scan.lookup.values()];
    const direct = entries.filter((e) => touchedBy(e, [target]) || e.el.ownerDocument?.getElementById?.(e.el.getAttribute?.("aria-controls") ?? "")?.contains(target));
    if (direct.length) return direct.length === 1 ? direct[0] : null;
    const owners = entries.filter((e) => {
      let node = e.el.parentElement;
      for (let depth = 0; depth < 4 && node; depth++, node = node.parentElement) {
        if (!node.contains(target)) continue;
        return !entries.some((o) => o !== e && o.members.some((m) => node.contains(m)));
      }
      return false;
    });
    return owners.length === 1 ? owners[0] : null;
  }

  // The fields that hold a value now and that the user touched with their own trusted input (never the helper's writes, never a
  // value the site or an autofill put there), or whose value a trusted click inside them changed: it differs from the value at
  // hand-off (`before`) and from the value when the person first clicked there (`clicked`), so a custom select or button group
  // answered with the mouse alone. Never a password, file or hidden field. The server learns only the questions on its plain
  // allowlist (resolver.learn_block) and drops the rest.
  function collectAnswers(scan, touched, clicked = null, before = null) {
    const out = [];
    for (const record of scan.records) {
      if (!learnable(record)) continue;
      const entry = scan.lookup.get(record.ref);
      const changed = (e) => {
        const now = clicked?.has(e.el) && before?.has(e.el) ? valueKey(e) : null;
        return now !== null && before.get(e.el) !== now && clicked.get(e.el) !== now;
      };
      if (!entry || !(touchedBy(entry, touched) || changed(entry))) continue;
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

  // The fields the helper left empty: what it could not answer.
  function emptyFields(scan) {
    const out = new Set();
    for (const record of scan.records) {
      const entry = scan.lookup.get(record.ref);
      if (entry && learnable(record) && isEmpty(entry)) entry.members.forEach((el) => out.add(el));
    }
    return out;
  }

  // Sends what the user answered when they press Submit or submit the form: the fields the user's own trusted input or change
  // events changed (a click into a field the site filled is not an answer). On leaving the page, or as a draft the background
  // worker only keeps (closing the tab still sends it), a field counts only once a trusted change event committed it: half-typed
  // text in an abandoned tab is never sent. The worker accepts either only for a tab handed back to the user.
  // onPress(control) hears every trusted click and every trusted submit with its submitter, so the caller can tell the person's
  // own Submit press apart (run.js decides which press sends the application).
  function arm({ root, win, rpc, dom, watch, onPress = null }) {
    let sent = "";
    let drafted = "";
    let live = true;
    const committed = new Set();
    const edited = new Set();
    const clicked = new Map();
    const before = new Map();
    const start = ns.scan.scanFields(root, dom);
    for (const entry of start.lookup.values()) before.set(entry.el, valueKey(entry));
    const collect = (touched) => collectAnswers(ns.scan.scanFields(root, dom), touched, clicked, before);
    const send = (answers) => {
      const key = JSON.stringify(answers);
      if (!answers.length || key === sent) return;
      sent = drafted = key;
      Promise.resolve(rpc.learn(answers)).catch(() => {});
    };
    const flush = () => send(collect(edited));
    const leave = () => send(collect(committed));
    const draft = () => {
      if (!live) return;
      const answers = collect(committed);
      const key = JSON.stringify(answers);
      if (!answers.length || key === drafted || key === sent) return;
      drafted = key;
      Promise.resolve(rpc.learn(answers, true)).catch(() => {});
    };
    const onChange = (e) => {
      if (e.isTrusted !== true || watch.acting || !e.target) return;
      edited.add(e.target);
      if (e.type !== "change") return;
      committed.add(e.target);
      draft();
    };
    const note = (e) => {
      if (e.isTrusted !== true || !e.target || watch.acting || isSubmitControl(e.target)) return null;
      const owner = clickOwner(ns.scan.scanFields(root, dom), e.target);
      if (owner && !clicked.has(owner.el)) clicked.set(owner.el, valueKey(owner));
      return owner;
    };
    const press = (control) => {
      if (live && onPress && control && !watch.acting) onPress(control);
    };
    const onClick = (e) => {
      if (e.isTrusted === true && isSubmitControl(e.target)) {
        flush();
        return press(e.target);
      }
      if (e.isTrusted === true) press(e.target);
      if (note(e)) (win?.setTimeout?.bind(win) ?? setTimeout)(draft, CLICK_SETTLE_MS);
    };
    const onSubmit = (e) => {
      flush();
      if (e.isTrusted === true && e.submitter) press(e.submitter);
    };
    const listeners = [[root, "click", onClick], [root, "mousedown", note], [root, "submit", onSubmit],
      [root, "change", onChange], [root, "input", onChange], [win, "pagehide", leave]];
    for (const [target, type, fn] of listeners) target?.addEventListener?.(type, fn, true);
    return () => {
      live = false;
      for (const [target, type, fn] of listeners) target?.removeEventListener?.(type, fn, true);
    };
  }

  ns.learn = Object.freeze({ collectAnswers, emptyFields, isSubmitControl, arm });
})((globalThis.JobwatchHelper ??= {}));
