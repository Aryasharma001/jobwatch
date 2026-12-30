import test from "node:test";
import assert from "node:assert/strict";
import { FakeEvent, FakeFile, loadFixture, makeDom, makeEnv, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { runApply } = ns.run;

const R = {
  name: "id:input-candidate.name-radix-:R1:",
  email: "id:input-candidate.email-radix-:R2:",
  phone: "id:input-candidate.phone-radix-:R3:",
  cv: "id:input-candidate.cv-radix-:R4:",
  auth: "name:candidate.openQuestionAnswers.7900001.flag",
  source: "id:input-candidate.openQuestionAnswers.7900002.content-radix-:R7:",
  notice: "name:candidate.openQuestionAnswers.7900003.content",
  city: "id:input-candidate.openQuestionAnswers.7900004.content-radix-:R9:",
  office: "name:candidate.openQuestionAnswers.7900005.flag",
  consent: "name:candidate.agreements.0.consent",
};

const FULL_FILLS = [
  { ref: R.name, action: "fill", value: "Test User", source: "profile", confidence: 1 },
  { ref: R.email, action: "fill", value: "test@example.com", source: "profile", confidence: 1 },
  { ref: R.phone, action: "fill", value: "+91 98765 43210", source: "profile", confidence: 1 },
  { ref: R.cv, action: "upload", source: "resume", confidence: 1 },
  { ref: R.auth, action: "select", option_value: "true", source: "answers", confidence: 1 },
  { ref: R.source, action: "fill", value: "Company website", source: "answers", confidence: 0.9 },
  { ref: R.notice, action: "select", option_value: "Up to 30 days", source: "answers", confidence: 1 },
  { ref: R.city, action: "fill", value: "Bengaluru", source: "profile", confidence: 1 },
  { ref: R.office, action: "select", option_value: "true", source: "answers", confidence: 1 },
  { ref: R.consent, action: "check", value: true, source: "consent", confidence: 1 },
];

function harness(doc, { plans, href = "https://acme.recruitee.com/o/backend-engineer/c/new", file } = {}) {
  const dom = makeDom(doc);
  const env = makeEnv(doc);
  const reports = [];
  const learned = [];
  const planBodies = [];
  const queue = Array.isArray(plans) ? [...plans] : null;
  const rpc = {
    plan: async (body) => {
      planBodies.push(structuredClone(body));
      const p = queue ? queue.shift() : plans(body);
      return { fills: [], missing: [], verdict: "assist", reason: "", ...p };
    },
    resumeFile: async () => file ?? new FakeFile([new Uint8Array([1, 2, 3])], "Test_User_Resume.pdf", { type: "application/pdf" }),
    report: async (r) => reports.push(r),
    learn: async (answers, draft = false) => draft || learned.push(answers),
  };
  const wait = { settle: env.settle, waitFor: (check, ms) => env.waitFor(check, Math.min(ms, 300)) };
  const location = new URL(href);
  const run = () => runApply({ root: doc, dom, env, wait, rpc, location, job: { id: 41 } });
  return { dom, env, reports, learned, planBodies, run, final: () => reports.at(-1), clicks: () => env.log.filter((x) => x[0] === "click").map((x) => x[1]) };
}

function recruitee({ outcome = "success" } = {}) {
  const doc = loadFixture("recruitee_form.html");
  const submit = doc.querySelector('button[type="submit"]');
  submit.addEventListener("click", () => {
    if (outcome === "success") doc.getElementById("result").hidden = false;
    if (outcome === "captcha") doc.getElementById("captcha-frame").hidden = false;
  });
  return { doc, submit };
}

const APPLY_FILLS = [{ ref: "id:email", action: "fill", value: "test@example.com" }, { ref: "id:name", action: "fill", value: "Test User" }];
const later = () => new Promise((r) => setImmediate(r));
async function until(pred, rounds = 50) {
  for (let i = 0; i < rounds && !pred(); i++) await later();
  return pred();
}
const press = (el, init = {}) => el.dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true, ...init }));
// A site answers a Submit press after its own round trip, not inside the click.
function confirmsLater(doc, button, id = "result") {
  button.addEventListener("click", () => setImmediate(() => { doc.getElementById(id).hidden = false; }));
}

test("fill only: plan, fill every field, re-scan, report filled, and never press Submit", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS }] });
  await h.run();
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  assert.equal(h.final().detail.filled, 10);
  assert.equal(h.final().note, "Filled 10 field(s).");
  assert.equal(h.planBodies.length, 1);
  const body = h.planBodies[0];
  assert.deepEqual(Object.keys(body), ["job_id", "url", "captcha", "code_gate", "fields"]);
  assert.equal(body.fields.length, 11);
  assert.equal(doc.getElementById("input-candidate.email-radix-:R2:").value, "test@example.com");
  assert.equal(doc.getElementById("input-candidate.cv-radix-:R4:").files[0].name, "Test_User_Resume.pdf");
  assert.equal(doc.querySelector('input[value="Up to 30 days"]').checked, true);
  const touched = h.env.log.map((x) => x[1]);
  assert.ok(touched.indexOf("input-candidate.cv-radix-:R4:") < touched.indexOf("input-candidate.name-radix-:R1:"), "the resume goes first");
  assert.ok(!h.clicks().includes("button"), "Submit is the person's");
  assert.equal(doc.getElementById("result").hidden, true);
});

test("a plan that still says submit_allowed true is never obeyed", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, verdict: "auto", submit_allowed: true }] });
  await h.run();
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  assert.deepEqual(h.clicks().filter((c) => c === "button"), []);
});

test("missing answers are listed for the person in the hand-over note", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.slice(0, 3), missing: [{ ref: R.notice, label: "What is your notice period?", category: "custom" }] }] });
  await h.run();
  assert.equal(h.final().stage, "filled");
  assert.match(h.final().note, /Needs your answer: What is your notice period\?/);
  assert.doesNotMatch(h.final().note, /submit/i);
});

test("an emailed-code step or CAPTCHA visible before filling stops everything", async () => {
  for (const id of ["code-step", "captcha-frame"]) {
    const { doc } = recruitee();
    doc.getElementById(id).hidden = false;
    const h = harness(doc, { plans: [{ fills: FULL_FILLS }] });
    await h.run();
    assert.equal(h.planBodies.length, 0, id);
    assert.deepEqual(h.reports.map((r) => r.stage), ["needs_human"], id);
    assert.equal(h.env.log.filter((x) => x[0] === "set").length, 0, `${id}: nothing was typed`);
  }
});

test("a value that does not stick and a field that throws are reported; the other fields are still filled", async () => {
  const { doc } = recruitee();
  const city = doc.getElementById("input-candidate.openQuestionAnswers.7900004.content-radix-:R9:");
  city.addEventListener("blur", () => { city.value = ""; });
  const h = harness(doc, { plans: [{ fills: FULL_FILLS }] });
  const setValue = h.env.setValue;
  h.env.setValue = (el, v) => {
    if (el.id === "input-candidate.email-radix-:R2:") throw new Error("secret internal failure at line 7");
    setValue(el, v);
  };
  await h.run();
  assert.equal(h.final().stage, "filled");
  assert.deepEqual([...h.final().detail.unconfirmed].sort(), ["Email address", "Where do you live?"]);
  assert.match(h.final().note, /Did not stick: /);
  assert.doesNotMatch(JSON.stringify(h.reports), /secret internal failure/);
  assert.equal(doc.getElementById("input-candidate.phone-radix-:R3:").value, "+91 98765 43210");
  assert.ok(!h.clicks().includes("button"));
});

test("a required field the plan left empty is named for the person", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.filter((f) => f.ref !== R.consent) }] });
  await h.run();
  assert.equal(h.final().stage, "filled");
  assert.match(h.final().note, /Needs your answer: .+/);
});

test("verdict alert: nothing is typed", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, verdict: "alert", reason: "Sensitive questions need you." }] });
  await h.run();
  assert.deepEqual(h.reports.map((r) => [r.stage, r.note]), [["needs_human", "Sensitive questions need you."]]);
  assert.equal(h.env.log.filter((x) => x[0] === "set" || x[0] === "click").length, 0);
});

test("fields the user already typed in are never overwritten", async () => {
  const { doc } = recruitee();
  doc.getElementById("input-candidate.name-radix-:R1:").value = "Typed By User";
  const h = harness(doc, { plans: [{ fills: FULL_FILLS }] });
  await h.run();
  assert.equal(doc.getElementById("input-candidate.name-radix-:R1:").value, "Typed By User");
  assert.equal(h.final().stage, "filled");
});

test("conditional fields revealed by an answer are planned in a second round, only the new ones", async () => {
  const doc = parseHTML(`<!doctype html><html><body><form>
    <div><label for="email">Email *</label><input id="email" type="email"></div>
    <div><label for="name">Full name</label><input id="name" type="text"></div>
    <fieldset><legend>Need sponsorship? *</legend><label><input type="radio" name="sp" value="yes">Yes</label><label><input type="radio" name="sp" value="no">No</label></fieldset>
    <div id="more" hidden><label for="visa">Which visa? *</label><input id="visa" type="text"></div>
    <button type="submit">Submit application</button></form><div id="ok" hidden>Thank you for applying!</div></body></html>`);
  doc.querySelector('input[value="yes"]').addEventListener("change", () => { doc.getElementById("more").hidden = false; });
  const h = harness(doc, {
    href: "https://careers.acme.example/apply",
    plans: [
      { fills: [{ ref: "id:email", action: "fill", value: "test@example.com" }, { ref: "name:sp", action: "select", option_value: "yes" }] },
      { fills: [{ ref: "id:visa", action: "fill", value: "H-1B" }] },
    ],
  });
  await h.run();
  assert.deepEqual(h.planBodies.map((b) => b.fields.map((f) => f.ref)), [["id:email", "id:name", "name:sp"], ["id:visa"]]);
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  assert.equal(doc.getElementById("ok").hidden, true);
});

test("a multi-step form: the step on show is filled and Next is left to the person", async () => {
  const doc = parseHTML(`<!doctype html><html><body><form>
    <div id="s1"><label for="email">Email *</label><input id="email" type="email"><div><label for="name">Full name</label><input id="name" type="text"></div><button type="button" id="next">Next</button></div>
    <div id="s2" hidden><label for="phone">Phone *</label><input id="phone" type="tel"><button type="submit">Submit</button></div>
    </form></body></html>`);
  const h = harness(doc, { href: "https://careers.acme.example/apply", plans: [{ fills: [{ ref: "id:email", action: "fill", value: "test@example.com" }] }] });
  await h.run();
  assert.deepEqual(h.clicks(), [], "neither Next nor Submit");
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  assert.equal(doc.getElementById("s2").hidden, true);
});

test("the person's own Submit press is reported once as submitted_by_you, then the page's confirmation as confirmed", async () => {
  const { doc, submit } = recruitee({ outcome: "none" });
  confirmsLater(doc, submit);
  const h = harness(doc, { plans: [{ fills: FULL_FILLS }] });
  await h.run();
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  press(submit);
  press(submit);
  assert.ok(await until(() => h.reports.some((r) => r.stage === "confirmed")));
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled", "submitted_by_you", "confirmed"]);
  assert.match(h.final().proof.text, /Thank you for applying/);
  assert.ok(h.final().proof.text.length <= 300);
  assert.ok(!h.clicks().includes("button"), "every Submit press was the person's");
});

test("a press with a visible required field still empty is not taken as sent; a later press is", async () => {
  const { doc, submit } = recruitee({ outcome: "none" });
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.filter((f) => f.ref !== R.name) }] });
  await h.run();
  press(submit);
  await until(() => false, 5);
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"], "the site would turn this one down");
  doc.getElementById("input-candidate.name-radix-:R1:").value = "Test User";
  press(submit);
  assert.ok(await until(() => h.reports.some((r) => r.stage === "submitted_by_you")));
});

test("an empty required field outside the pressed form never holds the press back", async () => {
  const doc = parseHTML(`<!doctype html><html><body><form id="alerts"><label for="kw">Keywords *</label><input id="kw" type="text" required>
    <button type="submit">Search</button></form>
    <form id="app"><label for="email">Email *</label><input id="email" type="email" required><label for="name">Full name *</label>
    <input id="name" type="text" required><button type="submit" id="go">Submit application</button></form></body></html>`);
  const h = harness(doc, { href: "https://careers.acme.example/apply", plans: [{ fills: APPLY_FILLS }] });
  await h.run();
  press(doc.getElementById("go"));
  assert.ok(await until(() => h.reports.some((r) => r.stage === "submitted_by_you")));
});

test("a confirmation seen after a press counts even when the press itself looked blocked", async () => {
  const { doc, submit } = recruitee({ outcome: "none" });
  confirmsLater(doc, submit);
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.filter((f) => f.ref !== R.name) }] });
  await h.run();
  press(submit);
  assert.ok(await until(() => h.reports.some((r) => r.stage === "confirmed")));
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled", "submitted_by_you", "confirmed"]);
});

test("Enter in a field submits with the form's submitter: that counts; a submit without one, or an untrusted one, does not", async () => {
  const { doc, submit } = recruitee({ outcome: "none" });
  const h = harness(doc, { plans: [{ fills: FULL_FILLS }] });
  await h.run();
  const form = submit.closest("form");
  form.dispatchEvent(new FakeEvent("submit", { bubbles: true, isTrusted: true }));
  form.dispatchEvent(new FakeEvent("submit", { bubbles: true, isTrusted: false, submitter: submit }));
  press(submit, { isTrusted: false });
  await until(() => false, 5);
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  form.dispatchEvent(new FakeEvent("submit", { bubbles: true, isTrusted: true, submitter: submit }));
  assert.ok(await until(() => h.reports.some((r) => r.stage === "submitted_by_you")));
});

test("Next, a newsletter form's button and other presses outside the application form are never taken for Submit", async () => {
  const doc = loadFixture("newsletter_decoy.html");
  const h = harness(doc, { href: "https://careers.acme.example/apply", plans: [{ fills: APPLY_FILLS }] });
  await h.run();
  assert.equal(h.final().stage, "filled");
  press(doc.getElementById("nl-submit"));
  const step = doc.createElement("button");
  step.setAttribute("type", "submit");
  step.textContent = "Next";
  doc.getElementById("apply-submit").parentElement.appendChild(step);
  press(step);
  await until(() => false, 5);
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  press(doc.getElementById("apply-submit"));
  assert.ok(await until(() => h.reports.some((r) => r.stage === "submitted_by_you")));
});

test("without a form element the press counts only inside the container of the application's fields", async () => {
  const doc = parseHTML(`<!doctype html><html><body>
    <div id="promo"><button type="button" id="promo-submit">Submit</button></div>
    <div id="app"><div><label for="email">Email *</label><input id="email" type="email"></div>
    <div><label for="name">Full name *</label><input id="name" type="text"></div>
    <button type="button" id="go">Submit application</button></div><div id="ok" hidden>Thank you for applying!</div></body></html>`);
  confirmsLater(doc, doc.getElementById("go"), "ok");
  const h = harness(doc, { href: "https://careers.acme.example/apply", plans: [{ fills: APPLY_FILLS }] });
  await h.run();
  press(doc.getElementById("promo-submit"));
  await until(() => false, 5);
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled"]);
  press(doc.getElementById("go"));
  assert.ok(await until(() => h.reports.some((r) => r.stage === "confirmed")));
  assert.ok(!h.clicks().includes("go"));
});

test("presses on a page with no application form are never recorded", async () => {
  const doc = parseHTML(`<!doctype html><html><body><main><p>Read about the role.</p><button type="button" id="apply">Apply</button></main></body></html>`);
  const h = harness(doc, { href: "https://careers.acme.example/jobs/1", plans: [] });
  await h.run();
  press(doc.getElementById("apply"));
  await until(() => false, 5);
  assert.ok(h.reports.every((r) => r.stage !== "submitted_by_you"));
});

test("an upload aimed at a non-file field is refused when several file inputs exist", async () => {
  const doc = loadFixture("greenhouse_form.html");
  const h = harness(doc, { href: "https://boards.greenhouse.io/acme/jobs/1", plans: [{ fills: [{ ref: "id:first_name", action: "upload" }] }] });
  await h.run();
  assert.equal(doc.getElementById("resume").files.length, 0);
  assert.equal(doc.getElementById("cover_letter").files.length, 0);
  assert.match(h.final().note, /Did not stick: Resume upload/);
});

test("deny-listed host, empty frame, and plan errors", async () => {
  const doc = loadFixture("recruitee_form.html");
  const denied = harness(doc, { href: "https://www.naukri.com/job-listings-1", plans: [] });
  await denied.run();
  assert.deepEqual([denied.final().stage, denied.planBodies.length], ["failed", 0]);
  const empty = harness(parseHTML("<html><body><p>Nothing here</p></body></html>"), { href: "https://acme.example/", plans: [] });
  await empty.run();
  assert.equal(empty.final().stage, "empty");
  const broken = harness(doc, { plans: () => { throw new Error("jobwatch is not running on this computer."); } });
  await assert.rejects(broken.run(), /not running/);
});

test("after a hand-off the person's own answers are reported when they press Submit", async () => {
  const { doc } = recruitee({ outcome: "none" });
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.slice(0, 3), missing: [{ ref: R.notice, label: "What is your notice period?", category: "custom" }] }] });
  await h.run();
  const notice = doc.querySelector('[name="candidate.openQuestionAnswers.7900003.content"][value="Up to 30 days"]');
  notice.checked = true;
  notice.dispatchEvent(new FakeEvent("change", { bubbles: true, isTrusted: true }));
  press(doc.querySelector('button[type="submit"]'));
  assert.equal(h.learned.length, 1);
  assert.deepEqual(h.learned[0].map((a) => a.values), [["Up to 30 days"]]);
});

test("a page loaded after the person's press: the confirmation is reported, a form sent back keeps listening", async () => {
  const { runOutcome } = ns.run;
  const thanks = parseHTML(`<!doctype html><html><body><h1>Thank you for applying to Acme Corp!</h1></body></html>`);
  const t = harness(thanks, { href: "https://acme.recruitee.com/o/backend-engineer/thanks", plans: [] });
  await runOutcome({ root: thanks, dom: t.dom, env: t.env, wait: { settle: t.env.settle, waitFor: t.env.waitFor }, rpc: { report: async (r) => t.reports.push(r) },
    location: new URL("https://acme.recruitee.com/o/backend-engineer/thanks"), before: { url: "https://acme.recruitee.com/o/backend-engineer/c/new" } });
  assert.deepEqual(t.reports.map((r) => [r.stage, r.proof.text]), [["confirmed", "Thank you for applying to Acme Corp!"]]);
  const { doc, submit } = recruitee({ outcome: "none" });
  const back = harness(doc, { plans: [] });
  const ctx = { root: doc, dom: back.dom, env: back.env, wait: { settle: back.env.settle, waitFor: (c, ms) => back.env.waitFor(c, Math.min(ms, 300)) },
    rpc: { report: async (r) => back.reports.push(r), learn: async () => {} }, location: new URL("https://acme.recruitee.com/o/backend-engineer/c/new"),
    before: { url: "https://acme.recruitee.com/o/backend-engineer/c/new" } };
  await runOutcome(ctx);
  assert.deepEqual(back.reports, [], "the form again is no confirmation");
  confirmsLater(doc, submit);
  press(submit);
  assert.ok(await until(() => back.reports.some((r) => r.stage === "confirmed")));
});

const NO_FORM_NOTE = "No application form was found on the page. It may need you to click Apply first.";

test("a careers page with a cookie banner, a search box and a footer newsletter is never planned or filled", async () => {
  const doc = loadFixture("careers_page.html");
  const h = harness(doc, {
    href: "https://careers.acme.example/jobs",
    plans: [{ fills: [{ ref: "id:footer-form-email", action: "fill", value: "test@example.com" }, { ref: "id:footer-form-name", action: "fill", value: "Test User" }, { ref: "id:cookie-analytics", action: "check", value: true }] }],
  });
  await h.run();
  assert.deepEqual(h.reports.map((r) => [r.stage, r.note]), [["empty", NO_FORM_NOTE]]);
  assert.equal(h.planBodies.length, 0);
  assert.deepEqual(h.env.log, []);
  assert.equal(doc.getElementById("footer-form-email").value, "");
  assert.equal(doc.getElementById("cookie-analytics").checked, false);
});

test("a careers page whose job-search widget looks like a form but gets nothing to fill reports no application form, not Filled 0", async () => {
  const doc = parseHTML(`<!doctype html><html><body><main><h1>Find your next role</h1>
    <form id="job-finder"><label for="kw">Keywords</label><input id="kw" type="text" name="keywords">
    <label for="who">Your name</label><input id="who" type="text" name="name"><label for="mail">Email for job alerts</label><input id="mail" type="email" name="email">
    <button type="submit">Find jobs</button></form></main></body></html>`);
  assert.equal(ns.run.hasApplicationForm(ns.scan.scanFields(doc, makeDom(doc))), true, "the widget passes the page-side check");
  const h = harness(doc, { href: "https://careers.acme.example/jobs", plans: [{ verdict: "assist", reason: "this page is not the job's application form" }] });
  await h.run();
  assert.deepEqual(h.reports.map((r) => [r.stage, r.note]), [["empty", NO_FORM_NOTE]]);
  assert.equal(h.planBodies.length, 1);

  const real = harness(parseHTML(`<!doctype html><html><body><form><label for="n">Full name *</label><input id="n" type="text" required>
    <label for="e">Email *</label><input id="e" type="email" required><button type="submit">Submit application</button></form></body></html>`), { href: "https://careers.acme.example/apply", plans: [{ verdict: "assist" }] });
  await real.run();
  assert.equal(real.final().stage, "filled", "required fields left empty are named for the person");
  assert.match(real.final().note, /^Filled 0 field\(s\)\. Needs your answer: Full name; Email\./);
});

test("application-form evidence: real ATS forms qualify; chrome, newsletter, search and login fields do not", () => {
  const { hasApplicationForm } = ns.run;
  const { scanFields } = ns.scan;
  const check = (doc) => hasApplicationForm(scanFields(doc, makeDom(doc)));
  for (const name of ["greenhouse_form", "lever_form", "ashby_form", "recruitee_form", "newsletter_decoy"]) assert.equal(check(loadFixture(`${name}.html`)), true, name);
  assert.equal(check(loadFixture("careers_page.html")), false);
  const page = (body) => parseHTML(`<!doctype html><html><body>${body}</body></html>`);
  const pair = `<label for="n">Full name</label><input id="n" type="text"><label for="e">Email</label><input id="e" type="email">`;
  assert.equal(check(page(`<form>${pair}<button type="submit">Submit application</button></form>`)), true);
  assert.equal(check(page(`<form>${pair}</form>`)), false, "no control sends it");
  assert.equal(check(page(`<form><label for="e">Email</label><input id="e" type="email"><button type="submit">Submit</button></form>`)), false, "one identity field");
  assert.equal(check(page(`<aside><form>${pair}<button type="submit">Submit</button></form></aside>`)), false, "page chrome");
  assert.equal(check(page(`<form id="newsletter-signup"><label for="n">Full name</label><input id="n" name="newsletter_name" type="text"><label for="e">Email</label><input id="e" name="newsletter_email" type="email"><button type="submit">Submit</button></form>`)), false, "newsletter");
  assert.equal(check(page(`<form>${pair}<label for="p">Password</label><input id="p" type="password"><button type="submit">Submit</button></form>`)), false, "login");
  assert.equal(check(page(`<form><label for="cv">Upload</label><input id="cv" type="file"><button type="button" disabled>Submit application</button></form>`)), true, "a resume input and a disabled Submit");
  assert.equal(check(page(`<div id="app">${pair}<div role="button">Next</div></div>`)), true, "a formless container with Next");
});
