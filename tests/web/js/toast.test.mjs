import test from "node:test";
import assert from "node:assert/strict";
import { toastDuration, normalizeAlert, normalizeUndo, safeLink, trimOldest, showFlashToast, showToast, UNDO_MS } from "../../../src/jobwatch/web/static/js/modules/toast.js";

test("toastDuration: loud lingers, soft is short", () => {
  assert.ok(toastDuration("loud") > toastDuration("soft"));
  assert.ok(toastDuration("warn") > toastDuration("ok"));
});

test("safeLink only lets local absolute paths through", () => {
  assert.equal(safeLink("/job/4"), "/job/4");
  assert.equal(safeLink("//evil.example"), "");
  assert.equal(safeLink("/\\evil"), "");
  assert.equal(safeLink("https://example.com"), "");
  assert.equal(safeLink("javascript:alert(1)"), "");
  assert.equal(safeLink(null), "");
});

test("normalizeAlert coerces junk safely", () => {
  assert.deepEqual(normalizeAlert({ id: "7", ts: 5, title: "T", message: "M", loud: 1, link: "/x" }),
                   { id: 7, ts: 5, title: "T", message: "M", loud: true, link: "/x" });
  assert.deepEqual(normalizeAlert(null), { id: 0, ts: 0, title: "", message: "", loud: false, link: "" });
  assert.equal(normalizeAlert({ link: "//x" }).link, "");
});

test("trimOldest", () => {
  assert.equal(trimOldest(3), 0);
  assert.equal(trimOldest(5), 0);
  assert.equal(trimOldest(8), 3);
  assert.equal(trimOldest(8, 2), 6);
});

test("showFlashToast ignores empty text", () => {
  assert.equal(showFlashToast("", "ok", {}), null);
});

test("an undo toast stays longer than a plain one", () => {
  assert.ok(toastDuration("ok", true) >= UNDO_MS);
  assert.ok(toastDuration("ok", true) > toastDuration("soft"));
  assert.equal(toastDuration("warn", true), toastDuration("warn"));
});

test("normalizeUndo accepts local actions and string fields only", () => {
  assert.deepEqual(normalizeUndo({ action: "/job/7/not-interested/undo", fields: [["next", "/jobs"], ["x", 1], [3, "y"], "z", ["", "v"]] }),
                   { action: "/job/7/not-interested/undo", fields: [["next", "/jobs"]], label: "Undo" });
  assert.equal(normalizeUndo({ action: "https://evil.example/x", fields: [] }), null);
  assert.equal(normalizeUndo({ action: "//evil.example/x" }), null);
  assert.equal(normalizeUndo(null), null);
  assert.deepEqual(normalizeUndo({ action: "/a", label: "Take back" }).label, "Take back");
});

class FakeEl {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.listeners = {}; this.className = ""; this.hidden = false; this.removed = false; }
  get firstElementChild() { return this.children[0] ?? null; }
  append(...kids) { for (const k of kids) this.children.push(k); }
  setAttribute(n, v) { this.attrs[n] = v; }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  remove() { this.removed = true; }
  find(tag) { return this.children.find((c) => c.tag === tag) ?? null; }
  fire(type, event = {}) { for (const fn of this.listeners[type] ?? []) fn({ target: { closest: () => null }, ...event }); }
}

const fakeDoc = () => {
  const box = new FakeEl("div");
  return { box, getElementById: (id) => (id === "toasts" ? box : null), createElement: (tag) => new FakeEl(tag) };
};

test("showToast with an undo builds a post form with its hidden fields and hides the toast on submit", () => {
  const doc = fakeDoc();
  const toast = showToast({ message: "Not interested: Backend Engineer.", kind: "ok", undo: { action: "/job/7/not-interested/undo", fields: [["csrf", "tok"], ["next", "/jobs"]] } }, doc);
  const form = toast.find("form");
  assert.equal(form.action, "/job/7/not-interested/undo");
  assert.equal(form.method, "post");
  assert.equal("data-enhance" in form.attrs, true);
  assert.deepEqual(form.children.filter((c) => c.tag === "input").map((c) => [c.name, c.value]), [["csrf", "tok"], ["next", "/jobs"]]);
  const button = form.find("button");
  assert.equal(button.type, "submit");
  assert.equal(button.textContent, "Undo");
  assert.equal(toast.hidden, false);
  form.fire("submit");
  assert.equal(toast.hidden, true);
});

test("showToast drops an undo that does not point at a local path", () => {
  const doc = fakeDoc();
  const toast = showToast({ message: "Done.", kind: "ok", undo: { action: "https://evil.example/undo", fields: [] } }, doc);
  assert.equal(toast.find("form"), null);
});

test("showFlashToast passes the undo through", () => {
  const doc = fakeDoc();
  const toast = showFlashToast("Done.", "ok", doc, { action: "/job/1/not-interested/undo", fields: [] });
  assert.notEqual(toast.find("form"), null);
});

test("clicking an alert toast opens its link; the close button only dismisses", () => {
  const doc = fakeDoc();
  let opened = 0;
  const toast = showToast({ title: "Strong match (91): Acme Corp", message: "m", kind: "loud", link: "/job/4" }, doc);
  toast.find("a").click = () => { opened += 1; };
  toast.fire("click");
  assert.deepEqual([opened, toast.removed], [1, true]);
  const other = showToast({ message: "m", kind: "loud", link: "/job/5" }, doc);
  other.find("a").click = () => { opened += 1; };
  other.fire("click", { target: { closest: (sel) => (sel.includes(".toast__close") ? {} : null) } });
  assert.deepEqual([opened, other.removed], [1, true]);
  const plain = showToast({ message: "Saved.", kind: "ok" }, doc);
  plain.fire("click");
  assert.equal(plain.removed, true);
});
