import test from "node:test";
import assert from "node:assert/strict";
import { mmss, deriveView, countsView, titleWithCount, createFeed, hhmm } from "../../../src/jobwatch/web/static/js/modules/live.js";
import { FakeTimers, FakeES } from "./support.mjs";

test("mmss formats minutes, hours and clamps", () => {
  assert.equal(mmss(0), "00:00");
  assert.equal(mmss(75), "01:15");
  assert.equal(mmss(59.6), "01:00");
  assert.equal(mmss(3725), "1:02:05");
  assert.equal(mmss(-5), "00:00");
  assert.equal(mmss(NaN), "00:00");
  assert.equal(mmss(undefined), "00:00");
});

test("hhmm pads local time", () => {
  assert.match(hhmm(1700000000), /^\d\d:\d\d$/);
});

const clock = () => "14:05";

test("deriveView: applying wins over everything", () => {
  const v = deriveView({ applying: { current: { label: "Acme Corp: Engineer" }, queued: 2, detail: "filling form" },
                         scheduler: { state: "checking" } }, 0, { clock });
  assert.equal(v.state, "applying");
  assert.equal(v.text, "Applying...");
  assert.equal(v.big, "Applying: Acme Corp: Engineer");
  assert.equal(v.detail, "filling form (2 more waiting)");
});

test("deriveView: applying without detail uses default wording", () => {
  const v = deriveView({ applying: { current: { label: "X" } }, scheduler: {} }, 0, { clock });
  assert.equal(v.detail, "working in your browser");
});

test("deriveView: checking with and without progress", () => {
  const a = deriveView({ scheduler: { state: "checking", what: "your watchlist", progress: [3, 312] } }, 0, { clock });
  assert.equal(a.state, "checking");
  assert.equal(a.text, "Checking 3 / 312");
  assert.equal(a.count, "3 / 312");
  assert.equal(a.big, "Checking your watchlist now...");
  const b = deriveView({ scheduler: { state: "checking" } }, 0, { clock });
  assert.equal(b.text, "Checking");
  assert.equal(b.count, "");
  assert.equal(b.big, "Checking now...");
});

test("deriveView: waiting counts down against server-adjusted now", () => {
  const st = { scheduler: { running: true, next_watch_at: 1000, next_market_at: 4600 } };
  const v = deriveView(st, 940, { clock });
  assert.equal(v.state, "waiting");
  assert.equal(v.text, "Next check in 01:00");
  assert.equal(v.count, "01:00");
  assert.equal(v.detail, "Next check at 14:05. Whole-market sweep in 1:01:00");
  assert.equal(deriveView(st, 1500, { clock }).count, "00:00");
});

test("deriveView: paused, offline, network error, empty", () => {
  assert.equal(deriveView({ scheduler: { running: false } }, 0, { clock }).state, "paused");
  assert.equal(deriveView({ scheduler: { running: false } }, 0, { clock }).text, "Paused");
  assert.equal(deriveView({ scheduler: {} }, 0, { offline: true }).state, "error");
  assert.equal(deriveView({ scheduler: {} }, 0, { offline: true }).text, "Cannot reach jobwatch");
  const net = deriveView({ scheduler: { running: true, next_watch_at: 100 }, network: { ok: false, message: "dns" } }, 0, { clock });
  assert.equal(net.state, "error");
  assert.match(net.big, /dns/);
  assert.equal(deriveView(null, 0).state, "paused");
});

test("countsView maps counters and applied/cap", () => {
  const v = countsView({ counts: { new_today: 4, strong_total: 9, needs_you: 3, total: 220, applied_today: 1, cap: 5 } });
  assert.equal(v.needs, 3);
  assert.deepEqual(v.values, { new_today: "4", strong_total: "9", needs_you: "3", total: "220", applied: "1/5" });
  assert.deepEqual(countsView({}).values.applied, "0/0");
  assert.equal(countsView({ counts: { needs_you: "x" } }).needs, 0);
});

test("titleWithCount adds and strips the prefix", () => {
  assert.equal(titleWithCount("Jobs - jobwatch", 3), "(3) Jobs - jobwatch");
  assert.equal(titleWithCount("(3) Jobs - jobwatch", 0), "Jobs - jobwatch");
  assert.equal(titleWithCount("(3) Jobs - jobwatch", 5), "(5) Jobs - jobwatch");
});

/* ---------------------------------------------------------------- transport state machine */

function rig(over = {}) {
  FakeES.reset();
  const timers = new FakeTimers();
  const log = { status: [], alerts: [], modes: [], reach: [], fetched: [] };
  let clockNow = 0;
  const responses = { "/api/status": { server_time: 1 }, alerts: { alerts: [] } };
  const fetchJson = async (url) => {
    log.fetched.push(url);
    if (over.failFetch) throw new Error("down");
    return url.startsWith("/api/alerts") ? responses.alerts : responses["/api/status"];
  };
  const feed = createFeed({
    EventSourceCtor: over.noES ? undefined : FakeES, fetchJson, timers, now: () => clockNow,
    onStatus: (j) => log.status.push(j), onAlert: (a) => log.alerts.push(a), onMode: (m) => log.modes.push(m), onReachable: (b) => log.reach.push(b),
    ...over.opts,
  });
  return { feed, timers, log, responses, setNow: (n) => { clockNow = n; } };
}

test("feed: SSE status and alert events are delivered; alerts are deduped by id", async () => {
  const { feed, timers, log } = rig();
  feed.start();
  await timers.flush();
  const es = FakeES.last();
  assert.equal(es.url, "/api/events");
  assert.equal(feed.mode(), "sse");
  es.emit("status", { server_time: 5 });
  es.emit("alert", { id: 1, title: "a" });
  es.emit("alert", { id: 1, title: "a" });
  es.emit("alert", { id: 2, title: "b" });
  es.emit("alert", "not json");
  assert.deepEqual(log.status.at(-1), { server_time: 5 });
  assert.deepEqual(log.alerts.map((a) => a.id), [1, 2]);
  feed.stop();
  assert.equal(es.closed, true);
});

test("feed: initial one-shot status and alerts fetch happens even in SSE mode, no polling timers", async () => {
  const { feed, timers, log } = rig();
  feed.start();
  await timers.flush();
  assert.deepEqual(log.fetched, ["/api/status", "/api/alerts?after=0"]);
  assert.equal(timers.pending(), 0);
  feed.stop();
});

test("feed: alerts older than lastAlert are ignored", async () => {
  const { feed, timers, log } = rig({ opts: { lastAlert: 10 } });
  feed.start();
  await timers.flush();
  FakeES.last().emit("alert", { id: 9 });
  FakeES.last().emit("alert", { id: 11 });
  assert.deepEqual(log.alerts.map((a) => a.id), [11]);
  assert.ok(log.fetched.includes("/api/alerts?after=10"));
  feed.stop();
});

test("feed: repeated errors fall back to polling, polling fetches on schedule", async () => {
  const { feed, timers, log } = rig();
  feed.start();
  await timers.flush();
  const es = FakeES.last();
  es.emit("error");
  es.emit("error");
  assert.equal(feed.mode(), "sse");
  es.emit("error");
  assert.equal(feed.mode(), "polling");
  assert.equal(es.closed, true);
  log.fetched.length = 0;
  await timers.advance(3000);
  assert.deepEqual(log.fetched, ["/api/alerts?after=0"]);
  await timers.advance(2000);
  assert.ok(log.fetched.includes("/api/status"));
  const n = log.fetched.length;
  await timers.advance(6000);
  assert.ok(log.fetched.length > n, "keeps polling");
  assert.deepEqual(log.modes, ["sse", "polling"]);
  feed.stop();
  assert.equal(timers.pending(), 0, "stop clears every timer");
  assert.equal(feed.mode(), "stopped");
});

test("feed: a closed EventSource (HTTP error) falls back at once", async () => {
  const { feed, timers } = rig();
  feed.start();
  await timers.flush();
  const es = FakeES.last();
  es.readyState = 2;
  es.emit("error");
  assert.equal(feed.mode(), "polling");
  feed.stop();
});

test("feed: no EventSource support means polling from the start", async () => {
  const { feed, timers, log } = rig({ noES: true });
  feed.start();
  await timers.flush();
  assert.equal(feed.mode(), "polling");
  assert.equal(FakeES.instances.length, 0);
  log.fetched.length = 0;
  await timers.advance(5000);
  assert.ok(log.fetched.includes("/api/status"));
  feed.stop();
});

test("feed: a long-lived connection that drops once does not count toward fallback", async () => {
  const { feed, timers, setNow } = rig();
  feed.start();
  await timers.flush();
  const es = FakeES.last();
  for (let i = 0; i < 5; i++) {
    es.emit("open");
    setNow((i + 1) * 100000);   // each connection had been up well over stableMs
    es.emit("error");
  }
  assert.equal(feed.mode(), "sse");
  feed.stop();
});

test("feed: open then instant error repeatedly (flapping) still falls back", async () => {
  const { feed, timers } = rig();
  feed.start();
  await timers.flush();
  const es = FakeES.last();
  for (let i = 0; i < 3; i++) { es.emit("open"); es.emit("error"); }
  assert.equal(feed.mode(), "polling");
  feed.stop();
});

test("feed: any message resets the error count", async () => {
  const { feed, timers } = rig();
  feed.start();
  await timers.flush();
  const es = FakeES.last();
  es.emit("error"); es.emit("error");
  es.emit("status", { server_time: 1 });
  es.emit("error"); es.emit("error");
  assert.equal(feed.mode(), "sse");
  feed.stop();
});

test("feed: SSE is probed again after 60s and polling stops once real data arrives", async () => {
  const { feed, timers, log } = rig();
  feed.start();
  await timers.flush();
  for (let i = 0; i < 3; i++) FakeES.last().emit("error");
  assert.equal(feed.mode(), "polling");
  const count = FakeES.instances.length;
  await timers.advance(59000);
  assert.equal(FakeES.instances.length, count);
  await timers.advance(1000);
  assert.equal(FakeES.instances.length, count + 1, "probe opened");
  assert.equal(feed.mode(), "polling", "still polling until the probe delivers");
  FakeES.last().emit("open");
  assert.equal(feed.mode(), "polling");
  FakeES.last().emit("status", { server_time: 9 });
  assert.equal(feed.mode(), "sse");
  assert.deepEqual(log.status.at(-1), { server_time: 9 });
  const n = log.fetched.length;
  await timers.advance(30000);
  assert.equal(log.fetched.length, n, "polling stopped");
  assert.equal(timers.pending(), 0);
  feed.stop();
});

test("feed: a failing probe backs off exponentially up to the cap", async () => {
  const { feed, timers } = rig({ opts: { sseRetryMs: 1000, sseRetryMaxMs: 4000 } });
  feed.start();
  await timers.flush();
  for (let i = 0; i < 3; i++) FakeES.last().emit("error");
  const opened = () => FakeES.instances.length;
  let base = opened();
  await timers.advance(1000);                       // first probe after 1s
  assert.equal(opened(), base + 1);
  FakeES.last().emit("error");                      // probe fails -> next retry in 2s
  base = opened();
  await timers.advance(1999);
  assert.equal(opened(), base);
  await timers.advance(1);
  assert.equal(opened(), base + 1);
  FakeES.last().emit("error");                      // next in 4s (cap)
  base = opened();
  await timers.advance(4000);
  assert.equal(opened(), base + 1);
  FakeES.last().emit("error");                      // stays at the cap
  base = opened();
  await timers.advance(3999);
  assert.equal(opened(), base);
  await timers.advance(1);
  assert.equal(opened(), base + 1);
  feed.stop();
});

test("feed: polling reports reachability from the status loop", async () => {
  const { feed, timers, log } = rig({ noES: true, failFetch: true });
  feed.start();
  await timers.flush();
  assert.deepEqual(log.reach.slice(0, 1), [false]);
  await timers.advance(5000);
  assert.ok(log.reach.every((x) => x === false));
  feed.stop();
});

test("feed: polling alerts trigger an immediate status refresh", async () => {
  const { feed, timers, log, responses } = rig({ noES: true });
  feed.start();
  await timers.flush();
  log.fetched.length = 0;
  responses.alerts = { alerts: [{ id: 4, title: "x" }] };
  await timers.advance(3000);
  assert.deepEqual(log.alerts.map((a) => a.id), [4]);
  assert.ok(log.fetched.includes("/api/status"));
  assert.ok(log.fetched.includes("/api/alerts?after=0"));
  await timers.advance(3000);
  assert.ok(log.fetched.includes("/api/alerts?after=4"));
  assert.equal(log.alerts.length, 1);
  feed.stop();
});

test("feed: constructor throwing falls back to polling; stop is idempotent; no callbacks after stop", async () => {
  FakeES.reset();
  const timers = new FakeTimers();
  const seen = [];
  const Boom = function () { throw new Error("blocked"); };
  const feed = createFeed({ EventSourceCtor: Boom, fetchJson: async () => ({ alerts: [] }), timers, onStatus: (j) => seen.push(j) });
  feed.start();
  await timers.flush();
  assert.equal(feed.mode(), "polling");
  feed.stop(); feed.stop();
  await timers.advance(20000);
  assert.equal(seen.length, 1, "only the initial fetch");
});
