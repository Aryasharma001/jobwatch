(function (ns) {
  "use strict";
  // A repeat injection into the same document keeps the first boot, so its in-progress guard still holds.
  if (ns.main) return;
  const { MSG } = ns.messages;
  const { isDeniedHost } = ns.denylist;
  const { createWaiter } = ns.wait;
  const { fileFromChunks, makeBrowserDom, makeBrowserEnv, makeObserver } = ns.browser;
  const { runApply, runHarvest } = ns.run;

  async function send(message) {
    const res = await chrome.runtime.sendMessage(message);
    if (res && res.ok === false) throw new Error(res.error || "The helper's background worker refused the request.");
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

  let applying = false;

  async function boot() {
    if (isDeniedHost(location.hostname)) return;
    const dom = makeBrowserDom(window);
    const hello = await chrome.runtime.sendMessage({ type: MSG.HELLO, url: location.href });
    if (hello?.action === "harvest") return runHarvest({ root: document, dom, location, rpc });
    if (hello?.action !== "apply" || applying) return;
    applying = true;
    try {
      const wait = createWaiter({ observe: makeObserver(window) });
      await runApply({ root: document, win: window, dom, env: makeBrowserEnv(window, wait), wait, rpc, location, job: hello.job });
    } catch (e) {
      await rpc.report({ stage: "failed", note: `The helper stopped: ${String(e?.message ?? e).slice(0, 300)}`, confirmation: false });
    } finally {
      applying = false;
    }
  }

  ns.main = Object.freeze({ boot });
})((globalThis.JobwatchHelper ??= {}));
