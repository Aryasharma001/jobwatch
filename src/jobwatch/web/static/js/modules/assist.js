/* assist.js: Assisted apply, page side (ASSIST interface 5), the one-click Connect of the jobwatch extension, and the question
   "Did you submit <title> at <company>?" for a filled tab that was closed with no Submit seen.

   Exports: extensionState, decide, isOwnMessage, assistOutcome, unsentToAsk, readDismissed, addDismissed, pairWithExtension,
     initAssist.
   Hooks:
     a[data-assist="<job id>"] (data-assist-title, data-assist-company)   the Assisted apply link; href: the application page
     aside[data-assist-panel] > [data-assist-job], [data-assist-reason], form[data-assist-applied]   copy panel and I applied
     section[data-assist-prompt]   the shell's region for the question (one form per job: Yes posts /job/<id>/applied)
     form[data-ext-connect] > [data-ext-status]   Connect: POST /settings/extension/pair with Accept: application/json
   Marks the extension's content script sets on <html>: data-jobwatch-ext="<version>", data-jobwatch-ext-paired="1" | "0".
   Messages (window.postMessage, this origin only): page -> extension {jw: "assist", job_id} and {jw: "pair", code};
     extension -> page {jw: "assist-result", job_id, ok, opened, reason} and {jw: "pair-result", ok, reason}.
   Event read: document "jw:status" (live.js), whose detail.assist.unsent lists the closed tabs.
   Rules: text only through textContent; nothing here ever presses anything on an employer's page. */

import { $, api, csrfToken, el } from "./dom.js";
import { isPlainLeftClick } from "./enhance.js";
import { showFlashToast } from "./toast.js";

export const DISMISSED_KEY = "jw-unsent-dismissed";
export const ANSWER_MS = 8000;
export const FILLING_TEXT = "Filling in a new tab. Check the form there, then press Submit yourself.";
export const SILENT_TEXT = "The extension did not answer. Open the posting below, or reload this page and try again.";
const MAX_DISMISSED = 50;

/** What the extension's content script says about itself on <html>. Duck-typed. */
export function extensionState(root = globalThis.document?.documentElement) {
  const data = root?.dataset ?? {};
  return { present: Boolean(data.jobwatchExt), paired: data.jobwatchExtPaired === "1", version: String(data.jobwatchExt ?? "") };
}

/** "extension" when a connected extension is on this page, else "fallback" (the link opens normally, the copy panel shows). */
export function decide(state) {
  return state?.present && state?.paired ? "extension" : "fallback";
}

/** True for a message the extension posted to this window, of the given kind. */
export function isOwnMessage(event, kind, win = globalThis) {
  return Boolean(event && event.source === win && event.origin === win.location?.origin && event.data?.jw === kind);
}

/** The ids the person answered "Not yet" for, from the stored text (bad text: none). Pure. */
export function readDismissed(raw) {
  try {
    const list = JSON.parse(raw ?? "[]");
    return Array.isArray(list) ? list.map(Number).filter(Number.isFinite) : [];
  } catch {
    return [];
  }
}

/** The stored text with one more id, newest last, at most MAX_DISMISSED kept. Pure. */
export function addDismissed(raw, id) {
  const list = readDismissed(raw).filter((x) => x !== Number(id));
  list.push(Number(id));
  return JSON.stringify(list.slice(-MAX_DISMISSED));
}

/** The closed tabs still to ask about: status.assist.unsent minus the dismissed event ids, at most 3. Pure. */
export function unsentToAsk(status, dismissed = []) {
  const list = Array.isArray(status?.assist?.unsent) ? status.assist.unsent : [];
  const skip = new Set(dismissed.map(Number));
  return list.filter((u) => Number.isFinite(Number(u?.job_id)) && !skip.has(Number(u?.id))).slice(0, 3);
}

/** What the page does with the extension's assist-result (null: no answer in time). Pure.
    -> {toast: [text, kind] | null, panel, reason, openLink}. openLink: nothing was opened (`opened` is not true), so the panel
    offers a clickable Open posting link; a window.open after the await would be blocked as a popup. */
export function assistOutcome(got) {
  if (!got) return { toast: null, panel: true, reason: SILENT_TEXT, openLink: true };
  const opened = got.opened === true;
  const reason = String(got.reason || "");
  if (got.ok) return { toast: reason && !opened ? [reason, "info"] : null, panel: false, reason, openLink: false };
  const why = reason
    || (opened ? "Opened in a new tab, but the extension could not fill it." : "The extension could not open this job.");
  return { toast: [why, "warn"], panel: true, reason: why, openLink: !opened };
}

/** Wait for one message of `kind` from the extension (matching `accept`), or null after `ms`. */
function waitForMessage(kind, accept, ms, win = globalThis) {
  return new Promise((resolve) => {
    const done = (value) => { win.removeEventListener("message", onMessage); clearTimeout(timer); resolve(value); };
    const onMessage = (event) => { if (isOwnMessage(event, kind, win) && accept(event.data)) done(event.data); };
    const timer = setTimeout(() => done(null), ms);
    win.addEventListener("message", onMessage);
  });
}

/** Pairing in one click: a fresh code from jobwatch, handed to the extension. Resolves {ok, reason}. Injected for tests. */
export async function pairWithExtension({ fetchCode, post, wait, ms = ANSWER_MS } = {}) {
  let code = "";
  try {
    const answer = await fetchCode();
    if (!answer?.ok || !answer.code) return { ok: false, reason: answer?.reason || "jobwatch could not make a connection code." };
    code = String(answer.code);
  } catch {
    return { ok: false, reason: "jobwatch could not make a connection code. Is it still running?" };
  }
  const result = wait("pair-result", () => true, ms);
  post({ jw: "pair", code });
  const got = await result;
  if (!got) return { ok: false, reason: "The extension did not answer. Reload this page and press Connect again." };
  return { ok: Boolean(got.ok), reason: String(got.reason ?? "") };
}

// --------------------------------------------------------------------------------------------------- the page
const storage = () => { try { return globalThis.localStorage ?? null; } catch { return null; } };

function showPanel(link, reason = "", openLink = false) {
  const panel = $("[data-assist-panel]");
  if (!panel) return;
  const id = link?.dataset.assist;
  const job = [link?.dataset.assistTitle, link?.dataset.assistCompany].filter(Boolean).join(", ");
  const who = $("[data-assist-job]", panel);
  if (who && job) who.textContent = job;
  const why = $("[data-assist-reason]", panel);
  if (why) why.textContent = reason;
  const form = $("form[data-assist-applied]", panel);
  if (form && id && /^\d+$/.test(id)) form.setAttribute("action", `/job/${id}/applied`);
  let open = $("[data-assist-open]", panel);
  if (openLink && link?.href) {
    if (!open) {
      open = el("a", { class: "btn btn--sm", target: "_blank", rel: "noopener", dataset: { assistOpen: "" } }, "Open posting");
      form?.parentElement?.prepend(open);
    }
    open.setAttribute("href", link.href);
    open.hidden = false;
  } else if (open) {
    open.hidden = true;
  }
  panel.hidden = false;
  panel.scrollIntoView?.({ block: "nearest" });
}

async function onAssistClick(event) {
  const link = event.target?.closest?.("a[data-assist]");
  if (!link) return;
  if (decide(extensionState()) !== "extension" || !isPlainLeftClick(event)) { showPanel(link); return; }
  event.preventDefault();
  const jobId = Number(link.dataset.assist);
  const answer = waitForMessage("assist-result", (d) => Number(d.job_id) === jobId, ANSWER_MS);
  globalThis.postMessage({ jw: "assist", job_id: jobId }, globalThis.location.origin);
  showFlashToast(FILLING_TEXT, "info");
  const next = assistOutcome(await answer);
  if (next.toast) showFlashToast(...next.toast);
  if (next.panel) showPanel(link, next.reason, next.openLink);
}

function renderPrompt(status) {
  const region = $("[data-assist-prompt]");
  if (!region) return;
  const ask = unsentToAsk(status, readDismissed(storage()?.getItem(DISMISSED_KEY)));
  region.replaceChildren(...ask.map((u) => {
    const who = [u.title || "this job", u.company].filter(Boolean);
    const action = `/job/${Number(u.job_id)}/applied`;
    const yes = el("form", { method: "post", action, class: "inline-form", dataset: { enhance: "" } },
      el("input", { type: "hidden", name: "csrf", value: csrfToken() }),
      el("input", { type: "hidden", name: "next", value: globalThis.location.pathname + globalThis.location.search }),
      el("button", { type: "submit", class: "btn btn--primary btn--sm" }, "Yes"));
    const no = el("button", { type: "button", class: "btn btn--ghost btn--sm", dataset: { unsentNo: String(Number(u.id)) } },
      "Not yet");
    return el("div", { class: "assist-prompt__item" },
      el("p", { class: "assist-prompt__text" }, "Did you submit ", el("strong", {}, who[0]), who[1] ? ` at ${who[1]}?` : "?"),
      el("div", { class: "actions" }, yes, no));
  }));
  region.hidden = ask.length === 0;
}

let lastStatus = null;

function onPromptClick(event) {
  const no = event.target?.closest?.("[data-unsent-no]");
  if (!no) return;
  const store = storage();
  store?.setItem(DISMISSED_KEY, addDismissed(store.getItem(DISMISSED_KEY), no.dataset.unsentNo));
  no.closest(".assist-prompt__item")?.remove();
  const region = $("[data-assist-prompt]");
  if (region && !region.children.length) region.hidden = true;
}

async function onConnect(event) {
  const form = event.target?.closest?.("form[data-ext-connect]");
  if (!form || !extensionState().present) return;      // no extension on the page: the form posts and shows a code to type
  event.preventDefault();
  const out = $("[data-ext-status]", form);
  const say = (text) => { if (out) out.textContent = text; };
  say("Connecting...");
  const result = await pairWithExtension({
    fetchCode: () => api("/settings/extension/pair", { method: "POST", headers: { Accept: "application/json" }, json: true }),
    post: (msg) => globalThis.postMessage(msg, globalThis.location.origin),
    wait: (kind, accept, ms) => waitForMessage(kind, accept, ms),
  });
  say(result.ok ? "Connected. Assisted apply now types your details into a new tab next to this one."
    : result.reason || "Not connected.");
}

let bound = false;
export function initAssist() {
  if (bound) { renderPrompt(lastStatus); return; }
  bound = true;
  const doc = globalThis.document;
  doc.addEventListener("click", (event) => { onAssistClick(event); onPromptClick(event); });
  doc.addEventListener("submit", onConnect);
  doc.addEventListener("jw:status", (event) => { lastStatus = event.detail; renderPrompt(lastStatus); });
}
