import test from "node:test";
import assert from "node:assert/strict";
import { sameOrigin, isPlainLeftClick, flashKind, extractRegions, buildGetUrl, describeFocus } from "../../../src/jobwatch/web/static/js/modules/enhance.js";

// Minimal DOMParser-result stub: querySelector over a flat map of selector -> node.
const node = (props = {}) => ({ textContent: "", classList: { contains: () => false }, querySelector: () => null, ...props });
const stubDoc = (map) => ({ querySelector: (sel) => map[sel] ?? null });

test("sameOrigin", () => {
  const base = "http://127.0.0.1:8765/jobs";
  assert.equal(sameOrigin("/job/1", base), true);
  assert.equal(sameOrigin("http://127.0.0.1:8765/x", base), true);
  assert.equal(sameOrigin("http://127.0.0.1:9999/x", base), false);
  assert.equal(sameOrigin("https://evil.example/x", base), false);
  assert.equal(sameOrigin("//evil.example/x", base), false);
  assert.equal(sameOrigin("/x", "not a url"), false);
});

test("isPlainLeftClick rejects modifiers, other buttons and handled events", () => {
  assert.equal(isPlainLeftClick({ button: 0 }), true);
  assert.equal(isPlainLeftClick({ button: 1 }), false);
  for (const m of ["metaKey", "ctrlKey", "shiftKey", "altKey", "defaultPrevented"]) assert.equal(isPlainLeftClick({ button: 0, [m]: true }), false);
});

test("flashKind reads the class, defaults to info, prefers warn", () => {
  const has = (...names) => ({ classList: { contains: (c) => names.includes(c) } });
  assert.equal(flashKind(has("flash", "ok")), "ok");
  assert.equal(flashKind(has("flash", "warn")), "warn");
  assert.equal(flashKind(has("flash", "info")), "info");
  assert.equal(flashKind(has("flash", "bad")), "info");
  assert.equal(flashKind(null), "info");
});

test("extractRegions: main, flash text and kind, title", () => {
  const flash = node({ textContent: "  Saved.\n", classList: { contains: (c) => c === "ok" } });
  const main = node({ querySelector: (sel) => (sel === ".flash" ? flash : null) });
  const parts = extractRegions(stubDoc({ '[data-region="main"]': main, title: node({ textContent: " Jobs - jobwatch " }) }));
  assert.equal(parts.main, main);
  assert.equal(parts.flashNode, flash);
  assert.deepEqual(parts.flash, { text: "Saved.", kind: "ok" });
  assert.equal(parts.title, "Jobs - jobwatch");
});

test("extractRegions: no main, no flash, empty flash text", () => {
  assert.equal(extractRegions(stubDoc({})).main, null);
  assert.equal(extractRegions(stubDoc({})).flash, null);
  assert.equal(extractRegions(null).main, null);
  const main = node({ querySelector: () => node({ textContent: "   " }) });
  assert.equal(extractRegions(stubDoc({ '[data-region="main"]': main })).flash, null);
  const noFlash = extractRegions(stubDoc({ '[data-region="main"]': node() }));
  assert.notEqual(noFlash.main, null);
  assert.equal(noFlash.flash, null);
});

test("extractRegions only ever asks for known regions", () => {
  const asked = [];
  const doc = { querySelector: (sel) => { asked.push(sel); return null; } };
  extractRegions(doc);
  assert.deepEqual(asked.sort(), ['[data-region="main"]', "title"].sort());
});

test("buildGetUrl replaces the action's query and encodes values", () => {
  assert.equal(buildGetUrl("/jobs", [["tier", "all"], ["q", "a b&c"]]), "/jobs?tier=all&q=a+b%26c");
  assert.equal(buildGetUrl("http://localhost/jobs?old=1", [["x", "1"]], "http://localhost/"), "/jobs?x=1");
  assert.equal(buildGetUrl("/jobs", []), "/jobs");
});

test("describeFocus keeps what identifies a control", () => {
  const form = { getAttribute: (n) => (n === "action" ? "/settings" : null) };
  assert.deepEqual(describeFocus({ id: "q", getAttribute: () => "", form }), { id: "q", name: "", action: "/settings" });
  assert.deepEqual(describeFocus({ id: "", getAttribute: (n) => (n === "name" ? "domain" : ""), form }), { id: "", name: "domain", action: "/settings" });
  assert.equal(describeFocus(null), null);
});
