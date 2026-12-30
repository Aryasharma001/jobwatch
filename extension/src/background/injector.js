import "../shared/denylist.js";

const { isDeniedHost, siteHost } = globalThis.JobwatchHelper.denylist;

export const CONTENT_ENTRY = "src/content/index.js";
// executeScript injects classic scripts in this order; each one adds its part to one namespace in the content script's world.
export const CONTENT_FILES = Object.freeze([
  "src/shared/labels.js", "src/shared/options.js", "src/shared/fields.js", "src/shared/denylist.js", "src/shared/captcha.js", "src/shared/b64.js",
  "src/shared/messages.js", "src/shared/harvest.js", "src/content/scan.js", "src/content/fill.js", "src/content/gate.js",
  "src/content/wait.js", "src/content/browser.js", "src/content/learn.js", "src/content/run.js", "src/content/main.js", CONTENT_ENTRY,
]);

export function originPattern(url) {
  const host = siteHost(url);
  return host ? `https://${host}/*` : null;
}

export function createBrowser(chrome) {
  async function permitted(url) {
    const pattern = originPattern(url);
    if (!pattern || isDeniedHost(url)) return { ok: false, pattern: null };
    return { ok: await chrome.permissions.contains({ origins: [pattern] }), pattern };
  }

  async function run(tabId, frameIds) {
    if (!frameIds.length) return [];
    try {
      await chrome.scripting.executeScript({ target: { tabId, frameIds }, files: [...CONTENT_FILES] });
      return frameIds;
    } catch {
      return [];
    }
  }

  return {
    hasOrigins: (origins) => chrome.permissions.contains({ origins }),
    // The new tab sits right after the jobwatch tab, in its window, opened from it and shown at once.
    async openTab({ url, windowId, index, openerTabId }) {
      const tab = await chrome.tabs.create({ url, windowId, index, openerTabId, active: true });
      return tab.id;
    },
    async tabInfo(tabId) {
      try {
        const tab = await chrome.tabs.get(tabId);
        return { status: String(tab?.status ?? ""), url: String(tab?.url ?? "") };
      } catch {
        return null;
      }
    },
    async focusTab(tabId) {
      const tab = await chrome.tabs.update(tabId, { active: true });
      if (tab?.windowId !== undefined) await chrome.windows?.update?.(tab.windowId, { focused: true });
    },
    async injectFrames(tabId, only = null) {
      const frames = (await chrome.webNavigation.getAllFrames({ tabId })) ?? [];
      const allowed = [];
      const blocked = new Set();
      for (const f of frames) {
        if (only !== null && f.frameId !== only) continue;
        const p = await permitted(f.url);
        if (p.ok) allowed.push(f.frameId);
        else if (p.pattern) blocked.add(p.pattern);
      }
      return { injected: await run(tabId, allowed), blocked: [...blocked] };
    },
    async injectTop(tabId) {
      return (await run(tabId, [0])).length > 0;
    },
    setBadge: (text, tabId) => chrome.action.setBadgeText(Number.isInteger(tabId) ? { text, tabId } : { text }).catch(() => {}),
  };
}
