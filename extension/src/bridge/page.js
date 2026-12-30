(function (ns) {
  "use strict";
  // Runs only on the jobwatch app's own pages (manifest content_scripts), from document_start. It marks the page so jobwatch
  // knows the extension is there and paired, and passes two requests from that page to the service worker:
  //   {jw: "assist", job_id}  -> {jw: "assist-result", job_id, ok, reason}   open the job in a new tab next to this one, fill it
  //   {jw: "pair", code}      -> {jw: "pair-result", ok, reason}             pair with the code jobwatch just made
  // A message counts only when this very window posted it, from the jobwatch origin, in exactly that shape.
  const { MSG, JOBWATCH_ORIGINS } = ns.messages;
  const MAX_CODE = 64;
  const UNREADABLE = "The extension could not read that request from jobwatch.";
  const STOPPED = "The extension stopped answering: reload this page and try again.";
  const NO_CODE = "Enter the connection code shown in jobwatch.";

  const plain = (data, keys) => data !== null && typeof data === "object" && !Array.isArray(data) &&
    Object.keys(data).length === keys.length && keys.every((k) => Object.prototype.hasOwnProperty.call(data, k));

  // {type, ...} for the worker, {bad: "assist" | "pair"} for a request of ours in the wrong shape, null for anything else.
  function parse(data) {
    if (data === null || typeof data !== "object" || Array.isArray(data)) return null;
    if (data.jw === "assist") {
      return plain(data, ["jw", "job_id"]) && Number.isSafeInteger(data.job_id) && data.job_id > 0
        ? { type: MSG.BRIDGE_ASSIST, job_id: data.job_id } : { bad: "assist" };
    }
    if (data.jw === "pair") {
      const code = typeof data.code === "string" ? data.code.trim() : "";
      return plain(data, ["jw", "code"]) && code && code.length <= MAX_CODE ? { type: MSG.BRIDGE_PAIR, code } : { bad: "pair" };
    }
    return null;
  }

  function start({ win, runtime }) {
    const doc = win.document;
    const origin = win.location.origin;
    if (!JOBWATCH_ORIGINS.includes(origin) || win.top !== win) return false;
    const version = String(runtime.getManifest?.()?.version ?? "");
    let paired = false;
    const mark = () => {
      const root = doc.documentElement;
      if (!root) return;
      root.dataset.jobwatchExt = version;
      root.dataset.jobwatchExtPaired = paired ? "1" : "0";
    };
    const setPaired = (on) => {
      paired = on === true;
      mark();
    };
    const ask = (message) => Promise.resolve().then(() => runtime.sendMessage(message));
    const refresh = () => ask({ type: MSG.BRIDGE_HELLO }).then((res) => setPaired(res?.paired === true), () => {});
    mark();
    doc.addEventListener("DOMContentLoaded", mark, { once: true });
    doc.addEventListener("visibilitychange", () => {
      if (doc.visibilityState === "visible") refresh();
    });
    refresh();

    win.addEventListener("message", (event) => {
      if (event.source !== win || event.origin !== origin) return;
      const msg = parse(event.data);
      if (!msg) return;
      const reply = (body) => win.postMessage(body, origin);
      const jobId = Number.isSafeInteger(event.data.job_id) ? event.data.job_id : null;
      if (msg.bad === "assist") return reply({ jw: "assist-result", job_id: jobId, ok: false, reason: UNREADABLE });
      if (msg.bad === "pair") return reply({ jw: "pair-result", ok: false, reason: NO_CODE });
      if (msg.type === MSG.BRIDGE_ASSIST) {
        ask(msg).then(
          (res) => reply({ jw: "assist-result", job_id: msg.job_id, ok: res?.ok === true, reason: String(res?.reason ?? STOPPED),
            opened: res?.opened === true }),
          () => reply({ jw: "assist-result", job_id: msg.job_id, ok: false, reason: STOPPED, opened: false }),
        );
        return;
      }
      ask(msg).then(
        (res) => {
          if (res?.ok === true) setPaired(true);
          reply({ jw: "pair-result", ok: res?.ok === true, reason: String(res?.reason ?? STOPPED) });
        },
        () => reply({ jw: "pair-result", ok: false, reason: STOPPED }),
      );
    });
    return true;
  }

  ns.bridge = Object.freeze({ parse, start });
})((globalThis.JobwatchHelper ??= {}));
