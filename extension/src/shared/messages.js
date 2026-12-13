(function (ns) {
  "use strict";
  const MSG = Object.freeze({
    HELLO: "content:hello",
    PLAN: "content:plan",
    RESUME_META: "content:resume-meta",
    RESUME_CHUNK: "content:resume-chunk",
    REPORT: "content:report",
    HARVEST_HITS: "content:harvest-hits",
    STATUS: "ui:status",
    PAIR: "ui:pair",
    UNPAIR: "ui:unpair",
    PAUSE: "ui:pause",
    PERMISSION_GRANTED: "ui:permission-granted",
    SKIP: "ui:skip",
    SHOW_TAB: "ui:show-tab",
    HARVEST_SCAN: "ui:harvest-scan",
    HARVEST_SEND: "ui:harvest-send",
    HARVEST_CLEAR: "ui:harvest-clear",
  });

  const STAGES = Object.freeze(["opened", "filled", "submitted", "needs_human", "failed"]);
  const FINAL_STAGES = Object.freeze(["submitted", "needs_human", "failed"]);

  const CONTENT_TYPES = new Set([MSG.HELLO, MSG.PLAN, MSG.RESUME_META, MSG.RESUME_CHUNK, MSG.REPORT, MSG.HARVEST_HITS]);
  const UI_TYPES = new Set(Object.values(MSG).filter((t) => t.startsWith("ui:")));

  function routeFor(message, sender, extensionId) {
    if (!message || typeof message.type !== "string") return null;
    if (!sender || sender.id !== extensionId) return null;
    if (CONTENT_TYPES.has(message.type)) return sender.tab && Number.isInteger(sender.tab.id) ? "content" : null;
    if (UI_TYPES.has(message.type)) return sender.tab ? null : "ui";
    return null;
  }

  function cleanReport(message) {
    const stage = String(message?.stage ?? "");
    if (stage !== "empty" && !STAGES.includes(stage)) return null;
    return {
      stage,
      note: String(message?.note ?? "").slice(0, 2000),
      confirmation: message?.confirmation === true,
      detail: {
        filled: Number.isInteger(message?.detail?.filled) ? message.detail.filled : 0,
        unconfirmed: (Array.isArray(message?.detail?.unconfirmed) ? message.detail.unconfirmed : []).slice(0, 50).map(String),
        missing: (Array.isArray(message?.detail?.missing) ? message.detail.missing : []).slice(0, 50).map(String),
      },
    };
  }

  ns.messages = Object.freeze({ MSG, STAGES, FINAL_STAGES, routeFor, cleanReport });
})((globalThis.JobwatchHelper ??= {}));
