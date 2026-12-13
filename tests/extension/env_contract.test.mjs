import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { CONTENT_FILES } from "../../extension/src/background/injector.js";
import { makeEnv, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { makeBrowserEnv } = ns.browser;
const { createWaiter } = ns.wait;
const TEST_ONLY = new Set(["log"]);

function calledOn(name) {
  const out = new Set();
  const re = new RegExp(`(?<!ns\\.)\\b${name}\\.([A-Za-z_$][\\w$]*)`, "g");
  for (const f of CONTENT_FILES) {
    const src = readFileSync(new URL(`../../extension/${f}`, import.meta.url), "utf8");
    for (const m of src.matchAll(re)) out.add(m[1]);
  }
  return [...out].sort();
}

const realEnvKeys = () => Object.keys(makeBrowserEnv({ document: {} })).sort();
const fakeEnvKeys = () => Object.keys(makeEnv(parseHTML("<html><body></body></html>"))).filter((k) => !TEST_ONLY.has(k)).sort();

test("the browser env provides every env method the content scripts call", () => {
  const used = calledOn("env");
  assert.ok(used.includes("waitFor") && used.includes("click"), `the scan found the calls: ${used}`);
  const real = new Set(realEnvKeys());
  assert.deepEqual(used.filter((m) => !real.has(m)), []);
});

test("the test env and the browser env expose the same methods", () => {
  assert.deepEqual(fakeEnvKeys(), realEnvKeys());
});

test("the waiter provides every wait method the content scripts call", () => {
  const keys = new Set(Object.keys(createWaiter({ observe: () => () => {} })));
  assert.deepEqual(calledOn("wait").filter((m) => !keys.has(m)), []);
});

test("the browser env waits through the waiter it is given, or its own one", async () => {
  const waiter = createWaiter({ observe: () => () => {} });
  const env = makeBrowserEnv({ document: {} }, waiter);
  assert.equal(env.waitFor, waiter.waitFor);
  assert.equal(env.settle, waiter.settle);
  assert.equal(await makeBrowserEnv({ document: {} }).waitFor(() => "ready", 10), "ready");
});
