import test from "node:test";
import assert from "node:assert/strict";
import { EMPTY_TIMEOUT_MS, LEARN_CLOSE_GRACE_MS, LEARN_WINDOW_MS, TASK_TIMEOUT_MS, createTasks } from "../../extension/src/background/tasks.js";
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

test("without site access the job is handed to Needs you at once and the helper moves on", async () => {
  const w = world({ granted: [] });
  const tasks = w.boot();
  assert.equal(await tasks.tick(), "idle", "nothing else is waiting");
  assert.equal(w.storage.session.data.task, undefined, "no task holds the helper");
  assert.ok(w.browser.calls.some((c) => c[0] === "setBadge" && c[1] === "!"));
  assert.ok(!w.browser.calls.some((c) => c[0] === "openTab"));
  const result = w.server.callsOf("result")[0][0];
  assert.deepEqual([result.job_id, result.stage], [41, "needs_human"]);
  assert.match(result.note, /Needs site access for jobs\.example\.com/);
  assert.deepEqual(w.storage.local.data.parked.map((p) => [p.job.id, p.origins]), [[41, [ORIGIN]]]);
  w.browser.grant(ORIGIN);
  assert.equal(await w.boot().tick(), "resumed");
  assert.equal(w.storage.session.data.task.phase, "running");
  assert.equal(w.storage.local.data.parked.length, 0);
  assert.equal((await w.boot().status()).task.phase, "running");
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

test("the resume download names the job, and the next job downloads its own file", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.tick();
  await tasks.onResumeMeta(sender(100));
  await tasks.onResumeMeta(sender(100));
  assert.deepEqual(w.server.callsOf("resume"), [[41]]);
  await tasks.onReport(sender(100), cleanReport({ stage: "failed", note: "x" }));
  const second = { ...JOB, id: 42, url: "https://jobs.example.com/acme/42/apply" };
  w.push(second);
  assert.equal(await w.boot().tick(), "claimed");
  const tab = w.storage.session.data.task.tabId;
  await w.boot().onResumeMeta(sender(tab, 0, second.url));
  assert.deepEqual(w.server.callsOf("resume"), [[41], [42]]);
  assert.equal(w.storage.session.data.resume.jobId, 42);
});

test("a cached resume of another job is never reused", async () => {
  const w = world();
  await w.boot().tick();
  await w.storage.session.set({ resume: { jobId: 7, name: "other.pdf", type: "application/pdf", size: 3, data: "AAEC" } });
  const meta = await w.boot().onResumeMeta(sender(100));
  assert.equal(meta.name, "resume.pdf");
  assert.deepEqual(w.server.callsOf("resume"), [[41]]);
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

test("an Apply click that lands on another site ends the task as needs_human naming it and never runs there", async () => {
  for (const there of ["https://apply.other-hiring.example/form/1", "https://www.linkedin.com/jobs/view/1",
    "https://jobs.example.com:8443/apply", "https://example.com.evil.example/apply"]) {
    const w = world();
    const tasks = w.boot();
    await tasks.tick();
    const before = w.browser.calls.filter((c) => c[0] === "injectFrames").length;
    const res = await tasks.onNavigated(100, 0, there);
    assert.deepEqual(res.injected, [], there);
    assert.equal(w.browser.calls.filter((c) => c[0] === "injectFrames").length, before, "nothing is injected there");
    const last = w.server.callsOf("result").at(-1)[0];
    assert.deepEqual([last.job_id, last.stage], [41, "needs_human"]);
    assert.match(last.note, new RegExp(new URL(there).hostname.replace(/\./g, "\\.")));
    assert.equal(w.storage.session.data.task, undefined);
    assert.deepEqual(await tasks.onHello(sender(100, 0, there)), { action: "none" });
  }
});

test("the same site, a vendor host and a frame of another site keep the task running", async () => {
  for (const [frameId, there] of [[0, "https://careers.example.com/acme/41"], [0, "https://jobs.lever.co/acme/41/apply"],
    [0, "https://job-boards.greenhouse.io/acme/jobs/41"], [3, "https://captcha.example.org/frame"]]) {
    const w = world();
    const tasks = w.boot();
    await tasks.tick();
    await tasks.onNavigated(100, frameId, there);
    assert.equal(w.storage.session.data.task?.phase, "running", there);
  }
  const w = world();
  const tasks = w.boot();
  await tasks.tick();
  assert.equal((await tasks.onHello(sender(100, 0, "https://apply.other-hiring.example/1"))).action, "none");
  assert.equal((await tasks.onHello(sender(100, 0, JOB.url))).action, "apply");
});

test("followable: shared hosts, downgrades and other ports are other sites", () => {
  const { followable, siteOf } = ns.denylist;
  assert.equal(followable("https://acme.github.io/jobs", "https://evil.github.io/apply"), false);
  assert.equal(followable("https://acme.netlify.app/jobs", "https://phish.netlify.app/apply"), false);
  assert.equal(followable("https://acme.firm.in/jobs", "https://evil.firm.in/apply"), false);
  assert.equal(followable("https://acme.co.uk/jobs", "https://evil.co.uk/apply"), false);
  assert.equal(followable("https://careers.acme.com/1", "http://apply.acme.com/1"), false);
  assert.equal(followable("https://careers.acme.com/1", "https://apply.acme.com:8443/1"), false);
  assert.equal(followable("https://careers.acme.com/1", "https://boards.greenhouse.io.evil.example/1"), false);
  assert.equal(followable("https://careers.acme.com/1", "https://evilgreenhouse.io/1"), false);
  assert.equal(followable("https://careers.acme.com/1", "https://apply.acme.com/1"), true);
  assert.equal(followable("https://acme.github.io/jobs", "https://acme.github.io/jobs/apply"), true);
  assert.equal(followable("https://careers.acme.co.uk/1", "https://apply.acme.co.uk/1"), true);
  assert.equal(followable("https://careers.acme.com/1", "https://jobs.ashbyhq.com/acme/1"), true);
  assert.equal(siteOf("a.b.acme.com"), "acme.com");
});

test("followable: two tenants of a multi-tenant job or site host are two sites; the supported vendors still follow", () => {
  const { followable } = ns.denylist;
  for (const host of ["myworkdayjobs.com", "sharepoint.com", "wordpress.com", "zohorecruit.com", "zohorecruit.in", "bamboohr.com",
    "breezy.hr", "personio.de", "personio.com", "teamtailor.com", "smartrecruiters.com", "jobvite.com", "icims.com", "taleo.net",
    "successfactors.com", "oraclecloud.com", "ultipro.com", "paylocity.com", "applytojob.com", "jazz.co"]) {
    assert.equal(followable(`https://acme.${host}/jobs`, `https://evil.${host}/apply`), false, host);
    assert.equal(followable(`https://acme.${host}/jobs`, `https://acme.${host}/jobs/apply`), true, host);
  }
  for (const to of ["https://boards.greenhouse.io/acme/jobs/1", "https://job-boards.greenhouse.io/acme/jobs/1", "https://jobs.lever.co/acme/1",
    "https://jobs.ashbyhq.com/acme/1", "https://apply.workable.com/acme/j/1", "https://acme.recruitee.com/o/x"]) {
    assert.equal(followable("https://acme.myworkdayjobs.com/jobs", to), true, to);
  }
});

test("followable: every hosted name is its own site, and odd characters are refused before parsing", () => {
  const { followable, siteOf } = ns.denylist;
  for (const s of ["amazonaws.com", "s3.amazonaws.com", "s3.us-east-1.amazonaws.com", "notion.site", "webflow.io",
    "cloudfront.net", "appspot.com", "uc.r.appspot.com", "azurestaticapps.net", "2.azurestaticapps.net", "vercel.app", "now.sh",
    "ghost.io", "carrd.co", "glitch.me", "repl.co", "surge.sh", "fly.dev", "railway.app", "up.railway.app"]) {
    assert.equal(followable(`https://acme.${s}/jobs`, `https://evil.${s}/apply`), false, s);
    assert.equal(followable(`https://acme.${s}/jobs`, `https://acme.${s}/jobs/apply`), true, s);
    assert.equal(siteOf(`acme.${s}`), `acme.${s}`, s);
  }
  const here = "https://boards.greenhouse.io/acme/jobs/1";
  for (const there of ["https://evil.example\\@boards.greenhouse.io/", "https://boards.greenhouse.io\\evil",
    "https://jobs.lever.co\n/acme/1", "https://jobs.lever.co/acme/1\t", "https://jobs.lever.co\r/acme",
    "https://jobs.lever.co/\u0000acme", "https://jobs.lever.co/acme\u007f", "https://jobs.lever.co\u001b/acme"]) {
    assert.equal(followable(here, there), false, JSON.stringify(there));
  }
  assert.equal(followable("https://careers.acme.com/1\n", "https://careers.acme.com/2"), false);
  assert.equal(followable("https://careers.acme.co.uk/1", "https://apply.acme.co.uk/2"), true);
});

test("status says whether every https site is allowed, so the popup can offer that one click", async () => {
  const w = world({ job: null });
  const tasks = w.boot();
  assert.equal((await tasks.status()).allSites, false);
  w.browser.grant("https://*/*");
  assert.equal((await tasks.status()).allSites, true);
});

test("a frame of another site is not offered for Allow while the page's own form is being filled", async () => {
  const frameOrigin = "https://captcha.example.org/*";
  const w = world({ frames: [{ frameId: 0, origin: ORIGIN }, { frameId: 3, origin: frameOrigin }] });
  const tasks = w.boot();
  await tasks.tick();
  await tasks.onNavigated(100, 0, JOB.url);
  await tasks.onHello(sender(100, 0));
  assert.deepEqual((await tasks.status()).task.blocked, []);
  await tasks.onReport(sender(100, 0), cleanReport({ stage: "empty" }));
  assert.deepEqual((await tasks.status()).task.blocked, [frameOrigin], "with no form of its own the page may hold it in that frame");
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
  w2.c.advance(LEARN_CLOSE_GRACE_MS + 1);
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
