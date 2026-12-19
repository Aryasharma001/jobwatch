import test from "node:test";
import assert from "node:assert/strict";
import { FakeEvent, makeDom, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { arm, collectAnswers, emptyFields } = ns.learn;
const { scanFields } = ns.scan;

const FORM = `<form id="f">
  <label for="fn">First name</label><input id="fn" name="fn" type="text">
  <label for="shift">Preferred shift</label><select id="shift" name="shift"><option value="">Select</option><option value="d">Day</option><option value="e">Evening</option></select>
  <label for="site">Portfolio link</label><input id="site" name="site" type="text">
  <label for="pw">Password</label><input id="pw" name="pw" type="password">
  <input type="hidden" name="token" value="abc">
  <button type="submit" id="go">Submit application</button>
</form>`;

function fakeWin() {
  const listeners = {};
  const timers = new Map();
  let next = 1;
  return {
    addEventListener: (type, fn) => (listeners[type] ??= []).push(fn),
    removeEventListener: (type, fn) => { listeners[type] = (listeners[type] ?? []).filter((f) => f !== fn); },
    fire: (type) => (listeners[type] ?? []).forEach((fn) => fn(new FakeEvent(type, { isTrusted: true }))),
    setTimeout: (fn) => { const id = next++; timers.set(id, fn); return id; },
    clearTimeout: (id) => timers.delete(id),
    runTimers: () => { const due = [...timers.values()]; timers.clear(); due.forEach((fn) => fn()); },
  };
}

// The helper filled the first name and handed the form back with the shift and the portfolio link left for the person. Like the
// content script, only trusted events outside the helper's own actions mark a field as touched by the person.
function handedBack() {
  const doc = parseHTML(FORM);
  const dom = makeDom(doc);
  doc.getElementById("fn").value = "Test";
  const sent = [];
  const win = fakeWin();
  const watch = { acting: false, touched: new Set() };
  for (const type of ["input", "change", "click"]) {
    doc.addEventListener(type, (e) => { if (e.isTrusted === true && !watch.acting && e.target) watch.touched.add(e.target); });
  }
  const disarm = arm({ root: doc, win, dom, watch, rpc: { learn: async (answers, draft = false) => sent.push({ answers, draft }) } });
  const type = (id, value, event = "change") => {
    const el = doc.getElementById(id);
    el.value = value;
    el.dispatchEvent(new FakeEvent(event, { bubbles: true, isTrusted: true }));
  };
  return { doc, dom, sent, win, watch, disarm, type };
}

test("the fields left empty at the hand-off are known, but only a field the person touched is collected", () => {
  const doc = parseHTML(FORM);
  const dom = makeDom(doc);
  doc.getElementById("fn").value = "Test";
  const left = emptyFields(scanFields(doc, dom));
  assert.ok(left.has(doc.getElementById("shift")) && left.has(doc.getElementById("site")));
  assert.ok(!left.has(doc.getElementById("fn")), "what the helper filled is not the person's answer");
  assert.ok(!left.has(doc.getElementById("pw")));
  doc.getElementById("shift").value = "e";
  doc.getElementById("site").value = "https://example.com/test-user";
  doc.getElementById("pw").value = "secret";
  assert.deepEqual(collectAnswers(scanFields(doc, dom), new Set()), [], "a value nobody typed is never sent");
  const touched = new Set([doc.getElementById("site"), doc.getElementById("pw")]);
  assert.deepEqual(collectAnswers(scanFields(doc, dom), touched).map((a) => a.label), ["Portfolio link"]);
});

test("pressing Submit never sends a value the site or an autofill put into a field the person never touched", () => {
  const p = handedBack();
  p.doc.getElementById("shift").value = "e";
  p.doc.getElementById("site").value = "https://example.com/test-user";
  p.doc.getElementById("site").dispatchEvent(new FakeEvent("change", { bubbles: true }));
  p.doc.getElementById("go").dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  assert.deepEqual(p.sent, []);
});

test("pressing Submit sends the final values of the fields the person answered themselves", () => {
  const p = handedBack();
  p.type("shift", "e");
  p.type("site", "https://example.com/test-user", "input");
  p.doc.getElementById("go").dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  const final = p.sent.filter((s) => !s.draft);
  assert.equal(final.length, 1);
  assert.deepEqual(final[0].answers.map((a) => [a.label, a.values]), [["Preferred shift", ["Evening"]], ["Portfolio link", ["https://example.com/test-user"]]]);
});

test("a committed change goes as a draft at once; half-typed text never leaves the page until the person commits it", () => {
  const p = handedBack();
  p.type("shift", "d");
  assert.deepEqual(p.sent.map((s) => [s.draft, s.answers.map((a) => a.label)]), [[true, ["Preferred shift"]]]);
  p.type("site", "https://example.com/t", "input");
  p.win.runTimers();
  assert.equal(p.sent.length, 1, "keystrokes alone are not a draft");
  p.type("shift", "e");
  assert.deepEqual(p.sent.at(-1).answers.map((a) => a.label), ["Preferred shift"], "a change elsewhere never carries half-typed text");
  p.type("site", "https://example.com/test-user", "change");
  assert.equal(p.sent.length, 3);
  assert.deepEqual(p.sent[2].answers.at(-1).values, ["https://example.com/test-user"]);
  p.doc.getElementById("site").dispatchEvent(new FakeEvent("change", { bubbles: true, isTrusted: true }));
  assert.equal(p.sent.length, 3, "an unchanged draft is not sent again");
});

test("leaving the page sends only committed answers; the helper's own writes and untrusted events send nothing", () => {
  const p = handedBack();
  p.watch.acting = true;
  p.type("shift", "d");
  p.watch.acting = false;
  p.doc.getElementById("site").value = "https://example.com/test-user";
  p.doc.getElementById("site").dispatchEvent(new FakeEvent("change", { bubbles: true }));
  p.win.fire("pagehide");
  assert.equal(p.sent.length, 0);
  p.type("site", "https://example.com/half", "input");
  p.win.fire("pagehide");
  assert.equal(p.sent.length, 0, "an abandoned half-typed answer is never sent");
  p.type("shift", "e");
  p.win.fire("pagehide");
  assert.deepEqual(p.sent.filter((s) => !s.draft).map((s) => s.answers.map((a) => a.label)), [["Preferred shift"]]);
  p.disarm();
  p.type("shift", "d");
  p.win.fire("pagehide");
  assert.equal(p.sent.filter((s) => !s.draft).length, 1, "nothing after disarming");
});

test("pressing Submit after only clicking into a field the site filled learns nothing from it", () => {
  const p = handedBack();
  const site = p.doc.getElementById("site");
  site.value = "https://example.com/prefilled";
  site.dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  site.dispatchEvent(new FakeEvent("focus", { bubbles: true, isTrusted: true }));
  assert.ok(p.watch.touched.has(site), "the click is the person's own");
  p.type("shift", "e");
  p.doc.getElementById("go").dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  const final = p.sent.filter((s) => !s.draft);
  assert.equal(final.length, 1);
  assert.deepEqual(final[0].answers.map((a) => a.label), ["Preferred shift"]);
});
