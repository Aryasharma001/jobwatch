import test from "node:test";
import assert from "node:assert/strict";
import { FakeDataTransfer, FakeFile, loadFixture, makeDom, makeEnv } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { scanFields, comboDisplay } = ns.scan;
const { applyAction, checkGroup, chooseRadio, fillCombobox, fillSelect, fillText, hasUserValue, pressButton, setChecked, uploadFile, wantsChecked } = ns.fill;
const { fileFromChunks, makeBrowserEnv, makeEvent } = ns.browser;
const { bytesToBase64, chunkString } = ns.b64;

function setup(name) {
  const doc = loadFixture(`${name}.html`);
  const dom = makeDom(doc);
  const scan = scanFields(doc, dom);
  return { doc, dom, scan, env: makeEnv(doc), entry: (ref) => scan.lookup.get(ref) };
}

function fakeWindow() {
  const protoSets = [];
  class HTMLInputElement {}
  class HTMLTextAreaElement {}
  class HTMLSelectElement {}
  for (const C of [HTMLInputElement, HTMLTextAreaElement, HTMLSelectElement]) {
    Object.defineProperty(C.prototype, "value", {
      configurable: true,
      get() { return this._v ?? ""; },
      set(v) { protoSets.push([C.name, v]); this._v = v; },
    });
  }
  class Ev { constructor(type, init) { this.type = type; Object.assign(this, init); this.kind = this.constructor.name; } }
  class InputEvent extends Ev {}
  class MouseEvent extends Ev {}
  class KeyboardEvent extends Ev {}
  class FocusEvent extends Ev {}
  const doc = { activeElement: null };
  return { protoSets, win: { document: doc, HTMLInputElement, HTMLTextAreaElement, HTMLSelectElement, InputEvent, MouseEvent, KeyboardEvent, FocusEvent, Event: Ev, MessageChannel, DataTransfer: FakeDataTransfer }, HTMLInputElement, HTMLTextAreaElement };
}

test("browser env writes through the prototype setter, not a framework's own-property tracker", () => {
  const { win, protoSets, HTMLInputElement, HTMLTextAreaElement } = fakeWindow();
  const env = makeBrowserEnv(win);
  const input = new HTMLInputElement();
  const trackerSets = [];
  Object.defineProperty(input, "value", { configurable: true, get() { return this._v ?? ""; }, set(v) { trackerSets.push(v); this._v = v; } });
  env.setValue(input, "Test User");
  assert.deepEqual(protoSets, [["HTMLInputElement", "Test User"]]);
  assert.deepEqual(trackerSets, []);
  assert.equal(input.value, "Test User");
  env.setValue(new HTMLTextAreaElement(), "Hello");
  assert.deepEqual(protoSets.at(-1), ["HTMLTextAreaElement", "Hello"]);
});

test("browser env dispatches bubbling input/change and a blur pair when the field is not focused", async () => {
  const { win } = fakeWindow();
  const env = makeBrowserEnv(win);
  const seen = [];
  const el = { dispatchEvent: (e) => seen.push([e.kind, e.type, e.bubbles]), blur: () => seen.push(["blur()"]) };
  env.dispatch(el, "input", { data: "x" });
  env.dispatch(el, "change");
  env.blur(el);
  env.key(el, "Enter");
  assert.deepEqual(seen, [["InputEvent", "input", true], ["Ev", "change", true], ["FocusEvent", "blur", false], ["FocusEvent", "focusout", true], ["KeyboardEvent", "keydown", true], ["KeyboardEvent", "keyup", true]]);
  win.document.activeElement = el;
  env.blur(el);
  assert.deepEqual(seen.at(-1), ["blur()"]);
  assert.equal(makeEvent(win, "click").kind, "MouseEvent");
  await env.tick();
  const input = {};
  env.assignFiles(input, [new FakeFile([new Uint8Array(1)], "cv.pdf", { type: "application/pdf" })]);
  assert.equal(input.files[0].name, "cv.pdf");
});

test("text fill writes, fires input, change and blur, then reads back", async () => {
  const { entry, env, doc } = setup("greenhouse_form");
  const res = await fillText(entry("id:first_name"), "Test", env);
  assert.equal(res.status, "filled");
  assert.equal(doc.getElementById("first_name").value, "Test");
  assert.deepEqual(env.log, [["focus", "first_name"], ["set", "first_name", "Test"], ["input", "first_name"], ["change", "first_name"], ["blur", "first_name"], ["focusout", "first_name"]]);
  const inputEvent = doc.events.find((e) => e.type === "input").event;
  assert.equal(inputEvent.bubbles, true);
  assert.equal(inputEvent.inputType, "insertText");
});

test("a field that resets its value is reported unconfirmed, not filled", async () => {
  const { entry, env, doc } = setup("lever_form");
  const loc = doc.getElementById("location-input");
  loc.addEventListener("blur", () => { loc.value = ""; });
  const res = await fillText(entry("id:location-input"), "Bengaluru, Karnataka, India", env);
  assert.equal(res.status, "unconfirmed");
  assert.match(res.reason, /did not keep/);
});

test("phone read-back tolerates page formatting but not a different number", async () => {
  const { entry, env, doc } = setup("greenhouse_form");
  const phone = doc.getElementById("phone");
  phone.addEventListener("change", () => { phone.value = "+91 98765 43210"; });
  assert.equal((await fillText(entry("id:phone"), "9876543210", env)).status, "filled");
  phone.addEventListener("blur", () => { phone.value = "+91 11111 11111"; });
  assert.equal((await fillText(entry("id:phone"), "9876543210", env)).status, "unconfirmed");
});

test("checkbox toggling is idempotent and only clicks when the state differs", async () => {
  const { entry, env, doc } = setup("consent");
  const box = doc.getElementById("gdpr");
  assert.equal(await setChecked(box, true, env), true);
  assert.equal(await setChecked(box, true, env), true);
  assert.equal(env.log.filter((x) => x[0] === "click").length, 1);
  assert.equal(await setChecked(box, false, env), true);
  assert.equal(box.checked, false);
  const stubborn = entry("name:newsletter").el;
  stubborn.click = () => {};
  assert.equal(await setChecked(stubborn, true, env), false, "a checkbox that ignores clicks is not confirmed");
  assert.equal(wantsChecked(true), true);
  assert.equal(wantsChecked("no"), false);
  assert.equal(wantsChecked(undefined), true);
});

test("radio choice by value or label text, idempotent", async () => {
  const { entry, env, doc } = setup("radios");
  assert.equal((await chooseRadio(entry("name:sponsor"), "No", env)).status, "filled");
  assert.equal(doc.querySelector('input[value="no"]').checked, true);
  assert.equal((await chooseRadio(entry("name:sponsor"), "no", env)).status, "filled");
  assert.equal(env.log.filter((x) => x[0] === "click").length, 1);
  assert.equal((await chooseRadio(entry("name:sponsor"), "yes", env)).status, "filled");
  assert.equal(doc.querySelector('input[value="no"]').checked, false, "the other radio is cleared");
  assert.equal((await chooseRadio(entry("name:sponsor"), "maybe", env)).status, "unconfirmed");
});

test("button-group answers are confirmed only by a visible selected state", async () => {
  const { entry, env, doc } = setup("ashby_form");
  const box = doc.getElementById("22222222-aaaa-bbbb-cccc-000000000001");
  const plain = await pressButton(entry("id:22222222-aaaa-bbbb-cccc-000000000002"), "No", env);
  assert.equal(plain.status, "unconfirmed");
  for (const b of box.children) b.addEventListener("click", () => { for (const x of box.children) x.classList.remove("_active"); b.classList.add("_active"); });
  assert.equal((await pressButton(entry("id:22222222-aaaa-bbbb-cccc-000000000001"), "Yes", env)).status, "filled");
  const clicks = env.log.filter((x) => x[0] === "click").length;
  assert.equal((await pressButton(entry("id:22222222-aaaa-bbbb-cccc-000000000001"), "Yes", env)).status, "filled");
  assert.equal(env.log.filter((x) => x[0] === "click").length, clicks, "already pressed: no second click");
});

test("native selects are set by option value or exact text and fire change", async () => {
  const { entry, env, doc } = setup("lever_form");
  const ref = "name:cards[11111111-0000-4000-8000-000000000001][field1]";
  assert.equal((await fillSelect(entry(ref), "10 - 15 LPA", env)).status, "filled");
  assert.equal(entry(ref).el.value, "10 - 15 LPA");
  assert.ok(doc.events.some((e) => e.type === "change" && e.target === entry(ref).el));
  const ashby = setup("ashby_form");
  assert.equal((await fillSelect(ashby.entry("id:22222222-aaaa-bbbb-cccc-000000000004"), "1 month", ashby.env)).status, "filled");
  assert.equal((await fillSelect(ashby.entry("id:22222222-aaaa-bbbb-cccc-000000000004"), "6 months", ashby.env)).status, "unconfirmed");
});

function reactSelect(doc, inputId, { clickWorks = true, enterWorks = false } = {}) {
  const input = doc.getElementById(inputId);
  const shell = input.closest(".select-shell");
  const menu = shell.querySelector('[role="listbox"]');
  const vc = shell.querySelector(".select__value-container");
  const multi = menu.getAttribute("aria-multiselectable") === "true";
  const choose = (o) => {
    if (!multi) vc.querySelector(".select__single-value")?.remove();
    vc.querySelector(".select__placeholder")?.remove();
    const d = doc.createElement("div");
    d.setAttribute("class", multi ? "select__multi-value" : "select__single-value");
    d.textContent = o.textContent;
    vc.insertBefore(d, vc.children[0] ?? null);
    input.value = "";
    menu.hidden = true;
  };
  input.addEventListener("input", () => {
    setImmediate(() => {
      menu.hidden = false;
      const q = input.value.toLowerCase();
      for (const o of menu.children) o.hidden = !o.textContent.toLowerCase().includes(q);
    });
  });
  input.addEventListener("keydown", (e) => {
    if (enterWorks && e.key === "Enter") {
      const first = menu.children.find((o) => !o.hidden);
      if (first) choose(first);
    }
  });
  for (const o of menu.children) o.addEventListener("click", () => { if (clickWorks) choose(o); });
}

test("combobox: type, wait for the async option list, click the exact match, read back", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  reactSelect(doc, "country");
  const res = await fillCombobox(entry("id:country"), "India", env, dom);
  assert.equal(res.status, "filled");
  assert.equal(comboDisplay(doc.getElementById("country")), "India");
  const order = env.log.map((x) => x.join(":"));
  assert.deepEqual(order.slice(0, 5), ["focus:country", "mousedown:country", "click:country", "set:country:India", "input:country"]);
  assert.ok(order.includes("click:div"), "the option itself is clicked");
});

test("combobox: ArrowDown+Enter fallback when clicking the option does not stick", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  reactSelect(doc, "country", { clickWorks: false, enterWorks: true });
  const res = await fillCombobox(entry("id:country"), "Ireland", env, dom);
  assert.equal(res.status, "filled");
  assert.ok(env.log.some((x) => x[0] === "keydown"));
});

test("combobox: no list, no exact match or a choice that does not stick is unconfirmed", async () => {
  const a = setup("combobox");
  const none = await fillCombobox(a.entry("id:city"), "Pune", a.env, a.dom);
  assert.deepEqual([none.status, none.reason], ["unconfirmed", "No option list opened."]);
  const b = setup("combobox");
  reactSelect(b.doc, "country");
  const inexact = await fillCombobox(b.entry("id:country"), "Indi", b.env, b.dom);
  assert.deepEqual([inexact.status, inexact.reason], ["unconfirmed", "No option matched."]);
  const c = setup("combobox");
  reactSelect(c.doc, "country", { clickWorks: false });
  const stuck = await fillCombobox(c.entry("id:country"), "Indonesia", c.env, c.dom);
  assert.deepEqual([stuck.status, stuck.reason], ["unconfirmed", "The choice did not stick."]);
});

test("combobox: multi-select picks every value", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  reactSelect(doc, "skills");
  const res = await fillCombobox(entry("id:skills"), ["Python", "SQL"], env, dom);
  assert.equal(res.status, "filled");
  assert.equal(comboDisplay(doc.getElementById("skills")), "SQL Python");
});

function setOptions(doc, parent, tag, texts) {
  for (const o of [...parent.children]) o.remove();
  for (const t of texts) {
    const o = doc.createElement(tag);
    if (tag === "div") o.setAttribute("role", "option");
    o.textContent = t;
    parent.appendChild(o);
  }
}

const countryMenu = (doc) => doc.getElementById("country").closest(".select-shell").querySelector('[role="listbox"]');

test("combobox: a near-miss country name picks the one fitting option and reads back what the page shows", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  setOptions(doc, countryMenu(doc), "div", ["United States of America", "United States Minor Outlying Islands", "United Kingdom"]);
  reactSelect(doc, "country");
  const res = await fillCombobox(entry("id:country"), "United States", env, dom);
  assert.equal(res.status, "filled");
  assert.equal(comboDisplay(doc.getElementById("country")), "United States of America");
  const dial = setup("combobox");
  setOptions(dial.doc, countryMenu(dial.doc), "div", ["India (+91)", "Indonesia (+62)"]);
  reactSelect(dial.doc, "country");
  assert.equal((await fillCombobox(dial.entry("id:country"), "India", dial.env, dial.dom)).status, "filled");
  assert.equal(comboDisplay(dial.doc.getElementById("country")), "India (+91)");
});

test("combobox: two plausible options click nothing and say why", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  setOptions(doc, countryMenu(doc), "div", ["Acme Corp Bengaluru", "Acme Corp Pune"]);
  reactSelect(doc, "country");
  const res = await fillCombobox(entry("id:country"), "Acme Corp", env, dom);
  assert.deepEqual([res.status, res.reason], ["unconfirmed", "More than one option matched."]);
  assert.ok(!env.log.some((x) => x[0] === "click" && x[1] === "div"), "no option was clicked");
  assert.equal(comboDisplay(doc.getElementById("country")), "");
  const korea = setup("combobox");
  setOptions(korea.doc, countryMenu(korea.doc), "div", ["North Korea", "South Korea"]);
  reactSelect(korea.doc, "country");
  const k = await fillCombobox(korea.entry("id:country"), "Korea", korea.env, korea.dom);
  assert.deepEqual([k.status, k.reason], ["unconfirmed", "No option matched."]);
  assert.ok(!korea.env.log.some((x) => x[0] === "click" && x[1] === "div"));
});

test("native selects use the layered match: formal names, decline wording only for decline, never a gender value", async () => {
  const { entry, env } = setup("ashby_form");
  const ref = "id:22222222-aaaa-bbbb-cccc-000000000004";
  setOptions(entry(ref).el.ownerDocument, entry(ref).el, "option", ["Select...", "Korea, Republic of", "Korea, Democratic People's Republic of", "Türkiye"]);
  assert.equal((await fillSelect(entry(ref), "South Korea", env)).status, "filled");
  assert.equal(entry(ref).el.value, "Korea, Republic of");
  assert.equal((await fillSelect(entry(ref), "Turkey", env)).status, "filled");
  assert.equal(entry(ref).el.value, "Türkiye");
  assert.equal((await fillSelect(entry(ref), "Korea", env)).status, "unconfirmed");
  const gender = setup("ashby_form");
  const g = gender.entry("id:33333333-aaaa-bbbb-cccc-000000000001");
  assert.equal((await fillSelect(g, "Man", gender.env)).status, "unconfirmed");
  assert.equal(g.el.value, "");
  assert.equal((await fillSelect(g, "Prefer not to say", gender.env)).status, "filled");
  assert.equal(g.el.value, "Decline to self-identify");
});

test("radio and checkbox groups match their own scanned text first and never treat Remote as working from home", async () => {
  const { entry, env, doc } = setup("radios");
  assert.equal((await checkGroup(entry("name:office"), ["Work from home"], env)).status, "unconfirmed");
  assert.equal(doc.getElementById("office-remote").checked, false);
  assert.equal((await checkGroup(entry("name:office"), ["Remote", "Pune"], env)).status, "filled");
  assert.equal(doc.getElementById("office-remote").checked, true);
  assert.equal((await chooseRadio(entry("name:sponsor"), "Yes, I will need it", env)).status, "unconfirmed");
});

test("file upload: base64 chunks rebuild a File, DataTransfer assigns it, change fires, name is re-checked", async () => {
  const { entry, env, doc } = setup("recruitee_form");
  const bytes = new Uint8Array([37, 80, 68, 70, 45, 49, 46, 55, 0, 255]);
  const b64 = bytesToBase64(bytes);
  const chunks = chunkString(b64, 4);
  const file = await fileFromChunks({ name: "Test_User_Resume.pdf", type: "application/pdf", chunks: chunks.length }, async (i) => chunks[i], FakeFile);
  assert.deepEqual([...file.bytes], [...bytes]);
  const cv = entry("id:input-candidate.cv-radix-:R4:");
  const changes = [];
  cv.el.addEventListener("change", (e) => changes.push(e.target.files[0].name));
  const res = await uploadFile(cv, file, env);
  assert.equal(res.status, "filled");
  assert.deepEqual(changes, ["Test_User_Resume.pdf"]);
  assert.ok(doc.events.some((e) => e.type === "input" && e.target === cv.el));
  const docx = new FakeFile([new Uint8Array(1)], "cv.docx", { type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" });
  const refused = await uploadFile(entry("id:input-candidate.coverLetterFile-radix-:R5:"), docx, env);
  assert.equal(refused.status, "unconfirmed");
  assert.match(refused.reason, /does not accept/);
  const gh = setup("greenhouse_form");
  const ghResume = gh.entry("id:resume");
  const blocked = await uploadFile(ghResume, file, { ...gh.env, assignFiles: () => {} });
  assert.equal(blocked.status, "unconfirmed", "files that did not attach are not claimed");
  assert.equal((await uploadFile(ghResume, null, gh.env)).status, "unconfirmed");
});

test("applyAction never overwrites a value the user typed, but replaces a page default", async () => {
  const { entry, env, doc, dom } = setup("recruitee_form");
  const name = doc.getElementById("input-candidate.name-radix-:R1:");
  name.value = "Typed By User";
  const kept = await applyAction({ action: "fill", value: "Test User" }, entry("id:input-candidate.name-radix-:R1:"), { env, dom, getFile: async () => null });
  assert.equal(kept.status, "kept");
  assert.equal(name.value, "Typed By User");
  const phone = entry("id:input-candidate.phone-radix-:R3:");
  assert.equal(hasUserValue(phone), false, "the page's +91 prefix is a default, not user input");
  const filled = await applyAction({ action: "fill", value: "+91 98765 43210" }, phone, { env, dom, getFile: async () => null });
  assert.equal(filled.status, "filled");
});

test("applyAction routes by field kind", async () => {
  const { entry, env, dom, doc } = setup("radios");
  const ctx = { env, dom, getFile: async () => null };
  assert.equal((await applyAction({ action: "select", option_value: "yes" }, entry("name:sponsor"), ctx)).status, "filled");
  assert.equal((await applyAction({ action: "check", option_value: ["blr", "remote"] }, entry("name:office"), ctx)).status, "filled");
  assert.deepEqual([...doc.querySelectorAll('input[name="office"]')].map((x) => x.checked), [true, false, true]);
  assert.equal((await applyAction({ action: "fill", value: "7" }, entry("id:years"), ctx)).status, "filled");
  assert.equal((await applyAction({ action: "select", option_value: "0" }, entry("name:relocate"), ctx)).status, "filled", "a radio checked by the page itself is a default");
  const fresh = setup("radios");
  fresh.doc.querySelector('input[value="yes"]').click();
  const kept = await applyAction({ action: "select", option_value: "no" }, fresh.entry("name:sponsor"), { env: fresh.env, dom: fresh.dom, getFile: async () => null });
  assert.equal(kept.status, "kept", "a radio the user chose is left alone");
  assert.equal(fresh.doc.querySelector('input[value="yes"]').checked, true);
  const consent = setup("consent");
  const res = await applyAction({ action: "check", value: true }, consent.entry("id:gdpr"), { env: consent.env, dom: consent.dom, getFile: async () => null });
  assert.equal(res.status, "filled");
  assert.equal(consent.doc.getElementById("gdpr").checked, true);
});
