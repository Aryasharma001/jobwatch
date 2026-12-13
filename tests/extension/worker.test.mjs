import test from "node:test";
import assert from "node:assert/strict";
import { CONTENT_ENTRY, CONTENT_FILES, createBrowser, originPattern } from "../../extension/src/background/injector.js";
import { fakeArea } from "./_fakes.mjs";
import { ns } from "./_ns.mjs";

const { MSG } = ns.messages;

function event() {
  const fns = [];
  return { fns, addListener: (fn, filter) => fns.push({ fn, filter }), fire: (...a) => fns.map(({ fn }) => fn(...a)) };
}

function fakeChrome({ alarm = null, granted = [], frames = [] } = {}) {
  const calls = [];
  const c = {
    calls,
    runtime: { id: "ext-test", onInstalled: event(), onStartup: event(), onMessage: event(), getURL: (p) => `chrome-extension://ext-test/${p}` },
    alarms: {
      onAlarm: event(),
      get: async (name) => { calls.push(["alarms.get", name]); return alarm; },
      create: async (name, info) => { calls.push(["alarms.create", name, info]); alarm = { name, ...info }; },
    },
    storage: { local: fakeArea(), session: fakeArea() },
    permissions: { onAdded: event(), contains: async ({ origins }) => origins.every((o) => granted.includes(o)) },
    tabs: { onRemoved: event(), create: async (p) => { calls.push(["tabs.create", p]); return { id: 9, windowId: 1 }; }, update: async (id, p) => { calls.push(["tabs.update", id, p]); return { id, windowId: 1 }; } },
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
  const paused = await sendMessage(chrome, { type: MSG.PAUSE, paused: true }, { id: "ext-test" });
  assert.deepEqual(paused, { ok: true, paused: true });
  assert.equal(chrome.storage.local.data.paused, true);
  const plan = await sendMessage(chrome, { type: MSG.PLAN, body: {} }, { id: "ext-test", tab: { id: 3 }, frameId: 0 });
  assert.deepEqual(plan, { ok: false, error: "No active task for this tab." });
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
  const tab = await browser.openTab();
  assert.equal(tab, 9);
  assert.deepEqual(chrome.calls.find((c) => c[0] === "tabs.create")[1], { url: "about:blank", active: false });
  await browser.navigate(9, "https://careers.acme.example/jobs/1");
  assert.deepEqual(chrome.calls.find((c) => c[0] === "tabs.update"), ["tabs.update", 9, { url: "https://careers.acme.example/jobs/1" }]);
  chrome.scripting.executeScript = async () => { throw new Error("Frame with ID 0 was removed."); };
  assert.equal(await browser.injectTop(9), false);
});
