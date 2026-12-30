import test from "node:test";
import assert from "node:assert/strict";
import { createServer, pingQuery } from "../../extension/src/background/server.js";
import { beatInfo, createTasks } from "../../extension/src/background/tasks.js";
import { clock, fakeBrowser, fakeFetch, fakeServer, fakeStorage } from "./_fakes.mjs";

const ORIGIN = "https://jobs.example.com/*";
const JOB = { id: 41, url: "https://jobs.example.com/acme/41/apply" };
const JOBWATCH = { id: 7, index: 0, windowId: 1 };

function world({ granted = [ORIGIN] } = {}) {
  const storage = fakeStorage();
  const server = fakeServer();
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
  assert.equal(pingQuery({ phase: "paused" }), "", "there is no pause any more");
  for (const host of ["", "localhost", "10.0.0.1", "a.example:8443", "*.example.com", "jobs.example.com/x", "a b.com"]) {
    assert.equal(pingQuery({ phase: "running", host, job: 0 }), "?phase=running", `host ${host} is dropped`);
  }
  for (const job of [0, -1, 1.5, "7", NaN]) assert.equal(pingQuery({ phase: "running", job }), "?phase=running");
});

test("server.ping sends the phase on the existing ping and nothing new", async () => {
  const storage = fakeStorage({ local: { token: "tok" } });
  const fetch = fakeFetch({ "GET /api/ext/ping": { ok: true, version: "1", paired: true } });
  const server = createServer({ fetch, storage, now: clock().now });
  await server.ping({ phase: "permission", host: "jobs.example.com", job: 41 });
  await server.ping();
  assert.deepEqual(fetch.calls.map((c) => c.path + c.search), ["/api/ext/ping?phase=permission&host=jobs.example.com&job=41", "/api/ext/ping"]);
  assert.ok(fetch.calls.every((c) => c.url.startsWith("http://127.0.0.1:8765/")));
});

test("beatInfo: idle, a tab waiting for site access first, then a tab being filled", () => {
  assert.deepEqual(beatInfo([]), { phase: "idle" });
  assert.deepEqual(beatInfo(null), { phase: "idle" });
  const handed = { job: { id: 40, url: JOB.url }, phase: "handed" };
  const running = { job: JOB, phase: "running", blocked: [] };
  const asking = { job: { id: 42, url: "https://forms.example.org/42" }, phase: "permission", origins: ["https://forms.example.org/*"] };
  assert.deepEqual(beatInfo([handed]), { phase: "idle" }, "a filled tab waiting for your Submit is not work for the extension");
  assert.deepEqual(beatInfo([handed, running]), { phase: "running", host: "jobs.example.com", job: 41 });
  assert.deepEqual(beatInfo([handed, running, asking]), { phase: "permission", host: "forms.example.org", job: 42 });
  assert.deepEqual(beatInfo([{ ...running, blocked: ["https://forms.example.org/*"] }]), { phase: "permission", host: "forms.example.org", job: 41 });
});

test("beatInfo: a frame of another site beside a form that is being filled is not a wait for site access", () => {
  const task = { job: JOB, phase: "running", blocked: ["https://captcha.example.org/*"], frames: [0], emptyFrames: [] };
  assert.deepEqual(beatInfo([task]), { phase: "running", host: "jobs.example.com", job: 41 });
  assert.deepEqual(beatInfo([{ ...task, emptyFrames: [0] }]), { phase: "permission", host: "captcha.example.org", job: 41 });
});

test("the 30 s beat pings with the phase: idle, permission and running", async () => {
  const idle = world();
  await idle.boot().tick();
  assert.deepEqual(pings(idle), [{ phase: "idle" }]);

  const waiting = world({ granted: [] });
  await waiting.boot().assist(41, JOBWATCH);
  await waiting.boot().tick();
  assert.deepEqual(pings(waiting).at(-1), { phase: "permission", host: "jobs.example.com", job: 41 });

  const busy = world();
  await busy.boot().assist(41, JOBWATCH);
  await busy.boot().tick();
  await busy.boot().tick();
  assert.deepEqual(pings(busy), [{ phase: "running", host: "jobs.example.com", job: 41 }, { phase: "running", host: "jobs.example.com", job: 41 }]);
});
