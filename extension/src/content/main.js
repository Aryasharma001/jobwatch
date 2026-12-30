(function (ns) {
  "use strict";
  // A repeat injection into the same document keeps the first boot, so its in-progress guard still holds.
  if (ns.main) return;
  const { MSG } = ns.messages;
  const { isDeniedHost } = ns.denylist;
  const { createWaiter } = ns.wait;
  const { fileFromChunks, makeBrowserDom, makeBrowserEnv, makeObserver } = ns.browser;
  const { runApply, runHarvest, runOutcome } = ns.run;

  async function send(message) {
    const res = await chrome.runtime.sendMessage(message);
    if (res && res.ok === false) throw new Error(res.error || "The extension's background worker refused the request.");
    return res;
  }

  const rpc = {
    plan: async (body) => (await send({ type: MSG.PLAN, body })).plan,
    async resumeFile() {
      const meta = await send({ type: MSG.RESUME_META });
      return fileFromChunks(meta, async (index) => (await send({ type: MSG.RESUME_CHUNK, index })).data, File);
    },
    report: (r) => chrome.runtime.sendMessage({ type: MSG.REPORT, ...r }),
    harvestHits: (r) => chrome.runtime.sendMessage({ type: MSG.HARVEST_HITS, ...r }),
    learn: (answers, draft = false) => chrome.runtime.sendMessage({ type: MSG.LEARN, answers, ...(draft ? { draft: true } : {}) }),
  };

  // One run per document: a repeat injection into the same page (a restarted worker, a late load event) never fills it twice.
  let started = false;

  async function boot() {
    if (isDeniedHost(location.hostname)) return;
    const dom = makeBrowserDom(window);
    const hello = await chrome.runtime.sendMessage({ type: MSG.HELLO, url: location.href });
    if (hello?.action === "harvest") return runHarvest({ root: document, dom, location, rpc });
    if ((hello?.action !== "apply" && hello?.action !== "outcome") || started) return;
    started = true;
    const wait = createWaiter({ observe: makeObserver(window) });
    const ctx = { root: document, win: window, dom, env: makeBrowserEnv(window, wait), wait, rpc, location, job: hello.job };
    if (hello.action === "outcome") return runOutcome({ ...ctx, before: hello.before }).catch(() => {});
    try {
      await runApply(ctx);
    } catch (e) {
      await rpc.report({ stage: "failed", note: `The extension stopped: ${String(e?.message ?? e).slice(0, 300)}` });
    }
  }

  ns.main = Object.freeze({ boot });
})((globalThis.JobwatchHelper ??= {}));
