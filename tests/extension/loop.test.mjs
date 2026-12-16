import test from "node:test";
import assert from "node:assert/strict";
import { EMPTY_TIMEOUT_MS, LOCK_MS, SET_ASIDE_MAX, createTasks } from "../../extension/src/background/tasks.js";
import { MAX_WAIT_S, ServerError } from "../../extension/src/background/server.js";
import { describe, pendingOrigins } from "../../extension/src/ui/view.js";
import { clock, fakeBrowser, fakeServer, fakeStorage } from "./_fakes.mjs";
import { ns } from "./_ns.mjs";

const { cleanReport } = ns.messages;

const ORIGIN = "https://jobs.example.com/*";
const OTHER = "https://careers.globex.example/*";
const job = (id, host = "jobs.example.com") => ({ id, url: `https://${host}/apply/${id}`, title: "Backend Engineer", company: "Acme Corp", source: "lever", reason: "" });

function world({ jobs = [], granted = [ORIGIN], frames, serverOverrides = {} } = {}) {
  const storage = fakeStorage();
  const queue = [...jobs];
  const server = fakeServer({ next: () => queue.shift() ?? null, ...serverOverrides });
  const browser = fakeBrowser({ granted, frames: frames ?? [{ frameId: 0, origin: ORIGIN }] });
  const c = clock();
  return { storage, server, browser, c, queue, boot: () => createTasks({ storage, server, browser, now: c.now }) };
}

const results = (w) => w.server.callsOf("result").map(([body]) => body);
const sender = (tabId, frameId = 0) => ({ tab: { id: tabId }, frameId, url: "https://jobs.example.com/x" });

test("a job that needs site access is set aside and the next job starts in the same tick", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example"), job(41)] });
  assert.equal(await w.boot().tick(), "claimed");
  const sent = results(w);
  assert.deepEqual(sent.map((r) => [r.job_id, r.stage]), [[51, "needs_human"], [41, "opened"]]);
  assert.match(sent[0].note, /Needs site access for careers\.globex\.example/);
  assert.equal(w.storage.session.data.task.job.id, 41);
  assert.equal(w.storage.session.data.task.phase, "running");
  assert.equal(w.server.callsOf("next").length, 2);
  assert.deepEqual(w.storage.local.data.parked.map((p) => [p.job.id, p.origins]), [[51, [OTHER]]]);
});

test("allowing the site runs the set-aside job again before new jobs are asked for", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  await w.boot().tick();
  assert.equal(w.storage.local.data.parked.length, 1);
  const asked = w.server.callsOf("next").length;
  assert.equal(await w.boot().tick(), "idle", "still not allowed: nothing to run");
  w.browser.grant(OTHER);
  assert.equal(await w.boot().tick(), "resumed");
  assert.equal(w.storage.session.data.task.job.id, 51);
  assert.equal(w.storage.local.data.parked.length, 0);
  assert.equal(w.server.callsOf("next").length, asked + 1, "only the earlier idle tick asked for a job");
  assert.deepEqual(results(w).at(-1).stage, "opened");
});

test("a paused helper does not run set-aside jobs", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  await w.boot().tick();
  w.browser.grant(OTHER);
  const tasks = w.boot();
  await tasks.setPaused(true);
  assert.equal(await tasks.tick(), "paused");
  assert.equal(w.storage.local.data.parked.length, 1);
});

test("a task left in the old waiting-for-access phase is set aside, not waited for", async () => {
  const w = world({ granted: [] });
  w.storage.session.data.task = { job: job(41), phase: "permission", origins: [ORIGIN], createdAt: w.c.now(), updatedAt: w.c.now() };
  await w.boot().tick();
  assert.equal(w.storage.session.data.task, undefined);
  assert.equal(results(w)[0].stage, "needs_human");
  assert.equal(w.storage.local.data.parked[0].job.id, 41);
});

test("a refused job does not end the tick: the next one still starts", async () => {
  const w = world({ jobs: [job(60, "www.linkedin.com"), job(61, "jobs.example.com")] });
  assert.equal(await w.boot().tick(), "claimed");
  assert.deepEqual(results(w).map((r) => [r.job_id, r.stage]), [[60, "failed"], [61, "opened"]]);
});

test("a long run of jobs without access is set aside in one tick, within a bound", async () => {
  const w = world({ jobs: Array.from({ length: SET_ASIDE_MAX + 5 }, (_v, i) => job(100 + i, "careers.globex.example")), granted: [] });
  assert.equal(await w.boot().tick(), "parked");
  assert.equal(w.server.callsOf("next").length, SET_ASIDE_MAX);
  assert.equal(w.storage.local.data.parked.length, SET_ASIDE_MAX);
  assert.equal(w.queue.length, 5);
});

test("a form inside a frame the helper cannot read is set aside with that site named", async () => {
  const frameOrigin = "https://boards.example.net/*";
  const w = world({ jobs: [job(41)], frames: [{ frameId: 0, origin: ORIGIN }, { frameId: 3, origin: frameOrigin }] });
  const tasks = w.boot();
  await tasks.tick();
  await tasks.onNavigated(100, 0, job(41).url);
  await tasks.onHello(sender(100, 0));
  await tasks.onReport(sender(100, 0), cleanReport({ stage: "empty" }));
  w.c.advance(EMPTY_TIMEOUT_MS + 1);
  await w.boot().tick();
  assert.equal(w.storage.session.data.task, undefined);
  const last = results(w).at(-1);
  assert.deepEqual([last.job_id, last.stage], [41, "needs_human"]);
  assert.match(last.note, /Needs site access for boards\.example\.net/);
  assert.deepEqual(w.storage.local.data.parked[0].origins, [frameOrigin]);
});

test("a page where the helper never started is handed back after the grace period", async () => {
  const w = world({ jobs: [job(41)] });
  await w.boot().tick();
  await w.boot().tick();
  assert.ok(w.storage.session.data.task, "still within the grace period");
  w.c.advance(EMPTY_TIMEOUT_MS + 1);
  await w.boot().tick();
  assert.equal(w.storage.session.data.task, undefined);
  assert.match(results(w).at(-1).note, /could not start/);
});

test("status lists the set-aside jobs and the popup offers Allow for their sites", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  await w.boot().tick();
  const status = { ...(await w.boot().status()), paired: true, online: true };
  assert.deepEqual(status.parked.map((p) => [p.job.id, p.origins]), [[51, [OTHER]]]);
  assert.deepEqual(pendingOrigins(status), [OTHER]);
  const view = describe(status);
  assert.equal(view.headline, "Needs site access");
  assert.match(view.lines[0], /1 job\(s\) wait in Needs you.*careers\.globex\.example/);
  assert.deepEqual(pendingOrigins({ ...status, task: { phase: "running", blocked: [OTHER, ORIGIN] } }), [OTHER, ORIGIN]);
});

test("a result the server will never accept is dropped; later ones still go out", async () => {
  const sent = [];
  let gone = true;
  const w = world({
    jobs: [job(41)],
    serverOverrides: {
      result: (body) => {
        if (body.job_id === 7 && gone) throw new ServerError("Jobwatch answered 409.", 409, "http");
        sent.push(body.job_id);
        return { ok: true };
      },
    },
  });
  w.storage.session.data.outbox = [{ job_id: 7, stage: "needs_human", note: "x", confirmation: false }, { job_id: 8, stage: "needs_human", note: "y", confirmation: false }];
  await w.boot().tick();
  assert.deepEqual(w.storage.session.data.outbox, []);
  assert.ok(sent.includes(8), "the entry behind the refused one was delivered");
  const down = world({ jobs: [job(41)], serverOverrides: { result: () => { throw new ServerError("offline", 0, "offline"); } } });
  await down.boot().tick();
  assert.equal(down.storage.session.data.outbox.length, 1, "a server that is down is retried later");
  const busy = world({ jobs: [job(41)], serverOverrides: { result: () => { throw new ServerError("Jobwatch answered 409.", 409, "http"); } } });
  await busy.boot().tick();
  assert.equal((busy.storage.session.data.outbox ?? []).length, 0, "a 409 is not kept for retries");
});

test("kick tries again when another tick holds the lock, so a finished job never waits for the next alarm", async () => {
  const w = world({ jobs: [job(41)] });
  w.storage.session.data.pollLock = w.c.now() + 28000;
  const slept = [];
  const res = await w.boot().kick({ delayMs: 30000, sleep: async (ms) => { slept.push(ms); w.c.advance(ms); } });
  assert.equal(res, "claimed");
  assert.deepEqual(slept, [30000]);
  const stuck = world();
  stuck.storage.session.data.pollLock = stuck.c.now() + 10 ** 9;
  assert.equal(await stuck.boot().kick({ tries: 3, sleep: async () => {} }), "busy");
});

test("a set-aside job whose result was refused does not come back as a task", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [], serverOverrides: { result: () => { throw new ServerError("gone", 404, "http"); } } });
  await w.boot().tick();
  assert.deepEqual(w.storage.session.data.outbox ?? [], []);
  assert.equal(w.storage.session.data.task, undefined);
});

test("a set-aside job names its sites to jobwatch and says how to run it again", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  await w.boot().tick();
  const sent = results(w)[0];
  assert.deepEqual(sent.hosts, ["careers.globex.example"]);
  assert.match(sent.note, /click Allow in the helper's popup or side panel to run it again, or press Send to extension on the job\./);
});

test("the set-aside jobs survive a browser restart and still run once the site is allowed", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  await w.boot().tick();
  for (const k of Object.keys(w.storage.session.data)) delete w.storage.session.data[k];
  w.browser.grant(OTHER);
  assert.equal(await w.boot().tick(), "resumed");
  assert.equal(w.storage.session.data.task.job.id, 51);
  assert.equal(w.storage.local.data.parked.length, 0);
});

test("a tick never long-polls past its own lock, so a second tick cannot start while the first still polls", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example"), job(52, "careers.globex.example"), job(41)], granted: [ORIGIN] });
  const rival = w.boot();
  const rivals = [];
  let polling = false;
  w.server.next = async (wait) => {
    w.server.calls.push(["next", wait]);
    w.c.advance(wait * 1000);
    if (!polling) {
      polling = true;
      rivals.push(await rival.tick());
      polling = false;
    }
    return w.queue.shift() ?? null;
  };
  const res = await w.boot().tick();
  assert.deepEqual(rivals, ["busy", "busy", "busy"]);
  assert.equal(res, "claimed");
  const waits = w.server.callsOf("next").map(([wait]) => wait);
  assert.equal(waits[0], MAX_WAIT_S);
  assert.ok(waits.reduce((a, b) => a + b, 0) * 1000 < LOCK_MS, `waits ${waits}`);
  assert.equal(w.storage.session.data.task.job.id, 41);
});

test("a tick with too little lock left for another request ends and a fresh tick takes the next job", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example"), job(41)] });
  w.server.next = async (wait) => {
    w.server.calls.push(["next", wait]);
    w.c.advance(LOCK_MS - 4000);
    return w.queue.shift() ?? null;
  };
  assert.equal(await w.boot().tick(), "parked");
  assert.equal(w.server.callsOf("next").length, 1);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(w.storage.session.data.task.job.id, 41);
});

test("a job run again after an allow click tells the plan it was resumed, and a fresh one does not", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  await w.boot().tick();
  w.browser.grant(OTHER);
  const tasks = w.boot();
  assert.equal(await tasks.tick(), "resumed");
  await tasks.onPlan(sender(w.storage.session.data.task.tabId), { url: "https://careers.globex.example/apply" });
  assert.equal(w.server.callsOf("plan").at(-1)[0].resumed, true);

  const fresh = world({ jobs: [job(41)] });
  const t2 = fresh.boot();
  await t2.tick();
  await t2.onPlan(sender(fresh.storage.session.data.task.tabId), { url: "https://jobs.example.com/apply" });
  assert.equal("resumed" in fresh.server.callsOf("plan").at(-1)[0], false);
});

test("pairing again forgets the set-aside jobs of the earlier pairing", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  const tasks = w.boot();
  await tasks.tick();
  assert.equal(w.storage.local.data.parked.length, 1);
  await tasks.pair("123456");
  assert.equal(w.storage.local.data.parked, undefined);
});

test("unpairing forgets the set-aside jobs", async () => {
  const w = world({ jobs: [job(51, "careers.globex.example")], granted: [] });
  const tasks = w.boot();
  await tasks.tick();
  assert.equal(w.storage.local.data.parked.length, 1);
  await tasks.unpair();
  assert.equal(w.storage.local.data.parked, undefined);
});
