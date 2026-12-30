import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { FakeFile, makeDom, makeEnv, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { findApply, sendsForm } = ns.gate;
const { makeBrowserEnv } = ns.browser;
const HREF = "https://careers.acme.example/jobs/123";
const page = (body) => parseHTML(`<!doctype html><html><body><main><h1>Backend Engineer</h1>${body}</main>
  </body></html>`);
const found = (doc) => findApply(doc, makeDom(doc), new URL(HREF));

test("findApply never offers a control that could send a form", () => {
  const cases = [
    ['<form action="/apply" method="post"><input type="hidden" name="job" value="123"><input type="hidden" name="who" value="p1">'
      + "<button>Apply</button></form>", "a one-click Apply form with hidden inputs"],
    ['<form><input type="hidden" name="job" value="1"><button type="button">Apply</button></form>', "type=button in a form"],
    ['<form><a href="/jobs/123/apply">Apply now</a></form>', "a link inside a form"],
    ['<input type="submit" value="Apply">', "a submit input"],
    ['<input type="image" value="Apply" alt="Apply" src="/apply.png">', "an image input"],
    ["<button>Apply now</button>", "a button without a type"],
    ['<button type="submit">Apply</button>', "a submit button"],
    ['<button type="Submit">Apply</button>', "a submit button, upper case"],
    ['<form id="quick"><input type="hidden" name="job" value="1"></form><button type="button" form="quick">Apply</button>',
      "a form attribute"],
    ['<form id="quick"></form><a href="/jobs/123/apply" form="quick">Apply</a>', "a link with a form attribute"],
    ['<div role="button">Apply</div>', "a scripted div"],
    ['<button><a href="/jobs/123/apply">Apply</a></button>', "a link inside a submit button"],
  ];
  for (const [html, why] of cases) assert.equal(found(page(html)), null, why);
});

test("findApply follows only a link or an explicit type=button control outside every form", () => {
  const link = found(page('<a id="go" href="/jobs/123/apply">Apply now</a>'));
  assert.deepEqual([link.kind, link.el.id], ["follow", "go"]);
  const button = found(page('<button type="button" id="b">Apply for this job</button>'));
  assert.deepEqual([button.kind, button.el.id], ["in_page", "b"]);
  const input = found(page('<input type="button" id="i" value="Apply">'));
  assert.deepEqual([input.kind, input.el.id], ["in_page", "i"]);
  const beside = found(page('<form><input type="hidden" name="job" value="1"><button>Apply</button></form>'
    + '<a id="go" href="/jobs/123/apply">Apply</a>'));
  assert.equal(beside.el.id, "go", "the one-click form is skipped and the link still found");
});

test("a posting page with a one-click Apply form is never clicked or sent", async () => {
  const doc = page('<form id="quick" action="/apply" method="post"><input type="hidden" name="job" value="123">'
    + '<input type="hidden" name="candidate" value="p1"><button id="one">Apply</button></form>');
  const sent = [];
  doc.getElementById("one").addEventListener("click", () => sent.push("click"));
  doc.getElementById("quick").addEventListener("submit", () => sent.push("submit"));
  const env = makeEnv(doc);
  const reports = [];
  const rpc = {
    plan: async () => ({ fills: [], missing: [], verdict: "assist", reason: "" }),
    resumeFile: async () => new FakeFile([new Uint8Array([1])], "Test_User_Resume.pdf", { type: "application/pdf" }),
    report: async (r) => reports.push(r),
  };
  const wait = { settle: env.settle, waitFor: (check, ms) => env.waitFor(check, Math.min(ms, 300)) };
  await ns.run.runApply({ root: doc, dom: makeDom(doc), env, wait, rpc, location: new URL(HREF), job: { id: 9 } });
  assert.deepEqual(env.log.filter((x) => x[0] === "click"), []);
  assert.deepEqual(sent, []);
  assert.deepEqual(reports.map((r) => r.stage), ["empty"]);
});

test("sendsForm: a submit, image or untyped button with a form, anything inside one, or a label of one", () => {
  const doc = parseHTML(`<html><body><form id="f">
    <button id="untyped">Yes</button><button type="submit" id="sub">Go</button><button type="reset" id="reset">Clear</button>
    <button id="wrap"><span id="inner">Yes</span></button><input type="submit" id="isub" value="Send">
    <input type="image" id="img" alt="Go"><label for="sub" id="lab">Go</label>
    <label id="lab2"><input type="checkbox" id="box"> I agree</label><button type="button" id="plain">Yes</button>
    <input type="radio" id="radio" name="r"><li role="option" id="opt">Bengaluru</li></form>
    <button type="submit" id="owned" form="f">Send</button><button id="loose">Menu</button><input type="submit" id="loose-input">
  </body></html>`);
  const $ = (id) => doc.getElementById(id);
  const sends = ["untyped", "sub", "reset", "wrap", "inner", "isub", "img", "lab", "owned"];
  for (const id of sends) assert.equal(sendsForm($(id)), true, id);
  for (const id of ["lab2", "box", "plain", "radio", "opt", "loose", "loose-input"]) assert.equal(sendsForm($(id)), false, id);
  assert.equal(sendsForm(null), false);
});

test("the browser env refuses a click or click event that would send a form, and passes every other one", () => {
  const doc = parseHTML(`<html><body><form id="f"><button id="untyped">Yes</button><label for="untyped" id="lab">Yes</label>
    <button type="button" id="plain">Yes</button><input type="checkbox" id="box"></form></body></html>`);
  const clicks = [];
  doc.addEventListener("click", (e) => clicks.push(e.target.id));
  class MouseEvent { constructor(type, init) { Object.assign(this, init); this.type = type; } }
  const win = { document: doc, MouseEvent };
  const env = makeBrowserEnv(win);
  env.click(doc.getElementById("untyped"));
  env.click(doc.getElementById("lab"));
  env.dispatch(doc.getElementById("untyped"), "click");
  assert.deepEqual(clicks, []);
  env.click(doc.getElementById("plain"));
  env.click(doc.getElementById("box"));
  env.dispatch(doc.getElementById("plain"), "click");
  assert.deepEqual(clicks, ["plain", "box", "plain"]);
  assert.equal(doc.getElementById("box").checked, true);
});

const SRC = fileURLToPath(new URL("../../extension/src/", import.meta.url));
const walk = (dir) => readdirSync(dir).flatMap((n) => {
  const path = join(dir, n);
  return statSync(path).isDirectory() ? walk(path) : [path];
});
const sources = () => walk(SRC).filter((f) => f.endsWith(".js")).map((f) => [f.slice(SRC.length), readFileSync(f, "utf8")]);
const hits = (re) => sources().flatMap(([file, text]) => text.split("\n").filter((line) => re.test(line))
  .map((line) => [file, line.trim()]));

// Every press the extension makes, reviewed: the posting's Apply control (findApply) and the field controls it fills. A new
// one fails here until it is reviewed and added.
const REVIEWED_CLICKS = [
  ["content/browser.js", "click: (el) => (sendsForm(el) ? false : (el.click(), true)),"],
  ["content/fill.js", "env.click(input);"],
  ["content/fill.js", "env.click(target);"],
  ["content/fill.js", "env.click(el);"],
  ["content/fill.js", "env.click(b);"],
  ["content/run.js", "await act(() => env.click(page.click));"],
  ["content/scan.js", "env.click(el);"],
];

test("the extension source presses no Submit: every click is a reviewed one and nothing sends a form", () => {
  assert.deepEqual(hits(/\.click\s*\(/), REVIEWED_CLICKS);
  assert.deepEqual(hits(/requestSubmit|\.submit\s*\(|SubmitEvent|HTMLFormElement|\.form\.\w+\s*\(/), []);
  assert.deepEqual(hits(/\[\s*["'](?:click|submit|requestSubmit)["']\s*\]/), [], "no click or submit by a computed name");
  assert.deepEqual(hits(/dispatch\w*\([^)]*["'](?:click|submit|keypress)["']/), [], "no click, submit or keypress event sent");
  assert.deepEqual(hits(/["']Enter["']/), [["content/fill.js", 'env.key(input, "Enter");']],
    "Enter goes only to an open option list whose focused option is the wanted one");
  assert.deepEqual(hits(/["']keypress["']/), []);
});
