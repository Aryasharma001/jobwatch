import test from "node:test";
import assert from "node:assert/strict";
import { toastDuration, normalizeAlert, safeLink, trimOldest, showFlashToast } from "../../../src/jobwatch/web/static/js/modules/toast.js";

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
