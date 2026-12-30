import test from "node:test";
import assert from "node:assert/strict";
import { CONTENT_ENTRY, CONTENT_FILES, createBrowser, originPattern } from "../../extension/src/background/injector.js";
import { fakeArea, fakeFetch } from "./_fakes.mjs";
import { ns } from "./_ns.mjs";

const { MSG } = ns.messages;

function event() {
  const fns = [];
  return { fns, addListener: (fn, filter) => fns.push({ fn, filter }), fire: (...a) => fns.map(({ fn }) => fn(...a)) };
}

function fakeChrome({ alarm = null, granted = [], frames = [], local = {}, routes = {} } = {}) {
  const calls = [];
  const c = {
    calls,
    runtime: { id: "ext-test", onInstalled: event(), onStartup: event(), onMessage: event(), getURL: (p) => `chrome-extension://ext-test/${p}` },
    alarms: {
      onAlarm: event(),
      get: async (name) => { calls.push(["alarms.get", name]); return alarm; },
      create: async (name, info) => { calls.push(["alarms.create", name, info]); alarm = { name, ...info }; },
    },
    storage: { local: fakeArea(local), session: fakeArea() },
    permissions: { onAdded: event(), contains: async ({ origins }) => origins.every((o) => granted.includes(o)) },
    tabs: {
      onRemoved: event(),
      create: async (p) => { calls.push(["tabs.create", p]); return { id: 9, windowId: p.windowId }; },
      update: async (id, p) => { calls.push(["tabs.update", id, p]); return { id, windowId: 1 }; },
      get: async (id) => ({ id, status: "loading", url: "" }),
    },
    windows: { update: async (id, p) => calls.push(["windows.update", id, p]) },
    webNavigation: { onCompleted: event(), getAllFrames: async () => frames },
    scripting: { executeScript: async (p) => { calls.push(["executeScript", p]); return []; } },
    action: { setBadgeText: async (p) => calls.push(["setBadgeText", p]) },
  };
  return c;
}

let n = 0;
async function loadWorker(chrome) {
  globalThis.chrome = chrome;
  globalThis.fetch = fakeFetch(chrome.routes ?? {});
  await import(`../../extension/src/background/index.js?worker=${++n}`);
  await new Promise((r) => setImmediate(r));
}

function sendMessage(chrome, msg, sender) {
  return new Promise((resolve) => {
    const keep = chrome.runtime.onMessage.fns[0].fn(msg, sender, resolve);
    if (!keep) resolve(undefined);
  });
}

test("the worker registers its listeners at top level and creates a 0.5 minute alarm only if missing", async () => {
  const chrome = fakeChrome();
  await loadWorker(chrome);
  for (const ev of [chrome.runtime.onInstalled, chrome.runtime.onStartup, chrome.runtime.onMessage, chrome.alarms.onAlarm, chrome.permissions.onAdded, chrome.tabs.onRemoved, chrome.webNavigation.onCompleted]) assert.equal(ev.fns.length, 1);
  assert.deepEqual(chrome.calls.filter((c) => c[0] === "alarms.create"), [["alarms.create", "jobwatch-tick", { periodInMinutes: 0.5 }]]);
  assert.deepEqual(chrome.webNavigation.onCompleted.fns[0].filter, { url: [{ schemes: ["https"] }] });
  assert.equal(chrome.storage.local.accessLevel, "TRUSTED_CONTEXTS", "content scripts cannot read the token's storage area");
  assert.equal(chrome.storage.session.accessLevel, null, "session storage is already trusted-only by default");

  const existing = fakeChrome({ alarm: { name: "jobwatch-tick", periodInMinutes: 0.5 } });
  await loadWorker(existing);
  existing.runtime.onStartup.fire();
  await new Promise((r) => setImmediate(r));
  assert.equal(existing.calls.filter((c) => c[0] === "alarms.create").length, 0);
});

test("the worker routes UI and content messages and rejects strangers", async () => {
  const chrome = fakeChrome();
  await loadWorker(chrome);
  const status = await sendMessage(chrome, { type: MSG.STATUS }, { id: "ext-test" });
  assert.equal(status.paired, false);
  assert.equal(await sendMessage(chrome, { type: MSG.STATUS }, { id: "someone-else" }), undefined);
  assert.equal(await sendMessage(chrome, { type: MSG.PAIR, code: "1" }, { id: "ext-test", tab: { id: 3 } }), undefined, "pages cannot pair");
  const hello = await sendMessage(chrome, { type: MSG.HELLO }, { id: "ext-test", tab: { id: 3 }, frameId: 0, url: "https://jobs.example.com/" });
  assert.deepEqual(hello, { action: "none" });
  assert.equal(await sendMessage(chrome, { type: "ui:pause", paused: true }, { id: "ext-test" }), undefined, "there is no pause");
  const plan = await sendMessage(chrome, { type: MSG.PLAN, body: {} }, { id: "ext-test", tab: { id: 3 }, frameId: 0 });
  assert.deepEqual(plan, { ok: false, error: "No job is bound to this tab." });
});

const JOBWATCH_TAB = { id: 4, index: 1, windowId: 2 };
const fromPage = (url = "http://127.0.0.1:8765/jobs/41", extra = {}) => ({ id: "ext-test", tab: JOBWATCH_TAB, frameId: 0, url, origin: new URL(url).origin, ...extra });

test("Assisted apply from the jobwatch page opens the job next to that page and answers the page", async () => {
  const job = { id: 41, title: "Backend Engineer", company: "Acme Corp", url: "https://jobs.example.com/acme/41", apply_url: "https://jobs.example.com/acme/41/apply" };
  const chrome = fakeChrome({ local: { token: "tok" }, granted: ["https://jobs.example.com/*"] });
  chrome.routes = { "GET /api/ext/job": job, "POST /api/ext/result": { ok: true } };
  await loadWorker(chrome);
  assert.deepEqual(await sendMessage(chrome, { type: MSG.BRIDGE_HELLO }, fromPage()), { paired: true });
  const res = await sendMessage(chrome, { type: MSG.BRIDGE_ASSIST, job_id: 41 }, fromPage("http://localhost:8765/"));
  assert.deepEqual(res, { ok: true, opened: true, reason: "Filling in a new tab." });
  assert.deepEqual(chrome.calls.find((c) => c[0] === "tabs.create"),
    ["tabs.create", { url: "https://jobs.example.com/acme/41/apply", windowId: 2, index: 2, openerTabId: 4, active: true }]);
  assert.equal(chrome.storage.session.data["task:9"].job.id, 41);
});

test("bridge requests count only from the top frame of a jobwatch page", async () => {
  const chrome = fakeChrome({ local: { token: "tok" } });
  await loadWorker(chrome);
  for (const sender of [fromPage("https://evil.example/x"), fromPage("http://127.0.0.1:8766/"), fromPage("http://127.0.0.1:8765/", { frameId: 3 }),
    fromPage("http://127.0.0.1:8765/", { origin: "https://evil.example" }), { id: "ext-test", url: "http://127.0.0.1:8765/" }, fromPage("http://127.0.0.1:8765/", { id: "other" })]) {
    assert.equal(await sendMessage(chrome, { type: MSG.BRIDGE_ASSIST, job_id: 41 }, sender), undefined, JSON.stringify(sender));
  }
  assert.equal(await sendMessage(chrome, { type: MSG.STATUS }, fromPage()), undefined, "a page never reads the popup's status");
  assert.equal(await sendMessage(chrome, { type: MSG.PLAN, body: {} }, fromPage()), undefined, "a jobwatch page is never a form to fill");
  assert.ok(!chrome.calls.some((c) => c[0] === "tabs.create"));
});

test("one-click pairing from the jobwatch page stores the token and says so; a bad code says why", async () => {
  const chrome = fakeChrome();
  chrome.routes = { "POST /api/ext/pair": { token: "tok-new", version: "1", origin_pinned: "chrome-extension://x" } };
  await loadWorker(chrome);
  assert.deepEqual(await sendMessage(chrome, { type: MSG.BRIDGE_HELLO }, fromPage()), { paired: false });
  assert.deepEqual(await sendMessage(chrome, { type: MSG.BRIDGE_PAIR, code: "ABCD2345" }, fromPage()), { ok: true, reason: "Connected." });
  assert.equal(chrome.storage.local.data.token, "tok-new");
  assert.deepEqual(await sendMessage(chrome, { type: MSG.BRIDGE_PAIR, code: "x".repeat(65) }, fromPage()), { ok: false, reason: "Enter the connection code shown in jobwatch." });
  const bad = fakeChrome();
  bad.routes = {};
  await loadWorker(bad);
  const res = await sendMessage(bad, { type: MSG.BRIDGE_PAIR, code: "WRONG123" }, fromPage());
  assert.deepEqual(res, { ok: false, reason: "That connection code did not work: make a new one in jobwatch." });
});

test("origin patterns are one plain https site: no wildcard, IP, port, userinfo or localhost", () => {
  assert.equal(originPattern("https://jobs.example.com/acme/1?x=1"), "https://jobs.example.com/*");
  assert.equal(originPattern("HTTPS://Jobs.EXAMPLE.com/a"), "https://jobs.example.com/*");
  assert.equal(originPattern("https://jobs.example.com:443/a"), "https://jobs.example.com/*", "the default port is dropped by the URL parser");
  assert.equal(originPattern("https://xn--bcher-kva.example/a"), "https://xn--bcher-kva.example/*");
  assert.equal(originPattern("https://bücher.example/a"), "https://xn--bcher-kva.example/*");
  for (const url of [
    "https://*/apply", "https://*.example.com/apply", "https://exa*mple.com/apply", "https://jobs.example.com:8443/a",
    "https://user@jobs.example.com/a", "https://user:pw@jobs.example.com/a", "https://1.2.3.4/a", "https://[::1]/a",
    "https://0x7f.1/a", "https://localhost/a", "https://app.localhost/a", "https://example.com./a", "https://intranet/a",
    `https://${"a".repeat(64)}.example.com/a`, `https://${"abcdefghi.".repeat(25)}example.com/a`,
    "http://jobs.example.com/a", "chrome://settings", "nonsense", "",
  ]) assert.equal(originPattern(url), null, url);
});

test("injection targets only permitted, non-denied https frames and reports the rest", async () => {
  const frames = [
    { frameId: 0, url: "https://careers.acme.example/jobs/1" },
    { frameId: 4, url: "https://boards.example.net/embed/1" },
    { frameId: 5, url: "https://www.linkedin.com/embed" },
    { frameId: 6, url: "about:blank" },
  ];
  const chrome = fakeChrome({ granted: ["https://careers.acme.example/*"], frames });
  const browser = createBrowser(chrome);
  const res = await browser.injectFrames(9);
  assert.equal(CONTENT_FILES.at(-1), CONTENT_ENTRY, "the entry that boots runs after every part it uses");
  assert.deepEqual(res, { injected: [0], blocked: ["https://boards.example.net/*"] });
  assert.deepEqual(chrome.calls.find((c) => c[0] === "executeScript")[1], { target: { tabId: 9, frameIds: [0] }, files: [...CONTENT_FILES] });
  const only = await browser.injectFrames(9, 4);
  assert.deepEqual(only, { injected: [], blocked: ["https://boards.example.net/*"] });
  assert.equal(chrome.calls.filter((c) => c[0] === "executeScript").length, 1, "nothing is injected without permission");
  const tab = await browser.openTab({ url: "https://careers.acme.example/jobs/1", windowId: 1, index: 4, openerTabId: 3 });
  assert.equal(tab, 9);
  assert.deepEqual(chrome.calls.find((c) => c[0] === "tabs.create")[1], { url: "https://careers.acme.example/jobs/1", windowId: 1, index: 4, openerTabId: 3, active: true });
  assert.deepEqual(await browser.tabInfo(9), { status: "loading", url: "" });
  chrome.tabs.get = async () => { throw new Error("No tab with id: 9."); };
  assert.equal(await browser.tabInfo(9), null, "a tab that is gone");
  chrome.scripting.executeScript = async () => { throw new Error("Frame with ID 0 was removed."); };
  assert.equal(await browser.injectTop(9), false);
});
