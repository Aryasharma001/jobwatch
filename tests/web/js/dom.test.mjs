import test from "node:test";
import assert from "node:assert/strict";
import { debounce, isSafeLocalPath, api } from "../../../src/jobwatch/web/static/js/modules/dom.js";
import { FakeTimers } from "./support.mjs";

test("debounce fires once after the quiet period and can be cancelled", async () => {
  const t = new FakeTimers();
  const calls = [];
  const d = debounce((v) => calls.push(v), 400, t);
  d(1); await t.advance(300); d(2); await t.advance(399);
  assert.deepEqual(calls, []);
  await t.advance(1);
  assert.deepEqual(calls, [2]);
  d(3); d.cancel(); await t.advance(1000);
  assert.deepEqual(calls, [2]);
});

test("isSafeLocalPath", () => {
  assert.equal(isSafeLocalPath("/jobs?x=1"), true);
  for (const bad of ["//x.example", "/\\x", "http://x", "jobs", "", null, undefined, 4]) assert.equal(isSafeLocalPath(bad), false);
});

test("api: json mode parses, !ok throws, header carries csrf slot", async () => {
  const seen = [];
  const ok = async (url, opts) => { seen.push([url, opts]); return { ok: true, json: async () => ({ a: 1 }) }; };
  assert.deepEqual(await api("/x", { json: true, fetchFn: ok }), { a: 1 });
  assert.equal(seen[0][1].headers["X-CSRF-Token"], "");
  assert.equal(seen[0][1].cache, "no-store");
  const bad = async () => ({ ok: false, status: 500, json: async () => ({}) });
  await assert.rejects(api("/x", { json: true, fetchFn: bad }), /HTTP 500/);
});

test("api: times out and honours an external abort", async () => {
  const hang = (url, { signal }) => new Promise((_, reject) => signal.addEventListener("abort", () => reject(new Error("aborted"))));
  await assert.rejects(api("/slow", { timeoutMs: 10, fetchFn: hang }), /aborted/);
  const external = new AbortController();
  const p = api("/slow", { timeoutMs: 5000, fetchFn: hang, signal: external.signal });
  external.abort();
  await assert.rejects(p, /aborted/);
});
