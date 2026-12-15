import test from "node:test";
import assert from "node:assert/strict";
import { sameOrigin, isPlainLeftClick, flashKind, extractRegions, extractUndo, nextItemIndex, buildGetUrl, describeFocus } from "../../../src/jobwatch/web/static/js/modules/enhance.js";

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
  assert.deepEqual(parts.flash, { text: "Saved.", kind: "ok", undo: null });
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

const attrs = (map) => ({ getAttribute: (n) => (n in map ? map[n] : null) });

test("extractRegions keeps the message apart from the Undo button and hands over the undo form", () => {
  const form = {
    ...attrs({ action: "/job/7/not-interested/undo" }),
    querySelectorAll: () => [attrs({ name: "csrf", value: "tok" }), attrs({ name: "next", value: "/jobs?view=active" }), attrs({ name: "", value: "x" })],
  };
  const text = node({ textContent: " Not interested: Backend Engineer. " });
  const flash = node({
    textContent: "Not interested: Backend Engineer. Undo",
    classList: { contains: (c) => c === "ok" },
    querySelector: (sel) => (sel === ".flash__text" ? text : sel === ".flash__undo form" ? form : null),
  });
  const main = node({ querySelector: (sel) => (sel === ".flash" ? flash : null) });
  const parts = extractRegions(stubDoc({ '[data-region="main"]': main }));
  assert.deepEqual(parts.flash, {
    text: "Not interested: Backend Engineer.",
    kind: "ok",
    undo: { action: "/job/7/not-interested/undo", fields: [["csrf", "tok"], ["next", "/jobs?view=active"]] },
  });
});

test("extractUndo is null without a form or an action", () => {
  assert.equal(extractUndo(null), null);
  assert.equal(extractUndo(node()), null);
  assert.equal(extractUndo(node({ querySelector: () => attrs({}) })), null);
});

test("nextItemIndex: focus goes to the row now at the removed row's place, else the last one", () => {
  const rows = ["/job/1", "/job/3", "/job/4"];
  assert.equal(nextItemIndex(rows, "/job/2", 1), 1);
  assert.equal(nextItemIndex(rows, "/job/9", 7), 2);
  assert.equal(nextItemIndex(rows, "/job/9", -1), 0);
  assert.equal(nextItemIndex(rows, "/job/3", 1), -1);
  assert.equal(nextItemIndex([], "/job/2", 1), -1);
});
