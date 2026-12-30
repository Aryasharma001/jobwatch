/* notifications.js: jobwatch alerts as Chrome notifications, shown by an open jobwatch tab.

   Exports: KEY, SHOWN_KEY, SHOWN_MAX, alertKey, notificationFor, targetUrl, createShownLog, browserAlertsOn, streamUrl,
            switchNote, setBrowserAlerts, showBrowserAlert, initBrowserAlerts.
   Hooks (Settings, Checking and alerts):
     [data-browser-alerts-box]   hidden until this browser can show notifications.
     input[data-browser-alerts]  the switch. Turning it on asks for the browser's permission (that needs this click); it stays on
                                 only once the permission is granted.
     [data-browser-alerts-note]  one sentence: what is on, or why it cannot be.
   Storage: localStorage "jw_browser_alerts" ("on" while the switch is on) and "jw_browser_alerts_shown" (the keys of the last
   SHOWN_MAX alerts a tab showed, so no two tabs show the same one).
   While it is on and permitted, the live stream's address carries notify=1 (streamUrl), so jobwatch leaves out its own popup on
   Windows and keeps the sound. live.js passes only the alerts that came on this tab's own stream: with one stream for every tab
   that is the tab holding it. A click focuses that tab and opens the alert's link in it. */

import { safeLink } from "./toast.js";

export const KEY = "jw_browser_alerts";
export const SHOWN_KEY = "jw_browser_alerts_shown";
export const SHOWN_MAX = 50;

/** "<id>@<ts>": one alert, also across server restarts (alert ids start again at 1). "" without an id. Pure. */
export function alertKey(a) {
  const id = Number(a?.id) || 0;
  return id > 0 ? `${id}@${Number(a?.ts) || 0}` : "";
}

/** { title, options } for new Notification(), or null when the alert is not one to show outside the page (pop). Pure. */
export function notificationFor(a) {
  const key = alertKey(a);
  if (!key || a?.pop !== true) return null;
  return {
    title: String(a.title || "jobwatch"),
    options: { body: String(a.message ?? ""), tag: `jobwatch-${key}`, requireInteraction: Boolean(a.loud),
               data: { link: safeLink(a.link) || "/" } },
  };
}

/** The address a click opens in the jobwatch tab: the alert's local link (else Jobs) on that tab's origin. Pure. */
export function targetUrl(a, origin) {
  return new URL(safeLink(a?.link) || "/", origin).href;
}

/** claim(key): true for the first tab that asks for that key; every tab reads and writes the same `storage` list. */
export function createShownLog(storage, max = SHOWN_MAX) {
  const read = () => {
    try { const v = JSON.parse(storage?.getItem(SHOWN_KEY) || "[]"); return Array.isArray(v) ? v : []; } catch { return []; }
  };
  return {
    claim(key) {
      const seen = read();
      if (!key || seen.includes(key)) return false;
      try { storage?.setItem(SHOWN_KEY, JSON.stringify([...seen, key].slice(-max))); } catch { /* full or blocked */ }
      return true;
    },
  };
}

export function browserAlertsOn(storage = globalThis.localStorage, N = globalThis.Notification) {
  try { return typeof N === "function" && N.permission === "granted" && storage?.getItem(KEY) === "on"; } catch { return false; }
}

/** The live stream's address, with notify=1 while this browser shows alerts as notifications. Pure. */
export function streamUrl(base, on) {
  return on ? `${base}${base.includes("?") ? "&" : "?"}notify=1` : base;
}

/** The switch's note for a permission ("granted" | "denied" | "default") and whether it is on. Pure. */
export function switchNote(permission, on) {
  if (permission === "denied") {
    return "Chrome blocks notifications for jobwatch. Allow them in the site settings (the icon left of the address), " +
      "then turn this on again.";
  }
  return on ? "On. Strong matches and dream company roles show as Chrome notifications while a jobwatch tab is open." : "";
}

/** Turn it on (asking for the permission first when the browser has not been asked) or off. -> whether it is on now. */
export async function setBrowserAlerts(on, { N = globalThis.Notification, storage = globalThis.localStorage } = {}) {
  let granted = false;
  if (on && typeof N === "function") {
    let permission = N.permission;
    if (permission === "default") {
      try { permission = await N.requestPermission(); } catch { permission = "denied"; }
    }
    granted = permission === "granted";
  }
  try { storage?.setItem(KEY, granted ? "on" : "off"); } catch { /* blocked */ }
  return granted;
}

/** One alert as a notification when it is on, the alert pops, and no other tab showed it. -> the Notification or null. */
export function showBrowserAlert(a, { N = globalThis.Notification, storage = globalThis.localStorage, win = globalThis,
  log = createShownLog(storage) } = {}) {
  const spec = notificationFor(a);
  if (!spec || !browserAlertsOn(storage, N) || !log.claim(alertKey(a))) return null;
  let n;
  try { n = new N(spec.title, spec.options); } catch { return null; }
  const url = targetUrl(a, win.location.origin);
  n.onclick = (event) => {
    event?.preventDefault?.();
    try { win.focus(); } catch { /* the browser decides */ }
    win.location.assign(url);
    n.close?.();
  };
  return n;
}

function sync(doc) {
  const N = globalThis.Notification;
  const on = browserAlertsOn();
  for (const box of doc.querySelectorAll("[data-browser-alerts-box]")) box.hidden = typeof N !== "function";
  for (const input of doc.querySelectorAll("input[data-browser-alerts]")) input.checked = on;
  for (const note of doc.querySelectorAll("[data-browser-alerts-note]")) note.textContent = switchNote(N?.permission, on);
}

let bound = false;

/** Binds the switch (delegated, so it works after in-place swaps). onChange(): the choice or the permission changed here or in
 *  another tab, so the live stream must open again with the new address. */
export function initBrowserAlerts({ onChange = () => {}, doc = globalThis.document } = {}) {
  sync(doc);
  if (bound) return;
  bound = true;
  const changed = () => { sync(doc); onChange(); };
  doc.addEventListener("change", (event) => {
    const input = event.target.closest?.("input[data-browser-alerts]");
    if (input) setBrowserAlerts(input.checked).then(changed);
  });
  globalThis.addEventListener?.("storage", (event) => { if (event.key === KEY) changed(); });
  globalThis.navigator?.permissions?.query?.({ name: "notifications" })
    .then((status) => { status.addEventListener?.("change", changed); })
    .catch(() => {});
}
