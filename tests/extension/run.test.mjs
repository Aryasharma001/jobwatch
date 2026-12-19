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
      return { fills: [], missing: [], verdict: "auto", reason: "", submit_allowed: false, ...p };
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

test("happy path: plan, fill every field, re-scan, submit, see the confirmation", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
  await h.run();
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled", "submitted"]);
  assert.equal(h.final().confirmation, true);
  assert.match(h.final().proof.text, /thank you|submitted|received|sent/i);
  assert.ok(h.final().proof.text.length <= 300);
  assert.equal(h.final().detail.filled, 10);
  assert.equal(h.planBodies.length, 1);
  const body = h.planBodies[0];
  assert.deepEqual(Object.keys(body), ["job_id", "url", "captcha", "code_gate", "fields"]);
  assert.equal(body.fields.length, 11);
  assert.equal(doc.getElementById("input-candidate.email-radix-:R2:").value, "test@example.com");
  assert.equal(doc.getElementById("input-candidate.cv-radix-:R4:").files[0].name, "Test_User_Resume.pdf");
  assert.equal(doc.querySelector('input[value="Up to 30 days"]').checked, true);
  const touched = h.env.log.map((x) => x[1]);
  assert.ok(touched.indexOf("input-candidate.cv-radix-:R4:") < touched.indexOf("input-candidate.name-radix-:R1:"), "the resume goes first");
  assert.equal(h.clicks().at(-1), "button");
});

test("submit_allowed false: fills, then stops with needs_human and never clicks Submit", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.slice(0, 3), missing: [{ ref: R.notice, label: "What is your notice period?", category: "custom" }], submit_allowed: false }] });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /Needs your answer: What is your notice period\?/);
  assert.match(h.final().note, /did not allow submitting/);
  assert.ok(!h.clicks().includes("button"));
  assert.equal(doc.getElementById("result").hidden, true);
});

test("an emailed-code step or CAPTCHA visible before filling stops everything", async () => {
  for (const id of ["code-step", "captcha-frame"]) {
    const { doc } = recruitee();
    doc.getElementById(id).hidden = false;
    const h = harness(doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
    await h.run();
    assert.equal(h.planBodies.length, 0, id);
    assert.deepEqual(h.reports.map((r) => r.stage), ["needs_human"], id);
    assert.equal(h.env.log.filter((x) => x[0] === "set").length, 0, `${id}: nothing was typed`);
  }
});

test("a CAPTCHA that appears after clicking Submit is handed to the user", async () => {
  const { doc } = recruitee({ outcome: "captcha" });
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /Submitted, then A visible CAPTCHA/);
});

test("no confirmation within the bounded wait reports submitted with confirmation false", async () => {
  const { doc } = recruitee({ outcome: "nothing" });
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
  await h.run();
  assert.deepEqual([h.final().stage, h.final().confirmation], ["submitted", false]);
  assert.equal(h.final().proof.text, "", "no confirmation: no wording is claimed");
});

test("a required field whose value does not stick blocks submission", async () => {
  const { doc } = recruitee();
  const city = doc.getElementById("input-candidate.openQuestionAnswers.7900004.content-radix-:R9:");
  city.addEventListener("blur", () => { city.value = ""; });
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.deepEqual(h.final().detail.unconfirmed, ["Where do you live?"]);
  assert.ok(!h.clicks().includes("button"));
});

test("a required field the plan left empty blocks submission even when submit is allowed", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.filter((f) => f.ref !== R.consent), submit_allowed: true }] });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /1 required field\(s\) are empty/);
});

test("verdict alert: nothing is typed", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, verdict: "alert", reason: "Sensitive questions need you.", submit_allowed: false }] });
  await h.run();
  assert.deepEqual(h.reports.map((r) => [r.stage, r.note]), [["needs_human", "Sensitive questions need you."]]);
  assert.equal(h.env.log.filter((x) => x[0] === "set" || x[0] === "click").length, 0);
});

test("fields the user already typed in are never overwritten", async () => {
  const { doc } = recruitee();
  doc.getElementById("input-candidate.name-radix-:R1:").value = "Typed By User";
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
  await h.run();
  assert.equal(doc.getElementById("input-candidate.name-radix-:R1:").value, "Typed By User");
  assert.equal(h.final().stage, "submitted");
});

test("conditional fields revealed by an answer are planned in a second round, only the new ones", async () => {
  const doc = parseHTML(`<!doctype html><html><body><form>
    <div><label for="email">Email *</label><input id="email" type="email"></div>
    <div><label for="name">Full name</label><input id="name" type="text"></div>
    <fieldset><legend>Need sponsorship? *</legend><label><input type="radio" name="sp" value="yes">Yes</label><label><input type="radio" name="sp" value="no">No</label></fieldset>
    <div id="more" hidden><label for="visa">Which visa? *</label><input id="visa" type="text"></div>
    <button type="submit">Submit application</button></form><div id="ok" hidden>Thank you for applying!</div></body></html>`);
  doc.querySelector('input[value="yes"]').addEventListener("change", () => { doc.getElementById("more").hidden = false; });
  doc.querySelector('button').addEventListener("click", () => { doc.getElementById("ok").hidden = false; });
  const h = harness(doc, {
    href: "https://careers.acme.example/apply",
    plans: [
      { fills: [{ ref: "id:email", action: "fill", value: "test@example.com" }, { ref: "name:sp", action: "select", option_value: "yes" }], submit_allowed: true },
      { fills: [{ ref: "id:visa", action: "fill", value: "H-1B" }], submit_allowed: true },
    ],
  });
  await h.run();
  assert.deepEqual(h.planBodies.map((b) => b.fields.map((f) => f.ref)), [["id:email", "id:name", "name:sp"], ["id:visa"]]);
  assert.deepEqual([h.final().stage, h.final().confirmation], ["submitted", true]);
});

test("multi-step wizard: Next only after the gate passes, new step planned separately", async () => {
  const doc = parseHTML(`<!doctype html><html><body><form>
    <div id="s1"><label for="email">Email *</label><input id="email" type="email"><div><label for="name">Full name</label><input id="name" type="text"></div><button type="button" id="next">Next</button></div>
    <div id="s2" hidden><label for="phone">Phone *</label><input id="phone" type="tel"><button type="submit">Submit</button></div>
    </form><div id="ok" hidden>Your application has been submitted.</div></body></html>`);
  doc.getElementById("next").addEventListener("click", () => { doc.getElementById("s1").hidden = true; doc.getElementById("s2").hidden = false; });
  doc.querySelector('button[type="submit"]').addEventListener("click", () => { doc.getElementById("ok").hidden = false; });
  const h = harness(doc, {
    href: "https://careers.acme.example/apply",
    plans: [{ fills: [{ ref: "id:email", action: "fill", value: "test@example.com" }], submit_allowed: true }, { fills: [{ ref: "id:phone", action: "fill", value: "9876543210" }], submit_allowed: true }],
  });
  await h.run();
  assert.deepEqual(h.planBodies.map((b) => b.fields.map((f) => f.ref)), [["id:email", "id:name"], ["id:phone"]]);
  assert.deepEqual(h.clicks(), ["next", "button"]);
  assert.deepEqual(h.reports.map((r) => r.stage), ["filled", "filled", "submitted"]);

  const stuck = parseHTML(`<!doctype html><html><body><form><div><label for="email">Email *</label><input id="email" type="email"><div><label for="name">Full name</label><input id="name" type="text"></div><button type="button" id="next">Next</button></div></form></body></html>`);
  const h2 = harness(stuck, { href: "https://careers.acme.example/apply", plans: [{ fills: [], submit_allowed: true }] });
  await h2.run();
  assert.equal(h2.final().stage, "needs_human");
  assert.deepEqual(h2.clicks(), [], "Next is not clicked while a required field is empty");
});

test("an upload aimed at a non-file field is refused when several file inputs exist", async () => {
  const doc = loadFixture("greenhouse_form.html");
  const h = harness(doc, { href: "https://boards.greenhouse.io/acme/jobs/1", plans: [{ fills: [{ ref: "id:first_name", action: "upload" }], submit_allowed: true }] });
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
  const broken = harness(doc, { plans: () => { throw new Error("Jobwatch is not reachable on this computer."); } });
  await assert.rejects(broken.run(), /not reachable/);
});

const RELOCATE_FORM = `<!doctype html><html><body><form>
  <div><label for="email">Email *</label><input id="email" type="email"></div>
  <div><label for="name">Full name</label><input id="name" type="text"></div>
  <fieldset><legend>Willing to relocate? *</legend><label><input type="radio" name="reloc" value="yes" required>Yes</label><label><input type="radio" name="reloc" value="no" required checked>No</label></fieldset>
  <fieldset><legend>Need sponsorship? *</legend><label><input type="radio" name="sp" value="yes">Yes</label><label><input type="radio" name="sp" value="no">No</label></fieldset>
  <div id="more" hidden><label for="visa">Which visa? *</label><input id="visa" type="text"></div>
  <button type="submit">Submit application</button></form><div id="ok" hidden>Thank you for applying!</div></body></html>`;

function relocateHarness(round1, { onRound2 = () => {} } = {}) {
  const doc = parseHTML(RELOCATE_FORM);
  doc.querySelector('input[name="sp"][value="yes"]').addEventListener("change", () => { doc.getElementById("more").hidden = false; });
  doc.querySelector("button").addEventListener("click", () => { doc.getElementById("ok").hidden = false; });
  let round = 0;
  const h = harness(doc, {
    href: "https://careers.acme.example/apply",
    plans: () => {
      round++;
      if (round === 1) return { fills: [{ ref: "id:email", action: "fill", value: "test@example.com" }, { ref: "name:sp", action: "select", option_value: "yes" }], missing: [{ ref: "name:reloc", label: "Willing to relocate?", category: "custom" }], ...round1 };
      onRound2(doc);
      return { fills: [{ ref: "id:visa", action: "fill", value: "H-1B" }], missing: [], submit_allowed: true };
    },
  });
  return { doc, h };
}

test("a required answer missing in round 1 still blocks after round 2 allows submitting (page default hides it)", async () => {
  const { doc, h } = relocateHarness({ submit_allowed: false });
  await h.run();
  assert.deepEqual(h.planBodies.map((b) => b.fields.map((f) => f.ref)), [["id:email", "id:name", "name:reloc", "name:sp"], ["id:visa"]], "round 2 plans only the conditional field");
  assert.equal(doc.querySelector('input[value="no"][name="reloc"]').checked, true, "the page default makes the field look answered");
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /Needs your answer: Willing to relocate\?/);
  assert.match(h.final().note, /did not allow submitting/);
  assert.match(h.final().note, /1 field\(s\) still need your answer/);
  assert.ok(!h.clicks().includes("button"), "never submitted");
  assert.equal(doc.getElementById("ok").hidden, true);
});

test("a round that reports a missing answer blocks submission even if it also says submit is allowed", async () => {
  const { h } = relocateHarness({ submit_allowed: true });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /did not allow submitting/);
  assert.ok(!h.clicks().includes("button"));
});

test("a missing field stops blocking only after a trusted user change, never after a scripted one", async () => {
  const pick = (trusted) => (doc) => {
    const yes = doc.querySelector('input[name="reloc"][value="yes"]');
    doc.querySelector('input[name="reloc"][value="no"]').checked = false;
    yes.checked = true;
    yes.dispatchEvent(new FakeEvent("change", { bubbles: true, isTrusted: trusted }));
  };
  const user = relocateHarness({ submit_allowed: false }, { onRound2: pick(true) });
  await user.h.run();
  assert.doesNotMatch(user.h.final().note, /still need your answer/, "the user answered it");
  assert.match(user.h.final().note, /did not allow submitting/, "the earlier round's refusal still holds");
  assert.ok(!user.h.clicks().includes("button"));
  const script = relocateHarness({ submit_allowed: false }, { onRound2: pick(false) });
  await script.h.run();
  assert.match(script.h.final().note, /1 field\(s\) still need your answer/, "an untrusted change is not the user");
});

test("after a hand-off the user's own answers are reported when they press Submit; nothing is reported after the helper submits", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS.slice(0, 3), missing: [{ ref: R.notice, label: "What is your notice period?", category: "custom" }], submit_allowed: false }] });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  const notice = doc.querySelector('[name="candidate.openQuestionAnswers.7900003.content"][value="Up to 30 days"]');
  notice.checked = true;
  notice.dispatchEvent(new FakeEvent("change", { bubbles: true, isTrusted: true }));
  doc.querySelector('button[type="submit"]').dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  assert.equal(h.learned.length, 1);
  assert.deepEqual(h.learned[0].map((a) => a.values), [["Up to 30 days"]]);

  const done = recruitee();
  const h2 = harness(done.doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
  await h2.run();
  assert.equal(h2.final().stage, "submitted");
  done.doc.querySelector('[name="candidate.openQuestionAnswers.7900003.content"][value="Up to 30 days"]').dispatchEvent(new FakeEvent("change", { bubbles: true, isTrusted: true }));
  done.doc.querySelector('button[type="submit"]').dispatchEvent(new FakeEvent("click", { bubbles: true, isTrusted: true }));
  assert.deepEqual(h2.learned, [], "the helper's own submission is not a hand-off");
});

function decoy() {
  const doc = loadFixture("newsletter_decoy.html");
  const clicked = [];
  for (const id of ["nl-submit", "apply-submit"]) doc.getElementById(id).addEventListener("click", () => clicked.push(id));
  doc.getElementById("apply-submit").addEventListener("click", () => { doc.getElementById("ok").hidden = false; });
  return { doc, clicked };
}
const APPLY_FILLS = [{ ref: "id:email", action: "fill", value: "test@example.com" }, { ref: "id:name", action: "fill", value: "Test User" }];

test("submit is looked up only in the application's form, never in a decoy newsletter form above it", async () => {
  const { doc, clicked } = decoy();
  const h = harness(doc, { href: "https://careers.acme.example/apply", plans: [{ fills: APPLY_FILLS, submit_allowed: true }] });
  await h.run();
  assert.deepEqual(clicked, ["apply-submit"]);
  assert.deepEqual([h.final().stage, h.final().confirmation], ["submitted", true]);
});

test("filled fields in two forms refuse submission; an application form without a submit control is not filled and never falls back to the decoy", async () => {
  const both = decoy();
  const h = harness(both.doc, { href: "https://careers.acme.example/apply", plans: [{ fills: [...APPLY_FILLS, { ref: "id:nl-email", action: "fill", value: "test@example.com" }], submit_allowed: true }] });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /the filled fields span more than one form/);
  assert.deepEqual(both.clicked, []);

  const bare = decoy();
  bare.doc.getElementById("apply-submit").remove();
  const h2 = harness(bare.doc, { href: "https://careers.acme.example/apply", plans: [{ fills: APPLY_FILLS, submit_allowed: true }] });
  await h2.run();
  assert.deepEqual([h2.final().stage, h2.final().note, h2.planBodies.length], ["empty", "No application form was found on the page. It may need you to click Apply first.", 0]);
  assert.deepEqual(bare.clicked, []);
});

test("without a form element the nearest container of the filled fields scopes the buttons", async () => {
  const doc = parseHTML(`<!doctype html><html><body>
    <div id="promo"><button type="button" id="promo-submit">Submit</button></div>
    <div id="app"><div><label for="email">Email *</label><input id="email" type="email"></div>
    <div><label for="name">Full name *</label><input id="name" type="text"></div>
    <button type="button" id="go">Submit application</button></div><div id="ok" hidden>Thank you for applying!</div></body></html>`);
  doc.getElementById("go").addEventListener("click", () => { doc.getElementById("ok").hidden = false; });
  const h = harness(doc, { href: "https://careers.acme.example/apply", plans: [{ fills: APPLY_FILLS, submit_allowed: true }] });
  await h.run();
  assert.deepEqual(h.clicks().filter((c) => c === "promo-submit" || c === "go"), ["go"]);
  assert.equal(h.final().stage, "submitted");
});

test("a field whose fill throws becomes unconfirmed, the other fields are still filled, and nothing is submitted", async () => {
  const { doc } = recruitee();
  const h = harness(doc, { plans: [{ fills: FULL_FILLS, submit_allowed: true }] });
  const setValue = h.env.setValue;
  h.env.setValue = (el, v) => {
    if (el.id === "input-candidate.email-radix-:R2:") throw new Error("secret internal failure at line 7");
    setValue(el, v);
  };
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.deepEqual(h.final().detail.unconfirmed, ["Email address"]);
  assert.equal(h.final().detail.filled, 9);
  assert.match(h.final().note, /1 field\(s\) did not keep their value/);
  assert.doesNotMatch(JSON.stringify(h.reports), /secret internal failure/);
  assert.equal(doc.getElementById("input-candidate.phone-radix-:R3:").value, "+91 98765 43210");
  assert.ok(!h.clicks().includes("button"));
  assert.equal(doc.getElementById("result").hidden, true);
});

const NO_FORM_NOTE = "No application form was found on the page. It may need you to click Apply first.";

test("a careers page with a cookie banner, a search box and a footer newsletter is never planned, filled or submitted", async () => {
  const doc = loadFixture("careers_page.html");
  const h = harness(doc, {
    href: "https://careers.acme.example/jobs",
    plans: [{ fills: [{ ref: "id:footer-form-email", action: "fill", value: "test@example.com" }, { ref: "id:footer-form-name", action: "fill", value: "Test User" }, { ref: "id:cookie-analytics", action: "check", value: true }], submit_allowed: true }],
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
  assert.equal(real.final().stage, "needs_human", "required fields left empty still go to the user");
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
