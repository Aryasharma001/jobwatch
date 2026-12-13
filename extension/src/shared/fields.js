(function (ns) {
  "use strict";
  const ACTIONS = Object.freeze(["fill", "check", "select", "upload", "skip"]);

  const SKIP_TYPES = new Set(["hidden", "submit", "button", "reset", "image"]);
  const TEXT_TYPES = new Set(["text", "email", "tel", "url", "number", "search", ""]);
  const DATE_TYPES = new Set(["date", "month", "week", "time", "datetime-local"]);
  const BOT_TRAP = /honey|hpot|(?:^|[_\-\s])hp(?:$|[_\-\s])|bot[_\-]?(?:trap|check|field)|(?:^|[_\-\s])trap(?:$|[_\-\s])|leave.?(?:this.?)?(?:field.?)?(?:blank|empty)|do.?not.?fill|dont.?fill|no.?fill|(?:^|[_\-\s])(?:url2|website2|fax_only)(?:$|[_\-\s])/i;

  function isFillableInputType(type) {
    return !SKIP_TYPES.has(String(type ?? "text").toLowerCase());
  }

  function classify({ tag, type = "", role = "", ariaAutocomplete = "", multiple = false, hasOptions = false } = {}) {
    const t = String(tag ?? "").toLowerCase();
    const ty = String(type ?? "").toLowerCase();
    if (t === "textarea") return { kind: "textarea", type: "textarea" };
    if (t === "select") return multiple ? { kind: "multiselect", type: "select-multiple" } : { kind: "select", type: "select-one" };
    if (t === "group") return { kind: ty === "checkbox" ? "checkbox" : "radio", type: ty };
    if (t !== "input") return { kind: "other", type: ty || t };
    if (ty === "file") return { kind: "file", type: "file" };
    if (ty === "checkbox") return { kind: "checkbox", type: "checkbox" };
    if (ty === "radio") return { kind: "radio", type: "radio" };
    if (DATE_TYPES.has(ty)) return { kind: "date", type: ty };
    const combo = String(role).toLowerCase() === "combobox" || ["list", "both"].includes(String(ariaAutocomplete).toLowerCase());
    if (combo) {
      if (hasOptions) return { kind: multiple ? "multiselect" : "select", type: "combobox" };
      return { kind: "text", type: "combobox" };
    }
    if (TEXT_TYPES.has(ty)) return { kind: "text", type: ty || "text" };
    return { kind: "other", type: ty };
  }

  function exclusionReason({ name = "", id = "", className = "", label = "", autocomplete = "", kind = "text", visible = true, offscreen = false, ariaHidden = false, tabindex = null } = {}) {
    const hiddenish = !visible || offscreen || ariaHidden;
    const trap = [name, id, className, label].some((s) => BOT_TRAP.test(String(s ?? "")));
    if (trap && (hiddenish || String(tabindex) === "-1" || String(autocomplete).toLowerCase() === "off")) return "honeypot";
    // File, checkbox and radio inputs are routinely hidden behind custom styling, so hidden alone does not exclude them.
    const styledControl = kind === "file" || kind === "checkbox" || kind === "radio";
    return hiddenish && !styledControl ? "hidden" : null;
  }

  function isHoneypot(info) {
    return exclusionReason(info) === "honeypot";
  }

  function makeRef({ group = false, id = "", name = "", path = "" } = {}, taken = new Set()) {
    let ref;
    if (group && name) ref = `name:${name}`;
    else if (id) ref = `id:${id}`;
    else if (name) ref = `name:${name}`;
    else ref = `path:${path}`;
    if (!taken.has(ref)) return ref;
    let n = 2;
    while (taken.has(`${ref}#${n}`)) n++;
    return `${ref}#${n}`;
  }

  const ORDER = { file: 0, text: 1, textarea: 1, date: 1, other: 1, select: 2, multiselect: 2, radio: 3, checkbox: 3 };

  function orderActions(fills, records) {
    const byRef = new Map(records.map((r) => [r.ref, r]));
    return (Array.isArray(fills) ? fills : [])
      .map((f, i) => ({ fill: f, i, record: byRef.get(f?.ref) }))
      .filter(({ fill, record }) => record && fill && ACTIONS.includes(fill.action) && fill.action !== "skip")
      .sort((a, b) => (ORDER[a.record.kind] ?? 9) - (ORDER[b.record.kind] ?? 9) || a.i - b.i)
      .map(({ fill, record }) => ({ ...fill, record }));
  }

  function pickFileInput(records, ref) {
    const files = records.filter((r) => r.kind === "file");
    const named = files.find((r) => r.ref === ref);
    if (named) return { record: named };
    if (files.length === 1) return { record: files[0] };
    return { record: null, reason: files.length ? "More than one file input on the page and the plan did not name one." : "No file input on the page." };
  }

  function acceptsFile(accept, { name = "", type = "" } = {}) {
    const tokens = String(accept ?? "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean);
    if (!tokens.length) return true;
    const lowerName = name.toLowerCase();
    const lowerType = type.toLowerCase();
    return tokens.some((tok) => {
      if (tok.startsWith(".")) return lowerName.endsWith(tok);
      if (tok.endsWith("/*")) return lowerType.startsWith(tok.slice(0, -1));
      return lowerType === tok;
    });
  }

  ns.fields = Object.freeze({ ACTIONS, isFillableInputType, classify, exclusionReason, isHoneypot, makeRef, orderActions, pickFileInput, acceptsFile });
})((globalThis.JobwatchHelper ??= {}));
