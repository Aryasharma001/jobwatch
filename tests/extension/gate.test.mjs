import test from "node:test";
import assert from "node:assert/strict";
import { loadFixture, makeDom, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { captchaText, codeGateText, confirmationSnippet, confirmationText, detectChallenge, isChallengeFrame, isConfirmation } = ns.captcha;
const { awaitOutcome, decideSubmit, findNext, findSubmit, formScope, pageChallenge } = ns.gate;

const RECORDED = ["greenhouse_form", "ashby_form", "lever_form", "recruitee_form"];

test("challenge iframes count only when visible, large enough and not the invisible badge", () => {
  assert.ok(isChallengeFrame({ src: "https://www.google.com/recaptcha/api2/bframe", visible: true, width: 400, height: 580 }));
  assert.ok(isChallengeFrame({ src: "https://www.google.com/recaptcha/api2/anchor?k=1", visible: true, width: 304, height: 78 }));
  assert.ok(isChallengeFrame({ src: "https://newassets.hcaptcha.com/captcha/v1/x", visible: true, width: 300, height: 150 }));
  assert.ok(isChallengeFrame({ src: "https://challenges.cloudflare.com/turnstile/v0", visible: true, width: 300, height: 65 }));
  assert.ok(isChallengeFrame({ src: "https://client-api.arkoselabs.com/fc/gc/", visible: true, width: 400, height: 400 }));
  assert.ok(!isChallengeFrame({ src: "https://www.google.com/recaptcha/api2/anchor?k=1&size=invisible", visible: true, width: 256, height: 60 }));
  assert.ok(!isChallengeFrame({ src: "https://www.google.com/recaptcha/api2/bframe", visible: false, width: 400, height: 580 }));
  assert.ok(!isChallengeFrame({ src: "https://newassets.hcaptcha.com/captcha/v1/x", visible: true, width: 20, height: 20 }));
  assert.ok(!isChallengeFrame({ src: "https://video.example.com/embed", visible: true, width: 640, height: 360 }));
  assert.ok(!isChallengeFrame());
});

test("captcha and emailed-code text, positive and negative", () => {
  for (const t of ["Please verify you are human", "Verify you're a human", "Our systems have detected unusual traffic", "I'm not a robot", "Press & Hold to confirm", "Are you a robot?", "Checking your browser before accessing"]) assert.ok(captchaText(t), t);
  for (const t of ["Submit application", "We are humans who love robots", "Robotics engineer", "Traffic engineer, unusual hours"]) assert.ok(!captchaText(t), t);
  for (const t of ["Enter the security code sent to your email to finish submitting.", "Enter the verification code we sent to your email.", "Check your email for a verification code", "We've sent you a 6-digit code", "Enter the code from your email"]) assert.ok(codeGateText(t), t);
  for (const t of ["Postal code", "Enter your phone number with country code", "Code of conduct sent with the offer"]) assert.ok(!codeGateText(t), t);
  const both = detectChallenge({ frames: [], text: "Verify you are human. Check your inbox for the code." });
  assert.deepEqual([both.captcha, both.codeGate, both.hit], [true, true, true]);
  assert.equal(detectChallenge().hit, false);
});

test("recorded fixtures: hidden challenge scaffolding is not a hit; revealing it is", () => {
  for (const name of RECORDED) {
    const doc = loadFixture(`${name}.html`);
    const dom = makeDom(doc);
    assert.equal(pageChallenge(doc, dom).hit, false, `${name} clean`);
    doc.getElementById("captcha-frame").hidden = false;
    const c = pageChallenge(doc, dom);
    assert.deepEqual([c.captcha, c.codeGate], [true, false], `${name} captcha`);
    doc.getElementById("captcha-frame").hidden = true;
    doc.getElementById("code-step").hidden = false;
    const g = pageChallenge(doc, dom);
    assert.deepEqual([g.captcha, g.codeGate], [false, true], `${name} code`);
    assert.match(g.note, /code sent to you/);
  }
});

test("synthetic captcha page: invisible badge, tiny frame and video do not count; visible challenge and text do", () => {
  const doc = loadFixture("captcha.html");
  const dom = makeDom(doc);
  assert.equal(pageChallenge(doc, dom).hit, false);
  doc.getElementById("turnstile").setAttribute("style", "");
  assert.equal(pageChallenge(doc, dom).captcha, true);
  doc.getElementById("turnstile").setAttribute("style", "display:none");
  doc.getElementById("human").hidden = false;
  assert.equal(pageChallenge(doc, dom).captcha, true);
  doc.getElementById("human").hidden = true;
  doc.getElementById("code").hidden = false;
  assert.deepEqual([pageChallenge(doc, dom).captcha, pageChallenge(doc, dom).codeGate], [false, true]);
});

test("submission gate truth table: only the all-clear row submits", () => {
  const flags = ["submitAllowed", "requiredEmpty", "unconfirmed", "captcha", "codeGate"];
  let submits = 0;
  for (let mask = 0; mask < 32; mask++) {
    const v = Object.fromEntries(flags.map((f, i) => [f, Boolean(mask & (1 << i))]));
    const d = decideSubmit({
      submitAllowed: v.submitAllowed, verdict: "auto", requiredEmpty: v.requiredEmpty ? [{ ref: "a" }] : [],
      unconfirmed: v.unconfirmed ? [{ ref: "b" }] : [], captcha: v.captcha, codeGate: v.codeGate,
    });
    const expected = v.submitAllowed && !v.requiredEmpty && !v.unconfirmed && !v.captcha && !v.codeGate;
    assert.equal(d.submit, expected, JSON.stringify(v));
    assert.equal(d.blockers.length === 0, expected);
    if (d.submit) submits++;
  }
  assert.equal(submits, 1);
  assert.equal(decideSubmit({ submitAllowed: true, verdict: "assist" }).submit, false, "assist never submits");
  assert.equal(decideSubmit({ submitAllowed: true, verdict: "alert" }).submit, false);
  assert.equal(decideSubmit({ submitAllowed: "true", verdict: "auto" }).submit, false, "only boolean true allows");
  assert.equal(decideSubmit().submit, false, "default is not to submit");
});

test("submit and next buttons: visible, enabled and by text", () => {
  const lever = loadFixture("lever_form.html");
  const btn = findSubmit(lever, makeDom(lever));
  assert.equal(btn.id, "btn-submit", "the hidden type=submit is ignored; the visible Submit application button is used");
  assert.equal(findSubmit(lever, makeDom(lever)).textContent, "Submit application");
  const rec = loadFixture("recruitee_form.html");
  assert.equal(findSubmit(rec, makeDom(rec)).textContent, "Send");
  const ashby = loadFixture("ashby_form.html");
  assert.equal(findSubmit(ashby, makeDom(ashby)).textContent, "Submit Application");
  assert.equal(findNext(ashby, makeDom(ashby)), null);
  const gh = loadFixture("greenhouse_form.html");
  gh.querySelector('button[type="submit"]').setAttribute("disabled", "");
  assert.equal(findSubmit(gh, makeDom(gh)), null, "a disabled submit is not clicked");
});

test("confirmation detection by text and by URL", () => {
  for (const t of ["Thank you for applying.", "Your application was successfully submitted.", "Application submitted!", "Thanks for applying", "We have received your application.", "Your application has been sent"]) assert.ok(confirmationText(t), t);
  for (const t of ["Submit application", "Submit your application", "Application form", "Thank you for your patience"]) assert.ok(!confirmationText(t), t);
  assert.ok(isConfirmation({ beforeUrl: "https://jobs.example.com/acme/1/apply", url: "https://jobs.example.com/acme/1/thanks" }));
  assert.ok(isConfirmation({ beforeUrl: "https://x.example/apply", url: "https://x.example/apply/confirmation" }));
  assert.ok(!isConfirmation({ beforeUrl: "https://x.example/thanks", url: "https://x.example/thanks" }), "an unchanged URL is not a signal");
  assert.ok(!isConfirmation({ beforeText: "Thank you for applying", text: "Thank you for applying" }), "text already shown before the click does not count");
  assert.ok(isConfirmation({ beforeText: "Submit application", text: "Application submitted!" }));
});

test("awaitOutcome: confirmation, challenge after submit, and timeout", async () => {
  const quickWait = { waitFor: async (check) => check() || null };
  const doc = loadFixture("greenhouse_form.html");
  const dom = makeDom(doc);
  const location = { href: "https://boards.example.com/acme/jobs/1" };
  const before = { url: location.href, text: dom.visibleText(doc) };
  assert.equal((await awaitOutcome({ root: doc, dom, location, wait: quickWait, before })).kind, "timeout");
  doc.getElementById("result").hidden = false;
  const confirmed = await awaitOutcome({ root: doc, dom, location, wait: quickWait, before });
  assert.equal(confirmed.kind, "confirmed");
  assert.match(confirmed.text, /submitted|received|sent|thank/i, "the outcome carries the page's confirmation wording");
  assert.ok(confirmed.text.length <= 300);
  assert.equal(confirmed.url, location.href);
  doc.getElementById("result").hidden = true;
  doc.getElementById("captcha-frame").hidden = false;
  assert.equal((await awaitOutcome({ root: doc, dom, location, wait: quickWait, before })).kind, "challenge");
});

test("confirmationSnippet starts a little before the first confirmation wording, is capped and is empty without any", () => {
  const text = `${"Header ".repeat(30)}Thank you for applying to Acme Corp! ${"More words. ".repeat(60)}`;
  const snippet = confirmationSnippet(text);
  assert.equal(snippet.length, 300);
  assert.ok(snippet.includes("Thank you for applying to Acme Corp!"));
  assert.ok(text.indexOf(snippet) >= text.indexOf("Thank you") - 40);
  assert.equal(confirmationSnippet("Apply now\n\n  Submit  "), "");
  assert.equal(confirmationSnippet("  Your   application\nwas submitted. ").startsWith("Your application was submitted."), true);
  assert.equal(confirmationSnippet(null), "");
});

function attachShadow(host, html) {
  const root = host.ownerDocument.createElement("div");
  for (const c of [...parseHTML(html).children]) root.appendChild(c);
  host.shadowRoot = root;
  return root;
}
const RECAPTCHA = '<iframe src="https://www.google.com/recaptcha/api2/anchor?k=x" width="304" height="78"></iframe>';

test("CAPTCHA widgets inside open shadow roots are found, nested ones too; hidden ones are not", () => {
  const doc = parseHTML('<html><body><form><x-captcha id="w"></x-captcha><x-wrap id="outer"></x-wrap></form></body></html>');
  const dom = makeDom(doc);
  assert.equal(pageChallenge(doc, dom).hit, false);
  attachShadow(doc.getElementById("w"), RECAPTCHA);
  assert.equal(pageChallenge(doc, dom).captcha, true, "an iframe in an open shadow root");

  const nested = parseHTML('<html><body><x-wrap id="outer"></x-wrap></body></html>');
  const inner = attachShadow(nested.getElementById("outer"), '<div><x-inner id="inner"></x-inner></div>');
  attachShadow(inner.querySelector("x-inner"), "<p>Please verify you are human</p>");
  assert.deepEqual([pageChallenge(nested, makeDom(nested)).captcha, pageChallenge(nested, makeDom(nested)).note], [true, "The page asks to verify you are human."]);

  const hidden = parseHTML('<html><body><x-captcha id="w"></x-captcha></body></html>');
  attachShadow(hidden.getElementById("w"), RECAPTCHA.replace("<iframe ", "<iframe hidden "));
  assert.equal(pageChallenge(hidden, makeDom(hidden)).hit, false);
});

test("the shadow-root walk is bounded on pages with very many components", () => {
  const doc = parseHTML(`<html><body>${'<x-item></x-item>'.repeat(400)}</body></html>`);
  const items = [...doc.querySelectorAll("x-item")];
  attachShadow(items[0], RECAPTCHA);
  for (const el of items.slice(1)) attachShadow(el, "<span>ok</span>");
  let walked = 0;
  const dom = makeDom(doc);
  const counting = { ...dom, visibleText: (el) => { walked++; return dom.visibleText(el); } };
  assert.equal(pageChallenge(doc, counting).captcha, true);
  assert.ok(walked <= 51, `read ${walked} roots`);
});

test("a field still waiting for the user's answer blocks submission", () => {
  const clear = { submitAllowed: true, verdict: "auto" };
  assert.equal(decideSubmit(clear).submit, true);
  const d = decideSubmit({ ...clear, missing: [{ ref: "name:reloc" }] });
  assert.deepEqual([d.submit, d.blockers], [false, ["1 field(s) still need your answer"]]);
});

test("formScope: one form, the nearest shared container without a form, refusal across forms", () => {
  const doc = parseHTML(`<html><body><form id="a"><input id="a1"><div><input id="a2"></div></form><form id="b"><input id="b1"></form>
    <div id="free"><div><input id="f1"></div><div><input id="f2"></div></div></body></html>`);
  const $ = (id) => doc.getElementById(id);
  assert.equal(formScope([$("a1"), $("a2")]).scope.id, "a");
  assert.equal(formScope([$("f1"), $("f2")]).scope.id, "free");
  assert.deepEqual(formScope([$("a1"), $("b1")]), { scope: null, reason: "the filled fields span more than one form" });
  assert.equal(formScope([$("a1"), $("f1")]).scope, null, "a field outside any form next to one inside is a second container");
  assert.equal(formScope([]).scope, null);
});

test("Greenhouse's real emailed code step and reCAPTCHA rejection stop the helper as a code step and a CAPTCHA", () => {
  const legend = "A verification code was sent to test@example.com. To submit your application, "
    + "enter the 8-character code to confirm you're a human.";
  assert.ok(codeGateText(legend));
  assert.ok(captchaText("Please complete the reCAPTCHA and resubmit your application."));
  for (const t of ["Enter the code of conduct", "Security code reviews every sprint", "A 6-digit code of honour"]) {
    assert.ok(!codeGateText(t), t);
  }
  const doc = loadFixture("greenhouse_code_form.html");
  const dom = makeDom(doc);
  assert.equal(pageChallenge(doc, dom).hit, false, "nothing before Submit");
  doc.getElementById("code-step").hidden = false;
  const g = pageChallenge(doc, dom);
  assert.deepEqual([g.captcha, g.codeGate], [false, true]);
  assert.match(g.note, /code sent to you/);
  assert.equal(decideSubmit({ submitAllowed: true, verdict: "auto", codeGate: g.codeGate }).submit, false);
  for (const box of doc.querySelectorAll("fieldset#email-verification legend, #email-verification-label")) box.textContent = "";
  assert.equal(pageChallenge(doc, dom).codeGate, true, "the step's boxes alone still count");
  doc.getElementById("code-step").hidden = true;
  doc.getElementById("recaptcha-error").hidden = false;
  assert.deepEqual([pageChallenge(doc, dom).captcha, pageChallenge(doc, dom).codeGate], [true, false]);
});
