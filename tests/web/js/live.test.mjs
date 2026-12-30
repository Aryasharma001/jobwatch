import test from "node:test";
import assert from "node:assert/strict";
import { mmss, deriveView, countsView, titleWithCount, createFeed, hhmm, jobsSignature, shouldRefreshTop, createTopRefresher,
  pickFeed, LIVE_NAME } from "../../../src/jobwatch/web/static/js/modules/live.js";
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

test("deriveView: an old status with an applying block reads as checking or waiting, never applying", () => {
  const v = deriveView({ applying: { current: { label: "Acme Corp: Engineer" } }, scheduler: { state: "checking" } }, 0,
                       { clock });
  assert.equal(v.state, "checking");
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
  assert.equal(v.detail, "Next check at 14:05. Whole-market search in 1:01:00");
  assert.equal(deriveView(st, 1500, { clock }).count, "00:00");
});

test("deriveView: paused, offline, network error, empty", () => {
  assert.equal(deriveView({ scheduler: { running: false } }, 0, { clock }).state, "paused");
  assert.equal(deriveView({ scheduler: { running: false } }, 0, { clock }).text, "Not checking");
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

/* ---------------------------------------------------------------- one stream for every tab */

// The browser's Web Locks for one origin: one holder per name, waiters in request order, a waiting request can be aborted.
class FakeLocks {
  constructor() { this.held = new Map(); this.queues = new Map(); this.requests = 0; }
  request(name, opts, cb) {
    if (typeof opts === "function") { cb = opts; opts = {}; }
    this.requests += 1;
    return new Promise((resolve, reject) => {
      const entry = { name, cb, resolve, reject };
      const queue = this.queues.get(name) ?? this.queues.set(name, []).get(name);
      if (opts.steal) {                                      // the holder loses the lock at once, the stealer goes first
        const robbed = this.held.get(name);
        if (robbed) { robbed.stolen = true; this.held.delete(name); robbed.reject(new DOMException("stolen", "AbortError")); }
        queue.unshift(entry);
        this.next(name);
        return;
      }
      opts.signal?.addEventListener("abort", () => {
        const at = queue.indexOf(entry);
        if (at >= 0) { queue.splice(at, 1); reject(new DOMException("aborted", "AbortError")); }
      });
      queue.push(entry);
      this.next(name);
    });
  }
  next(name) {
    const queue = this.queues.get(name) ?? [];
    if (this.held.get(name) || !queue.length) return;
    const entry = queue.shift();
    this.held.set(name, entry);
    queueMicrotask(async () => {
      let value, error = null;
      try { value = await entry.cb({ name, mode: "exclusive" }); } catch (e) { error = e; }
      if (entry.stolen) return;                            // its request was already rejected; the lock is someone else's
      this.held.delete(name);
      if (error) entry.reject(error); else entry.resolve(value);
      this.next(name);
    });
  }
}

// BroadcastChannel: a copy of each message to every other open channel of the same name, never to the sender.
class FakeChannel {
  static buses = new Map();
  static reset() { FakeChannel.buses = new Map(); }
  constructor(name) {
    this.name = name;
    this.closed = false;
    this.onmessage = null;
    (FakeChannel.buses.get(name) ?? FakeChannel.buses.set(name, new Set()).get(name)).add(this);
  }
  postMessage(data) {
    if (this.closed) throw new DOMException("closed", "InvalidStateError");
    const copy = structuredClone(data);
    for (const other of FakeChannel.buses.get(this.name)) {
      if (other !== this) queueMicrotask(() => { if (!other.closed) other.onmessage?.({ data: copy }); });
    }
  }
  close() { this.closed = true; FakeChannel.buses.get(this.name)?.delete(this); }
}

function tabsRig(n, over = {}) {
  FakeES.reset();
  FakeChannel.reset();
  const timers = new FakeTimers();
  const locks = over.locks ?? new FakeLocks();
  const tabs = [];
  for (let i = 0; i < n; i++) {
    const tab = { hidden: Boolean(over.hidden?.[i]) };
    const log = { status: [], alerts: [], reach: [], fetched: [], modes: [] };
    const fetchJson = async (url) => {
      log.fetched.push(url);
      if (over.failFetch) throw new Error("down");
      return url.startsWith("/api/alerts") ? { alerts: over.alerts ?? [] } : { server_time: 1, from: i };
    };
    const feed = pickFeed({
      locks: over.noLocks ? undefined : locks, BroadcastChannelCtor: over.noChannel ? undefined : FakeChannel,
      EventSourceCtor: FakeES,
      fetchJson, timers, lastAlert: over.lastAlert?.[i] ?? 0, rejoinMs: 10000,
      onStatus: (j) => log.status.push(j), onAlert: (a) => log.alerts.push(a.id), onReachable: (b) => log.reach.push(b),
      onMode: (m) => log.modes.push(m), isHidden: () => tab.hidden,
    });
    tabs.push(Object.assign(tab, { feed, log }));
  }
  const open = () => FakeES.instances.filter((es) => !es.closed);
  const holders = () => tabs.filter((t) => ["sse", "polling"].includes(t.feed.mode()));
  return {
    tabs, timers, locks, open, holders,
    startAll: async () => { for (const t of tabs) t.feed.start(); await timers.flush(); },
  };
}

test("shared: one tab among four opens the stream and every tab gets each status and each alert once", async () => {
  const { tabs, timers, open, holders, startAll } = tabsRig(4);
  await startAll();
  assert.equal(LIVE_NAME, "jobwatch-live");
  assert.equal(open().length, 1, "one connection for all four tabs");
  assert.equal(open()[0].url, "/api/events?since=0");
  assert.equal(holders().length, 1);
  assert.deepEqual(tabs.map((t) => t.feed.mode()).filter((m) => m === "follower").length, 3);
  for (const t of tabs) {
    assert.deepEqual(t.log.fetched, ["/api/status", "/api/alerts?after=0"], "the one-shot start fetches, as before");
  }
  const es = open()[0];
  es.emit("status", { server_time: 5 });
  es.emit("alert", { id: 3, title: "a", loud: true });
  es.emit("alert", { id: 3, title: "a", loud: true });
  es.emit("alert", { id: 2, title: "older" });
  es.emit("alert", { id: 4, title: "b" });
  await timers.flush();
  for (const t of tabs) {
    assert.deepEqual(t.log.status.at(-1), { server_time: 5 });
    assert.deepEqual(t.log.alerts, [3, 4], "each alert once per tab, never an older one");
  }
  for (const t of tabs) t.feed.stop();
});

test("shared: when the holder's page goes, another tab opens the stream from the last alert id it saw", async () => {
  const { tabs, timers, open, holders, startAll } = tabsRig(3, { lastAlert: [0, 0, 0] });
  await startAll();
  const first = holders()[0];
  open()[0].emit("alert", { id: 7, title: "a" });
  await timers.flush();
  first.feed.stop();                                   // pagehide
  assert.equal(open().length, 0, "the holder's stream closes with its page");
  await timers.flush();
  assert.equal(open().length, 1);
  assert.equal(open()[0].url, "/api/events?since=7", "resumes after the last alert every tab has");
  const second = holders()[0];
  assert.notEqual(second, first);
  open()[0].emit("alert", { id: 7, title: "a" });   // a replay from the server is not shown again
  open()[0].emit("alert", { id: 8, title: "c" });
  open()[0].emit("status", { server_time: 9 });
  await timers.flush();
  for (const t of tabs.filter((x) => x !== first)) {
    assert.deepEqual(t.log.alerts, [7, 8]);
    assert.deepEqual(t.log.status.at(-1), { server_time: 9 });
  }
  assert.deepEqual(first.log.alerts, [7], "nothing reaches a page that is gone");
  assert.equal(first.feed.mode(), "stopped");
  for (const t of tabs) t.feed.stop();
  assert.equal(open().length, 0);
});

test("shared: a tab whose page knew a newer alert resumes from that one", async () => {
  const { tabs, timers, open } = tabsRig(2, { lastAlert: [0, 12] });
  tabs[0].feed.start();
  await timers.flush();
  tabs[1].feed.start();
  await timers.flush();
  tabs[0].feed.stop();
  await timers.flush();
  assert.equal(open()[0].url, "/api/events?since=12");
  tabs[1].feed.stop();
});

test("shared: leave() closes the holder's stream before its own navigation and asks again only if the page stayed", async () => {
  const { tabs, timers, open, holders, startAll } = tabsRig(2);
  await startAll();
  const first = holders()[0];
  const other = tabs.find((t) => t !== first);
  const es = open()[0];
  first.feed.leave();
  assert.equal(es.closed, true, "closed at once, before the click's request goes out");
  await timers.flush();
  assert.equal(other.feed.mode(), "sse", "the other tab took the stream over");
  assert.equal(first.feed.mode(), "follower");
  open()[0].emit("status", { server_time: 3 });
  await timers.flush();
  assert.deepEqual(first.log.status.at(-1), { server_time: 3 }, "the leaving page still shows updates");
  await timers.advance(10000);                         // the navigation was a download: the page stayed
  assert.equal(open().length, 1, "it waits in line again and opens nothing");
  other.feed.stop();
  await timers.flush();
  assert.equal(first.feed.mode(), "sse");
  assert.equal(open().length, 1);
  first.feed.stop();
});

test("shared: a single tab that leaves opens its stream again from where it was", async () => {
  const { tabs, timers, open, startAll } = tabsRig(1);
  await startAll();
  open()[0].emit("alert", { id: 5, title: "a" });
  tabs[0].feed.leave();
  await timers.flush();
  assert.equal(open().length, 0, "no stream while the next page loads");
  await timers.advance(9999);
  assert.equal(open().length, 0);
  await timers.advance(1);
  assert.equal(open().length, 1);
  assert.equal(open()[0].url, "/api/events?since=5");
  tabs[0].feed.stop();
  assert.equal(timers.pending(), 0);
});

test("shared: the holder's polling fallback and its probe serve every tab", async () => {
  const { tabs, timers, open, holders, startAll } = tabsRig(3);
  await startAll();
  const holder = holders()[0];
  const index = tabs.indexOf(holder);
  for (let i = 0; i < 3; i++) open()[0].emit("error");
  assert.equal(holder.feed.mode(), "polling");
  for (const t of tabs) t.log.fetched.length = 0;
  await timers.advance(5000);
  for (const t of tabs) {
    if (t === holder) assert.ok(t.log.fetched.includes("/api/status"));
    else assert.deepEqual(t.log.fetched, [], "followers fetch nothing themselves");
    assert.deepEqual(t.log.status.at(-1), { server_time: 1, from: index }, "the holder's poll reaches every tab");
  }
  await timers.advance(55000);
  assert.equal(open().length, 1, "the probe opened");
  open()[0].emit("status", { server_time: 2 });
  await timers.flush();
  assert.equal(holder.feed.mode(), "sse");
  for (const t of tabs) assert.deepEqual(t.log.status.at(-1), { server_time: 2 });
  for (const t of tabs) t.feed.stop();
  assert.equal(timers.pending(), 0, "stop clears every timer");
});

test("shared: reachability is relayed", async () => {
  const { tabs, timers, open, holders, startAll } = tabsRig(2, { failFetch: true });
  await startAll();
  const holder = holders()[0];
  const other = tabs.find((t) => t !== holder);
  for (let i = 0; i < 3; i++) open()[0].emit("error");
  await timers.advance(5000);
  assert.equal(other.log.reach.at(-1), false);
  for (const t of tabs) t.feed.stop();
});

test("without navigator.locks or BroadcastChannel every tab has its own stream, exactly as before", async () => {
  for (const over of [{ noLocks: true }, { noChannel: true }]) {
    const { tabs, timers, open, startAll } = tabsRig(3, over);
    await startAll();
    assert.equal(open().length, 3);
    assert.ok(open().every((es) => es.url === "/api/events"));
    for (const t of tabs) {
      assert.equal(t.feed.mode(), "sse");
      assert.deepEqual(t.log.fetched, ["/api/status", "/api/alerts?after=0"]);
      assert.equal(t.feed.leave, undefined, "leaveLive does nothing to such a tab");
    }
    for (const t of tabs) t.feed.stop();
    assert.equal(timers.pending(), 0);
  }
});

test("shared: a lock request that fails gives the tab its own stream; a stopped tab withdraws its waiting request", async () => {
  const broken = { request() { throw new DOMException("no", "SecurityError"); } };
  const a = tabsRig(1, { locks: broken });
  await a.startAll();
  assert.equal(a.open().length, 1);
  assert.equal(a.open()[0].url, "/api/events");
  a.tabs[0].feed.leave();
  assert.equal(a.open().length, 1, "its own stream stays, as before");
  a.tabs[0].feed.stop();

  const rejecting = { request: () => Promise.reject(new DOMException("no", "SecurityError")) };
  const b = tabsRig(1, { locks: rejecting });
  await b.startAll();
  assert.equal(b.tabs[0].feed.mode(), "sse");
  b.tabs[0].feed.stop();

  const c = tabsRig(2);
  await c.startAll();
  const waiting = c.tabs.find((t) => t.feed.mode() === "follower");
  const holder = c.holders()[0];
  waiting.feed.stop();
  holder.feed.stop();
  await c.timers.flush();
  assert.equal(c.open().length, 0, "nobody is left to open it");
  assert.equal(c.locks.held.size, 0);
});

async function pollingHolder(rig) {
  const holder = rig.holders()[0];
  for (let i = 0; i < 3; i++) rig.open()[0].emit("error");
  assert.equal(holder.feed.mode(), "polling");
  await rig.timers.flush();
  return holder;
}

test("shared: a visible tab takes over from a hidden holder that polls; no alert twice, never two holders", async () => {
  const rig = tabsRig(3, { hidden: [false, false, false] });
  await rig.startAll();
  rig.open()[0].emit("alert", { id: 4, title: "a" });
  await rig.timers.flush();
  const holder = rig.holders()[0];
  holder.hidden = true;
  holder.feed.visibilityChanged();
  await rig.timers.flush();
  assert.equal(rig.holders()[0], holder, "a hidden holder on a live stream keeps it");
  await pollingHolder(rig);
  const now = rig.holders();
  assert.equal(now.length, 1, "exactly one holder after the takeover");
  assert.notEqual(now[0], holder, "a visible tab holds it now");
  assert.equal(now[0].hidden, false);
  assert.equal(holder.feed.mode(), "follower", "the old holder waits in line again");
  assert.equal(rig.open().length, 1);
  assert.equal(rig.open()[0].url, "/api/events?since=4");
  const fetched = holder.log.fetched.length;
  await rig.timers.advance(30000);
  assert.equal(holder.log.fetched.length, fetched, "the old holder stopped polling");
  rig.open()[0].emit("alert", { id: 4, title: "a" });
  rig.open()[0].emit("alert", { id: 5, title: "b" });
  rig.open()[0].emit("status", { server_time: 6 });
  await rig.timers.flush();
  for (const t of rig.tabs) {
    assert.deepEqual(t.log.alerts, [4, 5]);
    assert.deepEqual(t.log.status.at(-1), { server_time: 6 });
  }
  now[0].feed.stop();
  await rig.timers.flush();
  assert.equal(rig.holders().length, 1, "the lock passes on as before");
  for (const t of rig.tabs) t.feed.stop();
  assert.equal(rig.timers.pending(), 0);
});

test("shared: a hidden holder on a live stream keeps it, and so does a polling holder while every tab is hidden", async () => {
  const sse = tabsRig(2, { hidden: [true, false] });
  await sse.startAll();
  const first = sse.holders()[0];
  first.hidden = true;
  first.feed.visibilityChanged();
  for (const t of sse.tabs) t.feed.visibilityChanged();
  await sse.timers.advance(60000);
  assert.deepEqual(sse.holders(), [first]);
  assert.equal(first.feed.mode(), "sse");
  for (const t of sse.tabs) t.feed.stop();

  const rig = tabsRig(3, { hidden: [true, true, true] });
  await rig.startAll();
  const holder = await pollingHolder(rig);
  for (const t of rig.tabs) t.feed.visibilityChanged();
  await rig.timers.advance(5000);
  assert.deepEqual(rig.holders(), [holder], "one holder remains, nobody steals");
  const other = rig.tabs.find((t) => t !== holder);
  const polled = { server_time: 1, from: rig.tabs.indexOf(holder) };
  assert.deepEqual(other.log.status.at(-1), polled, "its polls still reach the others");
  other.hidden = false;                                  // the person comes back to another tab
  other.feed.visibilityChanged();
  await rig.timers.flush();
  assert.deepEqual(rig.holders(), [other]);
  for (const t of rig.tabs) t.feed.stop();
  assert.equal(rig.timers.pending(), 0);
});

test("shared: a tab opened after the holder went hidden and polling learns of it and takes over", async () => {
  const rig = tabsRig(2, { hidden: [true, false] });
  rig.tabs[0].feed.start();
  await rig.timers.flush();
  await pollingHolder(rig);
  rig.tabs[1].feed.start();
  await rig.timers.flush();
  assert.deepEqual(rig.holders(), [rig.tabs[1]]);
  assert.equal(rig.tabs[0].feed.mode(), "follower");
  for (const t of rig.tabs) t.feed.stop();
});

test("shared: a steal the browser refuses puts the tab back in line instead of opening its own stream", async () => {
  const locks = new FakeLocks();
  const plain = locks.request.bind(locks);
  const refused = () => Promise.reject(new DOMException("no", "NotSupportedError"));
  locks.request = (name, opts, cb) => (opts?.steal ? refused() : plain(name, opts, cb));
  const rig = tabsRig(2, { locks, hidden: [true, false] });
  await rig.startAll();
  const holder = await pollingHolder(rig);
  await rig.timers.flush();
  assert.deepEqual(rig.holders(), [holder]);
  const other = rig.tabs.find((t) => t !== holder);
  assert.equal(other.feed.mode(), "follower");
  holder.feed.stop();
  await rig.timers.flush();
  assert.deepEqual(rig.holders(), [other], "it still gets the lock when the holder goes");
  assert.equal(rig.open().length, 1);
  other.feed.stop();
});

test("feed: each alert says how it came: on the event stream, or from a fetch", async () => {
  const got = [];
  const { feed, timers, responses } = rig({ opts: { onAlert: (a, via) => got.push([a.id, via]) } });
  responses.alerts = { alerts: [{ id: 1 }] };
  feed.start();
  await timers.flush();
  FakeES.last().emit("alert", { id: 2 });
  assert.deepEqual(got, [[1, "fetch"], [2, "stream"]]);
  feed.stop();
});

test("shared: the holder's alerts come on its own stream, the other tab's on the channel; the query stays", async () => {
  FakeES.reset();
  FakeChannel.reset();
  const timers = new FakeTimers();
  const locks = new FakeLocks();
  const got = [[], []];
  const feeds = got.map((log) => pickFeed({
    locks, BroadcastChannelCtor: FakeChannel, EventSourceCtor: FakeES, timers, rejoinMs: 10000,
    fetchJson: async (u) => (u.startsWith("/api/alerts") ? { alerts: [] } : { server_time: 1 }),
    url: () => "/api/events?notify=1", onAlert: (a, via) => log.push([a.id, via]),
  }));
  for (const f of feeds) f.start();
  await timers.flush();
  const open = FakeES.instances.filter((es) => !es.closed);
  assert.equal(open.length, 1);
  assert.equal(open[0].url, "/api/events?notify=1&since=0");
  open[0].emit("alert", { id: 5 });
  await timers.flush();
  const holder = feeds.findIndex((f) => ["sse", "polling"].includes(f.mode()));
  assert.deepEqual(got[holder], [[5, "stream"]]);
  assert.deepEqual(got[1 - holder], [[5, "channel"]]);
  for (const f of feeds) f.stop();
});
