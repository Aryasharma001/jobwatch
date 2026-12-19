import test from "node:test";
import assert from "node:assert/strict";
import { FakeDataTransfer, FakeFile, loadFixture, makeDom, makeEnv, parseHTML } from "./_dom.mjs";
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

// A react-select menu in a background tab: focus() fires no focus event and mousedown, click or typing into a closed control open
// nothing; a keydown ArrowDown opens the menu on the next task with the first option focused, ArrowDown/ArrowUp move the focus,
// Enter picks the focused option, a click on an option picks it, Escape and blur close the menu. In a frame without focus
// (frameFocused: false) blur does nothing and only Escape closes it. shows(text) is what the control displays once chosen.
function reactSelect(doc, inputId, { clickWorks = true, enterWorks = false, marksFocus = true, frameFocused = true, shows = (t) => t } = {}) {
  const input = doc.getElementById(inputId);
  const shell = input.closest(".select-shell");
  const menu = shell.querySelector('[role="listbox"]');
  const vc = shell.querySelector(".select__value-container");
  const multi = menu.getAttribute("aria-multiselectable") === "true";
  let focused = -1;
  const shown = () => menu.children.filter((o) => !o.hidden);
  const mark = () => marksFocus && shown().forEach((o, i) => o.setAttribute("class", i === focused ? "select__option select__option--is-focused" : "select__option"));
  const close = () => { menu.hidden = true; focused = -1; input.value = ""; };
  const choose = (o) => {
    if (!multi) vc.querySelector(".select__single-value")?.remove();
    vc.querySelector(".select__placeholder")?.remove();
    const d = doc.createElement("div");
    d.setAttribute("class", multi ? "select__multi-value" : "select__single-value");
    d.textContent = shows(o.textContent);
    vc.insertBefore(d, vc.children[0] ?? null);
    o.setAttribute("aria-selected", "true");
    close();
  };
  input.addEventListener("input", () => {
    if (menu.hidden) return;
    const q = input.value.toLowerCase();
    for (const o of menu.children) o.hidden = !o.textContent.toLowerCase().includes(q);
    focused = 0;
    mark();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && menu.hidden) {
      setImmediate(() => {
        for (const o of menu.children) o.hidden = false;
        menu.hidden = false;
        focused = 0;
        mark();
      });
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      focused = Math.max(0, Math.min(shown().length - 1, focused + (e.key === "ArrowDown" ? 1 : -1)));
      mark();
    }
    if (e.key === "Enter" && enterWorks && !menu.hidden && shown()[focused]) choose(shown()[focused]);
    if (e.key === "Escape") close();
  });
  if (frameFocused) input.addEventListener("blur", close);
  for (const o of menu.children) o.addEventListener("click", () => { if (clickWorks) choose(o); });
}

test("combobox: a menu that only an ArrowDown opens is opened, the exact match clicked and read back, nothing typed", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  reactSelect(doc, "country");
  const res = await fillCombobox(entry("id:country"), "India", env, dom);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(doc.getElementById("country")), "India");
  const order = env.log.map((x) => x.join(":"));
  assert.deepEqual(order.slice(0, 5), ["focus:country", "mousedown:country", "click:country", "keydown:country", "keyup:country"]);
  assert.ok(order.includes("click:div"), "the option itself is clicked");
  assert.ok(!env.log.some((x) => x[0] === "set"), "a short list is never typed into");
});

test("combobox: keyboard fallback walks the focus to the matching option before Enter when a click does not stick", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  reactSelect(doc, "country", { clickWorks: false, enterWorks: true });
  const res = await fillCombobox(entry("id:country"), "Ireland", env, dom);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(doc.getElementById("country")), "Ireland", "the third option, not the first");
  assert.equal(env.log.filter((x) => x[0] === "keydown").length, 4, "open, two steps down, Enter");
});

test("combobox: a long list that renders only part of its options is filtered by typing after it opened", async () => {
  const { doc, dom, env, entry } = setup("combobox");
  const names = Array.from({ length: 60 }, (_, i) => `Region ${String(i).padStart(2, "0")}`);
  setOptions(doc, countryMenu(doc), "div", names);
  reactSelect(doc, "country");
  const menu = countryMenu(doc);
  const input = doc.getElementById("country");
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") setImmediate(() => menu.children.forEach((o, i) => { if (i >= 50) o.hidden = true; }));
  });
  const res = await fillCombobox(entry("id:country"), "Region 57", env, dom);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(input), "Region 57");
  const typed = env.log.findIndex((x) => x[0] === "set");
  assert.ok(typed > env.log.findIndex((x) => x[0] === "keydown"), "typed only after the menu opened");
});

function twoSelects(layout) {
  const doc = parseHTML(`<!doctype html><html><body><form>${layout}<button type="submit">Submit application</button></form></body></html>`);
  return { doc, dom: makeDom(doc), env: makeEnv(doc) };
}

const SHELL = (id, label, menu = "") => `<label for="${id}">${label}</label><div class="select-shell"><div class="select__control"><div class="select__value-container"><div class="select__placeholder">Select...</div><div class="select__input-container"><input id="${id}" class="select__input" role="combobox" aria-autocomplete="list" type="text"></div></div></div>${menu}</div>`;
const COMPACT = (id, menu) => `<div class="select-shell"><div class="select__value-container"><input id="${id}" aria-label="${id}" role="combobox" aria-autocomplete="list" type="text"></div>${menu}</div>`;
const STALE = '<div class="select__menu" role="listbox"><div role="option">Male</div><div role="option">Female</div><div role="option">Decline To Self Identify</div></div>';
const OWN = '<div class="select__menu" role="listbox" hidden><div role="option">Yes</div><div role="option">No</div></div>';

test("combobox: the option search is scoped to the control's own menu, never a list another control left open", async () => {
  for (const layout of [
    `<div class="field">${SHELL("visa", "Do you need sponsorship?", OWN)}</div><div class="field">${SHELL("gender", "Gender", STALE)}</div>`,
    `<div class="row">${SHELL("visa", "Do you need sponsorship?", OWN)}${SHELL("gender", "Gender", STALE)}</div>`,
    `<div class="row">${COMPACT("visa", OWN)}${COMPACT("gender", STALE)}</div>`,
  ]) {
    const { doc, dom, env } = twoSelects(layout);
    reactSelect(doc, "visa");
    const scan = scanFields(doc, dom);
    const visa = scan.lookup.get("id:visa");
    assert.equal(visa.record.kind, "select");
    assert.deepEqual(ns.fill.visibleOptions(doc.getElementById("visa"), dom).map((o) => o.textContent), [], "the other control's open list is not this control's");
    const res = await fillCombobox(visa, "No", env, dom);
    assert.equal(res.status, "filled", res.reason);
    assert.equal(comboDisplay(doc.getElementById("visa")), "No");
  }
});

test("combobox: a menu rendered elsewhere on the page counts only through aria-controls or as the one unowned listbox", async () => {
  const { doc, dom } = twoSelects(`${SHELL("visa", "Do you need sponsorship?")}<div id="portal"><div role="listbox"><div role="option">Yes</div><div role="option">No</div></div></div>`);
  const input = doc.getElementById("visa");
  assert.deepEqual(ns.fill.visibleOptions(input, dom).map((o) => o.textContent), ["Yes", "No"]);
  const stale = twoSelects(`${SHELL("visa", "Do you need sponsorship?")}${SHELL("gender", "Gender", STALE)}`);
  assert.deepEqual(ns.fill.visibleOptions(stale.doc.getElementById("visa"), stale.dom).map((o) => o.textContent), []);
});

// A react-select whose options load as you type, in a frame without focus: ArrowDown opens an empty menu (aria-expanded true),
// typing into the open menu renders the matching items on the next task, typing into a closed one does nothing, clearing the
// text keeps the last items on show, blur does nothing, Escape closes (unless escapeCloses is false), a click on an option picks it.
function searchSelect(doc, inputId, items, { portal = null, escapeCloses = true } = {}) {
  const input = doc.getElementById(inputId);
  const shell = input.closest(".select-shell");
  const listId = `${inputId}-listbox`;
  const menu = () => doc.getElementById(listId);
  const close = () => {
    menu()?.remove();
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-controls");
  };
  const choose = (text) => {
    const vc = shell.querySelector(".select__value-container");
    vc.querySelector(".select__placeholder")?.remove();
    const d = doc.createElement("div");
    d.setAttribute("class", "select__single-value");
    d.textContent = text;
    vc.insertBefore(d, vc.children[0] ?? null);
    input.value = "";
    close();
  };
  const render = (texts) => {
    menu()?.remove();
    const box = doc.createElement("div");
    box.setAttribute("role", "listbox");
    box.setAttribute("id", listId);
    texts.forEach((t, i) => {
      const o = doc.createElement("div");
      o.setAttribute("role", "option");
      o.setAttribute("class", i === 0 ? "select__option select__option--is-focused" : "select__option");
      o.textContent = t;
      o.addEventListener("click", () => choose(t));
      box.appendChild(o);
    });
    (portal ? doc.getElementById(portal) : shell).appendChild(box);
    input.setAttribute("aria-expanded", "true");
    input.setAttribute("aria-controls", listId);
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && !menu()) setImmediate(() => render([]));
    if (e.key === "Escape" && escapeCloses) close();
  });
  input.addEventListener("input", () => {
    const q = input.value.toLowerCase();
    if (menu() && q) setImmediate(() => render(items.filter((t) => t.toLowerCase().includes(q))));
  });
  return input;
}

const GENDER_MENU = '<div class="select__menu" role="listbox" hidden><div role="option">Male</div><div role="option">Female</div><div role="option">Decline To Self Identify</div></div>';
const TOWNS = ["Springfield, Illinois, United States", "Springfield, Missouri, United States", "Springfield, Ontario, Canada"];
const PLACE = { city: "Springfield", country: "United States" };
const AMBIGUOUS_PLACE = "More than one place matches your city: add your state or region to your answers.";

function embeddedForm({ escapeCloses = true } = {}) {
  const doc = parseHTML(`<!doctype html><html><body><form>${SHELL("candidate-location", "Location (City)")}${SHELL("gender", "Gender", GENDER_MENU)}
    <button type="submit">Submit application</button></form><div id="portal"></div></body></html>`);
  const dom = makeDom(doc);
  const location = searchSelect(doc, "candidate-location", TOWNS, { portal: "portal", escapeCloses });
  reactSelect(doc, "gender", { frameFocused: false });
  const scan = scanFields(doc, dom);
  return { doc, dom, env: makeEnv(doc), location, entry: (ref) => scan.lookup.get(ref) };
}

test("embedded frame: a failed location choice is typed after the menu opened, then cleared and closed with Escape; the next dropdown finds its own options", async () => {
  const { doc, dom, env, location, entry } = embeddedForm();
  const loc = await fillCombobox(entry("id:candidate-location"), "Springfield", env, dom, PLACE);
  assert.deepEqual([loc.status, loc.reason], ["unconfirmed", AMBIGUOUS_PLACE]);
  assert.ok(env.log.findIndex((x) => x[0] === "set") > env.log.findIndex((x) => x[0] === "keydown"), "typed only after the menu opened");
  assert.equal(location.value, "", "the typed text is cleared");
  assert.equal(location.getAttribute("aria-expanded"), "false", "the menu is closed although blur does nothing here");
  assert.equal(doc.querySelectorAll('[role="listbox"]').length, 1, "only the gender menu, still hidden, is left");
  const gender = await fillCombobox(entry("id:gender"), "Decline To Self Identify", env, dom);
  assert.equal(gender.status, "filled", gender.reason);
  assert.equal(comboDisplay(doc.getElementById("gender")), "Decline To Self Identify");
});

function townForm(towns) {
  const doc = parseHTML(`<!doctype html><html><body><form>${SHELL("candidate-location", "Location (City)")}<button type="submit">Submit application</button></form></body></html>`);
  const dom = makeDom(doc);
  searchSelect(doc, "candidate-location", towns);
  return { doc, dom, entry: scanFields(doc, dom).lookup.get("id:candidate-location") };
}

async function pickTown(towns, context) {
  const { doc, dom, entry } = townForm(towns);
  const res = await fillCombobox(entry, "Springfield", makeEnv(doc), dom, context);
  return [res.status, res.status === "filled" ? comboDisplay(doc.getElementById("candidate-location")) : res.reason];
}

test("location tie-break: the profile region picks one of several same-name towns, by its name or its state code", async () => {
  assert.deepEqual(await pickTown(TOWNS, { ...PLACE, region: "IL" }), ["filled", "Springfield, Illinois, United States"]);
  assert.deepEqual(await pickTown(TOWNS, { ...PLACE, region: "Missouri" }), ["filled", "Springfield, Missouri, United States"]);
  const coded = ["Springfield, IL, USA", "Springfield, MO, USA", "Springfield, ON, Canada"];
  assert.deepEqual(await pickTown(coded, { ...PLACE, region: "Illinois" }), ["filled", "Springfield, IL, USA"]);
  assert.deepEqual(await pickTown(coded, { city: "Springfield", country: "Canada", region: "Ontario" }), ["filled", "Springfield, ON, Canada"]);
});

test("location tie-break: never first-wins, with or without a region", async () => {
  assert.deepEqual(await pickTown(TOWNS, PLACE), ["unconfirmed", AMBIGUOUS_PLACE]);
  const counties = ["Springfield, Clark County, Illinois, United States", "Springfield, Sangamon County, Illinois, United States"];
  assert.deepEqual(await pickTown(counties, { ...PLACE, region: "IL" }), ["unconfirmed", "More than one place matches your city and region."]);
  assert.deepEqual(await pickTown(TOWNS, { ...PLACE, region: "Ohio" }), ["unconfirmed", "No option matched."]);
  assert.deepEqual(await pickTown(["Springfield, Ontario, Canada", "Springfield, USA"], { ...PLACE, region: "Illinois" }),
    ["filled", "Springfield, USA"], "the region only breaks a tie the country leaves");
});

test("embedded frame: a menu that will not close is pressed twice, reported, and never read as another control's options", async () => {
  const { doc, dom, env, location, entry } = embeddedForm({ escapeCloses: false });
  const loc = await fillCombobox(entry("id:candidate-location"), "Springfield", env, dom, PLACE);
  assert.equal(loc.status, "unconfirmed");
  assert.equal(doc.events.filter((e) => e.type === "keydown" && e.event.key === "Escape" && e.target === location).length, 2);
  assert.equal(location.getAttribute("aria-expanded"), "true");
  assert.deepEqual(ns.fill.visibleOptions(doc.getElementById("gender"), dom).map((o) => o.textContent), [], "the location list is not the gender list");
  const gender = await fillCombobox(entry("id:gender"), "Decline To Self Identify", env, dom);
  assert.equal(gender.status, "filled", gender.reason);
});

test("combobox: options that load as you type are typed for with the first three letters once the menu is open", async () => {
  const doc = parseHTML(`<!doctype html><html><body><form>${SHELL("degree", "Degree")}<button type="submit">Submit application</button></form></body></html>`);
  const dom = makeDom(doc);
  const env = makeEnv(doc);
  searchSelect(doc, "degree", ["Bachelor's Degree", "Master's Degree", "Doctorate"]);
  const entry = scanFields(doc, dom).lookup.get("id:degree");
  assert.equal(entry.record.kind, "text");
  const res = await fillCombobox(entry, "Bachelor's Degree", env, dom);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(doc.getElementById("degree")), "Bachelor's Degree");
  assert.deepEqual(env.log.filter((x) => x[0] === "set").map((x) => x[2]), ["Bac"]);
});

test("phone country picker: a control that shows only the dial code or marks the option selected is confirmed; other controls stay strict", async () => {
  const phoneMenu = '<div class="select__menu" role="listbox" hidden><div role="option">United States +1</div><div role="option">Canada +1</div><div role="option">India +91</div></div>';
  const page = () => twoSelects(SHELL("phone-country", "Country", phoneMenu));
  const dial = page();
  reactSelect(dial.doc, "phone-country", { shows: (t) => t.match(/\+\d+/)[0] });
  const res = await fillCombobox(scanFields(dial.doc, dial.dom).lookup.get("id:phone-country"), "United States", dial.env, dial.dom);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(dial.doc.getElementById("phone-country")), "+1");
  const flag = page();
  reactSelect(flag.doc, "phone-country", { shows: () => "" });
  assert.equal((await fillCombobox(scanFields(flag.doc, flag.dom).lookup.get("id:phone-country"), "India", flag.env, flag.dom)).status, "filled");

  const plainMenu = '<div class="select__menu" role="listbox" hidden><div role="option">United States</div><div role="option">Canada</div></div>';
  const strict = twoSelects(SHELL("country", "Country", plainMenu));
  reactSelect(strict.doc, "country", { shows: () => "US" });
  const no = await fillCombobox(scanFields(strict.doc, strict.dom).lookup.get("id:country"), "United States", strict.env, strict.dom);
  assert.deepEqual([no.status, no.reason], ["unconfirmed", "The choice did not stick."], "aria-selected alone never confirms a non-phone control");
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
  const d = setup("combobox");
  reactSelect(d.doc, "country", { clickWorks: false, enterWorks: true, marksFocus: false });
  const unseen = await fillCombobox(d.entry("id:country"), "Ireland", d.env, d.dom);
  assert.deepEqual([unseen.status, unseen.reason], ["unconfirmed", "The choice did not stick."]);
  assert.ok(!d.doc.events.some((e) => e.type === "keydown" && e.event.key === "Enter"), "no Enter without a focused option shown by the page");
  assert.equal(comboDisplay(d.doc.getElementById("country")), "", "nothing was committed blind");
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

async function pickPlace(towns, context) {
  const { doc, dom, entry } = townForm(towns);
  const res = await fillCombobox(entry, context.city, makeEnv(doc), dom, context);
  return res.status === "filled" ? comboDisplay(doc.getElementById("candidate-location")) : "";
}

test("location: a lone suggestion naming another country, its state, or nothing of the profile's region is never clicked", async () => {
  const UK = { city: "London", region: "", country: "United Kingdom" };
  for (const [towns, context] of [
    [["London, ON, Canada"], UK],
    [["London, Ontario"], { ...UK, region: "England" }],
    [["Melbourne, FL"], { city: "Melbourne", region: "Victoria", country: "Australia" }],
    [["Melbourne, FL, USA"], { city: "Melbourne", region: "Victoria", country: "Australia" }],
    [["Newcastle, NSW", "Newcastle upon Tyne, England"], { city: "Newcastle", region: "", country: "United Kingdom" }],
    [["Hyderabad, Sindh, Pakistan"], { city: "Hyderabad", region: "Telangana", country: "India" }],
    [["Hyderabad, Sindh, PK"], { city: "Hyderabad", region: "", country: "India" }],
    [["Hyderabad, Sindh"], { city: "Hyderabad", region: "Telangana", country: "India" }],
    [["Newcastle, Tyne and Wear"], { city: "Newcastle", region: "New South Wales", country: "Australia" }],
    [["Birmingham, West Midlands"], { city: "Birmingham", region: "Alabama", country: "United States" }],
    [["Birmingham, AL", "Birmingham, West Midlands"], { city: "Birmingham", region: "Alabama", country: "United States" }],
  ]) assert.equal(await pickPlace(towns, context), "", JSON.stringify([towns, context]));
});

test("location: a lone suggestion in the person's own country or region is still taken", async () => {
  for (const [towns, context] of [
    [["Toronto, ON, Canada"], { city: "Toronto", region: "", country: "Canada" }],
    [["Toronto, ON, CA"], { city: "Toronto", region: "Ontario", country: "Canada" }],
    [["Pune"], { city: "Pune", region: "Maharashtra", country: "India" }],
    [["Belfast, Northern Ireland"], { city: "Belfast", region: "", country: "United Kingdom" }],
    [["Birmingham, West Midlands"], { city: "Birmingham", region: "", country: "United Kingdom" }],
    [["Hyderabad, Pakistan", "Hyderabad, Telangana, IN"], { city: "Hyderabad", region: "", country: "India" }],
  ]) assert.equal(await pickPlace(towns, context), towns.at(-1), JSON.stringify([towns, context]));
});

test("location: with no region, a lone suggestion must name the country or one of its known regions", async () => {
  for (const [towns, context] of [
    [["Hyderabad, Sindh"], { city: "Hyderabad", region: "", country: "India" }],
    [["Cambridge, Waikato"], { city: "Cambridge", region: "", country: "United Kingdom" }],
    [["Hamilton, Waikato"], { city: "Hamilton", region: "", country: "Canada" }],
    [["Hamilton, Bermuda"], { city: "Hamilton", region: "", country: "Canada" }],
    [["Paris, Île-de-France"], { city: "Paris", region: "", country: "United States" }],
    [["Kochi, Kochi"], { city: "Kochi", region: "", country: "India" }],
    [["Glasgow, England"], { city: "Glasgow", region: "Scotland", country: "United Kingdom" }],
    [["Cardiff, Scotland"], { city: "Cardiff", region: "Wales", country: "United Kingdom" }],
    [["Frankfurt (Oder), Brandenburg, Germany"], { city: "Frankfurt", region: "", country: "Germany" }],
    [["Frankfurt am Main, Brandenburg, Germany"], { city: "Frankfurt", region: "Hesse", country: "Germany" }],
  ]) assert.equal(await pickPlace(towns, context), "", JSON.stringify([towns, context]));
  for (const [towns, context] of [
    [["Hyderabad, TS, IN"], { city: "Hyderabad", region: "", country: "India" }],
    [["Portland, Oregon"], { city: "Portland", region: "", country: "United States" }],
    [["Paris, Île-de-France, France"], { city: "Paris", region: "", country: "France" }],
    [["Newport, Isle of Wight, England", "Newport, Wales"], { city: "Newport", region: "Wales", country: "United Kingdom" }],
    [["Glasgow, Scotland"], { city: "Glasgow", region: "Scotland", country: "United Kingdom" }],
    [["Frankfurt (Oder), Brandenburg, Germany", "Frankfurt am Main, Hessen, Germany"], { city: "Frankfurt", region: "Hesse", country: "Germany" }],
    [["Frankfurt (Oder), Brandenburg, Germany", "Frankfurt am Main, Hessen, Germany"], { city: "Frankfurt", region: "", country: "Germany" }],
    [["Frankfurt (Oder), BB, DE", "Frankfurt am Main, HE, DE"], { city: "Frankfurt", region: "Hessen", country: "Germany" }],
    [["Halle, NW, Germany", "Halle, ST, Germany"], { city: "Halle", region: "Saxony-Anhalt", country: "Germany" }],
    [["Munich, Bayern"], { city: "Munich", region: "Bavaria", country: "Germany" }],
  ]) assert.equal(await pickPlace(towns, context), towns.at(-1), JSON.stringify([towns, context]));
});

test("options: the UK's nations are distinct places, and German states answer to their codes", () => {
  const { samePlace, foreignPlace } = ns.options;
  assert.equal(samePlace("England", "Scotland"), false);
  assert.equal(samePlace("Wales", "Northern Ireland"), false);
  assert.equal(samePlace("England", "United Kingdom"), true);
  assert.equal(samePlace("SCT", "Scotland"), true);
  for (const [a, b] of [["HE", "Hesse"], ["Hessen", "Hesse"], ["BY", "Bavaria"], ["BW", "Baden-Württemberg"], ["NI", "Niedersachsen"],
    ["NW", "Nordrhein-Westfalen"], ["SN", "Sachsen"], ["ST", "Saxony-Anhalt"], ["Sachsen-Anhalt", "ST"], ["TH", "Thüringen"]]) {
    assert.equal(samePlace(a, b), true, `${a} / ${b}`);
  }
  assert.equal(foreignPlace("England", "United Kingdom", "Scotland"), true);
  assert.equal(foreignPlace("Scotland", "United Kingdom", "Scotland"), false);
  assert.equal(foreignPlace("England", "United Kingdom", ""), false);
});

test("options: foreignPlace knows country names and ISO codes, and the profile country settles a shared code", () => {
  const { foreignPlace, samePlace } = ns.options;
  for (const [text, country, want] of [
    [" PK", "India", true], [" Pakistan", "India", true], [" England", "Canada", true], [" Scotland", "Australia", true],
    [" NSW", "United Kingdom", true], [" OH", "Canada", true], [" Bavaria", "United States", true],
    [" West Midlands", "Australia", true], [" DEU", "India", true], [" CA", "India", true],
    [" CA", "Canada", false], [" CA", "United States", false], [" DE", "Germany", false], [" IN", "India", false],
    [" Northern Ireland", "United Kingdom", false], [" Bayern", "Germany", false], [" WA", "Australia", false],
    [" ON", "Canada", false], [" Sindh", "India", false],
  ]) assert.equal(foreignPlace(text, country), want, `${text} / ${country}`);
  assert.equal(samePlace(" CA", "Canada"), true);
  assert.equal(samePlace("Bayern", "Bavaria"), true);
});
