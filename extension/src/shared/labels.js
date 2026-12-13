(function (ns) {
  "use strict";
  const REQUIRED_MARK = /\s*(?:[*✱＊]|\(required\))\s*$/i;

  function collapse(text) {
    return String(text ?? "").replace(/[\s ​]+/g, " ").trim();
  }

  function hasRequiredMarker(text) {
    return REQUIRED_MARK.test(collapse(text));
  }

  function normalizeLabel(text) {
    let out = collapse(text);
    while (REQUIRED_MARK.test(out)) out = out.replace(REQUIRED_MARK, "");
    return out.replace(/[:：]\s*$/, "").trim();
  }

  function foldText(text) {
    return normalizeLabel(text).toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "");
  }

  function sameText(a, b) {
    const x = foldText(a);
    return x !== "" && x === foldText(b);
  }

  function looseEqual(a, b) {
    const strip = (s) => String(s ?? "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
    return strip(a) !== "" && strip(a) === strip(b);
  }

  function firstNonEmpty(...values) {
    for (const v of values) {
      const c = normalizeLabel(v);
      if (c) return c;
    }
    return "";
  }

  function isRequired({ requiredAttr = false, ariaRequired = null, labelTexts = [] } = {}) {
    if (requiredAttr) return true;
    if (String(ariaRequired).toLowerCase() === "true") return true;
    return labelTexts.some((t) => hasRequiredMarker(t));
  }

  ns.labels = Object.freeze({ collapse, hasRequiredMarker, normalizeLabel, foldText, sameText, looseEqual, firstNonEmpty, isRequired });
})((globalThis.JobwatchHelper ??= {}));
