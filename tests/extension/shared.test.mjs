import test from "node:test";
import assert from "node:assert/strict";
import { ns } from "./_ns.mjs";

const { collapse, foldText, hasRequiredMarker, isRequired, looseEqual, normalizeLabel, sameText } = ns.labels;
const { DENIED_BRANDS, isDeniedHost } = ns.denylist;
const { acceptsFile, classify, exclusionReason, isHoneypot, makeRef, orderActions, pickFileInput } = ns.fields;
const { JOBWATCH_ORIGINS, MSG, RUN_END, STAGES, cleanReport, routeFor } = ns.messages;

test("labels: whitespace and required markers are normalised", () => {
  assert.equal(collapse("  First\n\tName  "), "First Name");
  assert.equal(normalizeLabel("First Name*"), "First Name");
  assert.equal(normalizeLabel("Full name ✱"), "Full name");
  assert.equal(normalizeLabel("Phone number *"), "Phone number");
  assert.equal(normalizeLabel("Anything else? (required)"), "Anything else?");
  assert.equal(normalizeLabel("City:"), "City");
  assert.equal(normalizeLabel("Is a cover letter required"), "Is a cover letter required");
  assert.equal(hasRequiredMarker("Email<"), false);
  assert.equal(hasRequiredMarker("Email *"), true);
  assert.equal(hasRequiredMarker("Rate us 5* or more"), false);
});

test("labels: text comparison folds case, accents and markers", () => {
  assert.ok(sameText("Bengaluru, Karnataka, India", "bengaluru,  karnataka, india"));
  assert.ok(sameText("Résumé*", "resume"));
  assert.ok(!sameText("", ""));
  assert.ok(!sameText("India", "Indonesia"));
  assert.equal(foldText("  Café "), "cafe");
  assert.ok(looseEqual("+91 98765-43210", "+919876543210"));
  assert.ok(!looseEqual("", ""));
});

test("labels: required comes from the attribute, aria-required or a trailing star", () => {
  assert.equal(isRequired({ requiredAttr: true }), true);
  assert.equal(isRequired({ ariaRequired: "true" }), true);
  assert.equal(isRequired({ ariaRequired: "false" }), false);
  assert.equal(isRequired({ labelTexts: ["", "Email *"] }), true);
  assert.equal(isRequired({ labelTexts: ["Email"] }), false);
  assert.equal(isRequired(), false);
});

test("deny list: refuses the listed sites on every subdomain and country domain", () => {
  const denied = [
    "https://www.linkedin.com/jobs/view/1", "linkedin.com", "https://in.indeed.com/viewjob?jk=1", "https://www.indeed.co.in/",
    "https://www.naukri.com/job", "https://www.glassdoor.co.in/job", "https://glassdoor.com", "https://www.instahyre.com/job",
    "https://wellfound.com/jobs", "https://cutshort.io/job/1", "https://lnkd.in/abc", "https://angel.co/company/x", "WWW.LINKEDIN.COM.",
  ];
  for (const u of denied) assert.equal(isDeniedHost(u), true, u);
  const allowed = [
    "https://boards.greenhouse.io/acme/jobs/1", "https://jobs.lever.co/acme/1", "https://jobs.ashbyhq.com/acme", "https://acme.recruitee.com/o/x",
    "https://notlinkedin.com/", "https://linkedinsights.example.com/", "https://careers.acme.example/indeedish",
  ];
  for (const u of allowed) assert.equal(isDeniedHost(u), false, u);
  assert.equal(isDeniedHost(""), true, "an unparsable host is refused");
  assert.equal(isDeniedHost("http://[bad"), true);
  assert.equal(DENIED_BRANDS.length, 7);
});

test("fields: classification by tag, type and role", () => {
  assert.deepEqual(classify({ tag: "textarea" }), { kind: "textarea", type: "textarea" });
  assert.deepEqual(classify({ tag: "select" }), { kind: "select", type: "select-one" });
  assert.deepEqual(classify({ tag: "select", multiple: true }), { kind: "multiselect", type: "select-multiple" });
  assert.deepEqual(classify({ tag: "input", type: "file" }), { kind: "file", type: "file" });
  assert.deepEqual(classify({ tag: "input", type: "date" }), { kind: "date", type: "date" });
  assert.deepEqual(classify({ tag: "input", type: "email" }), { kind: "text", type: "email" });
  assert.deepEqual(classify({ tag: "input", type: "password" }), { kind: "other", type: "password" });
  assert.deepEqual(classify({ tag: "input", type: "text", role: "combobox", hasOptions: true }), { kind: "select", type: "combobox" });
  assert.deepEqual(classify({ tag: "input", type: "text", role: "combobox", hasOptions: true, multiple: true }), { kind: "multiselect", type: "combobox" });
  assert.deepEqual(classify({ tag: "input", type: "text", ariaAutocomplete: "list" }), { kind: "text", type: "combobox" });
  assert.deepEqual(classify({ tag: "div" }), { kind: "other", type: "div" });
});

test("fields: honeypots need a trap name plus a hiding signal; plain hidden text inputs are excluded too", () => {
  assert.equal(exclusionReason({ name: "hp_email", visible: false }), "honeypot");
  assert.equal(exclusionReason({ name: "website_hp", tabindex: "-1" }), "honeypot");
  assert.equal(exclusionReason({ label: "Leave this field blank", offscreen: true }), "honeypot");
  assert.equal(exclusionReason({ name: "honeypot", ariaHidden: true }), "honeypot");
  assert.equal(exclusionReason({ name: "website" }), null, "a visible website field is a real question");
  assert.equal(exclusionReason({ name: "website", tabindex: "-1" }), null);
  assert.equal(exclusionReason({ name: "nickname", visible: false }), "hidden");
  assert.equal(exclusionReason({ name: "resume", kind: "file", visible: false, tabindex: "-1" }), null, "styled file inputs stay");
  assert.equal(exclusionReason({ name: "agree", kind: "checkbox", visible: false }), null);
  assert.equal(isHoneypot({ name: "bot_field", tabindex: "-1" }), true);
});

test("fields: refs are stable and unique", () => {
  const taken = new Set();
  const a = makeRef({ id: "email" }, taken);
  taken.add(a);
  assert.equal(a, "id:email");
  assert.equal(makeRef({ id: "email" }, taken), "id:email#2");
  assert.equal(makeRef({ group: true, name: "sponsor", id: "x" }), "name:sponsor");
  assert.equal(makeRef({ name: "phone" }), "name:phone");
  assert.equal(makeRef({ path: "0.1.2" }), "path:0.1.2");
});

test("fields: plan fills are ordered upload, text, select, choice and unknown refs or skips are dropped", () => {
  const records = [
    { ref: "a", kind: "checkbox" }, { ref: "b", kind: "text" }, { ref: "c", kind: "file" }, { ref: "d", kind: "select" }, { ref: "e", kind: "radio" }, { ref: "f", kind: "textarea" },
  ];
  const fills = [
    { ref: "a", action: "check", value: true }, { ref: "b", action: "fill", value: "x" }, { ref: "zz", action: "fill", value: "?" },
    { ref: "c", action: "upload" }, { ref: "d", action: "select", option_value: "1" }, { ref: "e", action: "skip" }, { ref: "f", action: "fill", value: "y" },
    { ref: "b", action: "explode" }, null,
  ];
  assert.deepEqual(orderActions(fills, records).map((x) => x.ref), ["c", "b", "f", "d", "a"]);
  assert.deepEqual(orderActions(undefined, records), []);
});

test("fields: file input choice refuses to guess between several inputs", () => {
  const one = [{ ref: "id:resume", kind: "file" }, { ref: "id:name", kind: "text" }];
  const two = [{ ref: "id:resume", kind: "file" }, { ref: "id:cover", kind: "file" }];
  assert.equal(pickFileInput(one, null).record.ref, "id:resume");
  assert.equal(pickFileInput(two, "id:cover").record.ref, "id:cover");
  const refused = pickFileInput(two, null);
  assert.equal(refused.record, null);
  assert.match(refused.reason, /More than one file input/);
  assert.equal(pickFileInput([], null).record, null);
});

test("fields: accept attribute matching", () => {
  assert.ok(acceptsFile("", { name: "a.docx", type: "" }));
  assert.ok(acceptsFile(".pdf,.doc", { name: "Resume.PDF", type: "application/pdf" }));
  assert.ok(acceptsFile("application/pdf", { name: "x", type: "application/pdf" }));
  assert.ok(acceptsFile("application/*", { name: "x", type: "application/msword" }));
  assert.ok(!acceptsFile("application/pdf", { name: "cv.docx", type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" }));
  assert.ok(!acceptsFile(".pdf", { name: "cv.txt", type: "text/plain" }));
});

test("messages: only our own extension may talk, content only from tabs, UI never from tabs", () => {
  const id = "ext-1";
  assert.equal(routeFor({ type: MSG.HELLO }, { id, tab: { id: 4 } }, id), "content");
  assert.equal(routeFor({ type: MSG.HELLO }, { id }, id), null);
  assert.equal(routeFor({ type: MSG.STATUS }, { id }, id), "ui");
  assert.equal(routeFor({ type: MSG.PAIR }, { id, tab: { id: 4 } }, id), null, "a content script cannot pair");
  assert.equal(routeFor({ type: MSG.STATUS }, { id: "other" }, id), null);
  assert.equal(routeFor({ type: "nope" }, { id }, id), null);
  assert.equal(routeFor(null, { id }, id), null);
  assert.equal(routeFor({ type: "ui:pause" }, { id }, id), null, "there is no pause and no skip");
  assert.equal(routeFor({ type: "ui:skip" }, { id }, id), null);
});

test("messages: bridge requests come only from the top frame of a jobwatch page, which is never a form to fill", () => {
  const id = "ext-1";
  const page = (url, extra = {}) => ({ id, tab: { id: 4 }, frameId: 0, url, origin: new URL(url).origin, ...extra });
  assert.deepEqual(JOBWATCH_ORIGINS, ["http://127.0.0.1:8765", "http://localhost:8765"]);
  for (const type of [MSG.BRIDGE_HELLO, MSG.BRIDGE_ASSIST, MSG.BRIDGE_PAIR]) {
    assert.equal(routeFor({ type }, page("http://127.0.0.1:8765/jobs/1"), id), "bridge", type);
    assert.equal(routeFor({ type }, page("http://localhost:8765/"), id), "bridge", type);
    assert.equal(routeFor({ type }, page("http://localhost:8765/", { origin: undefined }), id), "bridge", "older Chrome gives no origin");
    for (const bad of [page("https://127.0.0.1:8765/"), page("http://127.0.0.1:8080/"), page("https://jobs.example.com/"), page("http://127.0.0.1:8765/", { frameId: 2 }),
      page("http://127.0.0.1:8765/", { origin: "https://jobs.example.com" }), page("http://127.0.0.1:8765/", { tab: undefined }), page("http://127.0.0.1:8765/", { id: "x" })]) {
      assert.equal(routeFor({ type }, bad, id), null, JSON.stringify(bad));
    }
  }
  assert.equal(routeFor({ type: MSG.HELLO }, page("http://127.0.0.1:8765/"), id), null);
  assert.equal(routeFor({ type: MSG.REPORT }, page("http://localhost:8765/"), id), null);
});

test("messages: reports are cleaned to the contract shape", () => {
  assert.equal(cleanReport({ stage: "bogus" }), null);
  assert.equal(cleanReport({ stage: "submitted" }), null, "the extension never submits, so it has no such stage");
  assert.equal(cleanReport({ stage: "closed" }), null, "only the worker reports a closed tab");
  assert.deepEqual(STAGES, ["opened", "filled", "needs_human", "failed", "submitted_by_you", "confirmed"]);
  assert.deepEqual(RUN_END, ["filled", "needs_human", "failed"]);
  const r = cleanReport({ stage: "filled", note: "x".repeat(3000), confirmation: true, detail: { filled: 3, unconfirmed: [1], missing: "no" } });
  assert.equal(r.note.length, 2000);
  assert.equal("confirmation" in r, false);
  assert.deepEqual(r.detail, { filled: 3, unconfirmed: ["1"], missing: [] });
  assert.equal(cleanReport({ stage: "empty" }).stage, "empty");
});

test("messages: the confirmation proof is flattened and capped", () => {
  const r = cleanReport({ stage: "confirmed", proof: { text: `Thank   you\n${"x".repeat(900)}`, url: `https://x.example/${"p".repeat(900)}` } });
  assert.equal(r.proof.text.length, 300);
  assert.ok(r.proof.text.startsWith("Thank you x"));
  assert.equal(r.proof.url.length, 500);
  assert.deepEqual(cleanReport({ stage: "failed" }).proof, { text: "", url: "" });
});
