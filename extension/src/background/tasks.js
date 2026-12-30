import "../shared/labels.js";
import "../shared/denylist.js";
import "../shared/b64.js";
import "../shared/messages.js";
import "../shared/harvest.js";
import { originPattern } from "./injector.js";

const { followable, hostOf, isDeniedHost, siteHost } = globalThis.JobwatchHelper.denylist;
const { CHUNK_CHARS, chunkCount } = globalThis.JobwatchHelper.b64;
const { RUN_END, cleanLearned } = globalThis.JobwatchHelper.messages;
const { MAX_HITS, engineFor } = globalThis.JobwatchHelper.harvest;

// One task per tab the extension opened for a job (Assisted apply), kept in session storage under task:<tabId>, so a restarted
// service worker still knows which tab holds which job. Phases: permission (waits for an Allow click), running (filling),
// handed (filled: the person checks it and presses Submit), submitted (the person pressed Submit: waiting for the confirmation).
export const MAX_TASKS = 10;
export const TASK_PREFIX = "task:";
export const TASK_TIMEOUT_MS = 15 * 60 * 1000;
export const EMPTY_TIMEOUT_MS = 2 * 60 * 1000;
export const LEARN_WINDOW_MS = 30 * 60 * 1000;
// Each tab keeps its own learning slot (newest first); a closed tab's slot takes a last report for a few seconds.
export const LEARN_SLOTS_MAX = MAX_TASKS;
export const LEARN_CLOSE_GRACE_MS = 5000;
const OUTBOX_MAX = 20;

const patternHost = (pattern) => String(pattern ?? "").replace(/^https:\/\//, "").replace(/\/\*$/, "");
const accessHosts = (origins) => origins.slice(0, 3).map(patternHost);
const accessReason = (origins) => "Opened in a new tab. To fill it, click the jobwatch icon in the toolbar and press "
  + `Allow for ${accessHosts(origins).join(", ")}.`;
const offSiteNote = (url) => `The page moved to ${hostOf(url) || "another site"}, which the extension does not fill: `
  + "finish there yourself.";
const NOT_CONNECTED = "The extension is not connected to jobwatch yet: press Connect in jobwatch's Settings.";
const FILLING = "Filling in a new tab.";
// A refusal that will never change (the job is gone, finished or not ours) is not worth keeping for another try.
const permanent = (e) => e.code === "http" && e.status >= 400 && e.status < 500 && e.status !== 408;

// A frame of another site (a CAPTCHA widget, a video) beside a form that is being filled holds nothing the extension needs.
export function waitingFrames(task) {
  const frames = task.frames ?? [];
  return frames.length && !frames.every((f) => (task.emptyFrames ?? []).includes(f)) ? [] : task.blocked ?? [];
}

function waitsFor(task) {
  if (task.phase === "permission") return task.origins ?? [];
  return task.phase === "running" ? waitingFrames(task) : [];
}

// What the 30 s ping says: the first tab waiting for site access, else the first one being filled, else idle.
export function beatInfo(tasks) {
  const list = Array.isArray(tasks) ? tasks : [];
  const waiting = list.find((t) => waitsFor(t).length);
  if (waiting) return { phase: "permission", host: patternHost(waitsFor(waiting)[0]), job: waiting.job.id };
  const running = list.find((t) => t.phase === "running");
  return running ? { phase: "running", host: siteHost(running.job.url), job: running.job.id } : { phase: "idle" };
}

const plainText = (v, max = 300) => String(v ?? "").replace(/[\u0000-\u001f\u007f]+/g, " ").slice(0, max);
const jobView = (job) => ({ id: job.id, url: job.url, title: String(job.title ?? ""), company: String(job.company ?? "") });
const keyOf = (tabId) => `${TASK_PREFIX}${tabId}`;

function openUrl(job) {
  for (const raw of [job.apply_url, job.url]) {
    try {
      const u = new URL(String(raw ?? ""));
      if (u.protocol === "https:" || u.protocol === "http:") return u.href;
    } catch {
      continue;
    }
  }
  return "";
}

export function createTasks({ storage, server, browser, now = Date.now }) {
  const local = storage.local;
  const session = storage.session;

  // Every read-modify-write of a task runs one at a time: a report racing a navigation or a closing tab never undoes the other.
  let taskChain = Promise.resolve();
  const locked = (chain, fn) => {
    const run = chain.then(fn, fn);
    return [run, run.catch(() => {})];
  };
  function withTasks(fn) {
    const [run, next] = locked(taskChain, fn);
    taskChain = next;
    return run;
  }
  async function readTask(tabId) {
    if (!Number.isInteger(tabId)) return null;
    return (await session.get(keyOf(tabId)))[keyOf(tabId)] ?? null;
  }
  // fn gets the stored task (or null) and returns the new one, null to drop it, or undefined to leave it as it is.
  const update = (tabId, fn) => withTasks(async () => {
    const cur = await readTask(tabId);
    const next = fn(cur);
    if (next === undefined) return cur;
    if (next === null) {
      await session.remove([keyOf(tabId)]);
      return null;
    }
    const saved = { ...next, updatedAt: now() };
    await session.set({ [keyOf(tabId)]: saved });
    return saved;
  });
  // Moves a task on only when `ok(task)` holds; true when this call made the move (a repeat or a race gets false).
  const transition = (tabId, ok, fn) => withTasks(async () => {
    const cur = await readTask(tabId);
    if (!cur || !ok(cur)) return false;
    const next = fn(cur);
    if (next === null) await session.remove([keyOf(tabId)]);
    else await session.set({ [keyOf(tabId)]: { ...next, updatedAt: now() } });
    return true;
  });
  async function allTasks() {
    const all = await session.get(null);
    return Object.entries(all).filter(([k, v]) => k.startsWith(TASK_PREFIX) && v && typeof v === "object").map(([, v]) => v)
      .sort((a, b) => (a.createdAt ?? 0) - (b.createdAt ?? 0));
  }

  // Learning slots, one per tab: {jobId, until, draft, sent, closed}. Every read-modify-write runs one at a time, so a report
  // racing the tab's closing cannot drop or double either.
  let learnChain = Promise.resolve();
  const serial = (fn) => {
    const [run, next] = locked(learnChain, fn);
    learnChain = next;
    return run;
  };
  const getSlots = async () => (await session.get("learn")).learn ?? {};
  async function saveSlots(slots) {
    const live = Object.entries(slots).filter(([, s]) => s && s.until > now()).sort((a, b) => b[1].until - a[1].until)
      .slice(0, LEARN_SLOTS_MAX);
    if (live.length) await session.set({ learn: Object.fromEntries(live) });
    else await session.remove(["learn"]);
  }
  const openLearn = (task) => serial(async () => {
    const slots = await getSlots();
    const had = slots[task.tabId];
    const fresh = { jobId: task.job.id, draft: null, sent: "", closed: false };
    const keep = had && had.jobId === task.job.id && !had.closed && had.until > now();
    slots[task.tabId] = { ...(keep ? had : fresh), until: now() + LEARN_WINDOW_MS };
    await saveSlots(slots);
  });
  async function sendLearned(slot, answers) {
    const key = JSON.stringify(answers);
    if (key === slot.sent) return { ok: true, queued: 0 };
    const res = await server.learn({ job_id: slot.jobId, answers });
    slot.sent = key;
    slot.draft = null;
    return { ok: true, queued: Number(res?.queued ?? 0) };
  }
  const setStatus = async (patch) => {
    const { status = {} } = await session.get("status");
    await session.set({ status: { ...status, ...patch, at: now() } });
  };
  const setLast = (task, stage, note = "", detail = null) => session.set({
    last: { job: jobView(task.job), stage, note, detail, at: now() },
  });

  async function sendResult(body) {
    try {
      await server.result(body);
    } catch (e) {
      if (e.code === "unpaired" || permanent(e)) return;
      const { outbox = [] } = await session.get("outbox");
      await session.set({ outbox: [...outbox, body].slice(-OUTBOX_MAX) });
    }
  }

  async function flushOutbox() {
    const { outbox = [] } = await session.get("outbox");
    if (!outbox.length) return;
    const left = [];
    for (const [i, body] of outbox.entries()) {
      try {
        await server.result(body);
      } catch (e) {
        if (permanent(e)) continue;
        if (e.code !== "unpaired") left.push(...outbox.slice(i));
        break;
      }
    }
    await session.set({ outbox: left });
  }

  async function dropResume(jobId) {
    const { resume } = await session.get("resume");
    if (resume?.jobId === jobId) await session.remove(["resume"]);
  }

  // The end of one filling run: the tab stays bound to its job, now waiting for the person to check the form and press Submit.
  async function endRun(tabId, stage, note, { detail = null, learn = true } = {}) {
    const moved = await transition(tabId, (t) => t.phase !== "submitted" && t.phase !== "permission",
      (t) => ({ ...t, phase: "handed", note, detail: detail ?? t.detail ?? null }));
    const task = moved ? await readTask(tabId) : null;
    if (!task) return null;
    const counts = detail && Array.isArray(detail.unconfirmed)
      ? { detail: { filled: detail.filled, unconfirmed: detail.unconfirmed.length } } : {};
    await sendResult({ job_id: task.job.id, stage, note, ...counts });
    await setLast(task, stage, note, detail);
    await dropResume(task.job.id);
    // A tab handed to the person is where they type answers jobwatch may remember: a plain question's answer is remembered at
    // once (removable under Profile), one that changes a remembered answer waits for their approval.
    if (learn && stage !== "failed") await openLearn(task);
    const clean = stage === "filled" && !(detail?.missing?.length || detail?.unconfirmed?.length);
    await browser.setBadge(clean ? "" : "!", tabId);
    return task;
  }

  async function startRun(tabId) {
    return transition(tabId, (t) => t.phase === "handed" || t.phase === "permission",
      (t) => ({ ...t, phase: "running", frames: [], emptyFrames: [], blocked: [], startedAt: now() }));
  }

  // The top frame of a bound tab finished loading: fill it (a new page of the form starts a new run), or say where it went.
  async function navigated(tabId, frameId, url) {
    const task = await readTask(tabId);
    if (!task || task.phase === "permission") return null;
    if (frameId === 0 && !followable(task.job.url, url)) {
      if (task.phase === "running") await endRun(tabId, "needs_human", offSiteNote(url), { learn: false });
      return { injected: [], blocked: [], left: hostOf(url) };
    }
    if (frameId === 0 && task.phase === "handed") await startRun(tabId);
    const res = await browser.injectFrames(tabId, frameId === 0 ? null : frameId);
    if (res.blocked.length) {
      await update(tabId, (t) => (t ? { ...t, blocked: [...new Set([...(t.blocked ?? []), ...res.blocked])] } : undefined));
    }
    return res;
  }

  // A tab created a moment ago may have finished loading before its task was stored: fill it now in that case.
  async function catchUp(tabId) {
    const info = await browser.tabInfo(tabId);
    const task = await readTask(tabId);
    const unseen = task?.phase === "running" && !(task.frames ?? []).length;
    if (info?.status === "complete" && info.url && unseen) await navigated(tabId, 0, info.url);
  }

  async function resume(task) {
    await startRun(task.tabId);
    await browser.setBadge("", task.tabId);
    const info = await browser.tabInfo(task.tabId);
    if (info?.url) await navigated(task.tabId, 0, info.url);
    else await browser.injectFrames(task.tabId);
  }

  // After an Allow click: every tab that waited for that site is filled now.
  async function resumePermitted() {
    let resumed = 0;
    for (const task of await allTasks()) {
      if (task.phase === "permission" && (await browser.hasOrigins(task.origins ?? []))) {
        await resume(task);
        resumed++;
      } else if (task.phase === "running" && (task.blocked ?? []).length && (await browser.hasOrigins(task.blocked))) {
        const res = await browser.injectFrames(task.tabId);
        await update(task.tabId, (t) => (t ? { ...t, blocked: res.blocked } : undefined));
      }
    }
    return resumed;
  }

  async function needAccess(task, origins) {
    await update(task.tabId, (t) => (t?.phase === "running" ? { ...t, phase: "permission", origins } : undefined));
    await browser.setBadge("!", task.tabId);
  }

  async function advance(task) {
    if (task.phase === "permission") {
      if (await browser.hasOrigins(task.origins ?? [])) await resume(task);
      return;
    }
    if (task.phase !== "running") return;
    if (now() - task.startedAt > TASK_TIMEOUT_MS) {
      await endRun(task.tabId, "failed", "The page did not finish in time.");
      return;
    }
    const frames = task.frames ?? [];
    const allEmpty = frames.length > 0 && frames.every((f) => (task.emptyFrames ?? []).includes(f));
    const quiet = (allEmpty && now() - task.updatedAt > EMPTY_TIMEOUT_MS)
      || (!frames.length && now() - task.startedAt > EMPTY_TIMEOUT_MS);
    if (quiet) {
      if ((task.blocked ?? []).length) return needAccess(task, task.blocked);
      const note = frames.length ? "No application form was found on the page. It may need you to click Apply first."
        : "The extension could not start on this page. Fill it in yourself.";
      await endRun(task.tabId, "needs_human", note);
    }
  }

  let ticking = null;
  async function tickOnce() {
    try {
      if (!(await server.isPaired())) {
        await setStatus({ paired: false, online: null, error: "" });
        return "unpaired";
      }
      const tasks = await allTasks();
      const ping = await server.ping(beatInfo(tasks));
      await setStatus({ paired: true, online: true, version: String(ping?.version ?? ""), error: "" });
      if (ping?.paired === false) {
        await server.unpair();
        await setStatus({ paired: false });
        return "unpaired";
      }
      await flushOutbox();
      for (const task of tasks) {
        if (!(await browser.tabInfo(task.tabId))) await onTabRemoved(task.tabId);
        else await advance(task);
      }
      return tasks.length ? "tasks" : "idle";
    } catch (e) {
      if (e.code === "unpaired") await setStatus({ paired: false, error: e.message });
      else await setStatus({ online: e.code !== "offline", error: e.message });
      return "error";
    }
  }

  // The alarm's 30 s beat: tell jobwatch the extension is alive and move every bound tab on. Overlapping beats share one run.
  function tick() {
    ticking ??= tickOnce().finally(() => {
      ticking = null;
    });
    return ticking;
  }

  async function taskFor(sender) {
    const task = await readTask(sender?.tab?.id);
    return task && task.phase !== "permission" ? task : null;
  }

  async function onTabRemoved(tabId) {
    await serial(async () => {
      const slots = await getSlots();
      const slot = slots[tabId];
      if (!slot || slot.closed) return;
      if (slot.draft?.length && now() <= slot.until) await sendLearned(slot, slot.draft).catch(() => {});
      slot.closed = true;
      slot.until = Math.min(slot.until, now() + LEARN_CLOSE_GRACE_MS);
      await saveSlots(slots);
    });
    const task = await withTasks(async () => {
      const t = await readTask(tabId);
      if (t) await session.remove([keyOf(tabId)]);
      return t;
    });
    if (!task) return;
    await dropResume(task.job.id);
    if (task.phase === "submitted") return;
    // No Submit was seen in this tab: jobwatch asks you whether you sent it.
    await sendResult({ job_id: task.job.id, stage: "closed", note: "" });
    await setLast(task, "closed", "The tab was closed with no Submit seen.");
  }

  let assistChain = Promise.resolve();
  const refuse = (reason) => ({ ok: false, opened: false, reason });

  async function assistOnce(jobId, from) {
    if (!(await server.isPaired())) return refuse(NOT_CONNECTED);
    if (!Number.isSafeInteger(jobId) || jobId <= 0 || ![from?.id, from?.index, from?.windowId].every(Number.isInteger)) {
      return refuse("The extension could not read which job to open.");
    }
    const tasks = await allTasks();
    const bound = tasks.find((t) => t.job.id === jobId);
    if (bound && (await browser.tabInfo(bound.tabId))) {
      await browser.focusTab(bound.tabId);
      return { ok: true, opened: false, reason: "This job is already open in a tab: switched to it." };
    }
    if (bound) await onTabRemoved(bound.tabId);
    let job;
    try {
      job = await server.job(jobId);
    } catch (e) {
      return refuse(e.code === "http" && e.status === 404 ? "jobwatch no longer has this job: reload the page." : e.message);
    }
    const url = openUrl(job);
    if (!url) return refuse("This job has no web address to open.");
    if ((await allTasks()).length >= MAX_TASKS) {
      return refuse(`${MAX_TASKS} applications are already open in tabs: finish or close one of them first.`);
    }
    const tabId = await browser.openTab({ url, windowId: from.windowId, index: from.index + 1, openerTabId: from.id });
    const unfilled = (reason) => ({ ok: false, opened: true, reason: `Opened in a new tab. ${reason}` });
    if (isDeniedHost(url)) return unfilled(`The extension never fills forms on ${hostOf(url)}: apply there yourself.`);
    const pattern = originPattern(url);
    if (!pattern) return unfilled("The extension fills only https pages: apply there yourself.");
    const granted = await browser.hasOrigins([pattern]);
    const task = { tabId, job: jobView({ ...job, url }), phase: granted ? "running" : "permission", origins: [pattern],
      frames: [], emptyFrames: [], blocked: [], createdAt: now(), startedAt: now() };
    await update(tabId, () => task);
    await sendResult({ job_id: jobId, stage: "opened", note: "" });
    if (!granted) {
      await browser.setBadge("!", tabId);
      return { ok: false, opened: true, reason: accessReason([pattern]) };
    }
    await catchUp(tabId);
    return { ok: true, opened: true, reason: FILLING };
  }

  return {
    tick,
    resumePermitted,

    // Assisted apply pressed on a jobwatch page (the tab `from`): open the job's application right after that tab and fill it.
    assist(jobId, from) {
      const [run, next] = locked(assistChain, () => assistOnce(jobId, from));
      assistChain = next;
      return run;
    },

    onNavigated: navigated,
    onTabRemoved,

    async onHello(sender) {
      const { harvest } = await session.get("harvest");
      if (harvest && !harvest.preview && sender?.tab?.id === harvest.tabId && sender.frameId === 0) return { action: "harvest" };
      const task = await taskFor(sender);
      if (!task || isDeniedHost(sender.url ?? "")) return { action: "none" };
      const frameId = sender.frameId ?? 0;
      if (frameId === 0 && !followable(task.job.url, sender.url ?? "")) return { action: "none" };
      const job = { id: task.job.id, url: task.job.url, title: task.job.title, company: task.job.company };
      if (task.phase === "submitted") return { action: "outcome", job, before: { url: task.submittedUrl ?? "" } };
      const seen = (t) => (t && !(t.frames ?? []).includes(frameId)
        ? { ...t, frames: [...(t.frames ?? []), frameId] } : undefined);
      if (task.phase === "running") await update(task.tabId, seen);
      return { action: "apply", job };
    },

    async onPlan(sender, body) {
      const task = await taskFor(sender);
      if (!task) throw new Error("No job is bound to this tab.");
      await update(task.tabId, (t) => t ?? undefined);
      return server.plan({ ...body, job_id: task.job.id });
    },

    async onResumeMeta(sender) {
      const task = await taskFor(sender);
      if (!task) throw new Error("No job is bound to this tab.");
      let { resume: file } = await session.get("resume");
      if (!file || file.jobId !== task.job.id) {
        const r = await server.resume(task.job.id);
        file = { jobId: task.job.id, name: String(r.name ?? "resume.pdf"), type: String(r.type ?? "application/pdf"),
          size: Number(r.size ?? 0), data: String(r.data_b64 ?? "") };
        await session.set({ resume: file });
      }
      return { name: file.name, type: file.type, size: file.size, chunks: chunkCount(file.data.length) };
    },

    async onResumeChunk(sender, index) {
      const task = await taskFor(sender);
      if (!task) throw new Error("No job is bound to this tab.");
      const { resume: file } = await session.get("resume");
      const i = Number(index);
      const ours = file && file.jobId === task.job.id;
      if (!ours || !Number.isInteger(i) || i < 0 || i >= chunkCount(file.data.length)) throw new Error("No such resume chunk.");
      return { index: i, data: file.data.slice(i * CHUNK_CHARS, (i + 1) * CHUNK_CHARS) };
    },

    async onReport(sender, report) {
      const task = await taskFor(sender);
      if (!task || !report) return { ok: false };
      const tabId = task.tabId;
      const frameId = sender.frameId ?? 0;
      if (report.stage === "empty") {
        const empty = (t) => (t?.phase === "running"
          ? { ...t, emptyFrames: [...new Set([...(t.emptyFrames ?? []), frameId])] } : undefined);
        await update(tabId, empty);
        return { ok: true };
      }
      if (RUN_END.includes(report.stage)) {
        const ended = await endRun(tabId, report.stage, report.note, { detail: report.detail });
        return { ok: Boolean(ended), final: Boolean(ended) };
      }
      if (report.stage === "submitted_by_you") {
        const before = String(sender.url ?? "");
        const first = await transition(tabId, (t) => t.phase !== "submitted",
          (t) => ({ ...t, phase: "submitted", submittedUrl: before }));
        if (!first) return { ok: true };
        await sendResult({ job_id: task.job.id, stage: "submitted_by_you", note: "" });
        await setLast(task, "submitted_by_you");
        await browser.setBadge("", tabId);
        return { ok: true };
      }
      if (report.stage === "confirmed") {
        if (!(await transition(tabId, () => true, () => null))) return { ok: false };
        const proof = report.proof ?? {};
        const seen = proof.text || proof.url ? { confirmation_text: proof.text, final_url: proof.url } : {};
        await sendResult({ job_id: task.job.id, stage: "confirmed", note: "", ...seen });
        await setLast(task, "confirmed", report.proof?.text ?? "");
        await browser.setBadge("", tabId);
        return { ok: true, final: true };
      }
      return { ok: false };
    },

    // A draft (sent as the person types) is only kept, so the tab's closing can still send it; a report (Submit, leaving the
    // page) is forwarded at once. The same answers are never forwarded twice for one tab.
    onLearn(sender, payload) {
      return serial(async () => {
        const slots = await getSlots();
        const slot = slots[sender?.tab?.id];
        if (!slot || now() > slot.until || isDeniedHost(sender.url ?? "")) return { ok: false };
        const answers = cleanLearned(payload?.answers);
        if (payload?.draft === true) {
          if (!slot.closed) {
            slot.draft = answers.length ? answers : null;
            await saveSlots(slots);
          }
          return { ok: true, queued: 0 };
        }
        if (!answers.length) return { ok: true, queued: 0 };
        try {
          return await sendLearned(slot, answers);
        } catch {
          slot.draft = answers;
          return { ok: false };
        } finally {
          await saveSlots(slots);
        }
      });
    },

    async showTab(tabId) {
      const task = await readTask(tabId);
      if (task) await browser.focusTab(tabId);
      return { ok: Boolean(task) };
    },

    async pair(code) {
      const info = await server.pair(code);
      await setStatus({ paired: true, error: "", version: info.version });
      return { ok: true, ...info };
    },

    async unpair() {
      await server.unpair();
      await setStatus({ paired: false, error: "" });
      return { ok: true };
    },

    isPaired: () => server.isPaired(),

    async harvestScan(tabId, url) {
      if (!Number.isInteger(tabId)) return { ok: false, error: "No tab to read." };
      if (isDeniedHost(url) || !engineFor(url)) {
        return { ok: false, error: "Open a search results page (Google, Bing, DuckDuckGo, Brave, Yahoo or Ecosia) first." };
      }
      await session.set({ harvest: { tabId, url, at: now(), preview: null } });
      const injected = await browser.injectTop(tabId);
      return injected ? { ok: true } : { ok: false, error: "The extension could not read this tab." };
    },

    async onHarvestHits(sender, payload) {
      const { harvest } = await session.get("harvest");
      if (!harvest || sender?.tab?.id !== harvest.tabId || sender.frameId !== 0) return { ok: false };
      const seen = new Set();
      const hits = (Array.isArray(payload?.hits) ? payload.hits : [])
        .filter((h) => h && typeof h.url === "string" && /^https?:\/\//.test(h.url))
        .filter((h) => !seen.has(h.url) && seen.add(h.url))
        .slice(0, MAX_HITS)
        .map((h) => ({ url: h.url, title: plainText(h.title), snippet: plainText(h.snippet) }));
      const preview = { engine: String(payload?.engine ?? ""), query: String(payload?.query ?? ""), hits,
        error: String(payload?.error ?? "") };
      await session.set({ harvest: { ...harvest, preview } });
      return { ok: true, count: hits.length };
    },

    async harvestSend() {
      const { harvest } = await session.get("harvest");
      const preview = harvest?.preview;
      if (!preview || !preview.hits.length) return { ok: false, error: "Nothing to send." };
      const res = await server.harvest({ engine: preview.engine, query: preview.query, hits: preview.hits });
      const sent = { added: Number(res?.added ?? 0), jobs: Number(res?.jobs ?? 0), skipped: Number(res?.skipped ?? 0),
        message: plainText(res?.message, 500), at: now() };
      await session.remove(["harvest"]);
      await session.set({ harvestSent: sent });
      return { ok: true, ...sent };
    },

    async harvestClear() {
      await session.remove(["harvest"]);
      return { ok: true };
    },

    async status() {
      const [{ status = {} }, { last = null }, { harvest = null }, { harvestSent = null }, { pairing = null }, tasks] =
        await Promise.all([session.get("status"), session.get("last"), session.get("harvest"), session.get("harvestSent"),
          local.get("pairing"), allTasks()]);
      const paired = await server.isPaired();
      const allSites = await browser.hasOrigins(["https://*/*"]).catch(() => false);
      return {
        paired, allSites, online: status.online ?? null, error: status.error ?? "",
        version: status.version ?? pairing?.version ?? "",
        originPinned: pairing?.origin_pinned === true,
        tasks: tasks.map((t) => ({
          tabId: t.tabId, phase: t.phase, job: t.job, origins: t.phase === "permission" ? t.origins ?? [] : [],
          blocked: t.phase === "running" ? waitingFrames(t) : [], note: t.note ?? "", detail: t.detail ?? null,
        })),
        last,
        harvest: harvest && { pending: !harvest.preview, ...(harvest.preview ?? {}), count: harvest.preview?.hits.length ?? 0 },
        harvestSent,
      };
    },
  };
}
