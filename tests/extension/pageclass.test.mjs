import test from "node:test";
import assert from "node:assert/strict";
import { FakeFile, loadFixture, makeDom, makeEnv, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { runApply } = ns.run;
const { scanFields } = ns.scan;
const NO_FORM_NOTE = "No application form was found on the page. It may need you to click Apply first.";

function harness(doc, { plans = [], href = "https://careers.acme.example/jobs/123", win } = {}) {
  const dom = makeDom(doc);
  const env = makeEnv(doc);
  const reports = [];
  const planBodies = [];
  const queue = [...plans];
  const rpc = {
    plan: async (body) => {
      planBodies.push(structuredClone(body));
      return { fills: [], missing: [], verdict: "auto", reason: "", submit_allowed: false, ...(queue.shift() ?? {}) };
    },
    resumeFile: async () => new FakeFile([new Uint8Array([1])], "Test_User_Resume.pdf", { type: "application/pdf" }),
    report: async (r) => reports.push(r),
  };
  const wait = { settle: env.settle, waitFor: (check, ms) => env.waitFor(check, Math.min(ms, 300)) };
  const run = () => runApply({ root: doc, dom, env, wait, rpc, location: new URL(href), job: { id: 9 }, ...(win ? { win } : {}) });
  return { env, reports, planBodies, run, final: () => reports.at(-1), clicks: () => env.log.filter((x) => x[0] === "click").map((x) => x[1]) };
}

const html = (body) => parseHTML(`<!doctype html><html><body>${body}</body></html>`);
const FORM = `<form id="app"><label for="email">Email *</label><input id="email" type="email" required><label for="resume">Resume</label><input id="resume" type="file">
  <button type="submit" id="send">Submit application</button></form>`;
const FILL = [{ ref: "id:email", action: "fill", value: "test@example.com" }, { ref: "id:resume", action: "upload" }];

test("a sign-in wall is handed to the person, its password field is never a field and nothing is planned", async () => {
  const doc = html(`<main><h1>Sign in to apply</h1><form><label for="u">Email</label><input id="u" type="email"><label for="p">Password</label><input id="p" type="password">
    <button type="submit">Sign in</button></form></main>`);
  assert.deepEqual(scanFields(doc, makeDom(doc)).records.map((r) => r.ref), ["id:u"]);
  const h = harness(doc);
  await h.run();
  assert.deepEqual([h.final().stage, h.final().note], ["needs_human", "No application form was found on the page: it asks you to sign in or create an account first."]);
  assert.equal(h.planBodies.length, 0);
  assert.deepEqual(h.env.log, []);
});

test("an application that asks for a password creates an account: inside a form it is a sign-in wall, in a bare container it is filled but never sent", async () => {
  const pw = '<label for="pw">Choose a password</label><input id="pw" type="password">';
  const inForm = harness(html(FORM.replace("<button", `${pw}<button`)), { plans: [{ fills: FILL, submit_allowed: true }] });
  await inForm.run();
  assert.deepEqual([inForm.final().stage, inForm.final().note, inForm.planBodies.length], ["needs_human", "No application form was found on the page: it asks you to sign in or create an account first.", 0]);

  const doc = html(FORM.replace("<form", "<div").replace("</form>", "").replace("<button", `${pw}<button`) + "</div>");
  const h = harness(doc, { plans: [{ fills: FILL, submit_allowed: true }] });
  await h.run();
  assert.ok(!h.planBodies[0].fields.some((f) => f.ref === "id:pw"), "the password field is never sent");
  assert.equal(doc.getElementById("pw").value, "");
  assert.equal(doc.getElementById("email").value, "test@example.com");
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /Not submitted because the form asks for a password, so sending it would create an account\.$/);
  assert.ok(!h.clicks().includes("send"));
});

test("a closed posting says so instead of waiting for a form", async () => {
  const doc = html("<main><h1>Backend Engineer</h1><p>Sorry, this job is no longer accepting applications.</p></main>");
  const h = harness(doc);
  await h.run();
  assert.deepEqual([h.final().stage, h.final().note], ["needs_human", "No application form was found on the page: the posting says it is closed."]);
  const open = html("<main><h1>Backend Engineer</h1><p>We closed our Series B and are hiring.</p></main>");
  const o = harness(open);
  await o.run();
  assert.deepEqual(o.reports.map((r) => r.stage), ["empty"]);
});

test("an Apply button that reveals the form on the same page is clicked once and the form is filled", async () => {
  const doc = html(`<main><h1>Backend Engineer</h1><button type="button" id="apply-btn">Apply for this job</button><div id="wrap" hidden>${FORM}</div></main>
    <div id="ok" hidden>Thank you for applying!</div>`);
  doc.getElementById("apply-btn").addEventListener("click", () => { doc.getElementById("wrap").hidden = false; });
  doc.getElementById("send").addEventListener("click", () => { doc.getElementById("ok").hidden = false; });
  const h = harness(doc, { plans: [{ fills: FILL, submit_allowed: true }] });
  await h.run();
  assert.deepEqual(h.clicks(), ["apply-btn", "send"]);
  assert.deepEqual([h.final().stage, h.final().confirmation], ["submitted", true]);
});

test("an Apply link to this posting's own apply page on the same site is followed; a listing's links are not", async () => {
  const doc = html('<main><h1>Backend Engineer</h1><a id="go" href="/jobs/123/apply">Apply now</a><a href="/jobs/124">Next job</a></main>');
  const h = harness(doc);
  await h.run();
  assert.deepEqual(h.clicks(), ["go"]);
  assert.deepEqual(h.reports.map((r) => [r.stage, r.note]), [["empty", NO_FORM_NOTE]], "the next page gets its own run");

  const list = harness(loadFixture("careers_page.html"), { href: "https://careers.acme.example/jobs" });
  await list.run();
  assert.deepEqual(list.clicks(), [], "an Apply link for another job on a list page is never followed");

  const many = html('<main><a href="/jobs/123/apply">Apply</a><button type="button">Apply now</button></main>');
  const m = harness(many);
  await m.run();
  assert.deepEqual(m.clicks(), [], "two different Apply targets: none is guessed");
});

test("an Apply link that leaves the site, opens a new tab or leads to an off-limits board is named, never clicked", async () => {
  const cases = [
    ['<a href="https://boards.example-ats.com/acme/jobs/1">Apply</a>', /^No application form was found on the page\. Its Apply button leads to https:\/\/boards\.example-ats\.com\/acme\/jobs\/1: open it to apply\.$/],
    ['<a href="/jobs/123/apply" target="_blank">Apply now</a>', /opens a new tab: https:\/\/careers\.acme\.example\/jobs\/123\/apply/],
    ['<a href="https://www.linkedin.com/jobs/view/1">Apply</a>', /leads to www\.linkedin\.com, a site the helper never acts on\./],
  ];
  for (const [link, note] of cases) {
    const h = harness(html(`<main><h1>Backend Engineer</h1>${link}</main>`));
    await h.run();
    assert.deepEqual(h.clicks(), []);
    assert.equal(h.final().stage, "needs_human");
    assert.match(h.final().note, note);
  }
  const sso = harness(html('<main><a href="/jobs/123/apply">Apply with LinkedIn</a></main>'));
  await sso.run();
  assert.deepEqual([sso.clicks(), sso.final().stage], [[], "empty"]);
});

test("page understanding runs only in the top frame of a page without an embedded form frame", async () => {
  const page = '<main><h1>Backend Engineer</h1><p>This position has been filled.</p><button type="button" id="apply-btn">Apply</button></main>';
  const framed = harness(html(page), { win: { top: {} } });
  await framed.run();
  assert.deepEqual([framed.clicks(), framed.reports.map((r) => r.stage)], [[], ["empty"]]);
  const embed = harness(html(`${page}<iframe src="https://boards.example-ats.com/embed/job?id=1" width="800" height="900"></iframe>`));
  await embed.run();
  assert.deepEqual([embed.clicks(), embed.reports.map((r) => r.stage)], [[], ["empty"]]);
});

test("a Next that does not move the form on stops at once with an honest note instead of pressing again", async () => {
  const doc = html(`<form><h2>Step 1 of 2</h2><label for="email">Email *</label><input id="email" type="email" required>
    <label for="resume">Resume</label><input id="resume" type="file"><button type="button" id="next">Next</button></form>`);
  const h = harness(doc, { plans: [{ fills: FILL, submit_allowed: true }] });
  await h.run();
  assert.deepEqual(h.clicks().filter((c) => c === "next"), ["next"]);
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /The form did not move past this step after Next\.$/);
});

test("every filled value is read back after the round: one the page cleared later counts as not filled and blocks submitting", async () => {
  const doc = html(`<form><label for="email">Email *</label><input id="email" type="email" required><label for="phone">Phone *</label><input id="phone" type="tel" required>
    <label for="resume">Resume</label><input id="resume" type="file"><button type="submit" id="send">Submit application</button></form>`);
  doc.getElementById("phone").addEventListener("change", () => { doc.getElementById("email").value = ""; });
  const fills = [...FILL, { ref: "id:phone", action: "fill", value: "5550100" }];
  const h = harness(doc, { plans: [{ fills, submit_allowed: true }] });
  await h.run();
  assert.equal(h.final().stage, "needs_human");
  assert.match(h.final().note, /Did not stick: Email\./);
  assert.ok(!h.clicks().includes("send"));
});
