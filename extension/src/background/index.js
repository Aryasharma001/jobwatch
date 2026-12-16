import "../shared/messages.js";
import { createServer } from "./server.js";
import { createTasks } from "./tasks.js";
import { createBrowser } from "./injector.js";

const { MSG, cleanReport, routeFor } = globalThis.JobwatchHelper.messages;
// The pairing token lives in local storage, which content scripts could otherwise read.
chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" }).catch(() => {});

const ALARM = "jobwatch-tick";
const storage = { local: chrome.storage.local, session: chrome.storage.session };
const server = createServer({ fetch: (url, init) => fetch(url, init), storage });
const tasks = createTasks({ storage, server, browser: createBrowser(chrome) });

async function ensureAlarm() {
  if (!(await chrome.alarms.get(ALARM))) await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
}

const asResult = (p) => p.then((value) => ({ ok: true, ...(value && typeof value === "object" ? value : { value }) }));

function handleContent(msg, sender) {
  switch (msg.type) {
    case MSG.HELLO: return tasks.onHello(sender);
    case MSG.PLAN: return asResult(tasks.onPlan(sender, msg.body ?? {}).then((plan) => ({ plan })));
    case MSG.RESUME_META: return asResult(tasks.onResumeMeta(sender));
    case MSG.RESUME_CHUNK: return asResult(tasks.onResumeChunk(sender, msg.index));
    case MSG.REPORT:
      return tasks.onReport(sender, cleanReport(msg)).then((res) => {
        if (res.final) tasks.kick();
        return res;
      });
    case MSG.HARVEST_HITS: return tasks.onHarvestHits(sender, msg);
    case MSG.LEARN: return tasks.onLearn(sender, msg);
    default: return Promise.resolve({ ok: false });
  }
}

function handleUi(msg) {
  switch (msg.type) {
    case MSG.STATUS: return tasks.status();
    case MSG.PAIR: return tasks.pair(msg.code).then((res) => {
      tasks.kick();
      return res;
    });
    case MSG.UNPAIR: return tasks.unpair();
    case MSG.PAUSE: return tasks.setPaused(msg.paused === true).then((res) => {
      if (!res.paused) tasks.kick();
      return res;
    });
    case MSG.PERMISSION_GRANTED: return tasks.kick().then(() => ({ ok: true }));
    case MSG.SKIP: return tasks.skip();
    case MSG.SHOW_TAB: return tasks.showTab();
    case MSG.HARVEST_SCAN: return tasks.harvestScan(msg.tabId, msg.url);
    case MSG.HARVEST_SEND: return tasks.harvestSend();
    case MSG.HARVEST_CLEAR: return tasks.harvestClear();
    default: return Promise.resolve({ ok: false });
  }
}

chrome.runtime.onInstalled.addListener(() => {
  ensureAlarm();
});
chrome.runtime.onStartup.addListener(() => {
  ensureAlarm();
});
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) tasks.tick();
});
chrome.permissions.onAdded.addListener(() => {
  tasks.kick();
});
chrome.tabs.onRemoved.addListener((tabId) => {
  tasks.onTabRemoved(tabId);
});
chrome.webNavigation.onCompleted.addListener((d) => {
  tasks.onNavigated(d.tabId, d.frameId, d.url);
}, { url: [{ schemes: ["https"] }] });
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  const route = routeFor(msg, sender, chrome.runtime.id);
  if (!route) return false;
  const work = route === "content" ? handleContent(msg, sender) : handleUi(msg);
  work.then(sendResponse, (e) => sendResponse({ ok: false, error: String(e?.message ?? e) }));
  return true;
});

ensureAlarm();
