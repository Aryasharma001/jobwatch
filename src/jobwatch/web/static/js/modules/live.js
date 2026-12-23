/* live.js: live status pill, countdown, count badges and alert delivery.

   Transport: EventSource on /api/events (events `status` = same JSON as /api/status, `alert` = alert object). If EventSource is missing,
   or errors repeatedly (maxErrors errors without a stable connection or message), it falls back to polling /api/status (5s) and
   /api/alerts (3s), and quietly probes SSE again later (60s, doubling to 5min) so a flapping server cannot cause a reconnect storm.
   Everything is cleaned up by stopLive() (main.js calls it on pagehide).

   Exports: mmss, clockTime, hhmm, deriveView, countsView, titleWithCount, jobsSignature, shouldRefreshTop, createTopRefresher, createFeed,
            initLive, stopLive, refreshLive.
   Hooks (all optional; absent elements are skipped):
     [data-live]              status block. Gets data-state="waiting|checking|applying|paused|error" and class "sweep--<state>" (old ones removed).
       [data-live-dot]        left alone (css styles it from the block state); JS only makes sure it is aria-hidden.
       [data-live-text]       short pill text: "Next check in 04:12", "Checking 3 / 312", "Applying...", "Paused", "Cannot reach jobwatch".
       [data-countdown]       mm:ss (h:mm:ss) until the next check while waiting; empty and hidden otherwise. Also ticks every second.
       [data-live-big]        longer headline (legacy hero text), e.g. "Waiting for the next check".
       [data-live-detail]     one line of detail, e.g. "Next check at 14:05. Whole-market sweep in 41:00".
     [data-needs-count]       text = needs-you count, hidden when 0.
     [data-count="K"]         K in new_today | strong_total | needs_you | total | applied ("applied_today/cap").
     [data-alert-feed]        ul that new alerts are prepended to. Rows: li.alert.alert--loud|soft[data-id] > span.alert__when, strong.alert__title (a when
                              the alert has a local link), span.alert__msg. Elements with [data-empty] inside the feed are removed on first alert.
     <meta name="last-alert">   last seen alert id (older alerts are never replayed).
     #dash-top                  dashboard Top fits section. When a status shows a different total / strong_total / new_today than the previous one
                                (the first status only sets the baseline), the current page is fetched again 1.5 s later (never two at once) and the
                                section is replaced in place, then jw:swap {preview: true} fires. Skipped while the tab is hidden (done once it is
                                visible again), while focus is inside the section or one of its forms has aria-busy (retried every 5 s), and silently
                                when the fetch fails, is not same-origin HTML or has no #dash-top.
   Hook additions: [data-live-big], [data-live-detail], [data-count="K"], [data-alert-feed], [data-empty] inside the feed, [data-state] and
     class sweep--<state> on [data-live], rows classes above, #dash-top.
   Document title gets a "(N) " prefix while N > 0 things need you. */

import { api, meta } from "./dom.js";
import { sameOrigin } from "./enhance.js";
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
  const ap = status.applying ?? {};
  if (ap.current) {
    let detail = ap.detail || "working in your browser";
    if (ap.queued) detail += ` (${ap.queued} more waiting)`;
    return { state: "applying", text: "Applying...", big: `Applying: ${ap.current.label}`, count: "", detail };
  }
  if (sc.state === "checking") {
    const count = Array.isArray(sc.progress) ? `${sc.progress[0]} / ${sc.progress[1]}` : "";
    return { state: "checking", text: count ? `Checking ${count}` : "Checking", big: `Checking ${sc.what || ""} now...`.replace("  ", " "),
             count, detail: "Looking for new jobs. You will be alerted if something fits." };
  }
  if (sc.running && sc.next_watch_at) {
    const count = mmss(sc.next_watch_at - nowSec);
    let detail = `Next check at ${clock(sc.next_watch_at)}`;
    if (sc.next_market_at) detail += `. Whole-market sweep in ${mmss(sc.next_market_at - nowSec)}`;
    if (status.network && status.network.ok === false) {
      return { state: "error", text: "No connection", big: `No connection: ${status.network.message || "network problem"}`, count: "", detail };
    }
    return { state: "waiting", text: `Next check in ${count}`, big: "Waiting for the next check", count, detail };
  }
  if (status.network && status.network.ok === false) {
    return { state: "error", text: "No connection", big: `No connection: ${status.network.message || "network problem"}`, count: "", detail: "" };
  }
  return { state: "paused", text: "Paused", big: "Automatic checking is paused", count: "", detail: "Press Check now on the dashboard." };
}

/** /api/status counts -> display strings keyed by [data-count] value, plus the numeric needs-you count. Pure. */
export function countsView(status) {
  const c = status?.counts ?? {};
  const n = (v) => String(Number.isFinite(Number(v)) ? Number(v) : 0);
  return {
    needs: Number(c.needs_you) || 0,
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
 * Callbacks: onStatus(obj), onAlert(obj), onMode("sse"|"polling"|"stopped"), onReachable(bool).
 * Returns { start, stop, refresh, mode, setLastAlert }.
 */
export function createFeed({
  EventSourceCtor, fetchJson, timers = { setTimeout: globalThis.setTimeout.bind(globalThis), clearTimeout: globalThis.clearTimeout.bind(globalThis) },
  now = () => Date.now(), url = "/api/events", onStatus = () => {}, onAlert = () => {}, onMode = () => {}, onReachable = () => {},
  maxErrors = 3, stableMs = 10000, statusPollMs = 5000, alertPollMs = 3000, sseRetryMs = 60000, sseRetryMaxMs = 300000, lastAlert = 0,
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

  function deliverAlert(a) {
    const id = Number(a?.id) || 0;
    if (id && id <= last) return false;
    if (id) last = id;
    onAlert(a);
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
      for (const a of j?.alerts ?? []) any = deliverAlert(a) || any;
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
    try { source = new EventSourceCtor(url); } catch { if (!probe) startPolling(); return; }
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
      deliverAlert(a);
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
      fetchStatus();
      fetchAlerts();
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

/* ------------------------------------------------------------------------------------------ DOM binding */

let feed = null;
let tickTimer = null;
let status = null;
let offset = 0;
let offline = false;
let baseTitle = "";
let pending = [];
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

function handleAlert(raw) {
  pending.push(normalizeAlert(raw));
  if (pending.length === 1) queueMicrotask(flushAlerts);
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

const resumeTop = () => { if (!document.hidden) topRefresher?.resume(); };

function onStatus(j) {
  status = j;
  if (Number.isFinite(Number(j?.server_time))) offset = Number(j.server_time) - Date.now() / 1000;
  render();
  noteJobs(j);
}

export function initLive() {
  if (feed) { render(); return; }
  stateClasses = ["waiting", "checking", "applying", "paused", "error"].map((s) => `sweep--${s}`);
  baseTitle = document.title.replace(/^\(\d+\)\s+/, "");
  feed = createFeed({
    EventSourceCtor: globalThis.EventSource,
    fetchJson: (u) => api(u, { json: true, timeoutMs: 8000 }),
    lastAlert: parseInt(meta("last-alert") || "0", 10) || 0,
    onStatus,
    onAlert: handleAlert,
    onReachable: (ok) => { if (offline === ok) { offline = !ok; render(); } },
  });
  topRefresher = createTopRefresher({ load: loadTop, apply: applyTop, isHidden: () => document.hidden, isBusy: topBusy });
  document.addEventListener("visibilitychange", resumeTop);
  feed.start();
  tickTimer = setInterval(render, 1000);
  render();
}

export function refreshLive(refetch = true) { render(); if (refetch) feed?.refresh(); }

export function stopLive() {
  feed?.stop();
  feed = null;
  topRefresher?.cancel();
  topRefresher = null;
  document.removeEventListener("visibilitychange", resumeTop);
  clearInterval(tickTimer);
  tickTimer = null;
}
