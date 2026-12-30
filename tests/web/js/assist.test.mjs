import test from "node:test";
import assert from "node:assert/strict";
import { SILENT_TEXT, addDismissed, assistOutcome, decide, extensionState, isOwnMessage, pairWithExtension, readDismissed,
  unsentToAsk } from "../../../src/jobwatch/web/static/js/modules/assist.js";

test("extensionState reads the marks the extension's content script sets on <html>", () => {
  assert.deepEqual(extensionState({ dataset: { jobwatchExt: "0.9.0", jobwatchExtPaired: "1" } }),
                   { present: true, paired: true, version: "0.9.0" });
  assert.deepEqual(extensionState({ dataset: { jobwatchExt: "0.9.0", jobwatchExtPaired: "0" } }),
                   { present: true, paired: false, version: "0.9.0" });
  assert.deepEqual(extensionState({ dataset: {} }), { present: false, paired: false, version: "" });
  assert.deepEqual(extensionState(undefined), { present: false, paired: false, version: "" });
});

test("decide hands the click to the extension only when it is there and connected", () => {
  assert.equal(decide({ present: true, paired: true }), "extension");
  assert.equal(decide({ present: true, paired: false }), "fallback", "installed but not connected: the link opens normally");
  assert.equal(decide({ present: false, paired: false }), "fallback");
  assert.equal(decide(null), "fallback");
});

test("isOwnMessage accepts only this window, this origin and the asked kind", () => {
  const win = { location: { origin: "http://127.0.0.1:8765" } };
  const ok = { source: win, origin: "http://127.0.0.1:8765", data: { jw: "assist-result", job_id: 4, ok: true } };
  assert.equal(isOwnMessage(ok, "assist-result", win), true);
  assert.equal(isOwnMessage({ ...ok, origin: "https://example.com" }, "assist-result", win), false);
  assert.equal(isOwnMessage({ ...ok, source: {} }, "assist-result", win), false, "a frame or another window");
  assert.equal(isOwnMessage(ok, "pair-result", win), false);
  assert.equal(isOwnMessage({ ...ok, data: "assist-result" }, "assist-result", win), false);
});

test("assistOutcome offers a clickable Open posting link with the reason only when nothing was opened", () => {
  const full = "10 applications are already open in tabs: finish or close one of them first.";
  assert.deepEqual(assistOutcome({ ok: false, opened: false, reason: full }),
                   { toast: [full, "warn"], panel: true, reason: full, openLink: true }, "turned down: nothing opened");
  const access = "Opened in a new tab. To fill it, click the jobwatch icon in the toolbar and press Allow for jobs.example.com.";
  assert.deepEqual(assistOutcome({ ok: false, opened: true, reason: access }),
                   { toast: [access, "warn"], panel: true, reason: access, openLink: false }, "a tab is open: no second one");
  assert.deepEqual(assistOutcome(null), { toast: null, panel: true, reason: SILENT_TEXT, openLink: true }, "no answer");
  assert.deepEqual(assistOutcome({ ok: true, opened: true, reason: "Filling" }),
                   { toast: null, panel: false, reason: "Filling", openLink: false });
  const open = "This job is already open in a tab: switched to it.";
  assert.deepEqual(assistOutcome({ ok: true, opened: false, reason: open }),
                   { toast: [open, "info"], panel: false, reason: open, openLink: false });
  const bare = assistOutcome({ ok: false });
  assert.equal(bare.openLink, true, "no opened field: treated as nothing opened");
  assert.match(bare.reason, /could not open this job/);
  assert.equal(assistOutcome({ ok: false, opened: "yes", reason: "x" }).openLink, true, "only opened: true counts");
});

test("the Not yet list is kept as JSON, newest last, each id once, and bad text reads as empty", () => {
  assert.deepEqual(readDismissed(null), []);
  assert.deepEqual(readDismissed("not json"), []);
  assert.deepEqual(readDismissed('{"a":1}'), []);
  let raw = addDismissed(null, 7);
  raw = addDismissed(raw, "9");
  raw = addDismissed(raw, 7);
  assert.deepEqual(readDismissed(raw), [9, 7]);
  let many = null;
  for (let i = 0; i < 60; i++) many = addDismissed(many, i);
  assert.equal(readDismissed(many).length, 50);
  assert.equal(readDismissed(many).at(-1), 59);
});

test("unsentToAsk lists the closed tabs from the status, minus the ones answered Not yet, at most three", () => {
  const status = { assist: { unsent: [{ id: 11, job_id: 1, title: "Backend Engineer", company: "Acme Corp" },
                                      { id: 12, job_id: 2, title: "Data Engineer", company: "Globex" },
                                      { id: 13, job_id: 3 }, { id: 14, job_id: 4 }, { id: 15, job_id: "x" }] } };
  assert.deepEqual(unsentToAsk(status, [12]).map((u) => u.job_id), [1, 3, 4]);
  assert.deepEqual(unsentToAsk(status).map((u) => u.id), [11, 12, 13]);
  assert.deepEqual(unsentToAsk({}), []);
  assert.deepEqual(unsentToAsk(null), []);
  assert.deepEqual(unsentToAsk({ assist: { unsent: "no" } }), []);
});

test("pairWithExtension gets a code, hands it to the extension and reports its answer", async () => {
  const posted = [];
  const ok = await pairWithExtension({ fetchCode: async () => ({ ok: true, code: "ABCD2345" }), post: (m) => posted.push(m),
                                       wait: async () => ({ jw: "pair-result", ok: true, reason: "" }) });
  assert.deepEqual(ok, { ok: true, reason: "" });
  assert.deepEqual(posted, [{ jw: "pair", code: "ABCD2345" }]);
  const refused = await pairWithExtension({ fetchCode: async () => ({ ok: true, code: "X" }), post: () => {},
                                            wait: async () => ({ ok: false, reason: "That code has expired." }) });
  assert.deepEqual(refused, { ok: false, reason: "That code has expired." });
  const silent = await pairWithExtension({ fetchCode: async () => ({ ok: true, code: "X" }), post: () => {},
                                           wait: async () => null });
  assert.equal(silent.ok, false);
  assert.match(silent.reason, /did not answer/);
  const down = await pairWithExtension({ fetchCode: async () => { throw new Error("offline"); },
                                         post: () => assert.fail("no code"), wait: async () => null });
  assert.equal(down.ok, false);
  const none = await pairWithExtension({ fetchCode: async () => ({ ok: false, reason: "No." }),
                                         post: () => assert.fail("no code"), wait: async () => null });
  assert.deepEqual(none, { ok: false, reason: "No." });
});
