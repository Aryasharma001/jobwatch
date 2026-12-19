import test from "node:test";
import assert from "node:assert/strict";
import { LEARN_CLOSE_GRACE_MS, LEARN_SLOTS_MAX, LEARN_WINDOW_MS, createTasks } from "../../extension/src/background/tasks.js";
import { clock, fakeBrowser, fakeServer, fakeStorage } from "./_fakes.mjs";
import { ns } from "./_ns.mjs";

const { cleanReport } = ns.messages;

const ORIGIN = "https://jobs.example.com/*";
const job = (id) => ({ id, url: `https://jobs.example.com/acme/${id}/apply`, title: "Backend Engineer", company: "Acme Corp", source: "lever", reason: "", resume: "default" });
const SHIFT = [{ label: "Preferred shift", kind: "select", options: ["Day", "Evening"], values: ["Day"] }];
const SHIFT_2 = [{ label: "Preferred shift", kind: "select", options: ["Day", "Evening"], values: ["Evening"] }];
const sender = (tabId) => ({ tab: { id: tabId }, frameId: 0, url: "https://jobs.example.com/acme/1/apply" });

function world(jobs = [job(41), job(42)], serverOverrides = {}) {
  const storage = fakeStorage();
  const queue = [...jobs];
  const server = fakeServer({ next: () => queue.shift() ?? null, ...serverOverrides });
  const browser = fakeBrowser({ granted: [ORIGIN], frames: [{ frameId: 0, origin: ORIGIN }] });
  const c = clock();
  const tasks = createTasks({ storage, server, browser, now: c.now });
  return { storage, server, browser, c, tasks };
}

async function handBack(w) {
  assert.equal(await w.tasks.tick(), "claimed");
  const tabId = w.storage.session.data.task.tabId;
  await w.tasks.onReport(sender(tabId), cleanReport({ stage: "needs_human", note: "Needs your answer: Preferred shift." }));
  return tabId;
}

test("two jobs handed back one after the other each keep their own slot and job", async () => {
  const w = world();
  const first = await handBack(w);
  const second = await handBack(w);
  assert.notEqual(first, second);
  assert.deepEqual(await w.tasks.onLearn(sender(first), { answers: SHIFT }), { ok: true, queued: 1 });
  assert.deepEqual(await w.tasks.onLearn(sender(second), { answers: SHIFT_2 }), { ok: true, queued: 1 });
  assert.deepEqual(w.server.callsOf("learn").map(([b]) => b.job_id), [41, 42], "the first hand-off is not overwritten by the second");
});

test("a tab closed right after a field was filled still sends what was typed, once", async () => {
  const w = world([job(41)]);
  const tab = await handBack(w);
  assert.deepEqual(await w.tasks.onLearn(sender(tab), { answers: SHIFT, draft: true }), { ok: true, queued: 0 });
  assert.equal(w.server.callsOf("learn").length, 0, "a draft is only kept");
  await w.tasks.onTabRemoved(tab);
  assert.deepEqual(w.server.callsOf("learn"), [[{ job_id: 41, answers: SHIFT }]]);
  assert.deepEqual(await w.tasks.onLearn(sender(tab), { answers: SHIFT }), { ok: true, queued: 0 }, "the page's late report repeats it");
  assert.equal(w.server.callsOf("learn").length, 1);
  assert.deepEqual(await w.tasks.onLearn(sender(tab), { answers: SHIFT_2 }), { ok: true, queued: 1 }, "a late change still counts");
  w.c.advance(LEARN_CLOSE_GRACE_MS + 1);
  assert.deepEqual(await w.tasks.onLearn(sender(tab), { answers: SHIFT }), { ok: false });
});

test("the page's last report and the tab's closing at the same moment send the answers once", async () => {
  const w = world([job(41)]);
  const tab = await handBack(w);
  await w.tasks.onLearn(sender(tab), { answers: SHIFT, draft: true });
  await Promise.all([w.tasks.onTabRemoved(tab), w.tasks.onLearn(sender(tab), { answers: SHIFT })]);
  assert.equal(w.server.callsOf("learn").length, 1);
});

test("a tab closed without a submit and without typing sends nothing and its slot goes", async () => {
  const w = world([job(41)]);
  const tab = await handBack(w);
  await w.tasks.onTabRemoved(tab);
  assert.equal(w.server.callsOf("learn").length, 0);
  w.c.advance(LEARN_CLOSE_GRACE_MS + 1);
  assert.deepEqual(await w.tasks.onLearn(sender(tab), { answers: SHIFT }), { ok: false });
  await w.tasks.onLearn(sender(tab), { answers: SHIFT, draft: true });
  assert.equal(w.server.callsOf("learn").length, 0);
});

test("a report the server could not take is sent when the tab closes", async () => {
  let down = true;
  const w = world([job(41)], { learn: () => { if (down) throw new Error("down"); return { queued: 1 }; } });
  const tab = await handBack(w);
  assert.deepEqual(await w.tasks.onLearn(sender(tab), { answers: SHIFT }), { ok: false });
  down = false;
  await w.tasks.onTabRemoved(tab);
  assert.equal(w.server.callsOf("learn").length, 2);
  assert.deepEqual(w.server.callsOf("learn")[1], [{ job_id: 41, answers: SHIFT }]);
});

test("a draft is never sent after the learning window ended", async () => {
  const w = world([job(41)]);
  const tab = await handBack(w);
  await w.tasks.onLearn(sender(tab), { answers: SHIFT, draft: true });
  w.c.advance(LEARN_WINDOW_MS + 1);
  await w.tasks.onTabRemoved(tab);
  assert.equal(w.server.callsOf("learn").length, 0);
});

test("only the newest slots are kept", async () => {
  const jobs = Array.from({ length: LEARN_SLOTS_MAX + 3 }, (_v, i) => job(100 + i));
  const w = world(jobs);
  const tabs = [];
  for (let i = 0; i < jobs.length; i++) {
    tabs.push(await handBack(w));
    w.c.advance(1000);
  }
  assert.equal(Object.keys(w.storage.session.data.learn).length, LEARN_SLOTS_MAX);
  assert.deepEqual(await w.tasks.onLearn(sender(tabs[0]), { answers: SHIFT }), { ok: false }, "the oldest slot went");
  assert.deepEqual(await w.tasks.onLearn(sender(tabs.at(-1)), { answers: SHIFT }), { ok: true, queued: 1 });
});

test("a tab closed while the helper was still filling opens no slot", async () => {
  const w = world([job(41)]);
  assert.equal(await w.tasks.tick(), "claimed");
  const tab = w.storage.session.data.task.tabId;
  await w.tasks.onTabRemoved(tab);
  assert.equal(w.storage.session.data.learn, undefined);
  assert.equal(w.storage.session.data.last.stage, "needs_human");
});
