(function (ns) {
  "use strict";
  const REQUIRED_MARK = /\s*(?:[*✱＊∗﹡⁎]|\(required\)|[(\[（【]?\s*필수(?:\s*입력)?(?:\s*항목)?\s*[)\]）】]?)\s*$/i;
  const LEADING_MARK = /^\s*(?:[*✱＊∗﹡⁎]|[(\[（【]\s*필수\s*[)\]）】])\s*(?=[^\s*✱＊∗﹡⁎])/;
  const REQUIRED_CLASS = /(?:^|\s)(?:required|required-field|is-required|field-required)(?:\s|$)/i;

  function collapse(text) {
    return String(text ?? "").replace(/[\s ​]+/g, " ").trim();
  }

  function hasRequiredMarker(text) {
    const t = collapse(text);
    return REQUIRED_MARK.test(t) || LEADING_MARK.test(t);
  }

  function normalizeLabel(text) {
    let out = collapse(text).replace(LEADING_MARK, "");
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

  function isRequired({ requiredAttr = false, ariaRequired = null, labelTexts = [], classNames = [] } = {}) {
    if (requiredAttr) return true;
    if (String(ariaRequired).toLowerCase() === "true") return true;
    if (classNames.some((c) => REQUIRED_CLASS.test(String(c ?? "")))) return true;
    return labelTexts.some((t) => hasRequiredMarker(t));
  }

  ns.labels = Object.freeze({ collapse, hasRequiredMarker, normalizeLabel, foldText, sameText, looseEqual, firstNonEmpty, isRequired });
})((globalThis.JobwatchHelper ??= {}));
