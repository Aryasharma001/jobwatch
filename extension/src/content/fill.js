(function (ns) {
  "use strict";
  const { collapse, foldText, looseEqual } = ns.labels;
  const { acceptsFile } = ns.fields;
  const { matchCandidates, matchOption, samePlace, foreignPlace, homePlace } = ns.options;
  const { comboDisplay, controlOptions, isLocationField, isPressed, openCombo } = ns.scan;

  const OPTION_WAIT_MS = 2500;
  const TYPEAHEAD_WAIT_MS = 5000;
  const LONG_LIST = 40;
  const CLOSE_WAIT_MS = 600;
  const DIAL = /\+\d{1,4}(?!\d)/;
  const AMBIGUOUS_PLACE = "More than one place matches your city: add your state or region to your answers.";
  const AMBIGUOUS_REGION = "More than one place matches your city and region.";
  const AMBIGUOUS = "More than one option matched.";
  const NO_MATCH = "No option matched.";
  const OTHER_PLACE = "The places offered for your city name other countries or regions: choose yours yourself.";
  const STUCK = "The choice did not stick.";
  const RETRY_PLACE = new Set([AMBIGUOUS_PLACE, AMBIGUOUS_REGION, AMBIGUOUS, NO_MATCH, OTHER_PLACE]);
  const NAME_SEEN = new Set([AMBIGUOUS_PLACE, AMBIGUOUS_REGION, AMBIGUOUS, OTHER_PLACE]);
  const MAX_QUERIES = 3;
  const MAX_SEEN = 10;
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

  function result(entry, status, reason = "", seen = []) {
    const out = { ref: entry.record.ref, label: entry.record.label, required: entry.record.required, status, reason };
    if (seen.length) out.seen = seen.slice(0, MAX_SEEN);
    return out;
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
    return controlOptions(input, dom, OPTION_SEL);
  }

  function focusedIndex(input, options) {
    const active = attr(input, "aria-activedescendant");
    return options.findIndex((o) => (active && attr(o, "id") === active) || /--is-focused(?:\s|$)/.test(attr(o, "class")));
  }

  function waitOptions(input, env, dom, ms, fits = (opts) => opts.length > 0) {
    return env.waitFor(() => {
      const opts = visibleOptions(input, dom);
      return fits(opts) ? opts : null;
    }, ms);
  }

  // Enter only once the page itself shows the wanted option as the focused one, so a wrong option is never committed.
  async function keyTo(input, chosen, env, dom) {
    if (!visibleOptions(input, dom).length) {
      openCombo(input, env);
      await waitOptions(input, env, dom, OPTION_WAIT_MS);
    }
    for (let step = 0, limit = visibleOptions(input, dom).length + 1; step <= limit; step++) {
      const options = visibleOptions(input, dom);
      const target = options.findIndex((o) => collapse(o.textContent) === chosen);
      const at = focusedIndex(input, options);
      if (target < 0 || at < 0) return;
      if (at === target) {
        env.key(input, "Enter");
        await env.tick();
        return;
      }
      env.key(input, at < target ? "ArrowDown" : "ArrowUp");
      await env.tick();
    }
  }

  function comboShows(input, text, displayOnly) {
    const shown = foldText(displayOnly ? comboDisplay(input) : comboDisplay(input) || input.value);
    return shown !== "" && shown.includes(foldText(text));
  }

  // A phone country picker may show only the dial code once chosen; every other control must show the chosen text.
  function stuck(input, target, chosen, displayOnly) {
    if (comboShows(input, chosen, displayOnly)) return true;
    const dial = DIAL.exec(chosen)?.[0];
    if (!dial || !displayOnly) return false;
    return attr(target, "aria-selected") === "true" || new RegExp(`(?:^|[^\\d+])\\${dial}(?!\\d)`).test(comboDisplay(input));
  }

  const expanded = (input) => attr(input, "aria-expanded") === "true";

  // A town's long official name that is the same town as its short one (never "Frankfurt (Oder)", another town).
  const LONG_FORMS = new Map([["frankfurt am main", "frankfurt"], ["frankfurt a m", "frankfurt"]]);
  const placeKey = (s) => foldText(s).replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const townKey = (s) => LONG_FORMS.get(placeKey(s)) ?? placeKey(s);

  function looseMatches(wanted, texts) {
    const want = placeKey(wanted);
    if (want.length < 3) return [];
    let hits = texts.flatMap((t, i) => (` ${placeKey(t)} `.includes(` ${want} `) ? [i] : []));
    if (hits.length > 1) {
      const head = townKey(String(wanted).split(",")[0]);
      hits = hits.filter((i) => townKey(String(texts[i]).split(",")[0]) === head);
    }
    return hits;
  }

  // Several suggestions for one city: keep those whose first part is the profile city and that name the profile country (or, for
  // a two-part "City, ST" suggestion, the profile region, or with no region one of the country's known regions); if several are
  // still left, keep those that also name the region.
  function inPlace(indexes, texts, context) {
    const city = townKey(context.city);
    const parts = (i) => String(texts[i]).split(",");
    const names = (i, place) => parts(i).slice(1).some((p) => samePlace(p, place));
    const away = (i) => parts(i).slice(1).some((p) => foreignPlace(p, context.country, context.region));
    const towns = indexes.filter((i) => townKey(parts(i)[0]) === city);
    let here = towns.filter((i) => names(i, context.country) && !away(i));
    if (!here.length) {
      if (towns.some(away)) return Object.assign([], { conflict: true });
      here = towns.filter((i) => parts(i).length === 2 && (context.region ? names(i, context.region) : homePlace(parts(i)[1], context.country)));
    }
    return here.length > 1 && context.region ? here.filter((i) => names(i, context.region)) : here;
  }

  // One suggestion left: never one naming another country, another country's state or (with a UK nation as the region) another
  // nation. With a region in the profile it must name the region, or the country and no other region of it; with none, it must
  // name the country, or only regions this table places in the country (an unknown place is foreign).
  function ownPlace(text, context) {
    const rest = String(text).split(",").slice(1).map((p) => p.trim()).filter(Boolean);
    const city = townKey(context.city);
    if ([...LONG_FORMS.values()].includes(city) && townKey(String(text).split(",")[0]) !== city) return false;
    if (rest.some((p) => foreignPlace(p, context.country, context.region))) return false;
    if (!rest.length) return true;
    if (context.region) {
      if (rest.some((p) => samePlace(p, context.region))) return true;
      return rest.some((p) => samePlace(p, context.country)) && !rest.some((p) => !samePlace(p, context.country) && homePlace(p, context.country));
    }
    return rest.some((p) => samePlace(p, context.country)) || rest.every((p) => homePlace(p, context.country));
  }

  function pickIndexes(text, texts, loose, context = null) {
    const strict = matchCandidates(text, texts)?.indexes ?? [];
    let hits = strict;
    if (loose && strict.length !== 1) {
      const near = looseMatches(text, texts);
      hits = near.length || !strict.length ? near : strict;
    }
    if (!loose || !context?.city || !context?.country) return hits;
    if (hits.length > 1) return inPlace(hits, texts, context);
    const kept = hits.filter((i) => ownPlace(texts[i], context));
    return kept.length || !hits.length ? kept : Object.assign([], { conflict: true });
  }

  function typeQuery(input, text, env) {
    env.setValue(input, text);
    env.dispatch(input, "input", { inputType: "insertText", data: text });
  }

  // A frame without focus fires no blur, and a menu left open would offer its options to the next control.
  async function abandon(input, env, dom, typed) {
    if (typed) {
      env.setValue(input, "");
      env.dispatch(input, "input", { inputType: "deleteContentBackward" });
    }
    for (let round = 0; round < 2; round++) {
      env.key(input, "Escape");
      env.blur(input);
      if (await env.waitFor(() => !expanded(input) && !visibleOptions(input, dom).length, CLOSE_WAIT_MS)) return;
    }
  }

  async function pickOne(input, text, env, dom, displayOnly, loose, context, state) {
    const type = (query) => {
      typeQuery(input, query, env);
      state.typed = true;
      if (!displayOnly) env.key(input, query.slice(-1));
    };
    let options = null;
    if (displayOnly || attr(input, "role") === "combobox") {
      openCombo(input, env);
      const seen = await env.waitFor(() => {
        const opts = visibleOptions(input, dom);
        return opts.length || expanded(input) ? opts : null;
      }, OPTION_WAIT_MS);
      if (seen?.length) options = seen;
      else if (seen || !displayOnly) {
        // Options that load as you type: the first letters filter a list, a place search needs the whole name.
        type(seen && !loose ? text.slice(0, 3) : text);
        options = await waitOptions(input, env, dom, displayOnly ? OPTION_WAIT_MS : TYPEAHEAD_WAIT_MS);
      }
    } else {
      env.focus(input);
      env.dispatch(input, "mousedown");
      env.click(input);
      type(text);
      options = await waitOptions(input, env, dom, TYPEAHEAD_WAIT_MS);
    }
    if (!options) return "No option list opened.";
    state.seen = [...new Set(options.map((o) => collapse(o.textContent)).filter(Boolean))];
    let indexes = pickIndexes(text, options.map((o) => o.textContent), loose, context);
    if (!indexes.length && displayOnly && options.length > LONG_LIST) {
      const before = options.length;
      type(text);
      options = (await waitOptions(input, env, dom, OPTION_WAIT_MS, (opts) => opts.length > 0 && opts.length < before)) ?? options;
      indexes = pickIndexes(text, options.map((o) => o.textContent), loose, context);
      state.seen = [...new Set(options.map((o) => collapse(o.textContent)).filter(Boolean))];
    }
    if (!indexes.length) return indexes.conflict ? OTHER_PLACE : NO_MATCH;
    if (indexes.length > 1) {
      if (!loose || !context?.city || !context?.country) return AMBIGUOUS;
      return context.region ? AMBIGUOUS_REGION : AMBIGUOUS_PLACE;
    }
    const target = options[indexes[0]];
    const chosen = collapse(target.textContent);
    env.dispatch(target, "mousedown");
    env.click(target);
    await env.tick();
    if (displayOnly && !stuck(input, target, chosen, displayOnly)) await keyTo(input, chosen, env, dom);
    env.blur(input);
    await env.tick();
    return stuck(input, target, chosen, displayOnly) ? "" : STUCK;
  }

  async function chooseOne(input, text, env, dom, displayOnly, loose = false, context = null) {
    const state = { typed: false, seen: [] };
    let problem = "The choice was interrupted.";
    try {
      problem = await pickOne(input, text, env, dom, displayOnly, loose, context, state);
      return { problem, seen: NAME_SEEN.has(problem) ? state.seen : [] };
    } finally {
      if (problem) await abandon(input, env, dom, state.typed);
    }
  }

  // After the city alone: the plan's own ordered queries, then "City, Region", each typed afresh and scored by the same rules.
  function placeQueries(value, context) {
    if (!context?.city) return [];
    const given = Array.isArray(context.queries) ? context.queries.map((q) => collapse(q)) : [];
    const own = context.region ? [`${collapse(context.city)}, ${collapse(context.region)}`] : [];
    return [...new Set([...given, ...own])].filter((q) => q && foldText(q) !== foldText(value)).slice(0, MAX_QUERIES);
  }

  // A choice that did not take is tried once more; a place that stays ambiguous is searched again with more of the address.
  async function chooseValue(input, value, env, dom, displayOnly, loose, context) {
    let got = await chooseOne(input, value, env, dom, displayOnly, loose, context);
    if (got.problem === STUCK) got = await chooseOne(input, value, env, dom, displayOnly, loose, context);
    if (!loose || !RETRY_PLACE.has(got.problem)) return got;
    for (const query of placeQueries(value, context)) {
      const next = await chooseOne(input, query, env, dom, displayOnly, loose, context);
      if (!next.problem) return next;
    }
    return got;
  }

  async function fillCombobox(entry, wanted, env, dom, context = null) {
    const values = (Array.isArray(wanted) ? wanted : [wanted]).map((v) => String(v ?? "")).filter(Boolean);
    if (!values.length) return result(entry, "unconfirmed", "No value to choose.");
    const displayOnly = entry.record.kind !== "text";
    const loose = !displayOnly && isLocationField(entry.record);
    for (const v of values) {
      const { problem, seen } = await chooseValue(entry.el, v, env, dom, displayOnly, loose, context);
      if (problem) return result(entry, "unconfirmed", problem, seen);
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
    if (record.type === "combobox") return fillCombobox(entry, record.kind === "text" ? action.value ?? pick : pick, env, dom, action.context ?? null);
    if (record.kind === "select" || record.kind === "multiselect") return fillSelect(entry, pick, env);
    return fillText(entry, action.value, env);
  }

  ns.fill = Object.freeze({ wantsChecked, hasUserValue, typeText, fillText, fillSelect, visibleOptions, fillCombobox, setChecked, chooseRadio, checkGroup, pressButton, uploadFile, applyAction });
})((globalThis.JobwatchHelper ??= {}));
