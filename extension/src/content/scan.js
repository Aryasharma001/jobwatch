(function (ns) {
  "use strict";
  const { collapse, firstNonEmpty, foldText, isRequired, normalizeLabel } = ns.labels;
  const { classify, exclusionReason, isFillableInputType, makeRef } = ns.fields;

  const CONTROL_TAGS = new Set(["input", "select", "textarea", "button"]);
  const SKIP_TEXT_TAGS = new Set(["select", "option", "textarea", "script", "style", "template", "svg", "noscript"]);
  const HEADING_TAGS = new Set(["h1", "h2", "h3", "h4", "h5", "h6"]);
  const BLOCK_TAGS = new Set(["br", "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"]);
  const LABELISH_CLASS = /(?:^|[\s_-])(?:label|question|title|prompt)(?:$|[\s_-])/i;
  const PRESSED_CLASS = /(?:^|[\s_-])(?:active|selected|checked|pressed|is-on)(?:$|[\s_-])/i;
  const AUTOMATION_ATTRS = ["data-automation-id", "data-qa", "data-testid", "data-test", "data-field"];
  const MAX_AUTOMATION = 80;
  const MAX_OPTIONS = 300;
  const MAX_OPTION_TEXT = 120;
  const MAX_PAYLOAD = 200_000;
  const PROBE_WAIT_MS = 700;
  const PROBE_BUDGET_MS = 12_000;
  const OPTION_SEL = '[role="option"]';
  const TYPEAHEAD_RESULTS = ".dropdown-results, .dropdown-location";
  const DISPLAY_STOP = `[role="listbox"], ${OPTION_SEL}, .dropdown-container, ${TYPEAHEAD_RESULTS}`;
  const TICK_WORDS = new Set(["yes", "ok", "okay", "i", "do", "hereby", "have", "read", "and", "agree", "agreed", "accept", "accepted",
    "acknowledge", "acknowledged", "confirm", "confirmed", "consent", "understand", "understood"]);
  const TICK_KEY = /^(?:yes|ok|okay|agreed?|accept(?:ed)?|acknowledged?|confirm(?:ed)?|consent|understand|understood)$/;
  const LOCATION_LABEL = /^(?:current |your |preferred )?(?:location|city|town)\b/i;
  const LOCATION_KEY = /(?:^|[^a-z])(?:location|city)(?:[^a-z]|$)/i;
  const LOCATION_AUTOCOMPLETE = /\b(?:address-level[12]|street-address|address-line\d)\b/i;
  const EXAMPLE_TEXT = /^\s*(?:e\.?\s?g\b\.?|ex(?:ample)?\s*[:.]|for example\b|i\.e\.)/i;
  const AUTOCOMPLETE_LABELS = {
    "given-name": "First name", "additional-name": "Middle name", "family-name": "Last name", name: "Full name", email: "Email",
    tel: "Phone", "tel-national": "Phone", organization: "Company", "organization-title": "Job title", "street-address": "Address",
    "address-line1": "Address", "address-level1": "State or region", "address-level2": "City", "postal-code": "Postal code",
    country: "Country", "country-name": "Country", url: "Website",
  };
  const COMMON_TOKEN_SHARE = 0.85;
  const COMMON_TOKEN_MIN_FIELDS = 4;
  const MAX_TEXT_BEFORE = 80;
  const MAX_SHADOW_ROOTS = 50;
  const probed = new WeakMap();

  const tag = (el) => String(el?.tagName ?? "").toLowerCase();
  const attr = (el, name) => (el?.getAttribute ? el.getAttribute(name) : null) ?? "";
  const has = (el, name) => Boolean(el?.hasAttribute?.(name));
  const automationOf = (el) => AUTOMATION_ATTRS.map((a) => collapse(attr(el, a))).find(Boolean)?.slice(0, MAX_AUTOMATION) ?? "";

  // A short agreement made only of generic words ("Yes, I agree", "I have read and agree") does not say what is agreed to.
  function isGenericTick(label) {
    const words = foldText(label).split(/[^\p{L}]+/u).filter(Boolean);
    return words.length > 0 && words.length <= 5 && words.every((w) => TICK_WORDS.has(w)) && words.some((w) => TICK_KEY.test(w));
  }

  function textOf(el) {
    let out = "";
    const visit = (node) => {
      if (node.nodeType === 3) {
        out += node.textContent;
        return;
      }
      if (node.nodeType !== 1) return;
      const t = tag(node);
      if (SKIP_TEXT_TAGS.has(t) || t === "input" || attr(node, "role") === "listbox") return;
      for (const child of node.childNodes) visit(child);
      if (BLOCK_TAGS.has(t)) out += " ";
    };
    visit(el);
    return collapse(out);
  }

  function isHiddenInput(el) {
    return tag(el) === "input" && String(attr(el, "type")).toLowerCase() === "hidden";
  }

  function containsControl(el, except) {
    const stack = [...el.children];
    while (stack.length) {
      const n = stack.pop();
      if (except.has(n)) continue;
      if (CONTROL_TAGS.has(tag(n)) && !isHiddenInput(n)) return true;
      stack.push(...n.children);
    }
    return false;
  }

  function closest(el, pred) {
    for (let n = el; n; n = n.parentElement) if (pred(n)) return n;
    return null;
  }

  function isLabelish(el) {
    const t = tag(el);
    return t === "label" || t === "legend" || HEADING_TAGS.has(t) || LABELISH_CLASS.test(attr(el, "class"));
  }

  function labelBlockText(labelEl) {
    const queue = [...labelEl.children];
    while (queue.length) {
      const n = queue.shift();
      if (LABELISH_CLASS.test(attr(n, "class")) && !containsControl(n, new Set())) return textOf(n);
      queue.push(...n.children);
    }
    return textOf(labelEl);
  }

  function nearbyLabel(el, members = [el]) {
    const own = new Set(members);
    let node = el;
    for (let depth = 0; depth < 5 && node.parentElement; depth++) {
      const parent = node.parentElement;
      const siblings = [...parent.children];
      for (let i = siblings.indexOf(node) - 1; i >= 0; i--) {
        const sib = siblings[i];
        if (isHiddenInput(sib)) continue;
        if (CONTROL_TAGS.has(tag(sib)) || containsControl(sib, own)) break;
        if (tag(sib) === "label" && attr(sib, "for")) continue;
        const text = isLabelish(sib) ? textOf(sib) : "";
        if (text) return text;
      }
      if (tag(parent) === "fieldset" || tag(parent) === "form" || containsControl(parent, own)) break;
      node = parent;
    }
    return "";
  }

  function fieldsetOf(el) {
    return closest(el.parentElement, (n) => tag(n) === "fieldset");
  }

  function legendText(fs) {
    const legend = fs ? [...fs.children].find((c) => tag(c) === "legend") : null;
    return legend ? textOf(legend) : "";
  }

  function ownLegend(members) {
    const fs = fieldsetOf(members[0]);
    return fs && !containsControl(fs, new Set(members)) ? legendText(fs) : "";
  }

  function textForIds(ids, ctx) {
    return collapse(String(ids).split(/\s+/).filter(Boolean).map((x) => (ctx.byId.get(x) ? textOf(ctx.byId.get(x)) : "")).join(" "));
  }

  function labelSignals(el, ctx) {
    const id = attr(el, "id");
    const forLabel = id && ctx.labelsFor.get(id) ? textOf(ctx.labelsFor.get(id)) : "";
    const wrapEl = closest(el.parentElement, (n) => tag(n) === "label");
    const wrap = wrapEl ? labelBlockText(wrapEl) : "";
    const viaLabels = el.labels ? collapse([...el.labels].map((l) => labelBlockText(l)).join(" ")) : "";
    const labelledby = textForIds(attr(el, "aria-labelledby"), ctx);
    return {
      for: forLabel,
      wrap,
      labels: viaLabels,
      labelledby,
      ariaLabel: collapse(attr(el, "aria-label")),
      nearby: forLabel || wrap || viaLabels || labelledby ? "" : nearbyLabel(el),
      placeholder: collapse(attr(el, "placeholder")),
      legend: legendText(fieldsetOf(el)),
    };
  }

  function optionText(el, ctx) {
    const id = attr(el, "id");
    if (id && ctx.labelsFor.get(id)) return normalizeLabel(textOf(ctx.labelsFor.get(id)));
    const wrapEl = closest(el.parentElement, (n) => tag(n) === "label");
    if (wrapEl && !containsControl(wrapEl, new Set([el]))) return normalizeLabel(textOf(wrapEl));
    return normalizeLabel(textForIds(attr(el, "aria-labelledby"), ctx) || attr(el, "aria-label") || attr(el, "value"));
  }

  function comboListbox(el, ctx) {
    for (const key of ["aria-controls", "aria-owns"]) {
      const target = ctx.byId.get(attr(el, key));
      if (target) return target;
    }
    const self = new Set([el]);
    let node = el.parentElement;
    for (let depth = 0; depth < 4 && node; depth++, node = node.parentElement) {
      if (containsControl(node, self)) break;
      const box = node.querySelector('[role="listbox"]');
      if (box) return box;
    }
    return null;
  }

  function listOptions(container) {
    return container ? [...container.querySelectorAll('[role="option"]')] : [];
  }

  function clipText(text) {
    if (text.length <= MAX_OPTION_TEXT) return text;
    const cut = text.slice(0, MAX_OPTION_TEXT);
    const space = cut.lastIndexOf(" ");
    return space > MAX_OPTION_TEXT / 2 ? cut.slice(0, space) : cut;
  }

  function capOptions(list) {
    return { options: list.slice(0, MAX_OPTIONS).map((o) => ({ value: o.value, text: clipText(o.text) })), truncated: list.length > MAX_OPTIONS };
  }

  function selectOptions(el) {
    const opts = el.options ? [...el.options] : [...el.querySelectorAll("option")];
    return opts.map((o) => ({ value: o.value ?? attr(o, "value"), text: collapse(o.textContent) })).filter((o) => o.value !== "");
  }

  function isTypeahead(el) {
    if (attr(el, "data-qa") === "location-input" || attr(el, "class").split(/\s+/).includes("location-input")) return true;
    return Boolean(el.parentElement?.querySelector(TYPEAHEAD_RESULTS));
  }

  function isLocationField(record) {
    const s = record.signals ?? {};
    return LOCATION_LABEL.test(record.label ?? "") || LOCATION_KEY.test(`${s.id ?? ""} ${s.name ?? ""}`) || LOCATION_AUTOCOMPLETE.test(s.autocomplete ?? "");
  }

  function requiredClasses(el, labelEls) {
    const out = [attr(el, "class")];
    for (const l of labelEls) if (l) out.push(attr(l, "class"), ...[...l.querySelectorAll("*")].map((d) => attr(d, "class")));
    const own = new Set([el]);
    let node = el.parentElement;
    for (let depth = 0; depth < 3 && node && !containsControl(node, own); depth++, node = node.parentElement) out.push(attr(node, "class"));
    return out;
  }

  function buttonGroupMembers(el) {
    if (attr(el, "role") === "radiogroup") {
      const radios = [...el.querySelectorAll('[role="radio"]')];
      return radios.length >= 2 ? radios : null;
    }
    const kids = [...el.children];
    if (kids.length < 2 || kids.length > 8) return null;
    const ok = kids.every((k) => {
      const text = collapse(k.textContent);
      return tag(k) === "button" && String(attr(k, "type")).toLowerCase() === "button" && text.length > 0 && text.length <= 40;
    });
    return ok ? kids : null;
  }

  const nameTokens = (s) => String(s ?? "").replace(/(\p{Ll})(\p{Lu})/gu, "$1 $2").toLowerCase().split(/[^\p{L}]+/u).filter((t) => t.length > 1);

  // Tokens that nearly every field's name or id carries ("applicant", "answers", "attributes") say nothing about any one field.
  function commonTokens(order) {
    const sets = order.filter(({ el }) => ["input", "select", "textarea"].includes(tag(el)) && !isHiddenInput(el) && (attr(el, "name") || attr(el, "id")))
      .map(({ el }) => new Set([...nameTokens(attr(el, "name")), ...nameTokens(attr(el, "id"))]));
    if (sets.length < COMMON_TOKEN_MIN_FIELDS) return new Set();
    const counts = new Map();
    for (const set of sets) for (const t of set) counts.set(t, (counts.get(t) ?? 0) + 1);
    return new Set([...counts].filter(([, n]) => n / sets.length >= COMMON_TOKEN_SHARE).map(([t]) => t));
  }

  function nameLabel(el, common) {
    for (const source of [attr(el, "name"), attr(el, "id")]) {
      const words = nameTokens(source).filter((t) => !common.has(t));
      if (words.length) return `${words[0][0].toUpperCase()}${words.join(" ").slice(1)}`;
    }
    return "";
  }

  function autocompleteLabel(el) {
    return AUTOCOMPLETE_LABELS[String(attr(el, "autocomplete")).toLowerCase().trim().split(/\s+/).pop()] ?? "";
  }

  const usefulPlaceholder = (text) => (EXAMPLE_TEXT.test(text) ? "" : text);

  // Wording the page put right before the field with no label element: text in the same parent, or the table cell to its left.
  function textBefore(el) {
    const parent = el.parentElement;
    if (!parent) return "";
    const nodes = parent.childNodes;
    let out = "";
    for (let i = [...nodes].indexOf(el) - 1; i >= 0; i--) {
      const n = nodes[i];
      if (n.nodeType === 3) out = `${n.textContent} ${out}`;
      else if (n.nodeType === 1) {
        if (CONTROL_TAGS.has(tag(n)) || tag(n) === "br" || containsControl(n, new Set())) break;
        out = `${textOf(n)} ${out}`;
      }
    }
    let text = collapse(out);
    if (!text) {
      const cell = closest(parent, (n) => tag(n) === "td");
      const row = cell?.parentElement;
      const cells = row ? [...row.children] : [];
      const prev = cells[cells.indexOf(cell) - 1];
      if (prev && ["td", "th"].includes(tag(prev)) && !containsControl(prev, new Set()) && !containsControl(cell, new Set([el]))) text = textOf(prev);
    }
    return text.length <= MAX_TEXT_BEFORE ? text : "";
  }

  function sectionOf(el) {
    for (let node = el; node.parentElement; node = node.parentElement) {
      const siblings = [...node.parentElement.children];
      for (let i = siblings.indexOf(node) - 1; i >= 0; i--) {
        const sib = siblings[i];
        if (HEADING_TAGS.has(tag(sib)) || attr(sib, "role") === "heading") return textOf(sib);
      }
    }
    return "";
  }

  function collect(root) {
    const byId = new Map();
    const labelsFor = new Map();
    const order = [];
    let shadows = 0;
    const visit = (el, path) => {
      const t = tag(el);
      const id = attr(el, "id");
      if (id && !byId.has(id)) byId.set(id, el);
      if (t === "label" && attr(el, "for") && !labelsFor.has(attr(el, "for"))) labelsFor.set(attr(el, "for"), el);
      order.push({ el, path });
      if (SKIP_TEXT_TAGS.has(t)) return;
      [...el.children].forEach((child, i) => visit(child, path ? `${path}.${i}` : String(i)));
      // Fields inside web components live in their open shadow roots, within the same bound the CAPTCHA check uses.
      if (el.shadowRoot?.children && shadows < MAX_SHADOW_ROOTS) {
        shadows++;
        [...el.shadowRoot.children].forEach((child, i) => visit(child, `${path}.s${i}`));
      }
    };
    visit(root, "");
    return { byId, labelsFor, order };
  }

  function commonAncestor(members) {
    let node = members[0].parentElement;
    while (node && !members.every((m) => node.contains(m))) node = node.parentElement;
    return node;
  }

  function offscreen(rect) {
    return rect.x + rect.width <= 0 || rect.y + rect.height <= 0 || rect.x >= 10000 || rect.y >= 100000;
  }

  function inputGroups(order) {
    const groups = new Map();
    for (const { el } of order) {
      if (tag(el) !== "input" || has(el, "disabled") || !attr(el, "name")) continue;
      const type = String(attr(el, "type")).toLowerCase();
      if (type !== "radio" && type !== "checkbox") continue;
      const key = `${type}:${attr(el, "name")}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(el);
    }
    return groups;
  }

  function scanFields(root, dom) {
    const ctx = collect(root);
    const records = [];
    const lookup = new Map();
    const excluded = [];
    const taken = new Set();
    const grouped = new Set();
    const groups = inputGroups(ctx.order);
    const common = commonTokens(ctx.order);

    const push = (cls, info) => {
      const first = info.members[0];
      const ref = makeRef(info.refParts, taken);
      taken.add(ref);
      const reason = exclusionReason({
        name: info.signals.name, id: info.signals.id, className: attr(first, "class"), label: info.label,
        autocomplete: info.signals.autocomplete, kind: cls.kind,
        visible: info.members.some((m) => dom.isVisible(m)), offscreen: offscreen(dom.rect(first)),
        ariaHidden: info.members.every((m) => closest(m, (n) => attr(n, "aria-hidden") === "true")), tabindex: attr(first, "tabindex") || null,
      });
      if (reason) {
        excluded.push({ ref, reason });
        return;
      }
      const capped = capOptions(info.options);
      const record = {
        ref, label: normalizeLabel(info.label), signals: info.signals, kind: cls.kind, type: cls.type,
        required: info.required, options: capped.options, accept: info.accept ?? "", multiple: info.multiple,
      };
      if (capped.truncated) record.truncated = true;
      records.push(record);
      lookup.set(ref, { record, el: first, members: info.members, container: info.container ?? null });
    };

    const signalsFor = (s, label, extra) => ({
      label: normalizeLabel(label), aria: normalizeLabel(s.labelledby || s.ariaLabel), placeholder: s.placeholder ?? "",
      name: "", id: "", autocomplete: "", legend: normalizeLabel(s.legend), section: "", automation: "", ...extra,
    });

    for (const { el, path } of ctx.order) {
      if (grouped.has(el)) continue;
      const t = tag(el);
      const section = () => normalizeLabel(sectionOf(el));
      const buttons = buttonGroupMembers(el);
      if (buttons) {
        buttons.forEach((b) => grouped.add(b));
        const s = labelSignals(el, ctx);
        const nearby = nearbyLabel(el);
        push({ kind: "radio", type: "buttons" }, {
          members: buttons, container: el, label: firstNonEmpty(s.labelledby, s.ariaLabel, nearby, s.legend),
          signals: signalsFor({ ...s, placeholder: "" }, nearby, { name: attr(el, "name"), id: attr(el, "id"), section: section(), automation: automationOf(el) }),
          required: isRequired({ ariaRequired: attr(el, "aria-required") || null, labelTexts: [nearby, s.labelledby] }),
          options: buttons.map((b) => ({ value: collapse(b.textContent), text: collapse(b.textContent) })),
          multiple: false, refParts: { id: attr(el, "id"), name: attr(el, "name"), path },
        });
        continue;
      }
      if (!["input", "select", "textarea"].includes(t) || has(el, "disabled")) continue;
      const type = String(attr(el, "type") || "text").toLowerCase();
      if (t === "input" && (!isFillableInputType(type) || type === "password")) continue;

      const members = (type === "radio" || type === "checkbox") && t === "input" && attr(el, "name") ? groups.get(`${type}:${attr(el, "name")}`) : null;
      if (members && (members.length > 1 || type === "radio")) {
        members.forEach((m) => grouped.add(m));
        const container = members.length > 1 ? commonAncestor(members) : el.parentElement;
        const legend = ownLegend(members);
        const nearby = nearbyLabel(container, members);
        const group = closest(container, (n) => ["radiogroup", "group"].includes(attr(n, "role")));
        const groupAria = group ? collapse(attr(group, "aria-label")) || textForIds(attr(group, "aria-labelledby"), ctx) : "";
        push({ kind: type, type }, {
          members, container, label: firstNonEmpty(legend, nearby, groupAria, legendText(fieldsetOf(el))),
          signals: signalsFor({ labelledby: groupAria, legend: legendText(fieldsetOf(el)) }, nearby, {
            name: attr(el, "name"), id: attr(el, "id"), autocomplete: attr(el, "autocomplete"), section: section(), automation: automationOf(el),
          }),
          required: members.some((m) => has(m, "required") || attr(m, "aria-required") === "true") || isRequired({ labelTexts: [legend, nearby, groupAria] }),
          options: members.map((m) => ({ value: attr(m, "value") || "on", text: optionText(m, ctx) })),
          multiple: type === "checkbox", refParts: { group: true, name: attr(el, "name"), path },
        });
        continue;
      }

      const s = labelSignals(el, ctx);
      const typeahead = t === "input" && type === "text" && isTypeahead(el);
      const combo = typeahead || attr(el, "role") === "combobox" || ["list", "both"].includes(attr(el, "aria-autocomplete"));
      const listbox = combo ? comboListbox(el, ctx) : null;
      const seen = combo ? probed.get(el) : null;
      let comboOptions = listOptions(listbox).map((o) => collapse(o.textContent)).filter(Boolean);
      if (!comboOptions.length && seen?.options.length) comboOptions = seen.options;
      const multiple = t === "select" ? has(el, "multiple") : attr(listbox, "aria-multiselectable") === "true" || Boolean(seen?.multiple);
      const cls = classify({ tag: t, type, role: typeahead ? "combobox" : attr(el, "role"), ariaAutocomplete: attr(el, "aria-autocomplete"), multiple, hasOptions: comboOptions.length > 0 });
      const labelText = s.for || s.wrap || s.labels;
      let options = t === "select" ? selectOptions(el) : comboOptions.map((x) => ({ value: x, text: x }));
      const pageLabel = firstNonEmpty(labelText, s.labelledby, s.ariaLabel, s.nearby, usefulPlaceholder(s.placeholder), cls.kind === "checkbox" ? "" : s.legend);
      const before = pageLabel ? "" : textBefore(el);
      let label = pageLabel || firstNonEmpty(before, autocompleteLabel(el), nameLabel(el, common));
      const questionTexts = before ? [before] : [];
      if (cls.kind === "checkbox" && isGenericTick(label)) {
        questionTexts.push(ownLegend([el]), nearbyLabel(el));
        const question = firstNonEmpty(...questionTexts, sectionOf(el));
        if (question) {
          options = [{ value: attr(el, "value") || "on", text: label }];
          label = question;
        }
      }
      const labelEls = [ctx.labelsFor.get(attr(el, "id")), closest(el.parentElement, (n) => tag(n) === "label"), ...(el.labels ?? [])];
      push(cls, {
        members: [el],
        label,
        signals: signalsFor(s, labelText || s.nearby, { name: attr(el, "name"), id: attr(el, "id"), autocomplete: attr(el, "autocomplete"), section: section(), automation: automationOf(el) }),
        required: isRequired({
          requiredAttr: has(el, "required"), ariaRequired: attr(el, "aria-required") || null,
          labelTexts: [labelText || s.nearby, s.labelledby, ...questionTexts], classNames: requiredClasses(el, labelEls),
        }),
        options, accept: type === "file" ? attr(el, "accept") : "", multiple: type === "file" ? has(el, "multiple") : multiple,
        refParts: { id: attr(el, "id"), name: attr(el, "name"), path },
      });
    }
    fitPayload(records);
    return { records, lookup, excluded };
  }

  function fitPayload(records) {
    while (JSON.stringify(records).length > MAX_PAYLOAD) {
      const big = records.reduce((a, b) => (b.options.length > (a?.options.length ?? 0) ? b : a), null);
      if (!big || big.options.length <= 20) return;
      big.options = big.options.slice(0, Math.floor(big.options.length / 2));
      big.truncated = true;
    }
  }

  function comboDisplay(input) {
    let best = "";
    let node = input.parentElement;
    for (let depth = 0; depth < 2 && node; depth++, node = node.parentElement) {
      if (node.querySelector(DISPLAY_STOP)) break;
      let out = "";
      const visit = (n) => {
        if (n.nodeType === 3) {
          out += n.textContent;
          return;
        }
        if (n.nodeType !== 1 || tag(n) === "input" || /placeholder/i.test(attr(n, "class")) || attr(n, "aria-live")) return;
        for (const c of n.childNodes) visit(c);
        out += " ";
      };
      visit(node);
      best = collapse(out);
    }
    return best;
  }

  function isPressed(el) {
    return attr(el, "aria-pressed") === "true" || attr(el, "aria-checked") === "true" || PRESSED_CLASS.test(attr(el, "class"));
  }

  function currentValue(entry) {
    const { record, el, members } = entry;
    if (record.type === "buttons") return members.filter(isPressed).map((m) => collapse(m.textContent));
    if (record.kind === "radio" || (record.kind === "checkbox" && members.length > 1)) return members.filter((m) => m.checked).map((m) => attr(m, "value") || "on");
    if (record.kind === "checkbox") return el.checked ? ["on"] : [];
    if (record.kind === "file") return el.files && el.files.length ? [...el.files].map((f) => f.name) : [];
    if (record.type === "combobox") return [comboDisplay(el) || collapse(el.value)].filter(Boolean);
    if (record.kind === "multiselect" && el.options) return [...el.options].filter((o) => o.selected && o.value !== "").map((o) => o.value);
    const v = collapse(el.value);
    return v ? [v] : [];
  }

  function isEmpty(entry) {
    return currentValue(entry).length === 0;
  }

  function requiredEmpty(scan) {
    return scan.records.filter((r) => r.required && isEmpty(scan.lookup.get(r.ref)));
  }

  const inListbox = (n) => Boolean(closest(n, (x) => attr(x, "role") === "listbox"));

  function controlsIn(scope) {
    return [...scope.querySelectorAll("input, select, textarea")].filter((n) => !isHiddenInput(n) && !inListbox(n));
  }

  function listOwner(box) {
    for (let n = box.parentElement; n; n = n.parentElement) {
      const found = controlsIn(n);
      if (found.length) return found.length === 1 ? found[0] : null;
    }
    return null;
  }

  // Only this control's own menu: its aria-controls/aria-owns target, else the nearest ancestors that hold no other control, else
  // the one visible listbox on the page when it belongs to no other control and no other combobox is expanded. A list another
  // control left open never counts.
  function controlOptions(el, dom, sel = OPTION_SEL) {
    const visible = (scope) => [...scope.querySelectorAll(sel)].filter((o) => dom.isVisible(o));
    for (const key of ["aria-controls", "aria-owns"]) {
      const box = attr(el, key) ? dom.getById(attr(el, key)) : null;
      const opts = box ? visible(box) : [];
      if (opts.length) return opts;
    }
    for (let node = el.parentElement, depth = 0; node && depth < 4; depth++, node = node.parentElement) {
      if (controlsIn(node).some((c) => c !== el)) break;
      const opts = visible(node);
      if (opts.length) return opts;
    }
    const boxes = [...dom.root.querySelectorAll('[role="listbox"]')].filter((b) => visible(b).length);
    const openElsewhere = [...dom.root.querySelectorAll('[role="combobox"][aria-expanded="true"]')].some((c) => c !== el);
    return boxes.length === 1 && !openElsewhere && [null, el].includes(listOwner(boxes[0])) ? visible(boxes[0]) : [];
  }

  function openOptions(el, dom) {
    const opts = controlOptions(el, dom);
    return opts.length ? { opts, multiple: attr(closest(opts[0], (n) => attr(n, "role") === "listbox"), "aria-multiselectable") === "true" } : null;
  }

  // A background tab fires no focus event, so a menu that opens on focus stays shut; a keydown ArrowDown opens it anyway.
  function openCombo(el, env) {
    env.focus(el);
    env.dispatch(el, "mousedown");
    env.click(el);
    env.key(el, "ArrowDown");
  }

  async function probeOne(el, dom, env, waitFor) {
    const shown = () => comboDisplay(el) || collapse(el.value);
    const before = shown();
    let found = null;
    try {
      openCombo(el, env);
      found = await waitFor(() => openOptions(el, dom), PROBE_WAIT_MS);
    } finally {
      env.key(el, "Escape");
      env.blur(el);
      await env.tick();
    }
    if (!found || shown() !== before) return { options: [], multiple: false };
    const options = [...new Set(found.opts.map((o) => collapse(o.textContent)).filter(Boolean))];
    return { options, multiple: found.multiple };
  }

  async function probeCombos(scan, dom, { env, wait, now = Date.now } = {}) {
    const waitFor = wait?.waitFor ?? env?.waitFor;
    if (!env || !waitFor) return 0;
    const start = now();
    let found = 0;
    for (const record of scan.records) {
      if (record.type !== "combobox" || record.kind !== "text" || isLocationField(record)) continue;
      const entry = scan.lookup.get(record.ref);
      if (!entry || probed.has(entry.el) || !isEmpty(entry)) continue;
      if (now() - start > PROBE_BUDGET_MS) break;
      let seen = { options: [], multiple: false };
      try {
        seen = await probeOne(entry.el, dom, env, waitFor);
      } catch {
        seen = { options: [], multiple: false };
      }
      probed.set(entry.el, seen);
      if (seen.options.length) found++;
    }
    return found;
  }

  async function scanForm(root, dom, opts) {
    const scan = scanFields(root, dom);
    return (await probeCombos(scan, dom, opts)) ? scanFields(root, dom) : scan;
  }

  ns.scan = Object.freeze({
    MAX_OPTIONS, textOf, nearbyLabel, labelSignals, listOptions, sectionOf, scanFields, probeCombos, scanForm, isLocationField,
    comboDisplay, controlOptions, openCombo, isPressed, currentValue, isEmpty, requiredEmpty,
  });
})((globalThis.JobwatchHelper ??= {}));
