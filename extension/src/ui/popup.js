import "../shared/messages.js";
import { DISCLOSURE, describe, jobLine } from "./view.js";
import { bindAllow, renderAllow } from "./allow.js";

const { MSG } = globalThis.JobwatchHelper.messages;

const $ = (id) => document.getElementById(id);
let current = null;
let activeTab = null;
let windowId = null;

const send = (message) => chrome.runtime.sendMessage(message);

function setList(el, items) {
  el.replaceChildren(...items.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
}

// jobwatch's own answer ("Added 12 jobs: 7 from careers pages, ..."), else the bare counts.
const sentLine = (sent) => sent.message || `${sent.added} added, ${sent.skipped} skipped.`;

function renderHarvest(status) {
  const h = status.harvest;
  const sent = status.harvestSent;
  const info = $("harvest-status");
  $("harvest-send").hidden = true;
  $("harvest-cancel").hidden = true;
  $("harvest-scan").hidden = false;
  info.replaceChildren();
  if (h?.pending) info.textContent = "Reading the visible results…";
  else if (h && h.error) info.textContent = h.error;
  else if (h) {
    $("harvest-scan").hidden = true;
    $("harvest-cancel").hidden = false;
    $("harvest-send").hidden = h.count === 0;
    $("harvest-send").textContent = `Send ${h.count} result(s)`;
    info.append(`Found ${h.count} result(s) for “${h.query}” on ${h.engine}.`);
    const ol = Object.assign(document.createElement("ol"), { className: "hits" });
    setList(ol, (h.hits ?? []).slice(0, 5).map((x) => x.title));
    info.append(ol);
  } else if (sent) info.textContent = `Last send: ${sentLine(sent)}`;
}

// One Show button per tab the extension filled, so a job is one click away among several open applications.
function renderTabs(tasks) {
  $("tabs").replaceChildren(...tasks.map((task) => {
    const show = Object.assign(document.createElement("button"), { type: "button", textContent: "Show" });
    show.addEventListener("click", () => send({ type: MSG.SHOW_TAB, tabId: task.tabId }));
    const li = document.createElement("li");
    li.append(`${jobLine(task.job)} `, show);
    return li;
  }));
}

function render(status) {
  current = status;
  const view = describe(status);
  $("headline").textContent = view.headline;
  $("headline").className = `headline ${view.tone}`;
  setList($("lines"), view.lines);
  const paired = Boolean(status?.paired);
  $("pair-form").hidden = paired;
  $("controls").hidden = !paired;
  $("harvest").hidden = !paired;
  $("unpair").hidden = !paired;
  if (!paired) return;
  renderAllow({ allow: $("allow"), allowAll: $("allow-all"), note: $("allow-all-note") }, status);
  renderTabs(status.tasks ?? []);
  renderHarvest(status);
}

async function refresh() {
  render(await send({ type: MSG.STATUS }));
}

$("disclosure").textContent = DISCLOSURE;

$("pair-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const res = await send({ type: MSG.PAIR, code: $("pair-code").value });
  if (res?.ok === false) {
    $("headline").textContent = res.error || "Connecting failed.";
    $("headline").className = "headline warn";
    return;
  }
  $("pair-code").value = "";
  refresh();
});

bindAllow({
  allow: $("allow"), allowAll: $("allow-all"), getStatus: () => current, permissions: chrome.permissions,
  onGranted: () => send({ type: MSG.PERMISSION_GRANTED }).then(refresh),
});

$("unpair").addEventListener("click", () => send({ type: MSG.UNPAIR }).then(refresh));

$("panel").addEventListener("click", () => {
  if (windowId !== null && chrome.sidePanel?.open) chrome.sidePanel.open({ windowId });
});

$("harvest-scan").addEventListener("click", async () => {
  if (!activeTab) return;
  const res = await send({ type: MSG.HARVEST_SCAN, tabId: activeTab.id, url: activeTab.url ?? "" });
  if (res?.ok === false) $("harvest-status").textContent = res.error;
});

$("harvest-send").addEventListener("click", async () => {
  const res = await send({ type: MSG.HARVEST_SEND });
  $("harvest-status").textContent = res?.ok ? sentLine(res) : res?.error || "Sending failed.";
});

$("harvest-cancel").addEventListener("click", () => send({ type: MSG.HARVEST_CLEAR }).then(refresh));

chrome.storage.session.onChanged.addListener(() => {
  refresh();
});

chrome.tabs.query({ active: true, currentWindow: true }).then(([tab]) => {
  activeTab = tab ?? null;
});
chrome.windows.getCurrent().then((w) => {
  windowId = w.id;
});
refresh();
