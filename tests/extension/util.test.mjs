import test from "node:test";
import assert from "node:assert/strict";
import { DISCLOSURE, describe, hostLabel, pendingOrigins } from "../../extension/src/ui/view.js";
import { FakeTimers } from "../web/js/support.mjs";
import { ns } from "./_ns.mjs";

const { CHUNK_CHARS, base64ToBytes, bytesToBase64, chunkCount, chunkString, joinChunks } = ns.b64;
const { createWaiter } = ns.wait;

function bytes(n, seed = 7) {
  const out = new Uint8Array(n);
  let x = seed;
  for (let i = 0; i < n; i++) {
    x = (x * 1103515245 + 12345) >>> 0;
    out[i] = x >>> 24;
  }
  return out;
}

test("base64 chunks round-trip byte for byte at several sizes", () => {
  for (const n of [0, 1, 2, 3, 1000, 400_000, 1_300_000]) {
    const src = bytes(n, n + 1);
    const b64 = bytesToBase64(src);
    assert.equal(b64, Buffer.from(src).toString("base64"));
    const chunks = chunkString(b64);
    assert.equal(chunks.length, chunkCount(b64.length));
    assert.ok(chunks.every((c) => c.length <= CHUNK_CHARS));
    assert.deepEqual(base64ToBytes(joinChunks(chunks)), src);
  }
  assert.equal(CHUNK_CHARS, 512 * 1024);
  assert.throws(() => chunkString("abcd", 3), RangeError, "chunks must stay on 4-character boundaries");
  assert.deepEqual(chunkString("abcdefgh", 4), ["abcd", "efgh"]);
});

function fakeObserve() {
  const cbs = new Set();
  const observe = (cb) => {
    cbs.add(cb);
    return () => cbs.delete(cb);
  };
  observe.mutate = () => [...cbs].forEach((cb) => cb());
  observe.count = () => cbs.size;
  return observe;
}

test("waitFor resolves on the first mutation that satisfies the check and cleans up", async () => {
  const timers = new FakeTimers();
  const observe = fakeObserve();
  const { waitFor } = createWaiter({ observe, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
  let ready = false;
  const p = waitFor(() => ready && "yes", 5000);
  observe.mutate();
  ready = true;
  observe.mutate();
  assert.equal(await p, "yes");
  assert.equal(observe.count(), 0);
  assert.equal(timers.pending(), 0);
  assert.equal(await waitFor(() => 42, 10), 42, "already true resolves immediately");
});

test("waitFor gives up after the bounded timeout with null", async () => {
  const timers = new FakeTimers();
  const observe = fakeObserve();
  const { waitFor } = createWaiter({ observe, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
  const p = waitFor(() => false, 2500);
  await timers.advance(2499);
  observe.mutate();
  await timers.advance(1);
  assert.equal(await p, null);
  assert.equal(observe.count(), 0);
});

test("settle waits for a quiet period but never longer than the cap", async () => {
  const timers = new FakeTimers();
  const observe = fakeObserve();
  const { settle } = createWaiter({ observe, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
  let result = null;
  settle(400, 6000).then((r) => { result = r; });
  await timers.advance(300);
  observe.mutate();
  await timers.advance(300);
  assert.equal(result, null, "a mutation restarts the quiet timer");
  await timers.advance(100);
  assert.equal(result, "quiet");
  let capped = null;
  settle(400, 1000).then((r) => { capped = r; });
  for (let i = 0; i < 10; i++) {
    await timers.advance(200);
    observe.mutate();
  }
  assert.equal(capped, "timeout");
  assert.equal(observe.count(), 0);
});

test("status view: unpaired, waiting, paused, permission, working, last result", () => {
  assert.equal(describe(null).headline, "Starting…");
  assert.equal(describe({ paired: false }).headline, "Not paired");
  assert.equal(describe({ paired: true, online: true }).headline, "Waiting for the next job");
  assert.equal(describe({ paired: true, online: false }).headline, "Jobwatch is not running");
  assert.equal(describe({ paired: true, online: true, paused: true }).headline, "Paused");
  const job = { title: "Backend Engineer", company: "Acme Corp", url: "https://jobs.example.com/1" };
  const perm = describe({ paired: true, online: true, task: { phase: "permission", job, origins: ["https://jobs.example.com/*"] } });
  assert.equal(perm.headline, "Needs site access");
  assert.match(perm.lines[0], /jobs\.example\.com.*Backend Engineer at Acme Corp/);
  const last = describe({ paired: true, online: true, last: { stage: "submitted", confirmation: false, job, note: "Submitted, but the page showed no confirmation." } });
  assert.match(last.lines[0], /Submitted \(no confirmation seen\)/);
  assert.equal(hostLabel("https://a.example/*"), "a.example");
  assert.deepEqual(pendingOrigins({ task: { phase: "running", blocked: ["https://b.example/*"] } }), ["https://b.example/*"]);
  assert.deepEqual(pendingOrigins({}), []);
  const wild = ["https://*/*", "https://*.example.com/*", "https://exa*mple.com/*", "https://1.2.3.4/*", "https://a.example:8443/*", "https://localhost/*", "<all_urls>", "https://a.example/x"];
  assert.deepEqual(pendingOrigins({ task: { phase: "permission", origins: [...wild, "https://jobs.example.com/*"] } }), ["https://jobs.example.com/*"], "the popup never offers a wildcard or non-site pattern");
  assert.deepEqual(pendingOrigins({ task: { phase: "running", blocked: wild } }), []);
  assert.match(DISCLOSURE, /title, link and snippet/);
  assert.match(DISCLOSURE, /127\.0\.0\.1/);
});
