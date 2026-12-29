import test from "node:test";
import assert from "node:assert/strict";
import {
  MAX_MS, createProgress, isPageForm, isPageHref, isPageLink,
} from "../../../src/jobwatch/web/static/js/modules/progress.js";
import { FakeTimers } from "./support.mjs";

const BASE = "http://127.0.0.1:8765/jobs?tier=all";

function stubNode(attrs = {}) {
  const classes = new Set();
  const a = { ...attrs };
  return {
    className: "",
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c) },
    getAttribute: (k) => (k in a ? a[k] : null),
    hasAttribute: (k) => k in a,
    setAttribute: (k, v) => { a[k] = String(v); },
    removeAttribute: (k) => { delete a[k]; },
  };
}

function stubDoc() {
  const main = stubNode();
  const body = { children: [], append(n) { this.children.push(n); } };
  return {
    main, body,
    createElement: () => stubNode(),
    querySelector(sel) {
      if (sel === '[data-region="main"]') return main;
      if (sel === ".page-progress") return body.children.find((n) => n.className === "page-progress") ?? null;
      return null;
    },
  };
}

const click = (extra = {}) => ({ button: 0, ...extra });

test("isPageHref: internal pages only", () => {
  for (const ok of ["/", "/needs-you", "/jobs?tier=strong&page=2", "http://127.0.0.1:8765/settings#sessions", "?page=3",
    "/jobs?tier=all#x"]) {
    assert.equal(isPageHref(ok, BASE), ok !== "/jobs?tier=all#x", ok);
  }
  for (const bad of ["#top", "https://jobs.example.com/x", "http://127.0.0.1:9999/", "//evil.example/", "javascript:void(0)",
                     "mailto:test@example.com", "/applications.csv", "/static/app.css", "/api/status", "/favicon.ico"]) {
    assert.equal(isPageHref(bad, BASE), false, bad);
  }
  assert.equal(isPageHref("/x", "not a url"), false);
});

test("isPageLink: plain left clicks on page links in this tab", () => {
  assert.equal(isPageLink(stubNode({ href: "/needs-you" }), click(), BASE), true);
  assert.equal(isPageLink(stubNode({ href: "/needs-you", target: "_self" }), click(), BASE), true);
  assert.equal(isPageLink(stubNode({ href: "/needs-you", target: "_blank" }), click(), BASE), false);
  assert.equal(isPageLink(stubNode({ href: "/needs-you", download: "" }), click(), BASE), false);
  for (const m of ["metaKey", "ctrlKey", "shiftKey", "altKey", "defaultPrevented"]) {
    assert.equal(isPageLink(stubNode({ href: "/needs-you" }), click({ [m]: true }), BASE), false, m);
  }
  assert.equal(isPageLink(stubNode({ href: "/needs-you" }), click({ button: 1 }), BASE), false);
  assert.equal(isPageLink(null, click(), BASE), false);
});

test("isPageForm: GET submits the browser carries out", () => {
  const form = (attrs) => stubNode(attrs);
  assert.equal(isPageForm(form({ method: "get", action: "/jobs" }), null, {}, BASE), true);
  assert.equal(isPageForm(form({ action: "/search#boards" }), null, {}, BASE), true, "no method is GET");
  assert.equal(isPageForm(form({ method: "GET" }), null, {}, BASE), true, "no action is this page");
  assert.equal(isPageForm(form({ method: "post", action: "/jobs" }), null, {}, BASE), false);
  assert.equal(isPageForm(form({ method: "dialog" }), null, {}, BASE), false);
  assert.equal(isPageForm(form({ method: "get", action: "/jobs" }), null, { defaultPrevented: true }, BASE), false,
    "handled in place");
  assert.equal(isPageForm(form({ method: "get", action: "/jobs", target: "_blank" }), null, {}, BASE), false);
  assert.equal(isPageForm(form({ method: "post" }), stubNode({ formmethod: "get", formaction: "/jobs" }), {}, BASE), true);
  assert.equal(isPageForm(form({ method: "get" }), stubNode({ formaction: "https://jobs.example.com/" }), {}, BASE), false);
  assert.equal(isPageForm(null, null, {}, BASE), false);
});

test("createProgress: start shows the bar and marks main busy, done clears both", () => {
  const doc = stubDoc();
  const timers = new FakeTimers();
  const p = createProgress({ doc, timers });
  assert.equal(doc.querySelector(".page-progress"), null, "nothing is created before the first start");
  p.start();
  const bar = doc.querySelector(".page-progress");
  assert.ok(bar.classList.contains("is-on"));
  assert.equal(bar.getAttribute("aria-hidden"), "true");
  assert.equal(doc.main.getAttribute("aria-busy"), "true");
  assert.equal(p.active(), true);
  p.start();
  assert.equal(doc.body.children.length, 1, "one bar however often it starts");
  assert.equal(timers.pending(), 1, "one safety timer");
  p.done();
  assert.equal(bar.classList.contains("is-on"), false);
  assert.equal(doc.main.getAttribute("aria-busy"), null);
  assert.equal(p.active(), false);
  assert.equal(timers.pending(), 0);
  p.done();
});

test("createProgress: never left stuck when the page does not change", async () => {
  const doc = stubDoc();
  const timers = new FakeTimers();
  const p = createProgress({ doc, timers });
  p.start();
  await timers.advance(MAX_MS - 1);
  assert.equal(doc.main.getAttribute("aria-busy"), "true");
  await timers.advance(1);
  assert.equal(doc.main.getAttribute("aria-busy"), null);
  assert.equal(doc.querySelector(".page-progress").classList.contains("is-on"), false);
  assert.ok(MAX_MS >= 10000 && MAX_MS <= 60000);
});
