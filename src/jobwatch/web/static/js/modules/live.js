/* live.js: live status pill, countdown, count badges and alert delivery.

   Transport: EventSource on /api/events (events `status` = same JSON as /api/status, `alert` = alert object). If EventSource is missing,
   or errors repeatedly (maxErrors errors without a stable connection or message), it falls back to polling /api/status (5s) and
   /api/alerts (3s), and quietly probes SSE again later (60s, doubling to 5min) so a flapping server cannot cause a reconnect storm.
   Everything is cleaned up by stopLive() (main.js calls it on pagehide).
   One stream for every tab (createSharedFeed, when the browser has navigator.locks and BroadcastChannel): only the tab holding
   the Web Lock LIVE_NAME runs the transport above and relays each status, alert (with its id) and reachability change on the
   BroadcastChannel LIVE_NAME; the other tabs render from the channel and open no connection, so open tabs never use up the
   browser's few connections per host. When the holder goes (pagehide, close, or leaveLive() as it starts loading another
   page) the lock passes to a waiting tab, which opens the stream from the last alert id it saw (?since=). Every tab still
   shows and sounds each alert once.
   Without those two APIs every tab has its own stream, as before.
   Each alert reaches onAlert(alert, via): via "stream" when it came on this tab's own event stream, "channel" when the holder
   relayed it, "fetch" when it was polled. Only "stream" alerts become Chrome notifications (notifications.js), and the stream's
   address carries notify=1 while they are on (restartLive() opens it again when that changes).

   Exports: mmss, clockTime, hhmm, deriveView, countsView, titleWithCount, jobsSignature, shouldRefreshTop, createTopRefresher, createFeed,
            createSharedFeed, pickFeed, LIVE_NAME, initLive, stopLive, refreshLive, leaveLive, restartLive.
   Hooks (all optional; absent elements are skipped):
     [data-live]              status block. Gets data-state="waiting|checking|applying|paused|error" and class "sweep--<state>" (old ones removed).
       [data-live-dot]        left alone (css styles it from the block state); JS only makes sure it is aria-hidden.
       [data-live-text]       short pill text: "Next check in 04:12", "Checking 3 / 312", "Not checking", "Cannot reach jobwatch".
       [data-countdown]       mm:ss (h:mm:ss) until the next check while waiting; empty and hidden otherwise. Also ticks every second.
       [data-live-big]        longer headline (legacy hero text), e.g. "Waiting for the next check".
       [data-live-detail]     one line of detail, e.g. "Next check at 14:05. Whole-market search in 41:00".
     [data-needs-count]       text = needs-you count, hidden when 0.
     [data-count="K"]         K in new_today | strong_total | needs_you | total | applied ("applied_today/cap").
     [data-alert-feed]        ul that new alerts are prepended to. Rows: li.alert.alert--loud|soft[data-id] > span.alert__when, strong.alert__title (a when
                              the alert has a local link; a click anywhere on the row opens it), span.alert__msg. Elements with
                              [data-empty] inside the feed are removed on first alert.
     <meta name="last-alert">   last seen alert id (older alerts are never replayed).
     #dash-top                  dashboard Top fits section. When a status shows a different total / strong_total / new_today than the previous one
                                (the first status only sets the baseline), the current page is fetched again 1.5 s later (never two at once) and the
                                section is replaced in place, then jw:swap {preview: true} fires. Skipped while the tab is hidden (done once it is
                                visible again), while focus is inside the section or one of its forms has aria-busy (retried every 5 s), and silently
                                when the fetch fails, is not same-origin HTML or has no #dash-top.
   Hook additions: [data-live-big], [data-live-detail], [data-count="K"], [data-alert-feed], [data-empty] inside the feed, [data-state] and
     class sweep--<state> on [data-live], rows classes above, #dash-top.
   Event: every status received fires CustomEvent "jw:status" on document ({detail: status}); assist.js reads it.
   Document title gets a "(N) " prefix while N > 0 things need you. */

import { api, meta } from "./dom.js";
import { sameOrigin } from "./enhance.js";
import { browserAlertsOn, showBrowserAlert, streamUrl } from "./notifications.js";
import { beep } from "./sound.js";
import { normalizeAlert, showAlertToast } from "./toast.js";

const pad = (n) => String(n).padStart(2, "0");

/** 75 -> "01:15", 3725 -> "1:02:05". Negative and NaN clamp to "00:00". */
export function mmss(sec) {
  const total = Math.max(0, Math.round(Number(sec) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

export function clockTime(ts, locale) {
  return new Date(ts * 1000).toLocaleTimeString(locale ?? [], { hour: "2-digit", minute: "2-digit" });
}

export function hhmm(ts) {
  const d = new Date(ts * 1000);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/**
 * Map /api/status JSON to what the UI shows. Pure.
 * nowSec is "server now" in seconds (Date.now()/1000 + clock offset). offline=true when the last fetch failed.
 */
export function deriveView(status, nowSec, { offline = false, clock = clockTime } = {}) {
  if (offline) {
    return { state: "error", text: "Cannot reach jobwatch", big: "Cannot reach jobwatch (is it still running?)", count: "", detail: "" };
  }
  if (!status) return { state: "paused", text: "", big: "", count: "", detail: "" };
  const sc = status.scheduler ?? {};
  if (sc.state === "checking") {
    const count = Array.isArray(sc.progress) ? `${sc.progress[0]} / ${sc.progress[1]}` : "";
    return { state: "checking", text: count ? `Checking ${count}` : "Checking", big: `Checking ${sc.what || ""} now...`.replace("  ", " "),
             count, detail: "Looking for new jobs. You will be alerted if something fits." };
  }
  if (sc.running && sc.next_watch_at) {
    const count = mmss(sc.next_watch_at - nowSec);
    let detail = `Next check at ${clock(sc.next_watch_at)}`;
    if (sc.next_market_at) detail += `. Whole-market search in ${mmss(sc.next_market_at - nowSec)}`;
    if (status.network && status.network.ok === false) {
      return { state: "error", text: "No connection", big: `No connection: ${status.network.message || "network problem"}`, count: "", detail };
    }
    return { state: "waiting", text: `Next check in ${count}`, big: "Waiting for the next check", count, detail };
  }
  if (status.network && status.network.ok === false) {
    return { state: "error", text: "No connection", big: `No connection: ${status.network.message || "network problem"}`, count: "", detail: "" };
  }
  return { state: "paused", text: "Not checking", big: "Scheduled checking is not running", count: "",
           detail: "Press Check now in Settings." };
}

/** /api/status counts -> display strings keyed by [data-count] value, plus the numeric needs-you count. Pure. */
export function countsView(status) {
  const c = status?.counts ?? {};
  const n = (v) => String(Number.isFinite(Number(v)) ? Number(v) : 0);
  return {
    needs: Number(c.waiting ?? c.needs_you) || 0,     // the Applications badge: Waiting for you (older servers: needs_you)
    values: {
      new_today: n(c.new_today), strong_total: n(c.strong_total), needs_you: n(c.needs_you), total: n(c.total),
      applied: `${n(c.applied_today)}/${n(c.cap)}`,
    },
  };
}

/** "(3) Jobs - jobwatch" for needs=3; strips an existing prefix first. Pure. */
export function titleWithCount(baseTitle, needs) {
  const clean = String(baseTitle).replace(/^\(\d+\)\s+/, "");
  return needs > 0 ? `(${needs}) ${clean}` : clean;
}

/** "total|strong_total|new_today" from /api/status, or null when none of the three is a number. Pure. */
export function jobsSignature(status) {
  const c = status?.counts;
  const parts = [c?.total, c?.strong_total, c?.new_today].map((v) => (Number.isFinite(v) ? String(v) : ""));
  return parts.every((p) => p === "") ? null : parts.join("|");
}

/** True when both signatures are known and differ (prev is null until the first status has been seen). Pure. */
export function shouldRefreshTop(prevSig, nextSig) {
  return prevSig !== null && nextSig !== null && prevSig !== nextSig;
}

/**
 * Debounced, one-at-a-time refresh of a page region, no DOM. Injected: load() -> Promise<node|null>, apply(node), isHidden(), isBusy(), timers.
 * request() asks for a refresh (coalesced into one run delayMs later; a request during a fetch runs once more after it). A busy region
 * is retried after retryMs; a hidden page waits for resume(). A failed or empty load drops the request: the next request retries.
 * Returns { request, resume, cancel }.
 */
export function createTopRefresher({
  load, apply, isHidden = () => false, isBusy = () => false,
  timers = { setTimeout: globalThis.setTimeout.bind(globalThis), clearTimeout: globalThis.clearTimeout.bind(globalThis) },
  delayMs = 1500, retryMs = 5000,
} = {}) {
  let timer = null;
  let inFlight = false;
  let wanted = false;
  let dead = false;

  function schedule() {
    if (dead || !wanted || timer !== null || inFlight || isHidden()) return;
    timer = timers.setTimeout(run, isBusy() ? retryMs : delayMs);
  }

  async function run() {
    timer = null;
    if (dead || inFlight || !wanted) return;
    if (isHidden() || isBusy()) { schedule(); return; }
    inFlight = true;
    wanted = false;
    let node = null;
    try { node = await load(); } catch { node = null; }
    inFlight = false;
    if (dead) return;
    if (node && !isHidden() && !isBusy()) apply(node);
    else if (node) wanted = true;
    schedule();
  }

  return {
    request() { wanted = true; schedule(); },
    resume() { schedule(); },
    cancel() {
      dead = true;
      if (timer !== null) { timers.clearTimeout(timer); timer = null; }
    },
  };
}

/**
 * Transport state machine, no DOM. Injected: EventSourceCtor (may be undefined), fetchJson(url) -> Promise<object>, timers, now().
 * Callbacks: onStatus(obj), onAlert(obj, "stream"|"fetch"), onMode("sse"|"polling"|"stopped"), onReachable(bool).
 * `url` may be a function, read each time a stream opens. fetchOnStart=false skips the one-shot status and alerts fetch of
 * start().
 * Returns { start, stop, refresh, mode, setLastAlert }.
 */
export function createFeed({
  EventSourceCtor, fetchJson, timers = { setTimeout: globalThis.setTimeout.bind(globalThis), clearTimeout: globalThis.clearTimeout.bind(globalThis) },
  now = () => Date.now(), url = "/api/events", onStatus = () => {}, onAlert = () => {}, onMode = () => {}, onReachable = () => {},
  maxErrors = 3, stableMs = 10000, statusPollMs = 5000, alertPollMs = 3000, sseRetryMs = 60000, sseRetryMaxMs = 300000, lastAlert = 0,
  fetchOnStart = true,
} = {}) {
  let es = null;
  let mode = "stopped";
  let stopped = true;
  let errors = 0;
  let openedAt = 0;
  let retryDelay = sseRetryMs;
  let probing = false;
  let last = Number(lastAlert) || 0;
  const handles = { status: null, alerts: null, retry: null };

  const setMode = (m) => { if (m !== mode) { mode = m; onMode(m); } };
  const clear = (key) => { if (handles[key] !== null) { timers.clearTimeout(handles[key]); handles[key] = null; } };

  function deliverAlert(a, via) {
    const id = Number(a?.id) || 0;
    if (id && id <= last) return false;
    if (id) last = id;
    onAlert(a, via);
    return true;
  }

  async function fetchStatus() {
    try {
      const j = await fetchJson("/api/status");
      if (stopped) return;
      onReachable(true);
      onStatus(j);
    } catch {
      if (!stopped) onReachable(false);
    }
  }

  async function fetchAlerts() {
    try {
      const j = await fetchJson(`/api/alerts?after=${last}`);
      if (stopped) return;
      let any = false;
      for (const a of j?.alerts ?? []) any = deliverAlert(a, "fetch") || any;
      if (any && mode === "polling") fetchStatus();
    } catch { /* quiet: the status loop reports reachability */ }
  }

  function loop(key, fn, ms) {
    const tick = async () => {
      handles[key] = null;
      await fn();
      if (!stopped && mode === "polling") handles[key] = timers.setTimeout(tick, ms);
    };
    handles[key] = timers.setTimeout(tick, ms);
  }

  function startPolling() {
    setMode("polling");
    if (handles.status === null) loop("status", fetchStatus, statusPollMs);
    if (handles.alerts === null) loop("alerts", fetchAlerts, alertPollMs);
  }

  function stopPolling() { clear("status"); clear("alerts"); }

  function closeEs() {
    if (!es) return;
    try { es.close(); } catch { /* already closed */ }
    es = null;
  }

  function armRetry() {
    clear("retry");
    handles.retry = timers.setTimeout(() => { handles.retry = null; if (!stopped) openSse(true); }, retryDelay);
    retryDelay = Math.min(retryDelay * 2, sseRetryMaxMs);
  }

  function fallback() {
    closeEs();
    probing = false;
    startPolling();
    armRetry();
  }

  function openSse(probe) {
    if (typeof EventSourceCtor !== "function") { startPolling(); return; }
    let source;
    try { source = new EventSourceCtor(typeof url === "function" ? url() : url); } catch { if (!probe) startPolling(); return; }
    es = source;
    probing = probe;
    errors = 0;
    if (!probe) setMode("sse");
    const parse = (event) => { try { return JSON.parse(event.data); } catch { return null; } };
    const gotMessage = () => {
      errors = 0;
      if (probing || mode === "polling") {   // a probe produced real data: go back to push
        probing = false;
        stopPolling();
        clear("retry");
        retryDelay = sseRetryMs;
      }
      setMode("sse");
    };
    source.addEventListener("open", () => { openedAt = now(); });
    source.addEventListener("status", (event) => {
      const j = parse(event);
      if (!j || stopped) return;
      gotMessage();
      onReachable(true);
      onStatus(j);
    });
    source.addEventListener("alert", (event) => {
      const a = parse(event);
      if (!a || stopped) return;
      gotMessage();
      deliverAlert(a, "stream");
    });
    source.addEventListener("error", () => {
      if (stopped || es !== source) return;
      if (probing) { closeEs(); probing = false; armRetry(); return; }
      if (openedAt && now() - openedAt >= stableMs) errors = 0;   // it had been healthy: this is a normal reconnect
      openedAt = 0;
      errors += 1;
      if (errors >= maxErrors || source.readyState === 2) fallback();
    });
  }

  return {
    start() {
      if (!stopped) return;
      stopped = false;
      errors = 0;
      retryDelay = sseRetryMs;
      if (fetchOnStart) { fetchStatus(); fetchAlerts(); }
      openSse(false);
    },
    stop() {
      stopped = true;
      closeEs();
      stopPolling();
      clear("retry");
      setMode("stopped");
    },
    refresh() { if (!stopped) fetchStatus(); },
    mode: () => mode,
    setLastAlert(id) { last = Math.max(last, Number(id) || 0); },
  };
}

export const LIVE_NAME = "jobwatch-live";

/**
 * One stream shared by every tab (see the top of this file). Injected besides createFeed's options: locks (navigator.locks),
 * BroadcastChannelCtor, AbortControllerCtor, rejoinMs. Modes: "sse" | "polling" while this tab holds the stream, "follower" while
 * another one does, "stopped". leave(): give the stream up now (this page is being replaced); the tab asks for it again after
 * rejoinMs if it is still here. A lock request that fails for another reason than our own abort gives this tab its own stream.
 * `url` may be a function, as in createFeed; the holder adds since=<last alert id> to it.
 * The holder tells the channel whether it is hidden and how it gets its data; a hidden tab that polls gets its timers slowed by
 * the browser, so a visible follower then takes the lock over (steal) and the old holder waits in line again: there is always
 * one holder, and each tab still drops an alert id it has seen. isHidden() is injected; call visibilityChanged() when it changes.
 * Returns { start, stop, refresh, mode, setLastAlert, leave, visibilityChanged }.
 */
export function createSharedFeed({
  locks, BroadcastChannelCtor, AbortControllerCtor = globalThis.AbortController, fetchJson,
  timers = { setTimeout: globalThis.setTimeout.bind(globalThis), clearTimeout: globalThis.clearTimeout.bind(globalThis) },
  url = "/api/events", onStatus = () => {}, onAlert = () => {}, onMode = () => {}, onReachable = () => {}, lastAlert = 0,
  rejoinMs = 10000, isHidden = () => false, ...feedOptions
} = {}) {
  let last = Number(lastAlert) || 0;
  let stopped = true;
  let channel = null;
  let inner = null;        // the transport, while this tab holds the stream (or has its own)
  let own = false;         // inner is this tab's own stream: the lock could not be used
  let release = null;      // ends the lock callback, which hands the lock on
  let waiting = null;      // the AbortController of a lock request not granted yet
  let heldBy = null;       // the request whose grant inner belongs to
  let holder = null;       // the holder's latest {hidden, mode}, as a follower heard it
  let rejoin = null;
  let mode = "stopped";

  const post = (msg) => { try { channel?.postMessage(msg); } catch { /* closed */ } };
  const announce = () => { if (inner && !own) post({ type: "holder", hidden: Boolean(isHidden()), mode }); };
  const setMode = (m) => { if (m !== mode) { mode = m; onMode(m); announce(); } };

  function deliver(a, via = "channel") {
    const id = Number(a?.id) || 0;
    if (id && id <= last) return false;
    if (id) last = id;
    onAlert(a, via);
    return true;
  }

  async function fetchStatus() {
    try {
      const j = await fetchJson("/api/status");
      if (stopped) return;
      onReachable(true);
      onStatus(j);
    } catch {
      if (!stopped) onReachable(false);
    }
  }

  async function fetchAlerts() {
    try {
      const j = await fetchJson(`/api/alerts?after=${last}`);
      if (stopped) return;
      for (const a of j?.alerts ?? []) deliver(a, "fetch");
    } catch { /* quiet, as createFeed */ }
  }

  function onMessage(event) {
    const m = event?.data;
    if (stopped || !m || typeof m !== "object") return;
    if (m.type === "hello") { announce(); return; }
    if (inner) return;
    if (m.type === "status") onStatus(m.status);
    else if (m.type === "alert") deliver(m.alert);
    else if (m.type === "reach") onReachable(Boolean(m.ok));
    else if (m.type === "holder") { holder = { hidden: Boolean(m.hidden), mode: m.mode }; takeOver(); }
  }

  function takeOver() {
    if (stopped || inner || own || isHidden() || !holder?.hidden || holder.mode !== "polling") return;
    holder = null;
    join(true);
  }

  function withSince() {
    const base = typeof url === "function" ? url() : url;
    return `${base}${base.includes("?") ? "&" : "?"}since=${last}`;
  }

  function transport(relay) {
    return createFeed({
      ...feedOptions, fetchJson, timers, lastAlert: last, fetchOnStart: false,
      url: relay ? withSince : url,
      onStatus: (j) => { onStatus(j); if (relay) post({ type: "status", status: j }); },
      onAlert: (a, via) => { if (deliver(a, via) && relay) post({ type: "alert", alert: a }); },
      onReachable: (ok) => { onReachable(ok); if (relay) post({ type: "reach", ok }); },
      onMode: setMode,
    });
  }

  function hold(ctl) {
    if (stopped || waiting !== ctl) return undefined;      // given up while the grant was on its way: hand it on at once
    waiting = null;
    heldBy = ctl;
    inner = transport(true);
    inner.start();
    announce();
    return new Promise((resolve) => { release = resolve; });
  }

  function alone() {
    if (stopped || inner) return;
    own = true;
    inner = transport(false);
    inner.start();
  }

  function join(steal = false) {
    if (stopped || inner || (waiting && !steal)) return;
    if (waiting) { const old = waiting; waiting = null; old.abort(); }     // a steal replaces our place in the line
    const abortable = !steal && typeof AbortControllerCtor === "function";      // a steal cannot carry a signal
    const ctl = abortable ? new AbortControllerCtor() : { signal: undefined, abort() {} };
    waiting = ctl;
    setMode("follower");
    let granted;
    try {
      granted = locks.request(LIVE_NAME, steal ? { steal: true } : ctl.signal ? { signal: ctl.signal } : {}, () => hold(ctl));
    } catch {
      waiting = null;
      if (steal) join(); else alone();
      return;
    }
    Promise.resolve(granted).catch(() => {
      if (heldBy === ctl) { lost(); return; }              // another tab took the lock over: wait in line again
      if (waiting === ctl) waiting = null;
      if (ctl.signal?.aborted) return;
      if (steal) join(); else alone();
    });
  }

  function giveUp() {
    if (waiting) { const ctl = waiting; waiting = null; ctl.abort(); }
    if (inner && !own) {
      inner.stop();
      inner = null;
      heldBy = null;
      const done = release;
      release = null;
      done?.();
    }
  }

  function lost() {
    giveUp();
    if (stopped) return;
    setMode("follower");
    join();
  }

  return {
    start() {
      if (!stopped) return;
      stopped = false;
      try {
        channel = new BroadcastChannelCtor(LIVE_NAME);
        channel.onmessage = onMessage;
      } catch { channel = null; }
      fetchStatus();
      fetchAlerts();
      if (channel) { join(); post({ type: "hello" }); } else alone();
    },
    stop() {
      stopped = true;
      if (rejoin !== null) { timers.clearTimeout(rejoin); rejoin = null; }
      giveUp();
      inner?.stop();
      inner = null;
      own = false;
      try { channel?.close(); } catch { /* closed */ }
      channel = null;
      setMode("stopped");
    },
    leave() {
      if (stopped || own) return;
      giveUp();
      setMode("follower");
      if (rejoin !== null) timers.clearTimeout(rejoin);
      rejoin = timers.setTimeout(() => { rejoin = null; join(); }, rejoinMs);
    },
    refresh() { if (stopped) return; if (inner) inner.refresh(); else fetchStatus(); },
    mode: () => mode,
    setLastAlert(id) { last = Math.max(last, Number(id) || 0); inner?.setLastAlert(id); },
    visibilityChanged() { if (inner) announce(); else takeOver(); },
  };
}

/** createSharedFeed when both `locks.request` and BroadcastChannelCtor exist, else createFeed with the same options. */
export function pickFeed({ locks, BroadcastChannelCtor, ...opts } = {}) {
  if (typeof locks?.request === "function" && typeof BroadcastChannelCtor === "function") {
    return createSharedFeed({ locks, BroadcastChannelCtor, ...opts });
  }
  return createFeed(opts);
}

/* ------------------------------------------------------------------------------------------ DOM binding */

let feed = null;
let tickTimer = null;
let status = null;
let offset = 0;
let offline = false;
let baseTitle = "";
let pending = [];
let seenAlert = 0;         // the newest alert id this page has shown: a restarted stream never replays older ones
let stateClasses = [];
let jobsSig = null;
let topRefresher = null;

function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

function addToFeed(a) {
  for (const list of document.querySelectorAll("[data-alert-feed]")) {
    for (const empty of list.querySelectorAll("[data-empty]")) empty.remove();
    const li = document.createElement("li");
    li.className = `alert alert--${a.loud ? "loud" : "soft"}`;
    li.dataset.id = String(a.id);
    const when = document.createElement("span");
    when.className = "alert__when";
    when.textContent = hhmm(a.ts);
    const title = document.createElement("strong");
    title.className = "alert__title";
    if (a.link) {
      const link = document.createElement("a");
      link.href = a.link;
      link.textContent = a.title;
      title.append(link);
    } else {
      title.textContent = a.title;
    }
    const msg = document.createElement("span");
    msg.className = "alert__msg";
    msg.textContent = a.message;
    li.append(when, " ", title, " ", msg);
    const go = title.querySelector("a");
    if (go) li.addEventListener("click", (event) => { if (!event.target.closest("a")) go.click(); });
    list.insertBefore(li, list.firstChild);
  }
}

function flushAlerts() {
  const batch = pending;
  pending = [];
  if (!batch.length) return;
  for (const a of batch) { addToFeed(a); showAlertToast(a); }
  beep(batch.some((a) => a.loud));
}

function handleAlert(raw, via) {
  seenAlert = Math.max(seenAlert, Number(raw?.id) || 0);
  pending.push(normalizeAlert(raw));
  if (pending.length === 1) queueMicrotask(flushAlerts);
  if (via === "stream") showBrowserAlert(raw);
}

export function render() {
  const nowSec = Date.now() / 1000 + offset;
  const view = deriveView(status, nowSec, { offline });
  for (const block of document.querySelectorAll("[data-live]")) {
    block.dataset.state = view.state;
    for (const cls of stateClasses) block.classList.remove(cls);
    block.classList.add(`sweep--${view.state}`);
    block.querySelector("[data-live-dot]")?.setAttribute("aria-hidden", "true");
    const text = block.querySelector("[data-live-text]");
    if (text && view.text) setText(text, view.text);
    const countdown = block.querySelector("[data-countdown]");
    if (countdown) {
      const value = view.state === "waiting" ? view.count : "";
      setText(countdown, value);
      countdown.hidden = !value;
    }
    const big = block.querySelector("[data-live-big]");
    if (big) setText(big, view.big);
    const detail = block.querySelector("[data-live-detail]");
    if (detail) setText(detail, view.detail);
  }
  if (!status) return;
  const { needs, values } = countsView(status);
  for (const node of document.querySelectorAll("[data-count]")) {
    const v = values[node.dataset.count];
    if (v !== undefined) setText(node, v);
  }
  for (const badge of document.querySelectorAll("[data-needs-count]")) {
    setText(badge, String(needs));
    badge.hidden = needs === 0;
  }
  const title = titleWithCount(baseTitle, needs);
  if (document.title !== title) document.title = title;
}

const topNode = () => document.getElementById("dash-top");

function topBusy() {
  const top = topNode();
  return Boolean(top && (top.contains(document.activeElement) || top.querySelector('[aria-busy="true"]')));
}

async function loadTop() {
  if (!topNode()) return null;
  const res = await api(globalThis.location.href, { headers: { "X-JW-Partial": "top" }, timeoutMs: 15000 });
  if (!res.ok || !(res.headers.get("content-type") || "").includes("text/html") || !sameOrigin(res.url, globalThis.location.href)) return null;
  const doc = new DOMParser().parseFromString(await res.text(), "text/html");
  return doc.getElementById("dash-top");
}

function applyTop(node) {
  const current = topNode();
  if (!current || current.isEqualNode(node)) return;
  current.replaceWith(document.importNode(node, true));
  document.dispatchEvent(new CustomEvent("jw:swap", { detail: { url: globalThis.location.href, preview: true } }));
}

function noteJobs(j) {
  const sig = jobsSignature(j);
  if (sig === null) return;
  const changed = shouldRefreshTop(jobsSig, sig);
  jobsSig = sig;
  if (changed && topNode()) topRefresher?.request();
}

const onVisibility = () => { feed?.visibilityChanged?.(); if (!document.hidden) topRefresher?.resume(); };

function onStatus(j) {
  status = j;
  if (Number.isFinite(Number(j?.server_time))) offset = Number(j.server_time) - Date.now() / 1000;
  render();
  noteJobs(j);
  document.dispatchEvent(new CustomEvent("jw:status", { detail: j }));
}

export function initLive() {
  if (feed) { render(); return; }
  stateClasses = ["waiting", "checking", "applying", "paused", "error"].map((s) => `sweep--${s}`);
  baseTitle = document.title.replace(/^\(\d+\)\s+/, "");
  feed = pickFeed({
    locks: globalThis.navigator?.locks,
    BroadcastChannelCtor: globalThis.BroadcastChannel,
    EventSourceCtor: globalThis.EventSource,
    url: () => streamUrl("/api/events", browserAlertsOn()),
    fetchJson: (u) => api(u, { json: true, timeoutMs: 8000 }),
    lastAlert: Math.max(parseInt(meta("last-alert") || "0", 10) || 0, seenAlert),
    onStatus,
    onAlert: handleAlert,
    onReachable: (ok) => { if (offline === ok) { offline = !ok; render(); } },
    isHidden: () => document.hidden,
  });
  topRefresher = createTopRefresher({ load: loadTop, apply: applyTop, isHidden: () => document.hidden, isBusy: topBusy });
  document.addEventListener("visibilitychange", onVisibility);
  feed.start();
  tickTimer = setInterval(render, 1000);
  render();
}

export function refreshLive(refetch = true) { render(); if (refetch) feed?.refresh(); }

/** Open the stream again (its address changed: Chrome notifications were turned on or off). */
export function restartLive() { if (feed) { stopLive(); initLive(); } }

/** This page is about to be replaced (progress.js saw the click or submit): hand the shared stream on first, so the next page's
 *  request never waits behind it. Nothing changes for a tab with its own stream. */
export function leaveLive() { feed?.leave?.(); }

export function stopLive() {
  feed?.stop();
  feed = null;
  topRefresher?.cancel();
  topRefresher = null;
  document.removeEventListener("visibilitychange", onVisibility);
  clearInterval(tickTimer);
  tickTimer = null;
}
