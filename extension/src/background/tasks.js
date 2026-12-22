import "../shared/labels.js";
import "../shared/denylist.js";
import "../shared/b64.js";
import "../shared/messages.js";
import "../shared/harvest.js";
import { MAX_WAIT_S } from "./server.js";
import { originPattern } from "./injector.js";

const { followable, hostOf, isDeniedHost, siteHost } = globalThis.JobwatchHelper.denylist;
const { CHUNK_CHARS, chunkCount } = globalThis.JobwatchHelper.b64;
const { FINAL_STAGES, cleanLearned } = globalThis.JobwatchHelper.messages;
const { MAX_HITS, engineFor } = globalThis.JobwatchHelper.harvest;

export const LOCK_MS = 28000;
export const TASK_TIMEOUT_MS = 15 * 60 * 1000;
export const EMPTY_TIMEOUT_MS = 2 * 60 * 1000;
export const LEARN_WINDOW_MS = 30 * 60 * 1000;
// Each tab handed back keeps its own learning slot (newest first); a closed tab's slot takes a last report for a few seconds.
export const LEARN_SLOTS_MAX = 10;
export const LEARN_CLOSE_GRACE_MS = 5000;
export const SET_ASIDE_MAX = 20;
export const PARKED_MAX = 50;
// A request for the next job may take its wait plus 5 s before it times out: a long poll needs that much lock time left.
export const POLL_MARGIN_MS = 6000;
const OUTBOX_MAX = 20;

const patternHost = (pattern) => String(pattern ?? "").replace(/^https:\/\//, "").replace(/\/\*$/, "");
const accessHosts = (origins) => origins.slice(0, 3).map(patternHost);
const accessNote = (origins) => `Needs site access for ${accessHosts(origins).join(", ")}: click Allow in the helper's popup or side panel to run it again, or press Send to extension on the job.`;
const offSiteNote = (url) => `The Apply button led to ${hostOf(url) || "another page"}, another site the helper does not follow: open it and apply there yourself.`;
// A refusal that will never change (the job is gone, finished or not ours) is not worth keeping for another try.
const permanent = (e) => e.code === "http" && e.status >= 400 && e.status < 500 && e.status !== 408;

// A frame of another site (a CAPTCHA widget, a video) beside a form that is being filled holds nothing the helper needs.
export function waitingFrames(task) {
  const frames = task.frames ?? [];
  return frames.length && !frames.every((f) => (task.emptyFrames ?? []).includes(f)) ? [] : task.blocked ?? [];
}

export function beatInfo(task, paused) {
  if (!task) return { phase: paused ? "paused" : "idle" };
  const waiting = task.phase === "permission" ? task.origins ?? [] : waitingFrames(task);
  if (waiting.length) return { phase: "permission", host: patternHost(waiting[0]), job: task.job.id };
  return { phase: "running", host: siteHost(task.job.url), job: task.job.id };
}

const jobView = (job) => ({ id: job.id, url: job.url, title: String(job.title ?? ""), company: String(job.company ?? ""), source: String(job.source ?? ""), reason: String(job.reason ?? "") });

export function createTasks({ storage, server, browser, now = Date.now }) {
  const local = storage.local;
  const session = storage.session;

  const getTask = async () => (await session.get("task")).task ?? null;

  // Learning slots, one per tab handed back: {jobId, until, draft, sent, closed}. Every read-modify-write runs one at a time, so
  // a report racing the tab's closing cannot drop or double either.
  let learnChain = Promise.resolve();
  const serial = (fn) => {
    const run = learnChain.then(fn, fn);
    learnChain = run.catch(() => {});
    return run;
  };
  const getSlots = async () => (await session.get("learn")).learn ?? {};
  async function saveSlots(slots) {
    const live = Object.entries(slots).filter(([, s]) => s && s.until > now()).sort((a, b) => b[1].until - a[1].until).slice(0, LEARN_SLOTS_MAX);
    if (live.length) await session.set({ learn: Object.fromEntries(live) });
    else await session.remove(["learn"]);
  }
  const openLearn = (task) => serial(async () => {
    const slots = await getSlots();
    slots[task.tabId] = { jobId: task.job.id, until: now() + LEARN_WINDOW_MS, draft: null, sent: "", closed: false };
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
  const saveTask = (task) => session.set({ task: { ...task, updatedAt: now() } });
  const setStatus = async (patch) => {
    const { status = {} } = await session.get("status");
    await session.set({ status: { ...status, ...patch, at: now() } });
  };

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

  async function finish(task, stage, note, { confirmation = false, detail = null, proof = null, learn = true } = {}) {
    const counts = detail && Array.isArray(detail.unconfirmed) ? { detail: { filled: detail.filled, unconfirmed: detail.unconfirmed.length } } : {};
    const seen = stage === "submitted" && (proof?.text || proof?.url) ? { confirmation_text: proof.text, final_url: proof.url } : {};
    await sendResult({ job_id: task.job.id, stage, note, confirmation, ...counts, ...seen });
    await session.set({ last: { job: jobView(task.job), stage, note, confirmation, detail, at: now() } });
    await session.remove(["task", "resume"]);
    // A tab handed back to the user is where they type answers Jobwatch may remember: a plain question's answer is remembered at
    // once (removable under Profile), one that changes a remembered answer waits for approval on Needs you.
    if (learn && stage === "needs_human" && Number.isInteger(task.tabId)) await openLearn(task);
    await browser.setBadge(stage === "needs_human" || stage === "failed" ? "!" : "");
  }

  async function open(task) {
    // The tab starts blank and is navigated only after its id is stored, so no load event can arrive before the task knows its tab.
    const tabId = await browser.openTab();
    await saveTask({ ...task, phase: "running", tabId, frames: [], emptyFrames: [], blocked: [], startedAt: now() });
    await browser.navigate(tabId, task.job.url);
    await browser.setBadge("");
    await sendResult({ job_id: task.job.id, stage: "opened", note: "", confirmation: false });
  }

  // A job that cannot start without a click on Allow is handed to Needs you at once and remembered here, so the next job starts
  // now; the click on Allow runs the remembered jobs again (resumeParked).
  async function park(task, origins) {
    const { parked = [] } = await local.get("parked");
    await local.set({ parked: [...parked.filter((p) => p.job.id !== task.job.id), { job: task.job, origins, parkedAt: now() }].slice(-PARKED_MAX) });
    await sendResult({ job_id: task.job.id, stage: "needs_human", note: accessNote(origins), confirmation: false, hosts: accessHosts(origins) });
    await session.remove(["task", "resume"]);
    await browser.setBadge("!");
  }

  async function resumeParked() {
    const { parked = [] } = await local.get("parked");
    for (const entry of parked) {
      if (!(await browser.hasOrigins(entry.origins))) continue;
      await local.set({ parked: parked.filter((p) => p.job.id !== entry.job.id) });
      await open({ job: entry.job, phase: "permission", origins: entry.origins, createdAt: now(), resumed: true });
      return true;
    }
    return false;
  }

  async function advance(task) {
    if (task.phase === "permission") {
      if (await browser.hasOrigins(task.origins)) return open(task);
      return park(task, task.origins);
    }
    if (task.phase !== "running") return;
    if (now() - task.startedAt > TASK_TIMEOUT_MS) return finish(task, "failed", "The page did not finish in time.");
    if ((task.blocked ?? []).length && (await browser.hasOrigins(task.blocked))) {
      const res = await browser.injectFrames(task.tabId);
      await saveTask({ ...task, blocked: res.blocked });
      return;
    }
    const frames = task.frames ?? [];
    const allEmpty = frames.length > 0 && frames.every((f) => (task.emptyFrames ?? []).includes(f));
    if (allEmpty && now() - task.updatedAt > EMPTY_TIMEOUT_MS) {
      if ((task.blocked ?? []).length) return park(task, task.blocked);
      return finish(task, "needs_human", "No application form was found on the page. It may need you to click Apply first.");
    }
    if (!frames.length && now() - task.startedAt > EMPTY_TIMEOUT_MS) {
      if ((task.blocked ?? []).length) return park(task, task.blocked);
      return finish(task, "needs_human", "The helper could not start on this page. Open it yourself to finish.");
    }
  }

  // "started" when a tab opened for the job; "parked" or "refused" when the job was handed back and the next one can start.
  async function claim(job) {
    if (isDeniedHost(job.url)) {
      await sendResult({ job_id: job.id, stage: "failed", note: "Refused: this site is on the helper's deny list.", confirmation: false });
      return "refused";
    }
    const pattern = originPattern(job.url);
    if (!pattern) {
      await sendResult({ job_id: job.id, stage: "failed", note: "Only https job pages are supported.", confirmation: false });
      return "refused";
    }
    const task = { job: jobView(job), phase: "permission", origins: [pattern], createdAt: now() };
    if (!(await browser.hasOrigins(task.origins))) {
      await park(task, task.origins);
      return "parked";
    }
    await open(task);
    return "started";
  }

  async function withLock(fn) {
    const { pollLock = 0 } = await session.get("pollLock");
    if (pollLock > now()) return "busy";
    const until = now() + LOCK_MS;
    await session.set({ pollLock: until });
    try {
      return await fn(until);
    } finally {
      await session.remove(["pollLock"]);
    }
  }

  async function tick() {
    const res = await withLock(async (until) => {
      try {
        if (!(await server.isPaired())) {
          await setStatus({ paired: false, online: null, error: "" });
          return "unpaired";
        }
        const { paused = false } = await local.get("paused");
        const task = await getTask();
        const ping = await server.ping(beatInfo(task, paused));
        await setStatus({ paired: true, online: true, version: String(ping?.version ?? ""), mode: String(ping?.mode ?? ""), error: "" });
        if (ping?.paired === false) {
          await server.unpair();
          await setStatus({ paired: false });
          return "unpaired";
        }
        await flushOutbox();
        if (task) {
          await advance(task);
          return "task";
        }
        if (paused) return "paused";
        if (await resumeParked()) return "resumed";
        for (let i = 0; i < SET_ASIDE_MAX; i++) {
          const left = until - now();
          if (left <= POLL_MARGIN_MS) return "again";
          const job = await server.next(left > MAX_WAIT_S * 1000 + POLL_MARGIN_MS ? MAX_WAIT_S : 0);
          if (!job) return "idle";
          if (await getTask()) {
            await sendResult({ job_id: job.id, stage: "needs_human", note: "The helper was busy with another application.", confirmation: false });
            return "task";
          }
          if ((await claim(job)) === "started") return "claimed";
        }
        return "parked";
      } catch (e) {
        if (e.code === "unpaired") await setStatus({ paired: false, error: e.message });
        else await setStatus({ online: e.code !== "offline", error: e.message });
        return "error";
      }
    });
    if (res !== "again") return res;
    kick();
    return "parked";
  }

  async function taskFor(sender) {
    const task = await getTask();
    return task && task.phase === "running" && sender?.tab?.id === task.tabId ? task : null;
  }

  // A tick that found another one running tries again shortly, so a finished job never leaves the helper waiting for the next alarm.
  async function kick({ tries = 5, delayMs = 2000, sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)) } = {}) {
    for (let i = 0; i < tries; i++) {
      const res = await tick();
      if (res !== "busy") return res;
      await sleep(delayMs);
    }
    return "busy";
  }

  return {
    tick,
    kick,

    async onNavigated(tabId, frameId, url) {
      const task = await getTask();
      if (!task || task.phase !== "running" || task.tabId !== tabId) return null;
      if (frameId === 0 && !followable(task.job.url, url)) {
        await finish(task, "needs_human", offSiteNote(url), { learn: false });
        return { injected: [], blocked: [], left: hostOf(url) };
      }
      const res = await browser.injectFrames(tabId, frameId === 0 ? null : frameId);
      const blocked = [...new Set([...(task.blocked ?? []), ...res.blocked])];
      if (blocked.length !== (task.blocked ?? []).length) await saveTask({ ...task, blocked });
      return res;
    },

    async onHello(sender) {
      const { harvest } = await session.get("harvest");
      if (harvest && !harvest.preview && sender?.tab?.id === harvest.tabId && sender.frameId === 0) return { action: "harvest" };
      const task = await taskFor(sender);
      if (!task || isDeniedHost(sender.url ?? "")) return { action: "none" };
      if ((sender.frameId ?? 0) === 0 && !followable(task.job.url, sender.url ?? "")) return { action: "none" };
      const frameId = sender.frameId ?? 0;
      if (!(task.frames ?? []).includes(frameId)) await saveTask({ ...task, frames: [...(task.frames ?? []), frameId] });
      return { action: "apply", job: { id: task.job.id, url: task.job.url, title: task.job.title, company: task.job.company } };
    },

    async onPlan(sender, body) {
      const task = await taskFor(sender);
      if (!task) throw new Error("No active task for this tab.");
      await saveTask(task);
      return server.plan({ ...body, job_id: task.job.id, ...(task.resumed ? { resumed: true } : {}) });
    },

    async onResumeMeta(sender) {
      const task = await taskFor(sender);
      if (!task) throw new Error("No active task for this tab.");
      let { resume } = await session.get("resume");
      if (!resume || resume.jobId !== task.job.id) {
        const r = await server.resume(task.job.id);
        resume = { jobId: task.job.id, name: String(r.name ?? "resume.pdf"), type: String(r.type ?? "application/pdf"), size: Number(r.size ?? 0), data: String(r.data_b64 ?? "") };
        await session.set({ resume });
      }
      return { name: resume.name, type: resume.type, size: resume.size, chunks: chunkCount(resume.data.length) };
    },

    async onResumeChunk(sender, index) {
      if (!(await taskFor(sender))) throw new Error("No active task for this tab.");
      const { resume } = await session.get("resume");
      const i = Number(index);
      if (!resume || !Number.isInteger(i) || i < 0 || i >= chunkCount(resume.data.length)) throw new Error("No such resume chunk.");
      return { index: i, data: resume.data.slice(i * CHUNK_CHARS, (i + 1) * CHUNK_CHARS) };
    },

    async onReport(sender, report) {
      const task = await taskFor(sender);
      if (!task || !report) return { ok: false };
      const frameId = sender.frameId ?? 0;
      if (report.stage === "empty") {
        await saveTask({ ...task, emptyFrames: [...new Set([...(task.emptyFrames ?? []), frameId])] });
        return { ok: true };
      }
      if (report.stage === "filled") {
        await saveTask({ ...task, detail: report.detail, note: report.note });
        await sendResult({ job_id: task.job.id, stage: "filled", note: report.note, confirmation: false });
        return { ok: true };
      }
      if (!FINAL_STAGES.includes(report.stage)) return { ok: false };
      await finish(task, report.stage, report.note, { confirmation: report.stage === "submitted" && report.confirmation, detail: report.detail, proof: report.proof });
      return { ok: true, final: true };
    },

    // A draft (sent as the user types) is only kept, so the tab's closing can still send it; a report (Submit, leaving the page)
    // is forwarded at once. The same answers are never forwarded twice for one tab.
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

    async onTabRemoved(tabId) {
      await serial(async () => {
        const slots = await getSlots();
        const slot = slots[tabId];
        if (!slot || slot.closed) return;
        if (slot.draft?.length && now() <= slot.until) await sendLearned(slot, slot.draft).catch(() => {});
        slot.closed = true;
        slot.until = Math.min(slot.until, now() + LEARN_CLOSE_GRACE_MS);
        await saveSlots(slots);
      });
      const task = await getTask();
      if (task && task.phase === "running" && task.tabId === tabId) await finish(task, "needs_human", "The tab was closed before the helper finished.", { learn: false });
    },

    async skip() {
      const task = await getTask();
      if (task) await finish(task, "needs_human", "Skipped from the helper popup.");
      return { ok: true };
    },

    async showTab() {
      const task = await getTask();
      if (task?.tabId !== undefined) await browser.focusTab(task.tabId);
      return { ok: Boolean(task?.tabId !== undefined) };
    },

    async setPaused(paused) {
      await local.set({ paused: paused === true });
      return { ok: true, paused: paused === true };
    },

    async pair(code) {
      const info = await server.pair(code);
      await local.remove("parked");
      await setStatus({ paired: true, error: "", version: info.version });
      return { ok: true, ...info };
    },

    async unpair() {
      await server.unpair();
      await local.remove("parked");
      await setStatus({ paired: false, error: "" });
      return { ok: true };
    },

    async harvestScan(tabId, url) {
      if (!Number.isInteger(tabId)) return { ok: false, error: "No tab to read." };
      if (isDeniedHost(url) || !engineFor(url)) return { ok: false, error: "Open a search results page (Google, Bing, DuckDuckGo, Brave, Yahoo or Ecosia) first." };
      await session.set({ harvest: { tabId, url, at: now(), preview: null } });
      const injected = await browser.injectTop(tabId);
      return injected ? { ok: true } : { ok: false, error: "The helper could not read this tab." };
    },

    async onHarvestHits(sender, payload) {
      const { harvest } = await session.get("harvest");
      if (!harvest || sender?.tab?.id !== harvest.tabId || sender.frameId !== 0) return { ok: false };
      const seen = new Set();
      const hits = (Array.isArray(payload?.hits) ? payload.hits : [])
        .filter((h) => h && typeof h.url === "string" && /^https?:\/\//.test(h.url) && !isDeniedHost(h.url) && !seen.has(h.url) && seen.add(h.url))
        .slice(0, MAX_HITS)
        .map((h) => ({ url: h.url, title: String(h.title ?? "").slice(0, 300), snippet: String(h.snippet ?? "").slice(0, 300) }));
      const preview = { engine: String(payload?.engine ?? ""), query: String(payload?.query ?? ""), hits, error: String(payload?.error ?? "") };
      await session.set({ harvest: { ...harvest, preview } });
      return { ok: true, count: hits.length };
    },

    async harvestSend() {
      const { harvest } = await session.get("harvest");
      const preview = harvest?.preview;
      if (!preview || !preview.hits.length) return { ok: false, error: "Nothing to send." };
      const res = await server.harvest({ engine: preview.engine, query: preview.query, hits: preview.hits });
      const sent = { added: Number(res?.added ?? 0), jobs: Number(res?.jobs ?? 0), skipped: Number(res?.skipped ?? 0), at: now() };
      await session.remove(["harvest"]);
      await session.set({ harvestSent: sent });
      return { ok: true, ...sent };
    },

    async harvestClear() {
      await session.remove(["harvest"]);
      return { ok: true };
    },

    async status() {
      const [{ status = {} }, { task = null }, { last = null }, { harvest = null }, { harvestSent = null }, { paused = false }, { pairing = null }, { parked = [] }] = await Promise.all([
        session.get("status"), session.get("task"), session.get("last"), session.get("harvest"), session.get("harvestSent"), local.get("paused"), local.get("pairing"), local.get("parked"),
      ]);
      const paired = await server.isPaired();
      const allSites = await browser.hasOrigins(["https://*/*"]).catch(() => false);
      return {
        paired, paused, allSites, online: status.online ?? null, error: status.error ?? "", mode: status.mode ?? "", version: status.version ?? pairing?.version ?? "",
        originPinned: pairing?.origin_pinned === true,
        task: task && { phase: task.phase, job: task.job, origins: task.origins ?? [], blocked: waitingFrames(task), note: task.note ?? "", detail: task.detail ?? null },
        last,
        parked: parked.map((p) => ({ job: p.job, origins: p.origins })),
        harvest: harvest && { pending: !harvest.preview, ...(harvest.preview ?? {}), count: harvest.preview?.hits.length ?? 0 },
        harvestSent,
      };
    },
  };
}
