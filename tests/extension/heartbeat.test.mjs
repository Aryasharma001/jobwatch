import test from "node:test";
import assert from "node:assert/strict";
import { createServer, pingQuery } from "../../extension/src/background/server.js";
import { beatInfo, createTasks } from "../../extension/src/background/tasks.js";
import { clock, fakeBrowser, fakeFetch, fakeServer, fakeStorage } from "./_fakes.mjs";

const ORIGIN = "https://jobs.example.com/*";
const JOB = { id: 41, url: "https://jobs.example.com/acme/41/apply", title: "Backend Engineer", company: "Acme Corp", source: "lever", reason: "" };

function world({ job = JOB, granted = [ORIGIN] } = {}) {
  const storage = fakeStorage();
  const queue = job ? [job] : [];
  const server = fakeServer({ next: () => queue.shift() ?? null });
  const browser = fakeBrowser({ granted, frames: [{ frameId: 0, origin: ORIGIN }] });
  const c = clock();
  return { storage, server, browser, c, boot: () => createTasks({ storage, server, browser, now: c.now }) };
}

const pings = (w) => w.server.callsOf("ping").map(([info]) => info);

test("pingQuery carries only an allowed phase, a plain DNS host and a job number", () => {
  assert.equal(pingQuery(), "");
  assert.equal(pingQuery({}), "");
  assert.equal(pingQuery({ phase: "idle" }), "?phase=idle");
  assert.equal(pingQuery({ phase: "permission", host: "Jobs.Example.com", job: 7 }), "?phase=permission&host=jobs.example.com&job=7");
  assert.equal(pingQuery({ phase: "bogus", host: "jobs.example.com", job: 7 }), "", "an unknown phase sends nothing");
  for (const host of ["", "localhost", "10.0.0.1", "a.example:8443", "*.example.com", "jobs.example.com/x", "a b.com"]) {
    assert.equal(pingQuery({ phase: "running", host, job: 0 }), "?phase=running", `host ${host} is dropped`);
  }
  for (const job of [0, -1, 1.5, "7", NaN]) assert.equal(pingQuery({ phase: "running", job }), "?phase=running");
});

test("server.ping sends the phase on the existing ping and nothing new", async () => {
  const storage = fakeStorage({ local: { token: "tok" } });
  const fetch = fakeFetch({ "GET /api/ext/ping": { ok: true, version: "1", paired: true, mode: "review" } });
  const server = createServer({ fetch, storage, now: clock().now });
  await server.ping({ phase: "permission", host: "jobs.example.com", job: 41 });
  await server.ping();
  assert.deepEqual(fetch.calls.map((c) => c.path + c.search), ["/api/ext/ping?phase=permission&host=jobs.example.com&job=41", "/api/ext/ping"]);
  assert.ok(fetch.calls.every((c) => c.url.startsWith("http://127.0.0.1:8765/")));
});

test("beatInfo: idle, paused, waiting for site access, and running", () => {
  assert.deepEqual(beatInfo(null, false), { phase: "idle" });
  assert.deepEqual(beatInfo(null, true), { phase: "paused" });
  const job = { id: 41, url: JOB.url };
  assert.deepEqual(beatInfo({ job, phase: "permission", origins: [ORIGIN] }, false), { phase: "permission", host: "jobs.example.com", job: 41 });
  assert.deepEqual(beatInfo({ job, phase: "running", blocked: [] }, false), { phase: "running", host: "jobs.example.com", job: 41 });
  assert.deepEqual(beatInfo({ job, phase: "running", blocked: ["https://forms.example.org/*"] }, false), { phase: "permission", host: "forms.example.org", job: 41 });
});

test("beatInfo: a frame of another site beside a form that is being filled is not a wait for site access", () => {
  const job = { id: 41, url: JOB.url };
  const task = { job, phase: "running", blocked: ["https://captcha.example.org/*"], frames: [0], emptyFrames: [] };
  assert.deepEqual(beatInfo(task, false), { phase: "running", host: "jobs.example.com", job: 41 });
  assert.deepEqual(beatInfo({ ...task, emptyFrames: [0] }, false), { phase: "permission", host: "captcha.example.org", job: 41 });
});

test("the 30 s tick pings with the phase: idle, paused, permission and running, even in the middle of a task", async () => {
  const idle = world({ job: null });
  await idle.boot().tick();
  assert.deepEqual(pings(idle), [{ phase: "idle" }]);

  const paused = world({ job: null });
  const t = paused.boot();
  await t.setPaused(true);
  await t.tick();
  assert.deepEqual(pings(paused), [{ phase: "paused" }]);

  const waiting = world({ job: null, granted: [] });
  waiting.storage.session.data.task = { job: JOB, phase: "permission", origins: [ORIGIN], createdAt: waiting.c.now(), updatedAt: waiting.c.now() };
  await waiting.boot().tick();
  assert.deepEqual(pings(waiting).at(-1), { phase: "permission", host: "jobs.example.com", job: 41 });

  const busy = world();
  await busy.boot().tick();
  assert.equal(busy.storage.session.data.task.phase, "running");
  await busy.boot().tick();
  await busy.boot().tick();
  assert.deepEqual(pings(busy).slice(1), [{ phase: "running", host: "jobs.example.com", job: 41 }, { phase: "running", host: "jobs.example.com", job: 41 }]);
  assert.equal(busy.server.callsOf("next").length, 1, "a running task does not poll for another job");
});
