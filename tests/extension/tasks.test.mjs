import test from "node:test";
import assert from "node:assert/strict";
import { EMPTY_TIMEOUT_MS, LEARN_WINDOW_MS, MAX_TASKS, TASK_PREFIX, TASK_TIMEOUT_MS, createTasks } from "../../extension/src/background/tasks.js";
import { clock, fakeBrowser, fakeServer, fakeStorage } from "./_fakes.mjs";
import { ns } from "./_ns.mjs";

const { cleanReport } = ns.messages;

const ORIGIN = "https://jobs.example.com/*";
// The jobwatch tab the person pressed Assisted apply in: tab 7, third in window 3.
const JOBWATCH = { id: 7, index: 2, windowId: 3 };
const urlOf = (id) => `https://jobs.example.com/acme/${id}/apply`;

function world({ granted = [ORIGIN], serverOverrides = {}, frames, loaded = false } = {}) {
  const storage = fakeStorage();
  const server = fakeServer(serverOverrides);
  const browser = fakeBrowser({ granted, frames: frames ?? [{ frameId: 0, origin: ORIGIN }], loaded });
  const c = clock();
  const boot = () => createTasks({ storage, server, browser, now: c.now });
  const task = (tabId) => storage.session.data[`${TASK_PREFIX}${tabId}`];
  const results = () => server.callsOf("result").map(([b]) => b);
  return { storage, server, browser, c, boot, task, results };
}

const sender = (tabId, frameId = 0, url = urlOf(41)) => ({ tab: { id: tabId }, frameId, url });
const report = (tasks, tabId, r, url) => tasks.onReport(sender(tabId, 0, url), cleanReport(r));

test("Assisted apply opens the job right after the jobwatch tab, in its window, active, and binds the tab to the job", async () => {
  const w = world();
  const res = await w.boot().assist(41, JOBWATCH);
  assert.deepEqual(res, { ok: true, opened: true, reason: "Filling in a new tab." });
  assert.deepEqual(w.browser.calls.find((c) => c[0] === "openTab"), ["openTab", { url: urlOf(41), windowId: 3, index: 3, openerTabId: 7 }]);
  assert.deepEqual(w.server.callsOf("job"), [[41]]);
  const task = w.task(100);
  assert.deepEqual([task.tabId, task.phase, task.job], [100, "running", { id: 41, url: urlOf(41), title: "Backend Engineer", company: "Acme Corp" }]);
  assert.deepEqual(w.results()[0], { job_id: 41, stage: "opened", note: "" });
  const hello = await w.boot().onHello(sender(100));
  assert.deepEqual(hello, { action: "apply", job: { id: 41, url: urlOf(41), title: "Backend Engineer", company: "Acme Corp" } });
});

test("the real tab create call carries exactly windowId, index + 1, openerTabId and active", async () => {
  const { createBrowser } = await import("../../extension/src/background/injector.js");
  const made = [];
  const chrome = { tabs: { create: async (p) => (made.push(p), { id: 55 }) } };
  assert.equal(await createBrowser(chrome).openTab({ url: urlOf(41), windowId: 3, index: 3, openerTabId: 7 }), 55);
  assert.deepEqual(made, [{ url: urlOf(41), windowId: 3, index: 3, openerTabId: 7, active: true }]);
});

test("the job page opens when it has no application page of its own", async () => {
  const w = world({ serverOverrides: { job: (id) => ({ id, title: "SRE", company: "Globex", url: "https://jobs.example.com/globex/9", apply_url: "" }) } });
  await w.boot().assist(9, JOBWATCH);
  assert.equal(w.browser.calls.find((c) => c[0] === "openTab")[1].url, "https://jobs.example.com/globex/9");
});

test("three tabs at once each stay bound to their own job, across a worker restart", async () => {
  const w = world({ serverOverrides: { job: (id) => ({ id, title: `Role ${id}`, company: "Acme Corp", url: urlOf(id), apply_url: urlOf(id) }) } });
  const first = w.boot();
  for (const id of [41, 42, 43]) assert.equal((await first.assist(id, JOBWATCH)).ok, true);
  const restarted = w.boot();
  for (const [tab, id] of [[100, 41], [101, 42], [102, 43]]) {
    assert.equal((await restarted.onHello(sender(tab, 0, urlOf(id)))).job.id, id);
    await restarted.onPlan(sender(tab, 0, urlOf(id)), { job_id: 999, url: urlOf(id), fields: [] });
  }
  assert.deepEqual(w.server.callsOf("plan").map(([b]) => b.job_id), [41, 42, 43], "the worker pins each tab's job, never the page's");
  await w.boot().onReport(sender(101, 0, urlOf(42)), cleanReport({ stage: "filled", note: "Filled 4 field(s).", detail: { filled: 4, unconfirmed: [], missing: [] } }));
  assert.deepEqual([w.task(100).phase, w.task(101).phase, w.task(102).phase], ["running", "handed", "running"]);
  assert.deepEqual(w.results().filter((r) => r.stage === "filled").map((r) => r.job_id), [42]);
  assert.deepEqual((await w.boot().status()).tasks.map((t) => [t.tabId, t.job.id, t.phase]), [[100, 41, "running"], [101, 42, "handed"], [102, 43, "running"]]);
});

test("at most ten tabs are bound; the eleventh is refused with a plain reason and opens nothing", async () => {
  const w = world({ serverOverrides: { job: (id) => ({ id, title: "x", company: "y", url: urlOf(id), apply_url: "" }) } });
  const tasks = w.boot();
  for (let i = 0; i < MAX_TASKS; i++) assert.equal((await tasks.assist(200 + i, JOBWATCH)).ok, true);
  const res = await tasks.assist(300, JOBWATCH);
  assert.deepEqual([res.ok, res.opened], [false, false]);
  assert.match(res.reason, /10 applications are already open/);
  assert.equal(w.browser.calls.filter((c) => c[0] === "openTab").length, MAX_TASKS);
  await tasks.onTabRemoved(100);
  assert.equal((await tasks.assist(300, JOBWATCH)).ok, true, "closing one makes room");
});

test("two clicks at the same moment still open at most ten tabs", async () => {
  const w = world({ serverOverrides: { job: (id) => ({ id, title: "x", company: "y", url: urlOf(id), apply_url: "" }) } });
  const tasks = w.boot();
  const all = await Promise.all(Array.from({ length: MAX_TASKS + 2 }, (_v, i) => tasks.assist(500 + i, JOBWATCH)));
  assert.equal(all.filter((r) => r.opened).length, MAX_TASKS);
});

test("pressing Assisted apply again for an open job switches to its tab instead of opening another", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  const again = await tasks.assist(41, JOBWATCH);
  assert.deepEqual([again.ok, again.opened], [true, false]);
  assert.deepEqual(w.browser.calls.filter((c) => c[0] === "openTab" || c[0] === "focusTab").map((c) => c[0]), ["openTab", "focusTab"]);
  w.browser.close(100);
  assert.equal((await tasks.assist(41, JOBWATCH)).opened, true, "a tab that is gone is opened again");
});

test("without site access the tab still opens, the page gets a plain reason, and Allow fills that tab", async () => {
  const w = world({ granted: [] });
  const tasks = w.boot();
  const res = await tasks.assist(41, JOBWATCH);
  assert.deepEqual([res.ok, res.opened], [false, true]);
  assert.match(res.reason, /^Opened in a new tab\. To fill it, click the jobwatch icon in the toolbar and press Allow for jobs\.example\.com\.$/);
  assert.equal(w.task(100).phase, "permission");
  assert.deepEqual(await tasks.onHello(sender(100)), { action: "none" }, "nothing runs there before the Allow click");
  assert.deepEqual((await tasks.status()).tasks[0].origins, [ORIGIN]);
  assert.ok(w.browser.calls.some((c) => c[0] === "setBadge" && c[1] === "!" && c[2] === 100));
  assert.equal(await tasks.resumePermitted(), 0, "still not allowed");
  w.browser.grant(ORIGIN);
  w.browser.tabs.set(100, { status: "complete", url: urlOf(41) });
  assert.equal(await w.boot().resumePermitted(), 1);
  assert.equal(w.task(100).phase, "running");
  assert.ok(w.browser.calls.some((c) => c[0] === "injectFrames" && c[1] === 100));
  assert.equal((await w.boot().onHello(sender(100))).action, "apply");
});

test("deny-listed and plain http jobs open in a tab but are never bound or filled", async () => {
  for (const [url, why] of [["https://www.linkedin.com/jobs/view/1", /never fills forms on www\.linkedin\.com/], ["http://jobs.example.com/plain", /only https pages/]]) {
    const w = world({ serverOverrides: { job: (id) => ({ id, title: "x", company: "y", url, apply_url: "" }) } });
    const res = await w.boot().assist(41, JOBWATCH);
    assert.deepEqual([res.ok, res.opened], [false, true], url);
    assert.match(res.reason, why);
    assert.equal(w.task(100), undefined, url);
    assert.equal(w.results().length, 0);
  }
});

test("an unknown job, a job with no address, a stranger's tab and an unpaired extension open nothing", async () => {
  const gone = world({ serverOverrides: { job: () => { throw Object.assign(new Error("jobwatch answered 404."), { code: "http", status: 404 }); } } });
  assert.match((await gone.boot().assist(41, JOBWATCH)).reason, /no longer has this job/);
  const blank = world({ serverOverrides: { job: (id) => ({ id, title: "", company: "", url: "javascript:alert(1)", apply_url: "" }) } });
  assert.equal((await blank.boot().assist(41, JOBWATCH)).reason, "This job has no web address to open.");
  const w = world();
  for (const [id, tab] of [[0, JOBWATCH], [-1, JOBWATCH], [1.5, JOBWATCH], ["41", JOBWATCH], [41, null], [41, { id: 7 }]]) {
    assert.equal((await w.boot().assist(id, tab)).opened, false, JSON.stringify([id, tab]));
  }
  const unpaired = world({ serverOverrides: { isPaired: false } });
  assert.match((await unpaired.boot().assist(41, JOBWATCH)).reason, /not connected/);
  for (const x of [gone, blank, w, unpaired]) assert.ok(!x.browser.calls.some((c) => c[0] === "openTab"));
});

test("a tab that finished loading before its task was stored is filled at once", async () => {
  const w = world({ loaded: true });
  await w.boot().assist(41, JOBWATCH);
  assert.deepEqual(w.browser.calls.filter((c) => c[0] === "injectFrames"), [["injectFrames", 100, null]]);
});

test("the end of a fill hands the tab to the person; their Submit press and the confirmation are recorded once", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  await report(tasks, 100, { stage: "filled", note: "Filled 5 field(s). Needs your answer: Notice period.", detail: { filled: 5, unconfirmed: [], missing: ["Notice period"] } });
  assert.equal(w.task(100).phase, "handed");
  assert.deepEqual(w.results().at(-1), { job_id: 41, stage: "filled", note: "Filled 5 field(s). Needs your answer: Notice period.", detail: { filled: 5, unconfirmed: 0 } });
  assert.deepEqual(w.browser.calls.filter((c) => c[0] === "setBadge").at(-1), ["setBadge", "!", 100]);
  assert.equal((await tasks.onHello(sender(100, 2, "https://frames.example.net/x"))).action, "apply", "a frame that loads later is still filled");
  await report(tasks, 100, { stage: "submitted_by_you" });
  await report(tasks, 100, { stage: "submitted_by_you" });
  assert.equal(w.results().filter((r) => r.stage === "submitted_by_you").length, 1);
  assert.equal(w.task(100).phase, "submitted");
  assert.equal(w.task(100).submittedUrl, urlOf(41));
  assert.deepEqual(await tasks.onHello(sender(100, 0, "https://jobs.example.com/acme/41/thanks")),
    { action: "outcome", job: { id: 41, url: urlOf(41), title: "Backend Engineer", company: "Acme Corp" }, before: { url: urlOf(41) } });
  const res = await report(tasks, 100, { stage: "confirmed", proof: { text: "Thank you for applying", url: "https://jobs.example.com/acme/41/thanks" } });
  assert.deepEqual(res, { ok: true, final: true });
  assert.deepEqual(w.results().at(-1), { job_id: 41, stage: "confirmed", note: "", confirmation_text: "Thank you for applying", final_url: "https://jobs.example.com/acme/41/thanks" });
  assert.equal(w.task(100), undefined, "a confirmed tab is free again");
  assert.equal(w.storage.session.data.last.stage, "confirmed");
  await tasks.onTabRemoved(100);
  assert.ok(!w.results().some((r) => r.stage === "closed"), "a tab closed after the confirmation asks nothing");
});

test("closing a bound tab with no Submit seen reports closed; after a press it reports nothing", async () => {
  for (const [before, expect] of [[[], "closed"], [["filled"], "closed"], [["filled", "submitted_by_you"], null]]) {
    const w = world();
    const tasks = w.boot();
    await tasks.assist(41, JOBWATCH);
    for (const stage of before) await report(tasks, 100, { stage, note: "x" });
    await tasks.onTabRemoved(100);
    assert.equal(w.task(100), undefined);
    const closed = w.results().filter((r) => r.stage === "closed");
    assert.deepEqual(closed, expect ? [{ job_id: 41, stage: "closed", note: "" }] : [], before.join(","));
  }
  const waiting = world({ granted: [] });
  await waiting.boot().assist(41, JOBWATCH);
  await waiting.boot().onTabRemoved(100);
  assert.equal(waiting.results().at(-1).stage, "closed", "a tab that waited for site access counts too");
  const other = world();
  await other.boot().assist(41, JOBWATCH);
  await other.boot().onTabRemoved(99);
  assert.ok(other.task(100), "another tab closing changes nothing");
});

test("a tab that vanished without a close event is reported closed on the next beat", async () => {
  const w = world();
  await w.boot().assist(41, JOBWATCH);
  w.browser.close(100);
  assert.equal(await w.boot().tick(), "tasks");
  assert.equal(w.results().at(-1).stage, "closed");
  assert.equal(w.task(100), undefined);
});

test("filling never counts as applied: no stage the extension sends for a fill says submitted", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  for (const stage of ["filled", "needs_human", "failed"]) await report(tasks, 100, { stage, note: "x" });
  assert.ok(w.results().every((r) => ["opened", "filled", "needs_human", "failed"].includes(r.stage)), JSON.stringify(w.results()));
  assert.equal(cleanReport({ stage: "submitted", confirmation: true }), null, "the old stage of a helper submit does not exist");
});

test("a new page of the form in a handed tab starts a new fill run; the form moving to another site stops it there", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  await report(tasks, 100, { stage: "filled", note: "Filled 2 field(s)." });
  await tasks.onNavigated(100, 0, "https://jobs.example.com/acme/41/apply?step=2");
  assert.equal(w.task(100).phase, "running");
  const left = await tasks.onNavigated(100, 0, "https://apply.other-hiring.example/form/1");
  assert.deepEqual(left, { injected: [], blocked: [], left: "apply.other-hiring.example" });
  assert.equal(w.task(100).phase, "handed");
  assert.match(w.results().at(-1).note, /apply\.other-hiring\.example/);
  assert.deepEqual(await tasks.onHello(sender(100, 0, "https://apply.other-hiring.example/form/1")), { action: "none" });
});

test("an Apply click that lands on another site never runs there", async () => {
  for (const there of ["https://apply.other-hiring.example/form/1", "https://www.linkedin.com/jobs/view/1",
    "https://jobs.example.com:8443/apply", "https://example.com.evil.example/apply"]) {
    const w = world();
    const tasks = w.boot();
    await tasks.assist(41, JOBWATCH);
    const before = w.browser.calls.filter((c) => c[0] === "injectFrames").length;
    const res = await tasks.onNavigated(100, 0, there);
    assert.deepEqual(res.injected, [], there);
    assert.equal(w.browser.calls.filter((c) => c[0] === "injectFrames").length, before, "nothing is injected there");
    assert.deepEqual([w.results().at(-1).job_id, w.results().at(-1).stage], [41, "needs_human"]);
  }
});

test("the same site, a vendor host and a frame of another site keep the run going", async () => {
  for (const [frameId, there] of [[0, "https://careers.example.com/acme/41"], [0, "https://jobs.lever.co/acme/41/apply"],
    [0, "https://job-boards.greenhouse.io/acme/jobs/41"], [3, "https://captcha.example.org/frame"]]) {
    const w = world();
    const tasks = w.boot();
    await tasks.assist(41, JOBWATCH);
    await tasks.onNavigated(100, frameId, there);
    assert.equal(w.task(100).phase, "running", there);
  }
});

test("content messages from tabs without a job, and plans for them, are refused", async () => {
  const w = world();
  const tasks = w.boot();
  assert.deepEqual(await tasks.onHello(sender(5)), { action: "none" });
  await tasks.assist(41, JOBWATCH);
  assert.deepEqual(await tasks.onHello(sender(5)), { action: "none" });
  assert.deepEqual(await tasks.onHello(sender(100, 0, "https://www.linkedin.com/x")), { action: "none" }, "a frame on a denied host gets nothing");
  await assert.rejects(tasks.onPlan(sender(5), {}), /No job is bound to this tab/);
  assert.deepEqual(await tasks.onReport(sender(5), cleanReport({ stage: "submitted_by_you" })), { ok: false });
  assert.equal(w.task(100).phase, "running");
});

test("a page whose frames all report no fields is handed over after a grace period", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  await tasks.onHello(sender(100, 0));
  await report(tasks, 100, { stage: "empty" });
  await w.boot().tick();
  assert.equal(w.task(100).phase, "running", "still within the grace period");
  w.c.advance(EMPTY_TIMEOUT_MS + 1);
  await w.boot().tick();
  assert.equal(w.task(100).phase, "handed");
  assert.match(w.results().at(-1).note, /No application form/);
});

test("a page where the extension never started is handed over; a slow fill ends as failed", async () => {
  const quiet = world();
  await quiet.boot().assist(41, JOBWATCH);
  quiet.c.advance(EMPTY_TIMEOUT_MS + 1);
  await quiet.boot().tick();
  assert.match(quiet.results().at(-1).note, /could not start on this page/);
  const slow = world();
  await slow.boot().assist(41, JOBWATCH);
  await slow.boot().onHello(sender(100));
  slow.c.advance(TASK_TIMEOUT_MS + 1);
  await slow.boot().tick();
  assert.deepEqual([slow.results().at(-1).stage, slow.task(100).phase], ["failed", "handed"]);
});

test("a form inside a frame of a site without access waits for Allow with that site named, then fills", async () => {
  const frameOrigin = "https://boards.example.net/*";
  const w = world({ frames: [{ frameId: 0, origin: ORIGIN }, { frameId: 3, origin: frameOrigin }] });
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  assert.deepEqual(await tasks.onNavigated(100, 0, urlOf(41)), { injected: [0], blocked: [frameOrigin] });
  await tasks.onHello(sender(100, 0));
  assert.deepEqual((await tasks.status()).tasks[0].blocked, [], "beside a form of its own the frame is not asked for");
  await report(tasks, 100, { stage: "empty" });
  assert.deepEqual((await tasks.status()).tasks[0].blocked, [frameOrigin]);
  w.c.advance(EMPTY_TIMEOUT_MS + 1);
  await w.boot().tick();
  assert.deepEqual([w.task(100).phase, w.task(100).origins], ["permission", [frameOrigin]]);
  w.browser.grant(frameOrigin);
  await w.boot().resumePermitted();
  assert.equal(w.task(100).phase, "running");
});

test("resume bytes are served to a bound tab in 512 KB chunks, never another job's file", async () => {
  const big = "A".repeat(512 * 1024 * 2 + 8);
  const w = world({ serverOverrides: { resume: (id) => ({ name: `cv-${id}.pdf`, type: "application/pdf", size: 800000, data_b64: id === 41 ? big : "QkJC" }),
    job: (id) => ({ id, title: "x", company: "y", url: urlOf(id), apply_url: "" }) } });
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  await tasks.assist(42, JOBWATCH);
  const meta = await tasks.onResumeMeta(sender(100));
  assert.deepEqual(meta, { name: "cv-41.pdf", type: "application/pdf", size: 800000, chunks: 3 });
  await w.boot().onResumeMeta(sender(100));
  assert.equal(w.server.callsOf("resume").length, 1, "fetched once per job and kept in session storage");
  const parts = [];
  for (let i = 0; i < meta.chunks; i++) parts.push((await w.boot().onResumeChunk(sender(100), i)).data);
  assert.equal(parts.join(""), big);
  await assert.rejects(tasks.onResumeChunk(sender(101, 0, urlOf(42)), 0), /No such resume chunk/, "tab 101 never reads job 41's file");
  assert.equal((await tasks.onResumeMeta(sender(101, 0, urlOf(42)))).name, "cv-42.pdf");
  await assert.rejects(tasks.onResumeChunk(sender(7), 0), /No job is bound/);
});

test("results that fail to send are kept in an outbox and sent on the next beat; refused ones are dropped", async () => {
  let down = true;
  const w = world({ serverOverrides: { result: () => { if (down) throw Object.assign(new Error("offline"), { code: "offline" }); return { ok: true }; } } });
  await w.boot().assist(41, JOBWATCH);
  assert.equal(w.storage.session.data.outbox.length, 1);
  down = false;
  await w.boot().tick();
  assert.deepEqual(w.storage.session.data.outbox, []);
  assert.equal(w.results().filter((r) => r.stage === "opened").length, 2, "sent again once");
  const refused = world({ serverOverrides: { result: () => { throw Object.assign(new Error("gone"), { code: "http", status: 404 }); } } });
  await refused.boot().assist(41, JOBWATCH);
  assert.equal(refused.storage.session.data.outbox, undefined);
});

test("the beat pings and reports unpaired and offline states; overlapping beats share one run", async () => {
  const w = world();
  assert.equal(await w.boot().tick(), "idle");
  const t = w.boot();
  await Promise.all([t.tick(), t.tick(), t.tick()]);
  assert.equal(w.server.callsOf("ping").length, 2);
  const u = world({ serverOverrides: { isPaired: false } });
  assert.equal(await u.boot().tick(), "unpaired");
  assert.equal(u.storage.session.data.status.paired, false);
  const gone = world({ serverOverrides: { ping: { ok: true, paired: false } } });
  assert.equal(await gone.boot().tick(), "unpaired");
  assert.equal(gone.server.callsOf("unpair").length, 1, "the server forgetting us unpairs locally");
  const off = world({ serverOverrides: { ping: () => { throw Object.assign(new Error("jobwatch is not running on this computer."), { code: "offline" }); } } });
  assert.equal(await off.boot().tick(), "error");
  assert.equal(off.storage.session.data.status.online, false);
});

test("the beat never asks jobwatch for work: there is no queue to poll", async () => {
  const w = world();
  await w.boot().tick();
  assert.deepEqual(Object.keys(w.server).includes("next"), false);
  assert.deepEqual(w.server.calls.map((c) => c[0]).filter((n) => n !== "isPaired"), ["ping"]);
});

test("harvest: scan only search pages, take hits only from that tab's top frame, keep plain text, send on request", async () => {
  const w = world();
  const tasks = w.boot();
  assert.equal((await tasks.harvestScan(7, "https://jobs.example.com/acme")).ok, false);
  assert.equal((await tasks.harvestScan(7, "https://www.linkedin.com/search?q=x")).ok, false);
  assert.equal((await tasks.harvestScan(7, "https://www.google.com/search?q=backend+jobs")).ok, true);
  assert.deepEqual(w.browser.calls.at(-1), ["injectTop", 7]);
  assert.deepEqual(await tasks.onHello(sender(7, 0)), { action: "harvest" });
  assert.deepEqual(await tasks.onHello(sender(7, 2)), { action: "none" }, "never a subframe");
  assert.deepEqual(await tasks.onHarvestHits(sender(8, 0), { hits: [] }), { ok: false });
  const hits = [
    { url: "https://boards.greenhouse.io/acme/jobs/1", title: "Backend Engineer", snippet: "s", extra: "dropped" },
    { url: "https://www.linkedin.com/jobs/view/4100000001", title: "Acme Corp hiring\u0000 Backend Engineer",
      snippet: "x".repeat(400) },
    { url: "javascript:alert(1)", title: "Bad", snippet: "" },
    { url: "https://boards.greenhouse.io/acme/jobs/1", title: "Dup", snippet: "" },
  ];
  assert.deepEqual(await tasks.onHarvestHits(sender(7, 0), { engine: "google", query: "backend jobs", hits }),
    { ok: true, count: 2 });
  assert.equal((await tasks.status()).harvest.count, 2);
  assert.equal(w.server.callsOf("harvest").length, 0, "nothing is sent before the user clicks Send");
  const sent = await tasks.harvestSend();
  assert.deepEqual(w.server.callsOf("harvest")[0], [{ engine: "google", query: "backend jobs", hits: [
    { url: "https://boards.greenhouse.io/acme/jobs/1", title: "Backend Engineer", snippet: "s" },
    { url: "https://www.linkedin.com/jobs/view/4100000001", title: "Acme Corp hiring  Backend Engineer",
      snippet: "x".repeat(300) }] }]);
  assert.equal(sent.added, 1);
  assert.equal(sent.message, "Added 1 job from careers pages.", "jobwatch's own answer is what the popup shows");
  assert.equal((await tasks.status()).harvestSent.message, "Added 1 job from careers pages.");
  assert.equal((await tasks.harvestSend()).ok, false);
});

test("status never exposes the token and says whether every https site is allowed", async () => {
  const w = world();
  w.storage.local.data.token = "tok-secret";
  await w.boot().assist(41, JOBWATCH);
  const s = await w.boot().status();
  assert.ok(!JSON.stringify(s).includes("tok-secret"));
  assert.equal(s.allSites, false);
  w.browser.grant("https://*/*");
  assert.equal((await w.boot().status()).allSites, true);
});

test("Show focuses a bound tab only", async () => {
  const w = world();
  await w.boot().assist(41, JOBWATCH);
  assert.deepEqual(await w.boot().showTab(100), { ok: true });
  assert.deepEqual(await w.boot().showTab(5), { ok: false });
  assert.deepEqual(w.browser.calls.filter((c) => c[0] === "focusTab"), [["focusTab", 100]]);
});

const ANSWERS = [{ label: "Preferred shift", kind: "select", options: ["Day", "Evening"], values: ["Day"] }];

test("answers the person typed are forwarded only for a tab handed to them, and only for a while", async () => {
  const w = world();
  const tasks = w.boot();
  await tasks.assist(41, JOBWATCH);
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: ANSWERS }), { ok: false }, "not while the extension is still filling");
  await report(tasks, 100, { stage: "filled", note: "Needs your answer: Preferred shift." });
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: ANSWERS }), { ok: true, queued: 1 });
  assert.deepEqual(w.server.callsOf("learn")[0], [{ job_id: 41, answers: ANSWERS }], "the worker pins the job, not the page");
  assert.deepEqual(await tasks.onLearn(sender(7), { answers: ANSWERS }), { ok: false }, "another tab");
  assert.deepEqual(await tasks.onLearn(sender(100, 0, "https://www.linkedin.com/jobs/1"), { answers: ANSWERS }), { ok: false }, "a denied host");
  w.c.advance(LEARN_WINDOW_MS + 1);
  assert.deepEqual(await tasks.onLearn(sender(100), { answers: ANSWERS }), { ok: false });
});
