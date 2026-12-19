import test from "node:test";
import assert from "node:assert/strict";
import { FakeEvent, makeDom, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { collectAnswers, isSubmitControl, arm } = ns.learn;
const { cleanLearned } = ns.messages;
const { scanFields } = ns.scan;

const FORM = `<form id="f">
  <label for="nick">Nickname</label><input id="nick" name="nick" type="text">
  <label for="shift">Preferred shift</label><select id="shift" name="shift"><option value="">Select</option><option value="d">Day</option><option value="e">Evening</option></select>
  <fieldset><legend>Do you have a driving licence?</legend>
    <label><input type="radio" name="lic" value="y"> Yes</label><label><input type="radio" name="lic" value="n"> No</label></fieldset>
  <label for="other">Untouched</label><input id="other" name="other" type="text">
  <label for="pw">Password</label><input id="pw" name="pw" type="password">
  <button type="submit" id="go">Submit application</button><button type="button" id="help">Help</button>
</form>`;

function page() {
  const doc = parseHTML(FORM);
  const dom = makeDom(doc);
  const touched = new Set();
  const typed = (id, value) => {
    const el = doc.getElementById(id);
    el.value = value;
    touched.add(el);
    return el;
  };
  return { doc, dom, touched, typed, scan: () => scanFields(doc, dom) };
}

test("only fields the user touched and left with a value are collected, with option text rather than option value", () => {
  const p = page();
  p.typed("nick", "  Test  ");
  p.typed("shift", "e");
  const radio = p.doc.querySelector('input[value="y"]');
  radio.checked = true;
  p.touched.add(radio);
  p.doc.getElementById("other").value = "set by the page, not the user";
  const got = collectAnswers(p.scan(), p.touched);
  assert.deepEqual(got.map((a) => [a.label, a.kind, a.values]), [
    ["Nickname", "text", ["Test"]],
    ["Preferred shift", "select", ["Evening"]],
    ["Do you have a driving licence?", "radio", ["Yes"]],
  ]);
  assert.deepEqual(got[1].options, ["Day", "Evening"]);
});

test("an emptied field and a field never touched are not collected; password fields are never read", () => {
  const p = page();
  p.typed("nick", "");
  p.typed("pw", "secret");
  assert.deepEqual(collectAnswers(p.scan(), p.touched), []);
});

test("page signals such as the automation id never travel with a learned answer", () => {
  const doc = parseHTML(`<form><label for="n">Pseudonyme</label><input id="n" type="text" autocomplete="nickname" data-qa="nick-input"></form>`);
  const el = doc.getElementById("n");
  el.value = "Testy";
  const got = collectAnswers(scanFields(doc, makeDom(doc)), new Set([el]));
  assert.deepEqual(got, [{ label: "Pseudonyme", kind: "text", options: [], values: ["Testy"] }]);
});

test("cleanLearned drops malformed, oversized and valueless items", () => {
  const long = "x".repeat(900);
  const got = cleanLearned([
    { label: "Q", kind: "text", options: [], values: ["a"] },
    { label: "", kind: "text", values: ["a"] },
    { label: "Q2", kind: "file", values: ["a"] },
    { label: "Q3", kind: "text", values: [] },
    { label: long, kind: "text", values: [long] },
    null, "x",
  ]);
  assert.deepEqual(got.map((a) => a.label.length), [1, 300]);
  assert.equal(got[1].values[0].length, 300);
  assert.equal(cleanLearned(Array.from({ length: 80 }, () => ({ label: "Q", kind: "text", values: ["a"] }))).length, 40);
  assert.deepEqual(cleanLearned("nope"), []);
});

test("isSubmitControl accepts a submit button or an apply/send/submit label and nothing else", () => {
  const p = page();
  assert.equal(isSubmitControl(p.doc.getElementById("go")), true);
  assert.equal(isSubmitControl(p.doc.getElementById("help")), false);
  assert.equal(isSubmitControl(p.doc.getElementById("nick")), false);
  assert.equal(isSubmitControl(null), false);
});

test("arm reports once when the user presses Submit and ignores untrusted clicks and repeats", async () => {
  const p = page();
  const sent = [];
  const watch = { acting: false, touched: p.touched };
  const disarm = arm({ root: p.doc, win: null, rpc: { learn: async (a) => sent.push(a) }, dom: p.dom, watch });
  p.typed("nick", "Test").dispatchEvent(new FakeEvent("input", { bubbles: true, isTrusted: true }));
  const go = p.doc.getElementById("go");
  go.dispatchEvent(new FakeEvent("click", { bubbles: true }));
  assert.equal(sent.length, 0, "a click the helper made is not the user's");
  go.dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  go.dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  assert.equal(sent.length, 1, "the same answers are sent once");
  assert.equal(sent[0][0].values[0], "Test");
  p.typed("nick", "Test two").dispatchEvent(new FakeEvent("input", { bubbles: true, isTrusted: true }));
  p.doc.dispatchEvent(new FakeEvent("submit", { bubbles: true }));
  assert.equal(sent.length, 2, "a changed answer is sent again");
  disarm();
  p.typed("nick", "Test three").dispatchEvent(new FakeEvent("input", { bubbles: true, isTrusted: true }));
  go.dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  assert.equal(sent.length, 2, "nothing is sent after disarming");
});

test("a rejected send never breaks the page", async () => {
  const p = page();
  const watch = { acting: false, touched: p.touched };
  arm({ root: p.doc, win: null, rpc: { learn: () => Promise.reject(new Error("no")) }, dom: p.dom, watch });
  p.typed("nick", "Test");
  p.doc.getElementById("go").dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  await new Promise((r) => setImmediate(r));
});

const WIDGETS = `<form id="w">
  <label for="rs">Preferred shift</label>
  <div class="select-shell"><div class="select__control"><div class="select__value-container"><div class="select__placeholder">Select...</div>
    <div class="select__input-container"><input id="rs" class="select__input" role="combobox" aria-autocomplete="list" type="text"></div></div></div>
    <div role="listbox" id="rs-list"><div role="option" id="opt-day">Day</div><div role="option" id="opt-eve">Evening</div></div></div>
  <div role="radiogroup" aria-label="Are you willing to relocate?" id="rel">
    <div role="radio" aria-checked="false" id="rel-y">Yes</div><div role="radio" aria-checked="false" id="rel-n">No</div></div>
  <div role="radiogroup" aria-label="Can you work weekends?" id="wk">
    <div role="radio" aria-checked="true" id="wk-y">Yes</div><div role="radio" aria-checked="false" id="wk-n">No</div></div>
  <label for="city">Current city</label><input id="city" name="city" type="text" value="Pune">
  <button type="submit" id="go">Submit application</button>
</form>`;

function widgets() {
  const doc = parseHTML(WIDGETS);
  const dom = makeDom(doc);
  const sent = [];
  const watch = { acting: false, touched: new Set() };
  const disarm = arm({ root: doc, win: null, rpc: { learn: async (a, draft) => sent.push({ a, draft: Boolean(draft) }) }, dom, watch });
  const click = (id) => doc.getElementById(id).dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  const choose = (text) => {
    const vc = doc.querySelector(".select__value-container");
    vc.querySelector(".select__placeholder")?.remove();
    const d = doc.createElement("div");
    d.setAttribute("class", "select__single-value");
    d.textContent = text;
    vc.insertBefore(d, vc.children[0] ?? null);
  };
  const press = (id, others) => {
    doc.getElementById(id).setAttribute("aria-checked", "true");
    for (const o of others) doc.getElementById(o).setAttribute("aria-checked", "false");
  };
  return { doc, sent, click, choose, press, disarm };
}

const answered = (sent) => sent.filter((s) => !s.draft).flatMap((s) => s.a.map((x) => [x.label, x.values]));

test("an answer chosen only with the mouse in a custom select or role=radio group is reported on Submit", async () => {
  const w = widgets();
  w.click("opt-eve");
  w.choose("Evening");
  w.click("rel-y");
  w.press("rel-y", ["rel-n"]);
  w.click("go");
  assert.deepEqual(answered(w.sent), [["Preferred shift", ["Evening"]], ["Are you willing to relocate?", ["Yes"]]]);
  w.disarm();
});

test("a click that leaves a prefilled field's value as it was is never reported", async () => {
  const w = widgets();
  w.click("wk-y");
  w.click("city");
  w.click("opt-day");
  w.click("go");
  assert.deepEqual(answered(w.sent), []);
  w.disarm();
});

test("an untrusted click, or a value the page changes without a click, is never reported", async () => {
  const w = widgets();
  w.doc.getElementById("opt-eve").dispatchEvent(new FakeEvent("click", { bubbles: true }));
  w.choose("Evening");
  w.press("rel-n", ["rel-y"]);
  w.click("go");
  assert.deepEqual(answered(w.sent), []);
  w.disarm();
});

test("a mouse-chosen answer is kept as a draft once the page has settled", async () => {
  const w = widgets();
  w.click("rel-n");
  w.press("rel-n", ["rel-y"]);
  await new Promise((r) => setTimeout(r, 400));
  assert.deepEqual(w.sent.filter((s) => s.draft).flatMap((s) => s.a.map((x) => [x.label, x.values])),
    [["Are you willing to relocate?", ["No"]]]);
  w.disarm();
});

test("a widget that answers on mousedown is read from before the press", async () => {
  const w = widgets();
  w.doc.getElementById("rel-y").dispatchEvent(new FakeEvent("mousedown", { bubbles: true, isTrusted: true }));
  w.press("rel-y", ["rel-n"]);
  w.click("rel-y");
  w.click("go");
  assert.deepEqual(answered(w.sent), [["Are you willing to relocate?", ["Yes"]]]);
  w.disarm();
});
