import "../shared/messages.js";
import { describe, jobLine } from "./view.js";
import { bindAllow, renderAllow } from "./allow.js";

const { MSG } = globalThis.JobwatchHelper.messages;

const $ = (id) => document.getElementById(id);

function setList(el, items, empty) {
  const rows = items.length ? items : [empty];
  el.replaceChildren(...rows.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
}

let current = null;

// The application in the tab this window shows, else the most recent one.
async function shownTask(status) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true }).catch(() => []);
  const tasks = status?.tasks ?? [];
  return tasks.find((t) => t.tabId === tab?.id) ?? tasks.at(-1) ?? null;
}

async function refresh() {
  const status = await chrome.runtime.sendMessage({ type: MSG.STATUS });
  current = status;
  const task = await shownTask(status);
  renderAllow({ allow: $("allow"), allowAll: $("allow-all"), note: $("allow-all-note") }, status);
  const view = describe(status);
  $("headline").textContent = view.headline;
  $("headline").className = `headline ${view.tone}`;
  setList($("lines"), view.lines, "Nothing to report.");
  const job = task?.job ?? status?.last?.job ?? null;
  $("job").textContent = job ? `${jobLine(job)} (${job.url})` : "None";
  const detail = task?.detail ?? status?.last?.detail ?? { unconfirmed: [], missing: [] };
  setList($("unconfirmed"), detail.unconfirmed ?? [], "None");
  setList($("missing"), detail.missing ?? [], "None");
}

bindAllow({
  allow: $("allow"), allowAll: $("allow-all"), getStatus: () => current, permissions: chrome.permissions,
  onGranted: () => chrome.runtime.sendMessage({ type: MSG.PERMISSION_GRANTED }).then(refresh),
});

chrome.storage.session.onChanged.addListener(() => {
  refresh();
});
chrome.tabs.onActivated.addListener(() => {
  refresh();
});
refresh();
