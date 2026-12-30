import test from "node:test";
import assert from "node:assert/strict";
import { SERVER, createServer, normalizePlan, retryAfterMs } from "../../extension/src/background/server.js";
import { clock, fakeFetch, fakeStorage, jsonResponse } from "./_fakes.mjs";

const TOKEN = "tok-secret-abcdef123456";

function make(routes, { token = TOKEN } = {}) {
  const storage = fakeStorage({ local: token ? { token } : {} });
  const fetch = fakeFetch(routes);
  const c = clock();
  return { storage, fetch, c, server: createServer({ fetch, storage, now: c.now }) };
}

function captureConsole(fn) {
  const lines = [];
  const orig = {};
  for (const k of ["log", "info", "warn", "error", "debug"]) {
    orig[k] = console[k];
    console[k] = (...a) => lines.push(a.map(String).join(" "));
  }
  return Promise.resolve(fn()).finally(() => Object.assign(console, orig)).then(() => lines);
}

test("pair posts the code without auth and stores the token only in local storage", async () => {
  const { server, fetch, storage } = make({ "POST /api/ext/pair": { token: TOKEN, version: "2.1", origin_pinned: "chrome-extension://abcdefghijklmnopabcdefghijklmnop" } }, { token: null });
  assert.equal(await server.isPaired(), false);
  const info = await server.pair("  123-456 ");
  assert.deepEqual(info, { version: "2.1", origin_pinned: true });
  assert.equal(fetch.calls[0].url, `${SERVER}/api/ext/pair`);
  assert.deepEqual(fetch.calls[0].body, { code: "123-456" });
  assert.equal(fetch.calls[0].headers.Authorization, undefined);
  assert.equal(storage.local.data.token, TOKEN);
  assert.equal(storage.session.data.token, undefined);
  assert.equal(await server.isPaired(), true);
});

test("pair: a rejected code and an empty code give friendly errors", async () => {
  const { server } = make({ "POST /api/ext/pair": () => jsonResponse(403, { error: "bad" }) }, { token: null });
  await assert.rejects(server.pair("000"), { code: "bad_code", message: "That connection code did not work: make a new one in jobwatch." });
  await assert.rejects(server.pair(" "), { code: "bad_code" });
  const unauthorized = make({ "POST /api/ext/pair": () => jsonResponse(401, { error: "wrong code" }) }, { token: null });
  await assert.rejects(unauthorized.server.pair("111"), { code: "bad_code" }, "a 401 on /pair means a bad code, not an expired pairing");
});

test("every other call carries the bearer token and targets 127.0.0.1:8765", async () => {
  const { server, fetch } = make({
    "GET /api/ext/ping": { ok: true, version: "2.1", paired: true },
    "GET /api/ext/job": { id: 7, title: "Backend Engineer", company: "Acme Corp", url: "https://jobs.example.com/acme/7", apply_url: "" },
    "GET /api/ext/resume": { name: "cv.pdf", type: "application/pdf", size: 3, data_b64: "AAEC" },
    "POST /api/ext/result": { ok: true },
    "POST /api/ext/harvest": { added: 2, jobs: 2, skipped: 1 },
  });
  await server.ping();
  await server.job(7);
  await server.resume();
  await server.result({ job_id: 7, stage: "opened", note: "" });
  await server.harvest({ engine: "google", query: "q", hits: [] });
  for (const call of fetch.calls) {
    assert.ok(call.url.startsWith("http://127.0.0.1:8765/api/ext/"), call.url);
    assert.equal(call.headers.Authorization, `Bearer ${TOKEN}`);
    assert.ok(call.signal, "every request has a timeout signal");
  }
  assert.deepEqual(fetch.calls[3].body, { job_id: 7, stage: "opened", note: "" });
});

test("resume asks for the file of one job, its id encoded in the query", async () => {
  const { server, fetch } = make({ "GET /api/ext/resume": { name: "cv.pdf", type: "application/pdf", size: 3, data_b64: "AAEC" } });
  await server.resume(41);
  await server.resume("7&kind=x");
  assert.deepEqual(fetch.calls.map((c) => [c.path, c.search]), [["/api/ext/resume", "?job_id=41"], ["/api/ext/resume", "?job_id=7%26kind%3Dx"]]);
});

test("job asks for one job by number and returns it only when the reply is that job", async () => {
  let reply = { id: 9, title: "Backend Engineer", company: "Acme Corp", url: "https://jobs.example.com/acme/9", apply_url: "https://jobs.example.com/acme/9/apply", extra: 1 };
  const { server, fetch } = make({ "GET /api/ext/job": () => jsonResponse(200, reply) });
  assert.deepEqual(await server.job(9), { id: 9, title: "Backend Engineer", company: "Acme Corp", url: "https://jobs.example.com/acme/9", apply_url: "https://jobs.example.com/acme/9/apply" });
  assert.equal(fetch.calls[0].search, "?id=9");
  for (const bad of [{ id: 8, url: "https://jobs.example.com/acme/8" }, { id: "9", url: "x" }, { id: 9 }, null]) {
    reply = bad;
    await assert.rejects(server.job(9), { code: "bad_json" }, JSON.stringify(bad));
  }
  for (const id of [0, -1, 1.5, "9", NaN]) await assert.rejects(server.job(id), { code: "bad_job" });
  assert.equal(fetch.calls.length, 5, "a bad job number never reaches jobwatch");
});

test("the client has no long poll for jobs: nothing asks jobwatch for the next job", async () => {
  const { server } = make({});
  assert.equal(server.next, undefined);
});

test("401 removes the token (unpairs) and later calls fail fast without a request", async () => {
  const { server, fetch, storage } = make({ "GET /api/ext/ping": () => jsonResponse(401, { error: "unauthorized" }) });
  await assert.rejects(server.ping(), { code: "unpaired", status: 401 });
  assert.equal(storage.local.data.token, undefined);
  await assert.rejects(server.ping(), { code: "unpaired" });
  assert.equal(fetch.calls.length, 1);
});

test("429 honours Retry-After seconds and dates, then backs off without calling", async () => {
  const { server, fetch, storage, c } = make({ "GET /api/ext/ping": () => jsonResponse(429, { error: "slow" }, { "Retry-After": "12" }) });
  await assert.rejects(server.ping(), { code: "rate_limited" });
  assert.equal(storage.session.data.backoffUntil, c.now() + 12000);
  await assert.rejects(server.ping(), { code: "rate_limited" });
  assert.equal(fetch.calls.length, 1, "no request during the back-off window");
  c.advance(12001);
  await assert.rejects(server.ping(), { code: "rate_limited" });
  assert.equal(fetch.calls.length, 2);
  assert.equal(retryAfterMs("", 0), 30000);
  assert.equal(retryAfterMs("0", 0), 1000);
  assert.equal(retryAfterMs("99999", 0), 600000);
  assert.equal(retryAfterMs(new Date(60_000).toUTCString(), 0), 60000);
});

test("offline, HTTP errors and bad JSON become ServerErrors without leaking the token", async () => {
  const offline = createServer({ fetch: async () => { throw new TypeError("Failed to fetch"); }, storage: fakeStorage({ local: { token: TOKEN } }) });
  const errors = [];
  const lines = await captureConsole(async () => {
    await offline.ping().catch((e) => errors.push(e));
    const { server } = make({ "GET /api/ext/ping": () => jsonResponse(500, { detail: TOKEN }), "GET /api/ext/resume": () => new Response("not json", { status: 200 }) });
    await server.ping().catch((e) => errors.push(e));
    await server.resume().catch((e) => errors.push(e));
  });
  assert.deepEqual(errors.map((e) => e.code), ["offline", "http", "bad_json"]);
  for (const e of errors) {
    assert.ok(!e.message.includes(TOKEN));
    assert.ok(!JSON.stringify(e).includes(TOKEN));
  }
  assert.deepEqual(lines, [], "the client never logs");
});

test("plan responses are normalised defensively and never carry a permission to submit", async () => {
  assert.deepEqual(normalizePlan({}), { fills: [], missing: [], verdict: "alert", reason: "" });
  const p = normalizePlan({ fills: [{ ref: "a", action: "fill" }, { action: "fill" }, null], missing: [{ ref: "b" }, 3], verdict: "auto", submit_allowed: true });
  assert.equal(p.fills.length, 1);
  assert.equal(p.missing.length, 1);
  assert.equal(p.verdict, "alert", "an unknown verdict fills nothing");
  assert.equal("submit_allowed" in p, false);
  const { server, fetch } = make({ "POST /api/ext/plan": { fills: [], missing: [], verdict: "assist", reason: "r", submit_allowed: true } });
  const body = { job_id: 1, url: "https://x.example", captcha: false, code_gate: false, fields: [] };
  assert.deepEqual(await server.plan(body), { fills: [], missing: [], verdict: "assist", reason: "r" });
  assert.deepEqual(fetch.calls[0].body, body);
});

test("unpair forgets the token and pairing details", async () => {
  const { server, storage } = make({});
  storage.local.data.pairing = { version: "1" };
  await server.unpair();
  assert.deepEqual(storage.local.data, {});
});

test("learn posts the answers with the bearer token", async () => {
  const { server, fetch } = make({ "POST /api/ext/learn": { queued: 2, skipped: 0 } });
  assert.deepEqual(await server.learn({ job_id: 5, answers: [] }), { queued: 2, skipped: 0 });
  assert.equal(fetch.calls[0].headers.Authorization, `Bearer ${TOKEN}`);
  assert.deepEqual(fetch.calls[0].body, { job_id: 5, answers: [] });
});
