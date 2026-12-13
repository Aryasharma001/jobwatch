(function (ns) {
  "use strict";
  const { collapse, foldText, looseEqual } = ns.labels;
  const { acceptsFile } = ns.fields;
  const { matchCandidates, matchOption } = ns.options;
  const { comboDisplay, isLocationField, isPressed } = ns.scan;

  const OPTION_WAIT_MS = 2500;
  const TYPEAHEAD_WAIT_MS = 5000;
  const OPTION_SEL = '[role="option"], .dropdown-location';
  const FALSE_WORDS = /^(?:false|no|0|off|unchecked|uncheck)$/i;

  const attr = (el, name) => (el?.getAttribute ? el.getAttribute(name) : null) ?? "";

  function valueMatches(actual, wanted, type) {
    if (actual === wanted || collapse(actual) === collapse(wanted)) return true;
    if (type === "tel") {
      const digits = (s) => String(s ?? "").replace(/\D+/g, "");
      return digits(actual) !== "" && digits(actual).endsWith(digits(wanted).replace(/^0+/, ""));
    }
    return looseEqual(actual, wanted);
  }

  function result(entry, status, reason = "") {
    return { ref: entry.record.ref, label: entry.record.label, required: entry.record.required, status, reason };
  }

  function wantsChecked(value) {
    if (value === false || value === null) return false;
    return !FALSE_WORDS.test(String(value ?? "true").trim());
  }

  function hasUserValue(entry) {
    const { record, el, members } = entry;
    if (record.kind === "checkbox") return false;
    if (record.type === "buttons") return members.some(isPressed);
    if (record.kind === "radio") return members.some((m) => m.checked && !m.hasAttribute?.("checked"));
    if (record.kind === "file") return Boolean(el.files && el.files.length);
    if (record.type === "combobox") return Boolean(comboDisplay(el) || collapse(el.value));
    if (el.tagName?.toLowerCase() === "select") {
      const opts = el.options ? [...el.options] : [];
      const def = opts.find((o) => o.hasAttribute?.("selected")) ?? opts[0];
      return Boolean(el.value) && el.value !== (def?.value ?? "");
    }
    const v = collapse(el.value);
    return v !== "" && v !== collapse(attr(el, "value"));
  }

  async function typeText(el, value, env) {
    env.focus(el);
    env.setValue(el, value);
    env.dispatch(el, "input", { inputType: "insertText", data: value });
    env.dispatch(el, "change");
    env.blur(el);
    await env.tick();
  }

  async function fillText(entry, value, env) {
    const type = String(attr(entry.el, "type")).toLowerCase();
    let text = String(value ?? "");
    // A number input drops any value that is not a plain number, so a formatted phone number goes in as its digits.
    if (type === "number") text = /^-?\d+(?:\.\d+)?$/.test(text.trim()) ? text.trim() : text.replace(/\D+/g, "");
    if (type === "number" && !text) return result(entry, "unconfirmed", "The field takes a number only.");
    await typeText(entry.el, text, env);
    if (valueMatches(entry.el.value, text, type)) return result(entry, "filled");
    return result(entry, "unconfirmed", "The page did not keep the value.");
  }

  async function fillSelect(entry, wanted, env) {
    const el = entry.el;
    const opts = el.options ? [...el.options] : [...el.querySelectorAll("option")];
    const values = Array.isArray(wanted) ? wanted : [wanted];
    const texts = opts.map((o) => o.textContent);
    const picked = values.map((w) => opts.find((o) => o.value === String(w)) ?? opts[matchOption(w, texts)?.index]).filter(Boolean);
    if (picked.length !== values.length || !picked.length) return result(entry, "unconfirmed", "No matching option.");
    env.focus(el);
    if (entry.record.kind === "multiselect") for (const o of picked) o.selected = true;
    else env.setValue(el, picked[0].value);
    env.dispatch(el, "input");
    env.dispatch(el, "change");
    env.blur(el);
    await env.tick();
    const ok = entry.record.kind === "multiselect" ? picked.every((o) => o.selected) : el.value === picked[0].value;
    return ok ? result(entry, "filled") : result(entry, "unconfirmed", "The page did not keep the option.");
  }

  function visibleOptions(input, dom) {
    const ids = ["aria-controls", "aria-owns"].map((k) => attr(input, k)).filter(Boolean);
    for (const id of ids) {
      const box = dom.getById(id);
      const opts = box ? [...box.querySelectorAll(OPTION_SEL)].filter((o) => dom.isVisible(o)) : [];
      if (opts.length) return opts;
    }
    let node = input.parentElement;
    for (let depth = 0; depth < 4 && node; depth++, node = node.parentElement) {
      const opts = [...node.querySelectorAll(OPTION_SEL)].filter((o) => dom.isVisible(o));
      if (opts.length) return opts;
    }
    return [...dom.root.querySelectorAll(OPTION_SEL)].filter((o) => dom.isVisible(o));
  }

  function comboShows(input, text, displayOnly) {
    const shown = foldText(displayOnly ? comboDisplay(input) : comboDisplay(input) || input.value);
    return shown !== "" && shown.includes(foldText(text));
  }

  function looseMatches(wanted, texts) {
    const key = (s) => foldText(s).replace(/[^\p{L}\p{N}]+/gu, " ").trim();
    const want = key(wanted);
    if (want.length < 3) return [];
    let hits = texts.flatMap((t, i) => (` ${key(t)} `.includes(` ${want} `) ? [i] : []));
    if (hits.length > 1) {
      const head = key(String(wanted).split(",")[0]);
      hits = hits.filter((i) => key(String(texts[i]).split(",")[0]) === head);
    }
    return hits;
  }

  function pickIndexes(text, texts, loose) {
    const strict = matchCandidates(text, texts)?.indexes ?? [];
    if (!loose || strict.length === 1) return strict;
    const near = looseMatches(text, texts);
    return near.length || !strict.length ? near : strict;
  }

  async function dropTyped(input, env) {
    env.setValue(input, "");
    env.dispatch(input, "input", { inputType: "deleteContentBackward" });
    env.blur(input);
    await env.tick();
  }

  async function chooseOne(input, text, env, dom, displayOnly, loose = false) {
    env.focus(input);
    env.dispatch(input, "mousedown");
    env.click(input);
    env.setValue(input, text);
    env.dispatch(input, "input", { inputType: "insertText", data: text });
    if (!displayOnly) env.key(input, text.slice(-1));
    const options = await env.waitFor(() => {
      const opts = visibleOptions(input, dom);
      return opts.length ? opts : null;
    }, displayOnly ? OPTION_WAIT_MS : TYPEAHEAD_WAIT_MS);
    const fail = async (reason) => {
      if (!displayOnly) await dropTyped(input, env);
      return reason;
    };
    if (!options) return fail("No option list opened.");
    const indexes = pickIndexes(text, options.map((o) => o.textContent), loose);
    if (!indexes.length) return fail("No option matched.");
    if (indexes.length > 1) return fail("More than one option matched.");
    const index = indexes[0];
    const chosen = collapse(options[index].textContent);
    env.dispatch(options[index], "mousedown");
    env.click(options[index]);
    await env.tick();
    if (displayOnly && !comboShows(input, chosen, displayOnly) && index === 0) {
      env.key(input, "ArrowDown");
      env.key(input, "Enter");
      await env.tick();
    }
    env.blur(input);
    await env.tick();
    if (comboShows(input, chosen, displayOnly)) return "";
    return fail("The choice did not stick.");
  }

  async function fillCombobox(entry, wanted, env, dom) {
    const values = (Array.isArray(wanted) ? wanted : [wanted]).map((v) => String(v ?? "")).filter(Boolean);
    if (!values.length) return result(entry, "unconfirmed", "No value to choose.");
    const displayOnly = entry.record.kind !== "text";
    const loose = !displayOnly && isLocationField(entry.record);
    for (const v of values) {
      const problem = await chooseOne(entry.el, v, env, dom, displayOnly, loose);
      if (problem) return result(entry, "unconfirmed", problem);
    }
    return result(entry, "filled");
  }

  async function setChecked(el, want, env) {
    if (Boolean(el.checked) !== want) {
      env.click(el);
      await env.tick();
    }
    return Boolean(el.checked) === want;
  }

  function memberIndex(entry, wanted) {
    const opts = entry.record.options;
    let i = opts.findIndex((o) => o.value === String(wanted));
    if (i < 0) i = matchOption(wanted, opts.map((o) => o.text))?.index ?? -1;
    return i;
  }

  async function chooseRadio(entry, wanted, env) {
    const i = memberIndex(entry, wanted);
    if (i < 0) return result(entry, "unconfirmed", "No matching choice.");
    const ok = await setChecked(entry.members[i], true, env);
    return ok ? result(entry, "filled") : result(entry, "unconfirmed", "The choice did not stick.");
  }

  async function checkGroup(entry, wanted, env) {
    const values = Array.isArray(wanted) ? wanted : [wanted];
    for (const w of values) {
      const i = memberIndex(entry, w);
      if (i < 0) return result(entry, "unconfirmed", "No matching choice.");
      if (!(await setChecked(entry.members[i], true, env))) return result(entry, "unconfirmed", "The choice did not stick.");
    }
    return result(entry, "filled");
  }

  async function pressButton(entry, wanted, env) {
    const i = memberIndex(entry, wanted);
    if (i < 0) return result(entry, "unconfirmed", "No matching choice.");
    const b = entry.members[i];
    if (!isPressed(b)) {
      env.click(b);
      await env.tick();
    }
    return isPressed(b) ? result(entry, "filled") : result(entry, "unconfirmed", "The page shows no selected state.");
  }

  async function uploadFile(entry, file, env) {
    const el = entry.el;
    if (!file) return result(entry, "unconfirmed", "No resume file available.");
    if (!acceptsFile(entry.record.accept, file)) return result(entry, "unconfirmed", `The field does not accept ${file.type || file.name}.`);
    env.assignFiles(el, [file]);
    env.dispatch(el, "input");
    env.dispatch(el, "change");
    await env.tick();
    return el.files?.[0]?.name === file.name ? result(entry, "filled") : result(entry, "unconfirmed", "The file did not attach.");
  }

  async function applyAction(action, entry, { env, dom, getFile }) {
    const { record } = entry;
    if (hasUserValue(entry)) return result(entry, "kept", "Already has a value.");
    const pick = action.option_value ?? action.value;
    if (record.kind === "file") return uploadFile(entry, await getFile(), env);
    if (record.type === "buttons") return pressButton(entry, pick, env);
    if (record.kind === "radio") return chooseRadio(entry, pick, env);
    if (record.kind === "checkbox" && entry.members.length > 1) return checkGroup(entry, pick, env);
    if (record.kind === "checkbox") {
      const ok = await setChecked(entry.el, wantsChecked(action.value ?? action.option_value), env);
      return ok ? result(entry, "filled") : result(entry, "unconfirmed", "The checkbox did not change.");
    }
    if (record.type === "combobox") return fillCombobox(entry, record.kind === "text" ? action.value ?? pick : pick, env, dom);
    if (record.kind === "select" || record.kind === "multiselect") return fillSelect(entry, pick, env);
    return fillText(entry, action.value, env);
  }

  ns.fill = Object.freeze({ wantsChecked, hasUserValue, typeText, fillText, fillSelect, visibleOptions, fillCombobox, setChecked, chooseRadio, checkGroup, pressButton, uploadFile, applyAction });
})((globalThis.JobwatchHelper ??= {}));
