import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { fixturePath, loadFixture, makeDom, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { currentValue, isEmpty, labelSignals, nearbyLabel, requiredEmpty, scanFields, sectionOf, textOf } = ns.scan;

const FORMS = ["greenhouse_form", "ashby_form", "lever_form", "recruitee_form", "combobox", "radios", "honeypot", "consent", "dates"];
const KEYS = ["ref", "label", "signals", "kind", "type", "required", "options", "accept", "multiple"];
const SIGNAL_KEYS = ["label", "aria", "placeholder", "name", "id", "autocomplete", "legend", "section", "automation"];

function scan(name) {
  const doc = loadFixture(`${name}.html`);
  return { doc, ...scanFields(doc, makeDom(doc)) };
}

const byRef = (records, ref) => records.find((r) => r.ref === ref);

test("field records match the stored JSON snapshots", () => {
  for (const name of FORMS) {
    const { records, excluded } = scan(name);
    const actual = JSON.stringify({ records, excluded }, null, 2) + "\n";
    const path = fixturePath(`snapshots/${name}.json`);
    if (process.env.UPDATE_SNAPSHOTS === "1") writeFileSync(path, actual);
    assert.ok(existsSync(path), `missing snapshot ${name}.json (UPDATE_SNAPSHOTS=1 writes it)`);
    assert.equal(actual, readFileSync(path, "utf8"), `${name} snapshot differs (UPDATE_SNAPSHOTS=1 rewrites it)`);
  }
});

test("every record has exactly the contract keys and signals", () => {
  for (const name of FORMS) {
    for (const r of scan(name).records) {
      assert.deepEqual(Object.keys(r), KEYS, `${name} ${r.ref}`);
      assert.deepEqual(Object.keys(r.signals), SIGNAL_KEYS, `${name} ${r.ref}`);
      assert.ok(["text", "textarea", "select", "multiselect", "radio", "checkbox", "file", "date", "other"].includes(r.kind));
      for (const o of r.options) assert.deepEqual(Object.keys(o), ["value", "text"]);
    }
  }
});

test("label signals come from each source separately", () => {
  const doc = loadFixture("radios.html");
  const ctx = {
    byId: new Map([...doc.querySelectorAll("[id]")].map((e) => [e.id, e])),
    labelsFor: new Map([...doc.querySelectorAll("label[for]")].map((l) => [l.getAttribute("for"), l])),
  };
  const sig = (id) => labelSignals(doc.getElementById(id), ctx);
  assert.equal(sig("full-name").for, "Full name");
  assert.equal(sig("full-name").placeholder, "Jane Doe");
  assert.equal(sig("preferred").wrap, "Preferred name");
  assert.equal(sig("preferred").labels, "Preferred name", "element.labels includes the wrapping label");
  assert.equal(sig("pronoun").labelledby, "Pronouns you use");
  assert.equal(sig("github").ariaLabel, "GitHub profile URL");
  assert.equal(sig("portfolio").placeholder, "Portfolio link");
  assert.equal(sig("years").nearby, "Years of experience*");
  assert.equal(sig("full-name").nearby, "", "nearby text is only used when nothing better exists");
  const radio = doc.querySelector('input[name="sponsor"]');
  assert.equal(sig("office-blr").legend, "Which offices could you work from?");
  assert.equal(labelSignals(radio, ctx).legend, "Do you need visa sponsorship?*");
  assert.equal(sectionOf(doc.getElementById("office-pune")), "Work eligibility");
  assert.equal(sectionOf(doc.getElementById("full-name")), "About you");
});

test("label text skips option lists and inner controls", () => {
  const doc = loadFixture("lever_form.html");
  const label = doc.querySelector('select[name="eeo[gender]"]').closest("label");
  assert.equal(textOf(label), "Gender");
  assert.equal(nearbyLabel(doc.querySelector('input[name="cards[11111111-0000-4000-8000-000000000001][field0]"]')), "Current CTC✱");
});

test("record fields: kinds, options and signals on the recorded fixtures", () => {
  const gh = scan("greenhouse_form").records;
  assert.equal(byRef(gh, "id:first_name").required, true);
  assert.equal(byRef(gh, "id:first_name").label, "First Name");
  assert.equal(byRef(gh, "id:question_9000001").required, false);
  const gender = byRef(gh, "id:question_9000009");
  assert.deepEqual([gender.kind, gender.type], ["select", "combobox"]);
  assert.deepEqual(gender.options.map((o) => o.text), ["Man", "Woman", "Non-binary", "Prefer not to say"]);
  assert.deepEqual([byRef(gh, "id:candidate-location").kind, byRef(gh, "id:candidate-location").type], ["text", "combobox"]);

  const lever = scan("lever_form").records;
  assert.equal(byRef(lever, "name:eeo[gender]").signals.section, "U.S. Equal Employment Opportunity information");
  assert.deepEqual(byRef(lever, "name:cards[11111111-0000-4000-8000-000000000001][field1]").options[0], { value: "< 10 LPA", text: "< 10 LPA" });
  const visa = byRef(lever, "name:cards[11111111-0000-4000-8000-000000000002][field1]");
  assert.deepEqual([visa.kind, visa.multiple, visa.required], ["checkbox", true, true]);
  assert.deepEqual(visa.options.map((o) => o.text), ["Yes, I will need sponsorship", "No, I do not need sponsorship"]);
  assert.deepEqual(byRef(lever, "name:pronouns").options.map((o) => o.text), ["He/him", "Use name only"]);
  assert.ok(!lever.some((r) => r.signals.name === "h-captcha-response" || r.signals.name === "accountId"), "hidden inputs are never fields");

  const ashby = scan("ashby_form").records;
  const auth = byRef(ashby, "id:22222222-aaaa-bbbb-cccc-000000000001");
  assert.deepEqual([auth.kind, auth.type, auth.label], ["radio", "buttons", "Are you legally authorized to work in India?"]);
  assert.deepEqual(byRef(ashby, "id:33333333-aaaa-bbbb-cccc-000000000001").options.map((o) => o.value), ["Male", "Female", "Decline to self-identify"]);

  const rec = scan("recruitee_form").records;
  const radio = byRef(rec, "name:candidate.openQuestionAnswers.7900003.content");
  assert.equal(radio.label, "What is your notice period?");
  assert.equal(radio.required, true);
  assert.deepEqual(radio.options.map((o) => o.text), ["Immediately", "Up to 30 days", "More than 30 days"]);
  const consent = byRef(rec, "name:candidate.agreements.0.consent");
  assert.match(consent.label, /^We value your privacy/);
  assert.equal(consent.signals.legend, "Your personal data");
  assert.equal(byRef(rec, "id:input-candidate.cv-radix-:R4:").accept, "application/pdf");
  assert.equal(byRef(rec, "id:input-candidate.name-radix-:R1:").signals.autocomplete, "name");
});

test("automation signal: first present test id, value only, bounded", () => {
  const lever = scan("lever_form").records;
  assert.equal(byRef(lever, "name:name").signals.automation, "name-input");
  assert.equal(byRef(lever, "name:email").signals.automation, "email-input");
  const long = "x".repeat(300);
  const doc = parseHTML(`<form>
    <label for="a">Prénom</label><input id="a" type="text" autocomplete="given-name" data-qa="  first   name  " data-testid="other">
    <label for="b">Code</label><input id="b" type="text" data-testid="${long}">
    <label for="c">City</label><input id="c" type="text" data-qa="" data-field="city">
    <label for="d">Note</label><input id="d" type="text">
    <label>Office <select name="office" data-automation-id="office-select"><option value="1">Pune</option></select></label>
  </form>`);
  const r = scanFields(doc, makeDom(doc)).records;
  assert.deepEqual([byRef(r, "id:a").signals.automation, byRef(r, "id:a").signals.autocomplete], ["first name", "given-name"]);
  assert.equal(byRef(r, "id:b").signals.automation, "x".repeat(80));
  assert.equal(byRef(r, "id:c").signals.automation, "city");
  assert.equal(byRef(r, "id:d").signals.automation, "");
  assert.equal(byRef(r, "name:office").signals.automation, "office-select");
});

test("required detection: attribute, aria-required, star in label or legend", () => {
  const r = scan("radios").records;
  assert.equal(byRef(r, "id:full-name").required, true, "required attribute");
  assert.equal(byRef(r, "id:aria-req").required, true, "aria-required");
  assert.equal(byRef(r, "id:years").required, true, "star in a nearby label block");
  assert.equal(byRef(r, "id:notes").required, true, "(required) suffix");
  assert.equal(byRef(r, "name:sponsor").required, true, "star in the group legend");
  assert.equal(byRef(r, "name:office").required, false);
  assert.equal(byRef(r, "id:preferred").required, false);
});

test("radio groups with legends and aria radiogroups become one record each", () => {
  const r = scan("radios").records;
  const sponsor = byRef(r, "name:sponsor");
  assert.deepEqual(sponsor.options, [{ value: "yes", text: "Yes" }, { value: "no", text: "No" }]);
  assert.equal(sponsor.signals.legend, "Do you need visa sponsorship?");
  const relocate = byRef(r, "name:relocate");
  assert.equal(relocate.label, "Willing to relocate?");
  assert.equal(relocate.signals.aria, "Willing to relocate?");
  assert.equal(r.filter((x) => x.signals.name === "office").length, 1);
});

test("combobox records carry their option lists and multi-select flag", () => {
  const r = scan("combobox").records;
  assert.deepEqual(byRef(r, "id:country").options.map((o) => o.text), ["India", "Indonesia", "Ireland"]);
  assert.equal(byRef(r, "id:skills").kind, "multiselect");
  assert.equal(byRef(r, "id:skills").multiple, true);
  assert.equal(byRef(r, "id:city").kind, "text");
});

test("honeypots and hidden text inputs are never records", () => {
  const { records, excluded } = scan("honeypot");
  assert.deepEqual(records.map((r) => r.ref), ["id:email", "id:website", "id:cv", "id:agree"]);
  assert.deepEqual(excluded, [
    { ref: "id:hp_name", reason: "honeypot" },
    { ref: "id:contact_trap", reason: "honeypot" },
    { ref: "id:honeypot", reason: "honeypot" },
    { ref: "id:bot-check", reason: "honeypot" },
    { ref: "id:hidden-text", reason: "hidden" },
  ]);
});

test("split date inputs keep the shared legend as a separate signal", () => {
  const r = scan("dates").records;
  for (const ref of ["id:start-month", "id:start-day", "id:start-year"]) {
    assert.equal(byRef(r, ref).signals.legend, "Earliest start date");
    assert.equal(byRef(r, ref).required, true);
  }
  assert.deepEqual([byRef(r, "id:start-month").label, byRef(r, "id:start-day").label], ["Month", "Day"]);
  assert.deepEqual([byRef(r, "id:dob").kind, byRef(r, "id:dob").type], ["date", "date"]);
});

test("live values: empty detection per kind", () => {
  const { doc, records, lookup } = scan("greenhouse_form");
  const empty = () => requiredEmpty({ records, lookup }).map((r) => r.ref);
  assert.equal(empty().length, records.filter((r) => r.required).length);
  doc.getElementById("first_name").value = "Test";
  assert.ok(!empty().includes("id:first_name"));
  const vc = doc.getElementById("question_9000005").parentElement;
  const chosen = doc.createElement("div");
  chosen.setAttribute("class", "select__single-value");
  chosen.textContent = "Yes";
  vc.insertBefore(chosen, doc.getElementById("question_9000005"));
  assert.deepEqual(currentValue(lookup.get("id:question_9000005")), ["Yes"]);
  assert.ok(!empty().includes("id:question_9000005"));
  doc.getElementById("resume").files = [{ name: "cv.pdf" }];
  assert.ok(!isEmpty(lookup.get("id:resume")));

  const rad = scan("radios");
  assert.deepEqual(currentValue(rad.lookup.get("name:relocate")), ["1"], "checked attribute counts");
  assert.ok(isEmpty(rad.lookup.get("name:sponsor")));
  const combo = scan("combobox");
  assert.ok(isEmpty(combo.lookup.get("id:country")), "a placeholder is not a value");
});
