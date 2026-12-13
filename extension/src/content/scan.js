(function (ns) {
  "use strict";
  const { collapse, firstNonEmpty, isRequired, normalizeLabel } = ns.labels;
  const { classify, exclusionReason, isFillableInputType, makeRef } = ns.fields;

  const CONTROL_TAGS = new Set(["input", "select", "textarea", "button"]);
  const SKIP_TEXT_TAGS = new Set(["select", "option", "textarea", "script", "style", "template", "svg", "noscript"]);
  const HEADING_TAGS = new Set(["h1", "h2", "h3", "h4", "h5", "h6"]);
  const BLOCK_TAGS = new Set(["br", "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"]);
  const LABELISH_CLASS = /(?:^|[\s_-])(?:label|question|title|prompt)(?:$|[\s_-])/i;
  const PRESSED_CLASS = /(?:^|[\s_-])(?:active|selected|checked|pressed|is-on)(?:$|[\s_-])/i;

  const tag = (el) => String(el?.tagName ?? "").toLowerCase();
  const attr = (el, name) => (el?.getAttribute ? el.getAttribute(name) : null) ?? "";
  const has = (el, name) => Boolean(el?.hasAttribute?.(name));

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

  function selectOptions(el) {
    const opts = el.options ? [...el.options] : [...el.querySelectorAll("option")];
    return opts.map((o) => ({ value: o.value ?? attr(o, "value"), text: collapse(o.textContent) })).filter((o) => o.value !== "");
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
    const visit = (el, path) => {
      const t = tag(el);
      const id = attr(el, "id");
      if (id && !byId.has(id)) byId.set(id, el);
      if (t === "label" && attr(el, "for") && !labelsFor.has(attr(el, "for"))) labelsFor.set(attr(el, "for"), el);
      order.push({ el, path });
      if (SKIP_TEXT_TAGS.has(t)) return;
      [...el.children].forEach((child, i) => visit(child, path ? `${path}.${i}` : String(i)));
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
      const record = {
        ref, label: normalizeLabel(info.label), signals: info.signals, kind: cls.kind, type: cls.type,
        required: info.required, options: info.options, accept: info.accept ?? "", multiple: info.multiple,
      };
      records.push(record);
      lookup.set(ref, { record, el: first, members: info.members, container: info.container ?? null });
    };

    const signalsFor = (s, label, extra) => ({
      label: normalizeLabel(label), aria: normalizeLabel(s.labelledby || s.ariaLabel), placeholder: s.placeholder ?? "",
      name: "", id: "", autocomplete: "", legend: normalizeLabel(s.legend), section: "", ...extra,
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
          signals: signalsFor({ ...s, placeholder: "" }, nearby, { name: attr(el, "name"), id: attr(el, "id"), section: section() }),
          required: isRequired({ ariaRequired: attr(el, "aria-required") || null, labelTexts: [nearby, s.labelledby] }),
          options: buttons.map((b) => ({ value: collapse(b.textContent), text: collapse(b.textContent) })),
          multiple: false, refParts: { id: attr(el, "id"), name: attr(el, "name"), path },
        });
        continue;
      }
      if (!["input", "select", "textarea"].includes(t) || has(el, "disabled")) continue;
      const type = String(attr(el, "type") || "text").toLowerCase();
      if (t === "input" && !isFillableInputType(type)) continue;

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
            name: attr(el, "name"), id: attr(el, "id"), autocomplete: attr(el, "autocomplete"), section: section(),
          }),
          required: members.some((m) => has(m, "required") || attr(m, "aria-required") === "true") || isRequired({ labelTexts: [legend, nearby, groupAria] }),
          options: members.map((m) => ({ value: attr(m, "value") || "on", text: optionText(m, ctx) })),
          multiple: type === "checkbox", refParts: { group: true, name: attr(el, "name"), path },
        });
        continue;
      }

      const s = labelSignals(el, ctx);
      const combo = attr(el, "role") === "combobox" || ["list", "both"].includes(attr(el, "aria-autocomplete"));
      const listbox = combo ? comboListbox(el, ctx) : null;
      const comboOptions = listOptions(listbox).map((o) => collapse(o.textContent)).filter(Boolean);
      const multiple = t === "select" ? has(el, "multiple") : attr(listbox, "aria-multiselectable") === "true";
      const cls = classify({ tag: t, type, role: attr(el, "role"), ariaAutocomplete: attr(el, "aria-autocomplete"), multiple, hasOptions: comboOptions.length > 0 });
      const labelText = s.for || s.wrap || s.labels;
      const options = t === "select" ? selectOptions(el) : comboOptions.map((x) => ({ value: x, text: x }));
      push(cls, {
        members: [el],
        label: firstNonEmpty(labelText, s.labelledby, s.ariaLabel, s.nearby, s.placeholder, cls.kind === "checkbox" ? "" : s.legend, attr(el, "name")),
        signals: signalsFor(s, labelText || s.nearby, { name: attr(el, "name"), id: attr(el, "id"), autocomplete: attr(el, "autocomplete"), section: section() }),
        required: isRequired({ requiredAttr: has(el, "required"), ariaRequired: attr(el, "aria-required") || null, labelTexts: [labelText || s.nearby, s.labelledby] }),
        options, accept: type === "file" ? attr(el, "accept") : "", multiple: type === "file" ? has(el, "multiple") : multiple,
        refParts: { id: attr(el, "id"), name: attr(el, "name"), path },
      });
    }
    return { records, lookup, excluded };
  }

  function comboDisplay(input) {
    let best = "";
    let node = input.parentElement;
    for (let depth = 0; depth < 2 && node; depth++, node = node.parentElement) {
      if (node.querySelector('[role="listbox"], [role="option"]')) break;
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

  ns.scan = Object.freeze({ textOf, nearbyLabel, labelSignals, listOptions, sectionOf, scanFields, comboDisplay, isPressed, currentValue, isEmpty, requiredEmpty });
})((globalThis.JobwatchHelper ??= {}));
