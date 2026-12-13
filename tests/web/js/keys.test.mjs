import test from "node:test";
import assert from "node:assert/strict";
import { stepIndex, isTypingTarget, keyAction } from "../../../src/jobwatch/web/static/js/modules/keys.js";

test("stepIndex clamps without wrap", () => {
  assert.equal(stepIndex(0, 1, 5), 1);
  assert.equal(stepIndex(4, 1, 5), 4);
  assert.equal(stepIndex(0, -1, 5), 0);
  assert.equal(stepIndex(2, -1, 5), 1);
});

test("stepIndex wraps when asked", () => {
  assert.equal(stepIndex(4, 1, 5, true), 0);
  assert.equal(stepIndex(0, -1, 5, true), 4);
  assert.equal(stepIndex(1, 3, 5, true), 4);
});

test("stepIndex: nothing selected lands on the first item; empty list is -1", () => {
  assert.equal(stepIndex(-1, 1, 5), 0);
  assert.equal(stepIndex(-1, -1, 5), 0);
  assert.equal(stepIndex(9, 1, 5), 0, "stale index recovers");
  assert.equal(stepIndex(0, 1, 0), -1);
  assert.equal(stepIndex(-1, 1, 1), 0);
});

test("isTypingTarget", () => {
  assert.equal(isTypingTarget({ tagName: "INPUT", type: "text" }), true);
  assert.equal(isTypingTarget({ tagName: "INPUT" }), true);
  assert.equal(isTypingTarget({ tagName: "INPUT", type: "search" }), true);
  assert.equal(isTypingTarget({ tagName: "INPUT", type: "checkbox" }), false);
  assert.equal(isTypingTarget({ tagName: "INPUT", type: "submit" }), false);
  assert.equal(isTypingTarget({ tagName: "textarea" }), true);
  assert.equal(isTypingTarget({ tagName: "SELECT" }), true);
  assert.equal(isTypingTarget({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(isTypingTarget({ tagName: "A" }), false);
  assert.equal(isTypingTarget(null), false);
});

test("keyAction: plain keys", () => {
  const a = (key, extra = {}, state) => keyAction({ key, ...extra }, state);
  assert.equal(a("j"), "next");
  assert.equal(a("ArrowDown"), "next");
  assert.equal(a("k"), "prev");
  assert.equal(a("ArrowUp"), "prev");
  assert.equal(a("Enter"), "open");
  assert.equal(a("s"), "save");
  assert.equal(a("d"), "dismiss");
  assert.equal(a("/"), "search");
  assert.equal(a("?", { shiftKey: true }), "help");
  assert.equal(a("J"), "next", "caps lock");
  assert.equal(a("x"), null);
  assert.equal(a("Escape"), null);
});

test("keyAction: palette shortcut works everywhere, other keys do not", () => {
  const a = (key, extra, state) => keyAction({ key, ...extra }, state);
  assert.equal(a("k", { metaKey: true }), "palette");
  assert.equal(a("K", { ctrlKey: true }), "palette");
  assert.equal(a("k", { ctrlKey: true }, { typing: true }), "palette");
  assert.equal(a("k", { ctrlKey: true }, { modalOpen: true }), "palette");
  assert.equal(a("k", { ctrlKey: true, altKey: true }), null);
});

test("keyAction: ignored while typing, in modals, or with modifiers", () => {
  const a = (key, extra, state) => keyAction({ key, ...extra }, state);
  assert.equal(a("j", {}, { typing: true }), null);
  assert.equal(a("/", {}, { typing: true }), null);
  assert.equal(a("j", {}, { modalOpen: true }), null);
  assert.equal(a("j", { ctrlKey: true }), null);
  assert.equal(a("s", { metaKey: true }), null, "Cmd+S stays the browser's");
  assert.equal(a("d", { altKey: true }), null);
});
