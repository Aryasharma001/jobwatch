import test from "node:test";
import assert from "node:assert/strict";
import "../../extension/src/shared/messages.js";
import "../../extension/src/bridge/page.js";

const ns = globalThis.JobwatchHelper;
const { MSG } = ns.messages;
const { parse, start } = ns.bridge;
const ORIGIN = "http://127.0.0.1:8765";

// The jobwatch page's window as the content script sees it: its marks, its message events and what it posts back.
function page(origin = ORIGIN) {
  const listeners = {};
  const docListeners = {};
  const win = {
    location: { origin },
    document: { documentElement: { dataset: {} }, visibilityState: "visible", addEventListener: (t, fn) => (docListeners[t] ??= []).push(fn) },
    addEventListener: (t, fn) => (listeners[t] ??= []).push(fn),
    posted: [],
    postMessage(data, target) {
      this.posted.push([data, target]);
    },
  };
  win.top = win;
  win.fire = (data, { source = win, from = origin } = {}) => (listeners.message ?? []).forEach((fn) => fn({ data, source, origin: from }));
  win.fireDoc = (t) => (docListeners[t] ?? []).forEach((fn) => fn());
  win.marks = () => ({ ...win.document.documentElement.dataset });
  return win;
}

function worker(answer = {}) {
  const sent = [];
  const runtime = {
    getManifest: () => ({ version: "0.2.0" }),
    sendMessage: async (msg) => {
      sent.push(msg);
      const a = answer[msg.type];
      if (a instanceof Error) throw a;
      return typeof a === "function" ? a(msg) : a;
    },
  };
  return { runtime, sent };
}

const settle = async () => {
  for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r));
};

test("parse: only the two requests in exactly their shape; anything else is not ours", () => {
  assert.deepEqual(parse({ jw: "assist", job_id: 41 }), { type: MSG.BRIDGE_ASSIST, job_id: 41 });
  assert.deepEqual(parse({ jw: "pair", code: " ABCD-2345 " }), { type: MSG.BRIDGE_PAIR, code: "ABCD-2345" });
  for (const bad of [{ jw: "assist", job_id: "41" }, { jw: "assist", job_id: 0 }, { jw: "assist", job_id: -3 }, { jw: "assist", job_id: 1.5 },
    { jw: "assist", job_id: 2 ** 60 }, { jw: "assist" }, { jw: "assist", job_id: 41, url: "https://evil.example" }]) {
    assert.deepEqual(parse(bad), { bad: "assist" }, JSON.stringify(bad));
  }
  for (const bad of [{ jw: "pair", code: "" }, { jw: "pair", code: "   " }, { jw: "pair", code: "x".repeat(65) }, { jw: "pair", code: 12345678 }, { jw: "pair", code: "A", x: 1 }]) {
    assert.deepEqual(parse(bad), { bad: "pair" }, JSON.stringify(bad));
  }
  for (const other of [null, undefined, "assist", 41, [], [{ jw: "assist", job_id: 1 }], { jw: "assist-result", job_id: 1, ok: true }, { jw: "open" }, {}]) {
    assert.equal(parse(other), null, JSON.stringify(other));
  }
});

test("on a jobwatch page it marks the page with its version and whether it is paired, at once and after asking the worker", async () => {
  const win = page();
  const w = worker({ [MSG.BRIDGE_HELLO]: { paired: true } });
  assert.equal(start({ win, runtime: w.runtime }), true);
  assert.deepEqual(win.marks(), { jobwatchExt: "0.2.0", jobwatchExtPaired: "0" }, "before the worker answers, not paired");
  await settle();
  assert.deepEqual(win.marks(), { jobwatchExt: "0.2.0", jobwatchExtPaired: "1" });
  assert.deepEqual(w.sent, [{ type: MSG.BRIDGE_HELLO }]);
  w.runtime.sendMessage = async () => ({ paired: false });
  win.fireDoc("visibilitychange");
  await settle();
  assert.equal(win.marks().jobwatchExtPaired, "0", "coming back to the tab reads the pairing again");
  win.document.documentElement.dataset = {};
  win.fireDoc("DOMContentLoaded");
  assert.deepEqual(win.marks(), { jobwatchExt: "0.2.0", jobwatchExtPaired: "0" }, "the marks are set again once the page is parsed");
});

test("on any other page or inside a frame it does nothing at all", async () => {
  for (const origin of ["https://jobs.example.com", "http://127.0.0.1:8080", "https://127.0.0.1:8765", "null"]) {
    const win = page(origin);
    const w = worker();
    assert.equal(start({ win, runtime: w.runtime }), false, origin);
    assert.deepEqual(win.marks(), {});
    assert.deepEqual(w.sent, []);
  }
  const framed = page();
  framed.top = {};
  const w = worker();
  assert.equal(start({ win: framed, runtime: w.runtime }), false);
  assert.deepEqual(framed.marks(), {});
  assert.ok(start({ win: page("http://localhost:8765"), runtime: worker({ [MSG.BRIDGE_HELLO]: { paired: false } }).runtime }), "localhost counts too");
});

test("Assisted apply is passed to the worker and its answer goes back to the page, to the page's origin only", async () => {
  const win = page();
  const w = worker({ [MSG.BRIDGE_HELLO]: { paired: true }, [MSG.BRIDGE_ASSIST]: (m) => ({ ok: true, opened: true, reason: `Filling job ${m.job_id} in a new tab.` }) });
  start({ win, runtime: w.runtime });
  win.fire({ jw: "assist", job_id: 41 });
  await settle();
  assert.deepEqual(w.sent.at(-1), { type: MSG.BRIDGE_ASSIST, job_id: 41 });
  assert.deepEqual(win.posted, [[{ jw: "assist-result", job_id: 41, ok: true, reason: "Filling job 41 in a new tab.", opened: true }, ORIGIN]]);
});

test("a message from another window or origin, the page's own echo, or another shape never reaches the worker", async () => {
  const win = page();
  const w = worker({ [MSG.BRIDGE_HELLO]: { paired: true }, [MSG.BRIDGE_ASSIST]: { ok: true, opened: true, reason: "x" } });
  start({ win, runtime: w.runtime });
  await settle();
  const before = w.sent.length;
  win.fire({ jw: "assist", job_id: 41 }, { source: {} });
  win.fire({ jw: "assist", job_id: 41 }, { from: "https://evil.example" });
  win.fire({ jw: "assist", job_id: 41 }, { from: "http://localhost:8765" });
  win.fire({ jw: "assist-result", job_id: 41, ok: true, reason: "x" });
  win.fire("assist 41");
  await settle();
  assert.equal(w.sent.length, before);
  assert.deepEqual(win.posted, []);
});

test("a malformed Assisted apply request is answered with a plain reason and nothing is opened", async () => {
  const win = page();
  const w = worker({ [MSG.BRIDGE_HELLO]: { paired: true } });
  start({ win, runtime: w.runtime });
  win.fire({ jw: "assist", job_id: "41" });
  win.fire({ jw: "assist", job_id: 41, extra: true });
  await settle();
  assert.deepEqual(win.posted.map(([d]) => [d.jw, d.job_id, d.ok]), [["assist-result", null, false], ["assist-result", 41, false]]);
  assert.match(win.posted[0][0].reason, /could not read/);
  assert.ok(!w.sent.some((m) => m.type === MSG.BRIDGE_ASSIST));
});

test("when the worker is gone the page hears so instead of waiting", async () => {
  const win = page();
  const w = worker({ [MSG.BRIDGE_HELLO]: new Error("Extension context invalidated."), [MSG.BRIDGE_ASSIST]: new Error("Could not establish connection."),
    [MSG.BRIDGE_PAIR]: new Error("Could not establish connection.") });
  start({ win, runtime: w.runtime });
  win.fire({ jw: "assist", job_id: 7 });
  win.fire({ jw: "pair", code: "ABCD2345" });
  await settle();
  assert.deepEqual(win.posted.map(([d]) => [d.jw, d.ok]), [["assist-result", false], ["pair-result", false]]);
  assert.match(win.posted[0][0].reason, /reload this page/);
  assert.equal(win.marks().jobwatchExtPaired, "0");
});

test("one-click pairing: the code goes to the worker, the page hears the result, and the page is marked paired", async () => {
  const win = page();
  const w = worker({ [MSG.BRIDGE_HELLO]: { paired: false }, [MSG.BRIDGE_PAIR]: (m) => (m.code === "ABCD2345" ? { ok: true, reason: "Connected." } : { ok: false, reason: "That connection code did not work." }) });
  start({ win, runtime: w.runtime });
  await settle();
  win.fire({ jw: "pair", code: "WRONG000" });
  await settle();
  assert.deepEqual(win.posted.at(-1), [{ jw: "pair-result", ok: false, reason: "That connection code did not work." }, ORIGIN]);
  assert.equal(win.marks().jobwatchExtPaired, "0");
  win.fire({ jw: "pair", code: "ABCD2345" });
  await settle();
  assert.deepEqual(win.posted.at(-1), [{ jw: "pair-result", ok: true, reason: "Connected." }, ORIGIN]);
  assert.equal(win.marks().jobwatchExtPaired, "1");
  win.fire({ jw: "pair", code: "" });
  assert.deepEqual(win.posted.at(-1)[0], { jw: "pair-result", ok: false, reason: "Enter the connection code shown in jobwatch." });
});
