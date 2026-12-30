import "../shared/messages.js";
import { createServer } from "./server.js";
import { createTasks } from "./tasks.js";
import { createBrowser } from "./injector.js";

const { MSG, cleanReport, routeFor } = globalThis.JobwatchHelper.messages;
// The pairing token lives in local storage, which content scripts could otherwise read.
chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" }).catch(() => {});

const ALARM = "jobwatch-tick";
const MAX_CODE = 64;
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
    case MSG.REPORT: return tasks.onReport(sender, cleanReport(msg));
    case MSG.HARVEST_HITS: return tasks.onHarvestHits(sender, msg);
    case MSG.LEARN: return tasks.onLearn(sender, msg);
    default: return Promise.resolve({ ok: false });
  }
}

// From the jobwatch page itself (src/bridge/page.js): Assisted apply, one-click pairing, and whether the extension is paired.
async function handleBridge(msg, sender) {
  switch (msg.type) {
    case MSG.BRIDGE_HELLO: return { paired: await tasks.isPaired() };
    case MSG.BRIDGE_ASSIST: return tasks.assist(msg.job_id, sender.tab);
    case MSG.BRIDGE_PAIR: {
      const code = typeof msg.code === "string" ? msg.code.trim() : "";
      if (!code || code.length > MAX_CODE) return { ok: false, reason: "Enter the connection code shown in jobwatch." };
      try {
        await tasks.pair(code);
        return { ok: true, reason: "Connected." };
      } catch (e) {
        return { ok: false, reason: String(e?.message ?? e) };
      }
    }
    default: return { ok: false, reason: "The extension did not understand that request." };
  }
}

function handleUi(msg) {
  switch (msg.type) {
    case MSG.STATUS: return tasks.status();
    case MSG.PAIR: return tasks.pair(msg.code).then((res) => {
      tasks.tick();
      return res;
    });
    case MSG.UNPAIR: return tasks.unpair();
    case MSG.PERMISSION_GRANTED: return tasks.resumePermitted().then((resumed) => ({ ok: true, resumed }));
    case MSG.SHOW_TAB: return tasks.showTab(msg.tabId);
    case MSG.HARVEST_SCAN: return tasks.harvestScan(msg.tabId, msg.url);
    case MSG.HARVEST_SEND: return tasks.harvestSend();
    case MSG.HARVEST_CLEAR: return tasks.harvestClear();
    default: return Promise.resolve({ ok: false });
  }
}

const HANDLERS = { content: handleContent, bridge: handleBridge, ui: handleUi };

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
  tasks.resumePermitted();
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
  const fail = (e) => sendResponse({ ok: false, error: String(e?.message ?? e) });
  Promise.resolve(HANDLERS[route](msg, sender)).then(sendResponse, fail);
  return true;
});

ensureAlarm();
