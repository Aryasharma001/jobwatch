import "../shared/messages.js";
import { describe, jobLine } from "./view.js";

const { MSG } = globalThis.JobwatchHelper.messages;

const $ = (id) => document.getElementById(id);

function setList(el, items, empty) {
  const rows = items.length ? items : [empty];
  el.replaceChildren(...rows.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
}

async function refresh() {
  const status = await chrome.runtime.sendMessage({ type: MSG.STATUS });
  const view = describe(status);
  $("headline").textContent = view.headline;
  $("headline").className = `headline ${view.tone}`;
  setList($("lines"), view.lines, "Nothing to report.");
  const job = status?.task?.job ?? status?.last?.job ?? null;
  $("job").textContent = job ? `${jobLine(job)} (${job.url})` : "None";
  const detail = status?.task?.detail ?? status?.last?.detail ?? { unconfirmed: [], missing: [] };
  setList($("unconfirmed"), detail.unconfirmed ?? [], "None");
  setList($("missing"), detail.missing ?? [], "None");
}

chrome.storage.session.onChanged.addListener(() => {
  refresh();
});
refresh();
