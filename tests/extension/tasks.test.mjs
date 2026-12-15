import test from "node:test";
import assert from "node:assert/strict";
import { EMPTY_TIMEOUT_MS, LEARN_WINDOW_MS, PERMISSION_TIMEOUT_MS, TASK_TIMEOUT_MS, createTasks } from "../../extension/src/background/tasks.js";
import { clock, fakeBrowser, fakeServer, fakeStorage } from "./_fakes.mjs";
import { ns } from "./_ns.mjs";

const { cleanReport } = ns.messages;

const ORIGIN = "https://jobs.example.com/*";
const JOB = { id: 41, url: "https://jobs.example.com/acme/41/apply", title: "Backend Engineer", company: "Acme Corp", source: "lever", reason: "Strong match", resume: "default" };

function world({ job = JOB, granted = [ORIGIN], serverOverrides = {}, frames } = {}) {
  const storage = fakeStorage();
  let queue = job ? [job] : [];
  const server = fakeServer({ next: () => queue.shift() ?? null, ...serverOverrides });
  const browser = fakeBrowser({ granted, frames: frames ?? [{ frameId: 0, origin: ORIGIN }] });
  const c = clock();
  const boot = () => createTasks({ storage, server, browser, now: c.now });
  return { storage, server, browser, c, boot, push: (j) => queue.push(j) };
}

const sender = (tabId, frameId = 0, url = JOB.url) => ({ tab: { id: tabId }, frameId, url });

test("a claimed job opens a background tab, reports opened, and keeps all state in session storage", async () => {
  const w = world();
  const tasks = w.boot();
  assert.equal(await tasks.tick(), "claimed");
  const task = w.storage.session.data.task;
  assert.equal(task.phase, "running");
  assert.equal(task.tabId, 100);
  const order = w.browser.calls.filter((c) => c[0] === "openTab" || c[0] === "navigate");
  assert.deepEqual(order, [["openTab"], ["navigate", 100, JOB.url]], "the tab is navigated only after the task stored its id");
  assert.deepEqual(w.server.callsOf("result")[0], [{ job_id: 41, stage: "opened", note: "", confirmation: false }]);
  assert.deepEqual(w.server.callsOf("next")[0], [20], "long-poll wait is 20 s");
  assert.equal(w.storage.session.data.pollLock, undefined, "the poll lock is released");
});

test("resume after a worker restart: a fresh instance continues the same task from storage", async () => {
  const w = world();
  await w.boot().tick();
  const restarted = w.boot();
  const hello = await restarted.onHello(sender(100));
  assert.equal(hello.action, "apply");
  assert.deepEqual(hello.job, { id: 41, url: JOB.url, title: "Backend Engineer", company: "Acme Corp" });
  const plan = await restarted.onPlan(sender(100), { job_id: 999, url: JOB.url, fields: [] });
  assert.equal(plan.verdict, "assist");
  assert.equal(w.server.callsOf("plan")[0][0].job_id, 41, "the worker pins the job id, not the page");
  const again = w.boot();
  const res = await again.onReport(sender(100), cleanReport({ stage: "submitted", note: "ok", confirmation: true }));
  assert.equal(res.final, true);
  assert.deepEqual(w.server.callsOf("result").at(-1), [{ job_id: 41, stage: "submitted", note: "ok", confirmation: true, detail: { filled: 0, unconfirmed: 0 } }]);
  assert.equal(w.storage.session.data.task, undefined);
  assert.equal(w.storage.session.data.last.stage, "submitted");
});

test("a confirmed submission sends the page's confirmation wording and address with the result", async () => {
  const w = world();
  await w.boot().tick();
  const res = await w.boot().onReport(sender(100), cleanReport({ stage: "submitted", note: "ok", confirmation: true, proof: { text: "Thank you for applying", url: "https://jobs.example.com/acme/thanks" } }));
  assert.equal(res.final, true);
  const body = w.server.callsOf("result").at(-1)[0];
  assert.equal(body.confirmation_text, "Thank you for applying");
  assert.equal(body.final_url, "https://jobs.example.com/acme/thanks");
  const failed = world();
  await failed.boot().tick();
  await failed.boot().onReport(sender(100), cleanReport({ stage: "needs_human", note: "x", proof: { text: "Thank you", url: "https://jobs.example.com/a" } }));
  assert.equal("confirmation_text" in failed.server.callsOf("result").at(-1)[0], false, "only a submission carries proof");
});

test("without site access the task waits, badges the action, and opens once access is granted", async () => {
  const w = world({ granted: [] });
  const tasks = w.boot();
  await tasks.tick();
  assert.equal(w.storage.session.data.task.phase, "permission");
  assert.deepEqual(w.storage.session.data.task.origins, [ORIGIN]);
  assert.ok(w.browser.calls.some((c) => c[0] === "setBadge" && c[1] === "!"));
  assert.ok(!w.browser.calls.some((c) => c[0] === "openTab"));
  assert.equal(await w.boot().tick(), "task", "still waiting, and no second job is claimed");
  assert.equal(w.server.callsOf("next").length, 1);
  w.browser.grant(ORIGIN);
  await w.boot().tick();
  assert.equal(w.storage.session.data.task.phase, "running");
  const status = await w.boot().status();
  assert.equal(status.task.phase, "running");
});

test("site access that never comes times out as needs_human", async () => {
  const w = world({ granted: [] });
  await w.boot().tick();
  w.c.advance(PERMISSION_TIMEOUT_MS + 1);
  await w.boot().tick();
  assert.equal(w.storage.session.data.task, undefined);
  assert.equal(w.server.callsOf("result").at(-1)[0].stage, "needs_human");
});

test("deny-listed and non-https jobs are refused without opening anything", async () => {
  for (const url of ["https://www.linkedin.com/jobs/view/1", "https://in.indeed.com/viewjob?jk=2", "http://jobs.example.com/plain"]) {
    const w = world({ job: { ...JOB, url } });
    await w.boot().tick();
    assert.equal(w.storage.session.data.task, undefined, url);
    assert.ok(!w.browser.calls.some((c) => c[0] === "openTab"), url);
    assert.equal(w.server.callsOf("result")[0][0].stage, "failed", url);
  }
});

test("pausing stops new claims; unpaired and offline states are reported", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.setPaused(true);
  assert.equal(await tasks.tick(), "paused");
  assert.equal(w.server.callsOf("next").length, 0);
  await tasks.setPaused(false);
  assert.equal(await tasks.tick(), "claimed");

  const u = world({ serverOverrides: { isPaired: false } });
  assert.equal(await u.boot().tick(), "unpaired");
  assert.equal(u.storage.session.data.status.paired, false);

  const gone = world({ serverOverrides: { ping: { ok: true, paired: false } } });
  assert.equal(await gone.boot().tick(), "unpaired");
  assert.ok(gone.server.callsOf("unpair").length === 1, "the server forgetting us unpairs locally");

  const off = world({ serverOverrides: { ping: () => { throw Object.assign(new Error("Jobwatch is not reachable on this computer."), { code: "offline" }); } } });
  assert.equal(await off.boot().tick(), "error");
  assert.equal(off.storage.session.data.status.online, false);
  assert.equal(off.storage.session.data.pollLock, undefined);
});

test("overlapping ticks are guarded by a lock stored in session storage", async () => {
  const w = world();
  w.storage.session.data.pollLock = w.c.now() + 10_000;
  assert.equal(await w.boot().tick(), "busy");
  assert.equal(w.server.callsOf("ping").length, 0);
  w.c.advance(10_001);
  assert.equal(await w.boot().tick(), "claimed", "a stale lock from a dead worker expires");
});

test("content messages from other tabs or with no task are ignored", async () => {
  const w = world();
  const tasks = w.boot();
  assert.deepEqual(await tasks.onHello(sender(5)), { action: "none" });
  await tasks.tick();
  assert.deepEqual(await tasks.onHello(sender(5)), { action: "none" });
  assert.deepEqual(await tasks.onHello(sender(100, 0, "https://www.linkedin.com/x")), { action: "none" }, "a frame on a denied host gets nothing");
  await assert.rejects(tasks.onPlan(sender(5), {}), /No active task/);
  assert.deepEqual(await tasks.onReport(sender(5), cleanReport({ stage: "submitted" })), { ok: false });
  assert.equal(w.storage.session.data.task.phase, "running");
});

test("filled is relayed as an intermediate stage; final stages close the task and badge needs_human", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.tick();
  await tasks.onReport(sender(100), cleanReport({ stage: "filled", note: "Filled 5 field(s).", detail: { filled: 5, unconfirmed: [], missing: ["Gender"] } }));
  assert.equal(w.storage.session.data.task.detail.missing[0], "Gender");
  assert.deepEqual(w.server.callsOf("result").at(-1), [{ job_id: 41, stage: "filled", note: "Filled 5 field(s).", confirmation: false }]);
  await tasks.onReport(sender(100), cleanReport({ stage: "needs_human", note: "Needs your answer: Gender.", confirmation: true, detail: { filled: 5, unconfirmed: ["Phone"], missing: ["Gender"] } }));
  const last = w.server.callsOf("result").at(-1)[0];
  assert.deepEqual([last.stage, last.confirmation], ["needs_human", false], "confirmation only accompanies submitted");
  assert.deepEqual(last.detail, { filled: 5, unconfirmed: 1 }, "only counts reach the server, never the labels");
  assert.deepEqual(w.browser.calls.at(-1), ["setBadge", "!"]);
});

test("resume bytes are served to the task tab in 512 KB base64 chunks", async () => {
  const big = "A".repeat(512 * 1024 * 2 + 8);
  const w = world({ serverOverrides: { resume: { name: "Test_User.pdf", type: "application/pdf", size: 800000, data_b64: big } } });
  const tasks = w.boot();
  await tasks.tick();
  const meta = await tasks.onResumeMeta(sender(100));
  assert.deepEqual(meta, { name: "Test_User.pdf", type: "application/pdf", size: 800000, chunks: 3 });
  await w.boot().onResumeMeta(sender(100));
  assert.equal(w.server.callsOf("resume").length, 1, "fetched once per job and cached in session storage");
  const parts = [];
  for (let i = 0; i < meta.chunks; i++) parts.push((await w.boot().onResumeChunk(sender(100), i)).data);
  assert.equal(parts.join(""), big);
  await assert.rejects(tasks.onResumeChunk(sender(100), 3), /No such resume chunk/);
  await assert.rejects(tasks.onResumeChunk(sender(7), 0), /No active task/);
  await tasks.onReport(sender(100), cleanReport({ stage: "failed", note: "x" }));
  assert.equal(w.storage.session.data.resume, undefined, "the cached resume is dropped with the task");
});

test("closing the tab, skipping, and timeouts end the task", async () => {
  const a = world();
  await a.boot().tick();
  await a.boot().onTabRemoved(99);
  assert.ok(a.storage.session.data.task, "another tab closing changes nothing");
  await a.boot().onTabRemoved(100);
  assert.equal(a.server.callsOf("result").at(-1)[0].stage, "needs_human");

  const b = world();
  await b.boot().tick();
  await b.boot().skip();
  assert.match(b.server.callsOf("result").at(-1)[0].note, /Skipped/);

  const c = world();
  await c.boot().tick();
  c.c.advance(TASK_TIMEOUT_MS + 1);
  await c.boot().tick();
  assert.equal(c.server.callsOf("result").at(-1)[0].stage, "failed");
});

test("a page whose frames all report no fields becomes needs_human after a grace period", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.tick();
  await tasks.onHello(sender(100, 0));
  await tasks.onReport(sender(100, 0), cleanReport({ stage: "empty" }));
  await w.boot().tick();
  assert.ok(w.storage.session.data.task, "still within the grace period");
  w.c.advance(EMPTY_TIMEOUT_MS + 1);
  await w.boot().tick();
  assert.match(w.server.callsOf("result").at(-1)[0].note, /No application form/);
});

test("iframes on origins without access are recorded and injected once access is granted", async () => {
  const frameOrigin = "https://boards.example.net/*";
  const w = world({ frames: [{ frameId: 0, origin: ORIGIN }, { frameId: 3, origin: frameOrigin }] });
  const tasks = w.boot();
  await tasks.tick();
  const res = await tasks.onNavigated(100, 0, JOB.url);
  assert.deepEqual(res, { injected: [0], blocked: [frameOrigin] });
  assert.deepEqual(w.storage.session.data.task.blocked, [frameOrigin]);
  assert.deepEqual((await tasks.status()).task.blocked, [frameOrigin]);
  assert.equal(await tasks.onNavigated(55, 0, JOB.url), null, "other tabs are ignored");
  w.browser.grant(frameOrigin);
  await w.boot().tick();
  assert.deepEqual(w.storage.session.data.task.blocked, []);
});

test("results that fail to send are kept in an outbox and flushed on the next tick", async () => {
  let down = true;
  const w = world({ serverOverrides: { result: () => { if (down) throw Object.assign(new Error("offline"), { code: "offline" }); return { ok: true }; } } });
  await w.boot().tick();
  assert.equal(w.storage.session.data.outbox.length, 1);
  down = false;
  await w.boot().tick();
  assert.deepEqual(w.storage.session.data.outbox, []);
  assert.equal(w.server.callsOf("result").filter((c) => c[0].stage === "opened").length, 2, "retried once");
});

test("a job that arrives while a task is open is handed back as needs_human", async () => {
  const w = world();
  const tasks = w.boot();
  w.server.next = async () => {
    w.storage.session.data.task = { job: JOB, phase: "running", tabId: 1, startedAt: w.c.now(), updatedAt: w.c.now() };
    return { ...JOB, id: 42 };
  };
  assert.equal(await tasks.tick(), "task");
  assert.match(w.server.callsOf("result").at(-1)[0].note, /busy/);
});

test("harvest: scan only search pages, accept hits only from that tab's top frame, filter the deny list, send on request", async () => {
  const w = world({ job: null });
  const tasks = w.boot();
  assert.equal((await tasks.harvestScan(7, "https://jobs.example.com/acme")).ok, false);
  assert.equal((await tasks.harvestScan(7, "https://www.linkedin.com/search?q=x")).ok, false);
  assert.equal((await tasks.harvestScan(7, "https://www.google.com/search?q=backend+jobs")).ok, true);
  assert.deepEqual(w.browser.calls.at(-1), ["injectTop", 7]);
  assert.deepEqual(await tasks.onHello(sender(7, 0)), { action: "harvest" });
  assert.deepEqual(await tasks.onHello(sender(7, 2)), { action: "none" }, "never a subframe");
  assert.deepEqual(await tasks.onHarvestHits(sender(8, 0), { hits: [] }), { ok: false });
  const hits = [
    { url: "https://boards.greenhouse.io/acme/jobs/1", title: "Backend Engineer", snippet: "s", extra: "dropped" },
    { url: "https://www.linkedin.com/jobs/view/1", title: "Denied", snippet: "" },
    { url: "javascript:alert(1)", title: "Bad", snippet: "" },
    { url: "https://boards.greenhouse.io/acme/jobs/1", title: "Dup", snippet: "" },
  ];
  assert.deepEqual(await tasks.onHarvestHits(sender(7, 0), { engine: "google", query: "backend jobs", hits }), { ok: true, count: 1 });
  const status = await tasks.status();
  assert.equal(status.harvest.count, 1);
  assert.equal(w.server.callsOf("harvest").length, 0, "nothing is sent before the user clicks Send");
  assert.deepEqual(await tasks.onHello(sender(7, 0)), { action: "none" }, "a finished scan does not re-run");
  const sent = await tasks.harvestSend();
  assert.deepEqual(w.server.callsOf("harvest")[0], [{ engine: "google", query: "backend jobs", hits: [{ url: "https://boards.greenhouse.io/acme/jobs/1", title: "Backend Engineer", snippet: "s" }] }]);
  assert.equal(sent.added, 1);
  assert.equal(w.storage.session.data.harvest, undefined);
  assert.equal((await tasks.harvestSend()).ok, false);
});

test("status never exposes the token", async () => {
  const w = world();
  w.storage.local.data.token = "tok-secret";
  await w.boot().tick();
  const s = await w.boot().status();
  assert.ok(!JSON.stringify(s).includes("tok-secret"));
  assert.equal(s.paired, true);
});

const ANSWERS = [{ label: "Preferred shift", kind: "select", options: ["Day", "Evening"], values: ["Day"] }];

test("answers the user typed are forwarded only for the tab whose application was handed back, and only for a while", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.tick();
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: ANSWERS }), { ok: false }, "not while the helper is still working");
  await tasks.onReport(sender(100), cleanReport({ stage: "needs_human", note: "Needs your answer." }));
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: ANSWERS }), { ok: true, queued: 1 });
  assert.deepEqual(w.server.callsOf("learn")[0], [{ job_id: 41, answers: ANSWERS }], "the worker pins the job, not the page");
  assert.deepEqual(await tasks.onLearn(sender(7), { answers: ANSWERS }), { ok: false }, "another tab");
  assert.deepEqual(await tasks.onLearn(sender(100, 0, "https://www.linkedin.com/jobs/1"), { answers: ANSWERS }), { ok: false }, "a denied host");
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: [{ label: "x", kind: "file", values: ["a"] }] }), { ok: true, queued: 0 });
  assert.equal(w.server.callsOf("learn").length, 1, "an empty cleaned list is never sent");
});

test("the learning window closes with time, with the tab, and never opens after a submission", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.tick();
  await tasks.onReport(sender(100), cleanReport({ stage: "needs_human", note: "x" }));
  w.c.advance(LEARN_WINDOW_MS + 1);
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: ANSWERS }), { ok: false });

  const w2 = world();
  const t2 = w2.boot();
  await t2.tick();
  await t2.onReport(sender(100), cleanReport({ stage: "needs_human", note: "x" }));
  await t2.onTabRemoved(100);
  assert.equal(w2.storage.session.data.learn, undefined);
  assert.deepEqual(await t2.onLearn(sender(100), { answers: ANSWERS }), { ok: false });

  const w3 = world();
  const t3 = w3.boot();
  await t3.tick();
  await t3.onReport(sender(100), cleanReport({ stage: "submitted", confirmation: true }));
  assert.equal(w3.storage.session.data.learn, undefined);
});

test("a server failure while forwarding answers is swallowed", async () => {
  const w = world({ serverOverrides: { learn: () => { throw new Error("down"); } } });
  const tasks = w.boot();
  await tasks.tick();
  await tasks.onReport(sender(100), cleanReport({ stage: "needs_human", note: "x" }));
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: ANSWERS }), { ok: false });
});
