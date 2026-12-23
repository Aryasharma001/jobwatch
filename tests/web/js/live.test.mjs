import test from "node:test";
import assert from "node:assert/strict";
import { mmss, deriveView, countsView, titleWithCount, createFeed, hhmm, jobsSignature, shouldRefreshTop, createTopRefresher } from "../../../src/jobwatch/web/static/js/modules/live.js";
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

/* ---------------------------------------------------------------- top fits refresh */

const st = (total, strong, fresh) => ({ counts: { total, strong_total: strong, new_today: fresh } });

test("jobsSignature: joins the three job counts, null when none is a number", () => {
  assert.equal(jobsSignature(st(220, 9, 4)), "220|9|4");
  assert.equal(jobsSignature(st(0, 0, 0)), "0|0|0");
  assert.equal(jobsSignature({ counts: { total: 5 } }), "5||");
  for (const bad of [null, undefined, {}, { counts: null }, { counts: {} }, { counts: { total: NaN, strong_total: "x", new_today: null } }, "oops", 7]) {
    assert.equal(jobsSignature(bad), null);
  }
});

test("shouldRefreshTop: the first status never triggers, an unchanged signature does not, any job count change does", () => {
  assert.equal(shouldRefreshTop(null, jobsSignature(st(10, 2, 1))), false);
  assert.equal(shouldRefreshTop(jobsSignature(st(10, 2, 1)), jobsSignature(st(10, 2, 1))), false);
  assert.equal(shouldRefreshTop(jobsSignature(st(10, 2, 1)), jobsSignature(st(11, 2, 1))), true);
  assert.equal(shouldRefreshTop(jobsSignature(st(10, 2, 1)), jobsSignature(st(10, 3, 1))), true);
  assert.equal(shouldRefreshTop(jobsSignature(st(10, 2, 1)), jobsSignature(st(10, 2, 2))), true);
  assert.equal(shouldRefreshTop(jobsSignature(st(10, 2, 1)), jobsSignature(st(9, 2, 1))), true);
});

test("shouldRefreshTop: missing or NaN counts neither throw nor trigger", () => {
  const known = jobsSignature(st(10, 2, 1));
  assert.equal(shouldRefreshTop(known, jobsSignature({})), false);
  assert.equal(shouldRefreshTop(known, jobsSignature(st(NaN, undefined, null))), false);
  assert.equal(shouldRefreshTop(jobsSignature({}), known), false);
  assert.equal(shouldRefreshTop(null, null), false);
});

function topRig(over = {}) {
  const timers = new FakeTimers();
  const log = { loads: 0, applied: [] };
  const state = { hidden: false, busy: false, node: { id: "n1" }, release: null, fail: false };
  const r = createTopRefresher({
    timers,
    load: () => {
      log.loads += 1;
      if (state.fail) return Promise.reject(new Error("down"));
      if (state.release === "hold") return new Promise((resolve) => { state.release = () => resolve(state.node); });
      return Promise.resolve(state.node);
    },
    apply: (n) => log.applied.push(n),
    isHidden: () => state.hidden, isBusy: () => state.busy,
    ...over,
  });
  return { r, timers, log, state };
}

test("top refresher: a burst of requests becomes one load after the delay", async () => {
  const { r, timers, log } = topRig();
  r.request(); r.request(); r.request();
  await timers.advance(1499);
  assert.equal(log.loads, 0);
  await timers.advance(1);
  assert.equal(log.loads, 1);
  assert.deepEqual(log.applied, [{ id: "n1" }]);
  await timers.advance(60000);
  assert.equal(log.loads, 1, "nothing more without a new request");
  assert.equal(timers.pending(), 0);
});

test("top refresher: a request during a fetch never starts a second fetch, it runs once more afterwards", async () => {
  const { r, timers, log, state } = topRig();
  state.release = "hold";
  r.request();
  await timers.advance(1500);
  assert.equal(log.loads, 1);
  r.request(); r.request();
  await timers.advance(10000);
  assert.equal(log.loads, 1, "still in flight");
  assert.equal(timers.pending(), 0);
  state.release();
  await timers.flush();
  assert.equal(log.applied.length, 1);
  assert.equal(timers.pending(), 1, "one follow-up scheduled");
  await timers.advance(1500);
  assert.equal(log.loads, 2);
  assert.equal(log.applied.length, 2);
});

test("top refresher: a busy region is retried after retryMs and swapped once it is free", async () => {
  const { r, timers, log, state } = topRig();
  state.busy = true;
  r.request();
  await timers.advance(5000);
  assert.equal(log.loads, 0);
  await timers.advance(5000);
  assert.equal(log.loads, 0);
  state.busy = false;
  await timers.advance(5000);
  assert.equal(log.loads, 1);
  assert.equal(log.applied.length, 1);
});

test("top refresher: becoming busy during the fetch drops that result and retries later", async () => {
  const { r, timers, log, state } = topRig();
  state.release = "hold";
  r.request();
  await timers.advance(1500);
  state.busy = true;
  state.release();
  await timers.flush();
  assert.equal(log.applied.length, 0);
  state.busy = false;
  state.release = null;
  await timers.advance(5000);
  assert.equal(log.loads, 2);
  assert.equal(log.applied.length, 1);
});

test("top refresher: nothing happens while hidden, resume runs it once when visible again", async () => {
  const { r, timers, log, state } = topRig();
  state.hidden = true;
  r.request(); r.request();
  assert.equal(timers.pending(), 0);
  await timers.advance(60000);
  assert.equal(log.loads, 0);
  r.resume();
  assert.equal(timers.pending(), 0, "still hidden");
  state.hidden = false;
  r.resume();
  await timers.advance(1500);
  assert.equal(log.loads, 1);
  assert.equal(log.applied.length, 1);
  r.resume();
  assert.equal(timers.pending(), 0, "nothing missed, nothing to do");
});

test("top refresher: hiding while the delay runs defers the load until resume", async () => {
  const { r, timers, log, state } = topRig();
  r.request();
  await timers.advance(1000);
  state.hidden = true;
  await timers.advance(1000);
  assert.equal(log.loads, 0);
  state.hidden = false;
  r.resume();
  await timers.advance(1500);
  assert.equal(log.loads, 1);
});

test("top refresher: a failed or empty load is dropped quietly and the next request retries", async () => {
  const { r, timers, log, state } = topRig();
  state.fail = true;
  r.request();
  await timers.advance(1500);
  assert.equal(log.loads, 1);
  await timers.advance(60000);
  assert.equal(log.loads, 1, "no retry loop");
  state.fail = false;
  state.node = null;
  r.request();
  await timers.advance(1500);
  assert.equal(log.loads, 2);
  assert.equal(log.applied.length, 0);
  state.node = { id: "n2" };
  r.request();
  await timers.advance(1500);
  assert.deepEqual(log.applied, [{ id: "n2" }]);
});

test("top refresher: cancel stops timers and discards an in-flight result", async () => {
  const { r, timers, log, state } = topRig();
  r.request();
  r.cancel();
  assert.equal(timers.pending(), 0);
  await timers.advance(5000);
  assert.equal(log.loads, 0);
  r.request(); r.resume();
  assert.equal(timers.pending(), 0);

  const b = topRig();
  b.state.release = "hold";
  b.r.request();
  await b.timers.advance(1500);
  b.r.cancel();
  b.state.release();
  await b.timers.flush();
  assert.equal(b.log.applied.length, 0);
  assert.equal(b.timers.pending(), 0);
});
