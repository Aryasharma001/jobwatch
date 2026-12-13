import test from "node:test";
import assert from "node:assert/strict";
import { loadFixture, makeDom, makeEnv, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { MAX_OPTIONS, comboDisplay, isEmpty, probeCombos, scanFields, scanForm } = ns.scan;
const { applyAction, fillCombobox, hasUserValue } = ns.fill;
const { isRequired } = ns.labels;

const byRef = (records, ref) => records.find((r) => r.ref === ref);
const later = () => new Promise((r) => setImmediate(r));

function openOnlySelects(doc) {
  for (const shell of doc.querySelectorAll(".select-shell")) {
    const input = shell.querySelector("input");
    const vc = shell.querySelector(".select__value-container");
    const entries = JSON.parse(shell.getAttribute("data-options") ?? "[]");
    const listId = `react-select-${input.id}-listbox`;
    const menu = () => shell.querySelector(".select__menu");
    const close = () => {
      menu()?.remove();
      input.removeAttribute("aria-controls");
      input.setAttribute("aria-expanded", "false");
      input.value = "";
    };
    const choose = (text) => {
      vc.querySelector(".select__single-value")?.remove();
      vc.querySelector(".select__placeholder")?.remove();
      const d = doc.createElement("div");
      d.setAttribute("class", "select__single-value");
      d.textContent = text;
      vc.insertBefore(d, vc.children[0] ?? null);
      close();
    };
    const open = () => {
      if (!entries.length || menu()) return;
      const m = doc.createElement("div");
      m.setAttribute("class", "select__menu");
      const list = doc.createElement("div");
      list.setAttribute("role", "listbox");
      list.setAttribute("id", listId);
      entries.forEach((t, i) => {
        const o = doc.createElement("div");
        o.setAttribute("role", "option");
        o.setAttribute("id", `${listId}-${i}`);
        o.textContent = t;
        o.addEventListener("click", () => choose(t));
        list.appendChild(o);
      });
      m.appendChild(list);
      shell.appendChild(m);
      input.setAttribute("aria-controls", listId);
      input.setAttribute("aria-expanded", "true");
    };
    input.addEventListener("mousedown", open);
    input.addEventListener("input", () => {
      open();
      const q = input.value.toLowerCase();
      for (const o of menu()?.querySelectorAll('[role="option"]') ?? []) o.hidden = !o.textContent.toLowerCase().includes(q);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        if (shell.getAttribute("data-mode") === "autoselect" && entries.length) choose(entries[0]);
        open();
      }
      if (e.key === "Escape") close();
    });
    input.addEventListener("blur", () => { if (menu()) close(); });
  }
}

function leverLocation(doc) {
  const input = doc.getElementById("location-input");
  const box = doc.getElementById(input.getAttribute("data-results"));
  const sel = doc.getElementById("selected-location");
  const all = JSON.parse(input.getAttribute("data-lever-locations"));
  const clear = () => { for (const c of [...box.children]) c.remove(); };
  input.addEventListener("keydown", () => {
    later().then(later).then(() => {
      clear();
      const q = input.value.toLowerCase();
      all.forEach((s, i) => {
        if (!q || !s.toLowerCase().includes(q)) return;
        const d = doc.createElement("div");
        d.setAttribute("class", "break-word dropdown-location");
        d.setAttribute("id", `location-${i}`);
        d.textContent = s;
        box.appendChild(d);
      });
    });
  });
  input.addEventListener("input", () => { sel.value = ""; });
  doc.addEventListener("mousedown", (e) => {
    if (!e.target.classList?.contains("dropdown-location")) return;
    input.value = e.target.textContent;
    sel.value = JSON.stringify({ name: e.target.textContent });
    clear();
  });
  input.addEventListener("blur", () => {
    if (box.children.length || !sel.value) {
      input.value = "";
      clear();
    }
  });
  return { input, sel };
}

function reactForm() {
  const doc = loadFixture("react_select.html");
  openOnlySelects(doc);
  const dom = makeDom(doc);
  const env = makeEnv(doc);
  return { doc, dom, env, wait: { waitFor: env.waitFor } };
}

test("closed react-select menus: the plain scan sees no options, the probing scan reads them and closes the menus", async () => {
  const { doc, dom, env, wait } = reactForm();
  const plain = scanFields(doc, dom).records;
  assert.deepEqual([byRef(plain, "id:question_1").kind, byRef(plain, "id:question_1").options], ["text", []]);

  const { records, lookup } = await scanForm(doc, dom, { env, wait });
  const sponsor = byRef(records, "id:question_1");
  assert.deepEqual([sponsor.kind, sponsor.type, sponsor.required], ["select", "combobox", true]);
  assert.deepEqual(sponsor.options, [{ value: "Yes", text: "Yes" }, { value: "No", text: "No" }]);
  assert.deepEqual(byRef(records, "id:gender").options.map((o) => o.text), ["Man", "Woman", "Non-binary", "I do not wish to answer"]);
  assert.equal(byRef(records, "id:country").kind, "select");

  assert.deepEqual([byRef(records, "id:question_2").kind, byRef(records, "id:question_2").options], ["text", []], "a menu that never opens stays text");
  assert.equal(byRef(records, "id:question_3").kind, "text", "a menu that committed a value while probing is not trusted");
  assert.deepEqual([byRef(records, "id:candidate-location").kind, byRef(records, "id:candidate-location").type], ["text", "combobox"]);
  assert.ok(!env.log.some((x) => x[1] === "candidate-location"), "the location type-ahead is never opened");

  assert.equal(doc.querySelectorAll('[role="listbox"]').length, 0, "every probed menu was closed");
  for (const ref of ["id:question_1", "id:gender", "id:country", "id:question_2"]) assert.ok(isEmpty(lookup.get(ref)), `${ref} has nothing selected`);
  assert.ok(env.log.some((x) => x[0] === "keydown" && x[1] === "question_1"));
  assert.ok(!env.log.some((x) => x[0] === "set"), "probing never types");
});

test("probed options survive a rescan without reopening, and a probed select fills through the open-only menu", async () => {
  const { doc, dom, env, wait } = reactForm();
  await scanForm(doc, dom, { env, wait });
  const opened = env.log.filter((x) => x[0] === "mousedown").length;
  const again = await scanForm(doc, dom, { env, wait });
  assert.equal(env.log.filter((x) => x[0] === "mousedown").length, opened, "no second probe");
  assert.equal(byRef(again.records, "id:question_1").kind, "select");
  const res = await fillCombobox(again.lookup.get("id:question_1"), "No", env, dom);
  assert.equal(res.status, "filled");
  assert.equal(comboDisplay(doc.getElementById("question_1")), "No");
});

test("probing is bounded by a total time budget and survives a page that throws", async () => {
  const { doc, dom, env, wait } = reactForm();
  let t = 0;
  const scan = scanFields(doc, dom);
  const found = await probeCombos(scan, dom, { env, wait, now: () => (t += 7000) });
  assert.equal(found, 1, "only the first combobox fits in the budget");
  assert.equal(env.log.filter((x) => x[0] === "mousedown").length, 1);

  const b = reactForm();
  b.doc.getElementById("question_1").addEventListener("mousedown", () => { throw new Error("page bug"); });
  const out = await scanForm(b.doc, b.dom, { env: b.env, wait: b.wait });
  assert.equal(byRef(out.records, "id:question_1").kind, "text");
  assert.equal(byRef(out.records, "id:gender").kind, "select");
  assert.equal((await probeCombos(scanFields(b.doc, b.dom), b.dom, {})), 0, "no env means no probing");
});

test("Lever location: scanned as a combobox, typed, the one fitting suggestion picked and kept after blur", async () => {
  const doc = loadFixture("lever_form.html");
  const dom = makeDom(doc);
  const { input, sel } = leverLocation(doc);
  const entry = scanFields(doc, dom).lookup.get("id:location-input");
  assert.deepEqual([entry.record.kind, entry.record.type], ["text", "combobox"]);
  assert.equal(comboDisplay(input), "", "the no-results notice is not a value");
  assert.equal(hasUserValue(entry), false);

  const env = makeEnv(doc);
  const res = await fillCombobox(entry, "Bengaluru", env, dom);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(input.value, "Bengaluru, Karnataka, India");
  assert.match(sel.value, /Bengaluru, Karnataka, India/);
  assert.ok(env.log.some((x) => x[0] === "keydown" && x[1] === "location-input"), "the search is started by a key event");
  assert.ok(env.log.some((x) => x[0] === "mousedown" && x[1] === "location-0"));

  const pune = await fillCombobox(entry, "Pune", makeEnv(doc), dom);
  assert.equal(pune.status, "filled");
  assert.equal(input.value, "Pune, Maharashtra, India");
});

test("Lever location: no suggestion or an ambiguous one is reported and the typed text is not left behind", async () => {
  const doc = loadFixture("lever_form.html");
  const dom = makeDom(doc);
  const { input, sel } = leverLocation(doc);
  const entry = scanFields(doc, dom).lookup.get("id:location-input");

  const none = await fillCombobox(entry, "Mumbai", makeEnv(doc), dom);
  assert.deepEqual([none.status, none.reason], ["unconfirmed", "No option list opened."]);
  assert.equal(input.value, "");

  const env = makeEnv(doc);
  const both = await fillCombobox(entry, "Karnataka", env, dom);
  assert.deepEqual([both.status, both.reason], ["unconfirmed", "More than one option matched."]);
  assert.ok(!env.log.some((x) => x[0] === "mousedown" && /^location-\d/.test(String(x[1]))), "no suggestion was clicked");
  assert.deepEqual([input.value, sel.value], ["", ""]);

  const gone = await fillCombobox(entry, "Chennai", makeEnv(doc), dom);
  assert.equal(gone.status, "unconfirmed");
});

test("Lever location: several towns of one name are refused without the profile place and resolved by city and country with it", async () => {
  const setupTowns = (towns) => {
    const doc = loadFixture("lever_form.html");
    doc.getElementById("location-input").setAttribute("data-lever-locations", JSON.stringify(towns));
    const dom = makeDom(doc);
    const { input } = leverLocation(doc);
    return { doc, dom, input, entry: scanFields(doc, dom).lookup.get("id:location-input") };
  };
  const towns = ["Springfield, Illinois, USA", "Springfield, Saint Elizabeth, Jamaica", "Springfield, Ontario, Canada"];
  const plain = setupTowns(towns);
  const bare = await fillCombobox(plain.entry, "Springfield", makeEnv(plain.doc), plain.dom);
  assert.deepEqual([bare.status, bare.reason], ["unconfirmed", "More than one option matched."]);
  assert.equal(plain.input.value, "");

  const placed = setupTowns(towns);
  const ctx = { env: makeEnv(placed.doc), dom: placed.dom, getFile: async () => null };
  const res = await applyAction({ action: "fill", value: "Springfield", context: { city: "Springfield", country: "United States" } }, placed.entry, ctx);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(placed.input.value, "Springfield, Illinois, USA", "United States matches USA through the name groups");

  const twoStates = setupTowns(["Springfield, Illinois, USA", "Springfield, Missouri, USA", "Springfield, Ontario, Canada"]);
  const still = await fillCombobox(twoStates.entry, "Springfield", makeEnv(twoStates.doc), twoStates.dom, { city: "Springfield", country: "United States" });
  assert.deepEqual([still.status, still.reason], ["unconfirmed", "More than one place matches your city: add your state or region to your answers."], "never first-wins");
  assert.equal(twoStates.input.value, "");

  const elsewhere = setupTowns(["Springfield, Saint Elizabeth, Jamaica", "Springfield, Ontario, Canada"]);
  const none = await fillCombobox(elsewhere.entry, "Springfield", makeEnv(elsewhere.doc), elsewhere.dom, { city: "Springfield", country: "United States" });
  assert.equal(none.status, "unconfirmed");
});

test("a 3,500 option select is capped at 300 with a truncated flag and the payload stays small", () => {
  const opts = Array.from({ length: 3500 }, (_, i) => `<option value="c${i}">Country number ${i} ${"x".repeat(i === 1 ? 200 : 0)}</option>`).join("");
  const doc = parseHTML(`<form><label for="nation">Nationality</label><select id="nation"><option value="">Select...</option>${opts}</select>
    <label for="short">Notice</label><select id="short"><option value="a">A</option></select></form>`);
  const { records } = scanFields(doc, makeDom(doc));
  const nation = byRef(records, "id:nation");
  assert.equal(nation.options.length, MAX_OPTIONS);
  assert.equal(nation.truncated, true);
  assert.deepEqual(nation.options[0], { value: "c0", text: "Country number 0" });
  assert.ok(nation.options[1].text.length <= 120 && nation.options[1].value === "c1");
  assert.equal("truncated" in byRef(records, "id:short"), false);
  assert.ok(JSON.stringify(records).length < 200_000);
});

test("many long selects are halved until the whole scan fits the request budget", () => {
  const long = (i, j) => `Option ${i}-${j} ${"lorem ipsum dolor ".repeat(8)}`;
  const selects = Array.from({ length: 12 }, (_, i) => `<label for="s${i}">Question ${i}</label><select id="s${i}">${Array.from({ length: 300 }, (_, j) => `<option value="v${i}-${j}-${"k".repeat(40)}">${long(i, j)}</option>`).join("")}</select>`).join("");
  const doc = parseHTML(`<form>${selects}</form>`);
  const { records } = scanFields(doc, makeDom(doc));
  assert.ok(JSON.stringify(records).length <= 200_000);
  assert.ok(records.some((r) => r.truncated === true));
  assert.ok(records.every((r) => r.options.length >= 20));
});

test("a lone consent box with a generic label carries the question wording, keeps its own text as the option, and is not ticked", async () => {
  const { doc, dom } = reactForm();
  const { records } = scanFields(doc, dom);
  const agree = byRef(records, "id:question_4");
  assert.equal(agree.label, "I consent to Acme Corp storing my application data for 12 months.");
  assert.deepEqual(agree.options, [{ value: "1", text: "I Agree" }]);
  assert.equal(agree.required, true);
  const ack = byRef(records, "name:cards[11111111-0000-4000-8000-000000000009][field0]");
  assert.equal(ack.label, "Please acknowledge that you have read the candidate privacy notice.");
  assert.deepEqual(ack.options, [{ value: "Acknowledged", text: "Acknowledged" }]);
  assert.equal(ack.required, true);
  assert.equal(doc.getElementById("question_4").checked, false);

  const lever = scanFields(loadFixture("lever_form.html"), dom).records;
  assert.match(byRef(lever, "name:consent[marketing]").label, /^Yes, Acme Corp can contact me/, "a specific label is kept");
});

test("lone consent boxes worded as a short agreement take the question from the card, the legend or the section; specific wording stays", () => {
  const card = (n, question, answer) => `<li class="application-question custom-question"><div><div class="application-label full-width multiple-select"><div class="text">${question}<span class="required">✱</span></div></div><div class="application-field full-width required-field"><ul data-qa="checkboxes"><li><label><input type="checkbox" name="cards[11111111-0000-4000-8000-00000000010${n}][field0]" value="${answer}" /><span class="application-answer-alternative">${answer}</span></label></li></ul></div></div></li>`;
  const doc = parseHTML(`<!doctype html><html><body><form><ul>
    ${card(1, "Please confirm you have read the applicant privacy notice.", "Yes, I agree")}
    ${card(2, "Do you accept the recruitment data policy?", "I have read and agree")}
    ${card(3, "Please acknowledge the background check notice.", "I acknowledge and agree.")}
    ${card(4, "Marketing", "I agree to receive marketing emails")}
    </ul>
    <div class="checkbox__wrapper"><fieldset><legend class="label">I consent to Acme Corp keeping my application on file.<span class="required">*</span></legend>
      <div class="checkbox__input"><input type="checkbox" id="question_7" name="question_7[]" value="1"><label for="question_7">Yes, I consent</label></div></fieldset></div>
    <div data-qa="consent-section"><h4>Data retention</h4><ul><li class="application-question"><div class="application-field full-width"><ul><li><label><input type="hidden" name="consent[store]" value="0"><input type="checkbox" name="consent[store]" value="1"><p class="application-answer-alternative">I understand</p></label></li></ul></div></li></ul></div>
    <button type="submit">Submit application</button></form></body></html>`);
  const { records } = scanFields(doc, makeDom(doc));
  const got = (ref) => [byRef(records, ref).label, byRef(records, ref).options.map((o) => o.text)];
  const ref = (n) => `name:cards[11111111-0000-4000-8000-00000000010${n}][field0]`;
  assert.deepEqual(got(ref(1)), ["Please confirm you have read the applicant privacy notice.", ["Yes, I agree"]]);
  assert.deepEqual(got(ref(2)), ["Do you accept the recruitment data policy?", ["I have read and agree"]]);
  assert.deepEqual(got(ref(3)), ["Please acknowledge the background check notice.", ["I acknowledge and agree."]]);
  assert.equal(byRef(records, ref(4)).label, "I agree to receive marketing emails", "a specific statement keeps its own wording");
  assert.deepEqual(got("id:question_7"), ["I consent to Acme Corp keeping my application on file.", ["Yes, I consent"]]);
  assert.deepEqual(got("name:consent[store]"), ["Data retention", ["I understand"]]);
  assert.ok([...doc.querySelectorAll('input[type="checkbox"]')].every((c) => !c.checked), "nothing is ticked");
});

test("required marks: Korean words, asterisk variants, required classes and aria-required", () => {
  const { doc, dom } = reactForm();
  const { records } = scanFields(doc, dom);
  const req = (ref) => byRef(records, ref).required;
  assert.deepEqual([req("id:ko-name"), req("id:ko-phone"), req("id:ko-mail"), req("id:ko-note")], [true, true, true, false]);
  assert.deepEqual([byRef(records, "id:ko-name").label, byRef(records, "id:ko-phone").label, byRef(records, "id:ko-mail").label], ["이름", "연락처", "이메일"]);
  assert.equal(req("id:star-op"), true);
  assert.equal(req("id:cls-field"), true, "required-field container");
  assert.equal(req("id:first_name"), true);
  assert.equal(req("id:gender"), false);
  assert.equal(req("id:country"), true, "an empty required-class mark drawn by CSS");
  assert.equal(isRequired({ classNames: ["label", "required"] }), true);
  assert.equal(isRequired({ classNames: ["not-required", "requiredness"] }), false);
});
