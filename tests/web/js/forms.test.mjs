import test from "node:test";
import assert from "node:assert/strict";
import { pathStatus, wizardView, journeyView, activeSection, openAround, hashId, initForms } from "../../../src/jobwatch/web/static/js/modules/forms.js";

test("pathStatus: empty, found, missing", () => {
  assert.deepEqual(pathStatus({ empty: true, exists: false }), { kind: "muted", text: "not set" });
  assert.deepEqual(pathStatus({ empty: false, exists: true }), { kind: "ok", text: "file found" });
  assert.deepEqual(pathStatus({ empty: false, exists: false }), { kind: "signal", text: "file NOT found at that path" });
  assert.equal(pathStatus(null).kind, "signal");
});

test("wizardView: first, middle and last step", () => {
  assert.deepEqual(wizardView(0, 4), { backHidden: true, nextHidden: false, finishHidden: true, label: "Step 1 of 4" });
  assert.deepEqual(wizardView(2, 4), { backHidden: false, nextHidden: false, finishHidden: true, label: "Step 3 of 4" });
  assert.deepEqual(wizardView(3, 4), { backHidden: false, nextHidden: true, finishHidden: false, label: "Step 4 of 4" });
});

test("journeyView: done, progress, running, waiting", () => {
  assert.deepEqual(journeyView({ sweep_done: true }), { done: true });
  assert.deepEqual(journeyView({ progress: [12, 300] }), { done: false, value: 12, max: 300, text: "12 of 300 companies checked" });
  assert.equal(journeyView({ progress: [0, 0], sweep_running: true }).text, "Sweep running...");
  assert.equal(journeyView({ progress: null, sweep_running: false }).text, "Waiting for the sweep to start...");
  assert.equal(journeyView({ progress: null }).max, null);
  assert.equal(journeyView(null).done, false);
});

test("activeSection picks the last section whose top reached the offset", () => {
  const s = [{ id: "a", top: -400 }, { id: "b", top: 50 }, { id: "c", top: 900 }];
  assert.equal(activeSection(s, 120), "b");
  assert.equal(activeSection([{ id: "a", top: 300 }, { id: "b", top: 900 }], 120), "a", "before the first section: first");
  assert.equal(activeSection([{ id: "a", top: -9 }, { id: "b", top: -1 }], 120), "b");
  assert.equal(activeSection([], 120), "");
});


test("openAround opens every closed details around a target, and nothing else", () => {
  const outer = { open: false, parentElement: null };
  outer.closest = (sel) => (sel === "details" ? outer : null);
  const inner = { open: true, parentElement: outer, closest: (sel) => (sel === "details" ? inner : null) };
  const target = { closest: (sel) => (sel === "details" ? inner : null) };
  assert.equal(openAround(target), 1);
  assert.equal(outer.open, true);
  assert.equal(inner.open, true);
  assert.equal(openAround(target), 0, "already open: nothing to do");
  assert.equal(openAround({ closest: () => null }), 0);
  assert.equal(openAround(null), 0);
});

test("hashId decodes a location hash and gives '' for a malformed escape instead of throwing", () => {
  assert.equal(hashId("#a%20b"), "a b");
  assert.equal(hashId("#limits"), "limits");
  assert.equal(hashId("#%E0%A4%A"), "");
  assert.equal(hashId(""), "");
  assert.equal(hashId(undefined), "");
});

test("initForms on a page whose hash is a malformed escape does not throw, so main.js goes on to start live alerts", () => {
  const saved = { document: globalThis.document, location: globalThis.location, addEventListener: globalThis.addEventListener };
  const looked = [];
  globalThis.document = {
    querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {},
    getElementById: (id) => { looked.push(id); return null; },
  };
  globalThis.location = { hash: "#%E0%A4%A" };
  globalThis.addEventListener = () => {};
  try {
    assert.doesNotThrow(() => initForms());
    assert.deepEqual(looked, [], "a malformed hash names no element");
  } finally {
    Object.assign(globalThis, saved);
  }
});
