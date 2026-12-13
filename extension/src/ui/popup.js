import "../shared/messages.js";
import { DISCLOSURE, describe, pendingOrigins } from "./view.js";

const { MSG } = globalThis.JobwatchHelper.messages;

const $ = (id) => document.getElementById(id);
let current = null;
let activeTab = null;
let windowId = null;

const send = (message) => chrome.runtime.sendMessage(message);

function setList(el, items) {
  el.replaceChildren(...items.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
}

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
  } else if (sent) info.textContent = `Last send: ${sent.added} added, ${sent.skipped} skipped.`;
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
  $("pause").checked = Boolean(status.paused);
  const origins = pendingOrigins(status);
  $("allow").hidden = origins.length === 0;
  $("allow").textContent = origins.length ? `Allow ${origins.map((o) => o.replace(/^https:\/\//, "").replace(/\/\*$/, "")).join(", ")}` : "Allow site";
  $("show-tab").hidden = status.task?.phase !== "running";
  $("skip").hidden = !status.task;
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
    $("headline").textContent = res.error || "Pairing failed.";
    $("headline").className = "headline warn";
    return;
  }
  $("pair-code").value = "";
  refresh();
});

$("pause").addEventListener("change", (e) => send({ type: MSG.PAUSE, paused: e.target.checked }).then(refresh));

$("allow").addEventListener("click", () => {
  const origins = pendingOrigins(current);
  if (!origins.length) return;
  // permissions.request must run synchronously inside the click to count as a user gesture.
  chrome.permissions.request({ origins }).then((granted) => {
    if (granted) send({ type: MSG.PERMISSION_GRANTED }).then(refresh);
  });
});

$("show-tab").addEventListener("click", () => send({ type: MSG.SHOW_TAB }));
$("skip").addEventListener("click", () => send({ type: MSG.SKIP }).then(refresh));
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
  $("harvest-status").textContent = res?.ok ? `Sent. ${res.added} added, ${res.skipped} skipped.` : res?.error || "Sending failed.";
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
