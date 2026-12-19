import test from "node:test";
import assert from "node:assert/strict";
import { makeDom, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { scanFields } = ns.scan;

const page = (body) => parseHTML(`<!doctype html><html><body><form>${body}<button type="submit">Submit application</button></form></body></html>`);
const labels = (doc) => Object.fromEntries(scanFields(doc, makeDom(doc)).records.map((r) => [r.ref, r.label]));

function attachShadow(host, html) {
  const root = host.ownerDocument.createElement("div");
  for (const c of [...parseHTML(html).children]) root.appendChild(c);
  host.shadowRoot = root;
  return root;
}

test("label cascade: a field with only a name is labelled from its name, split at camelCase and separators", () => {
  const got = labels(page('<input name="first_name"><input name="lastName"><input name="job-title">'));
  assert.deepEqual(got, { "name:first_name": "First name", "name:lastName": "Last name", "name:job-title": "Job title" });
});

test("label cascade: name tokens that almost every field shares say nothing and are dropped", () => {
  const got = labels(page(["firstName", "lastName", "emailAddress", "phoneNumber", "currentCompany"].map((n) => `<input name="applicant.${n}">`).join("")));
  assert.deepEqual(Object.values(got), ["First name", "Last name", "Email address", "Phone number", "Current company"]);
  const rails = labels(page([0, 1, 2, 3].map((i) => `<input name="job_application[answers_attributes][${i}][text_value]">`).join("")));
  assert.ok(Object.values(rails).every((l) => l === ""), "a name made only of shared tokens gives no label rather than a raw name");
});

test("label cascade: an example placeholder is not a label, a descriptive one is", () => {
  const got = labels(page('<input name="linkedin_profile" placeholder="e.g. linkedin.com/in/test-user"><input name="x9" placeholder="Your city"><input id="w" placeholder="Ex: https://example.com">'));
  assert.deepEqual(got, { "name:linkedin_profile": "Linkedin profile", "name:x9": "Your city", "id:w": "" }, "a one-letter id says nothing");
});

test("label cascade: the autocomplete token names a field the page left unlabelled", () => {
  const got = labels(page('<input name="f1" autocomplete="given-name"><input name="f2" autocomplete="section-a family-name"><input name="f3" autocomplete="tel"><input name="f4" autocomplete="address-level2">'));
  assert.deepEqual(Object.values(got), ["First name", "Last name", "Phone", "City"]);
});

test("label cascade: text just before the field and the table cell before it", () => {
  const got = labels(page(`<div>Phone number <input name="x1"></div>
    <table><tr><td>Current employer</td><td><input name="x2"></td></tr><tr><th>Notice period *</th><td><select name="x3"><option value="">-</option><option>30 days</option></select></td></tr></table>
    <p><span>Years of experience</span> <input name="x4"></p>`));
  assert.deepEqual(got, { "name:x1": "Phone number", "name:x2": "Current employer", "name:x3": "Notice period", "name:x4": "Years of experience" });
  const marked = page('<table><tr><th>Notice period *</th><td><input name="x3"></td></tr></table>');
  const req = scanFields(marked, makeDom(marked)).records[0];
  assert.equal(req.required, true, "a required mark in the cell counts");
});

test("label cascade: explicit labels still win and the label signal keeps only the page's own label", () => {
  const doc = page('<label for="e">Email</label><input id="e" name="applicant_email_field" autocomplete="email" placeholder="e.g. test@example.com">');
  const [r] = scanFields(doc, makeDom(doc)).records;
  assert.equal(r.label, "Email");
  const bare = page('<input name="applicant_email_field" placeholder="e.g. test@example.com">');
  const [b] = scanFields(bare, makeDom(bare)).records;
  assert.equal(b.label, "Applicant email field");
  assert.deepEqual([b.signals.label, b.signals.placeholder, b.signals.name], ["", "e.g. test@example.com", "applicant_email_field"]);
});

test("open shadow roots: fields inside web components are scanned, labelled and kept apart by ref", () => {
  const doc = page('<x-field id="host1"></x-field><x-wrap id="host2"></x-wrap><label for="plain">Plain</label><input id="plain">');
  attachShadow(doc.getElementById("host1"), '<label for="sh-email">Email *</label><input id="sh-email" type="email">');
  const inner = attachShadow(doc.getElementById("host2"), '<div><x-inner></x-inner></div>');
  attachShadow(inner.querySelector("x-inner"), '<label>Phone<input name="phone" type="tel" required></label>');
  const { records, lookup } = scanFields(doc, makeDom(doc));
  const by = Object.fromEntries(records.map((r) => [r.ref, r]));
  assert.deepEqual(Object.keys(by).sort(), ["id:plain", "id:sh-email", "name:phone"]);
  assert.deepEqual([by["id:sh-email"].label, by["id:sh-email"].required, by["id:sh-email"].type], ["Email", true, "email"]);
  assert.deepEqual([by["name:phone"].label, by["name:phone"].required], ["Phone", true]);
  assert.equal(lookup.get("name:phone").el.getAttribute("type"), "tel");
});

test("react-select's hidden required twin is never a second field", () => {
  const doc = page(`<label for="react-select-3-input" id="lbl">Country *</label><div class="select__control"><div class="select__value-container">
    <input id="react-select-3-input" role="combobox" aria-autocomplete="list" aria-labelledby="lbl" type="text"></div></div>
    <input required tabindex="-1" aria-hidden="true" class="select__required-input" value="" name="country">
    <input type="hidden" name="country" value="">`);
  const refs = scanFields(doc, makeDom(doc)).records.map((r) => r.ref);
  assert.deepEqual(refs, ["id:react-select-3-input"]);
});
