import test from "node:test";
import assert from "node:assert/strict";
import {
  KEY, SHOWN_KEY, SHOWN_MAX, alertKey, browserAlertsOn, createShownLog, notificationFor, setBrowserAlerts, showBrowserAlert,
  streamUrl, switchNote, targetUrl,
} from "../../../src/jobwatch/web/static/js/modules/notifications.js";
import { memoryStorage } from "./support.mjs";

const ORIGIN = "http://127.0.0.1:8765";
const strong = { id: 7, ts: 1767000000.5, title: "Strong match (91): Acme Corp", message: "Backend Engineer (Bengaluru).",
                 loud: true, pop: true, link: "/job/42", kind: "job" };

class FakeNotification {
  static permission = "granted";
  static made = [];
  static asked = 0;
  static answer = "granted";
  static async requestPermission() { FakeNotification.asked += 1; return FakeNotification.answer; }
  constructor(title, options) {
    Object.assign(this, { title, options, closed: false });
    FakeNotification.made.push(this);
  }
  close() { this.closed = true; }
  static reset(permission = "granted") {
    Object.assign(FakeNotification, { permission, made: [], asked: 0, answer: "granted" });
  }
}

const fakeWin = () => {
  const win = { focused: 0, opened: [], location: { origin: ORIGIN, assign: (u) => win.opened.push(u) } };
  win.focus = () => { win.focused += 1; };
  return win;
};

test("alert -> notification options: title, body, a tag per alert, requireInteraction for strong matches", () => {
  assert.deepEqual(notificationFor(strong), {
    title: "Strong match (91): Acme Corp",
    options: { body: "Backend Engineer (Bengaluru).", tag: "jobwatch-7@1767000000.5", requireInteraction: true,
               data: { link: "/job/42" } },
  });
  const quiet = notificationFor({ ...strong, loud: false, link: "https://example.com/x" });
  assert.equal(quiet.options.requireInteraction, false);
  assert.equal(quiet.options.data.link, "/", "a link that is not local opens Jobs");
  assert.equal(notificationFor({ ...strong, pop: false }), null, "only alerts meant to show outside the page");
  assert.equal(notificationFor({ ...strong, pop: "yes" }), null);
  assert.equal(notificationFor({ ...strong, id: 0 }), null);
  assert.equal(notificationFor(null), null);
  assert.notEqual(alertKey(strong), alertKey({ ...strong, ts: 5 }), "the same id after a restart is another alert");
});

test("click -> the alert's link on the jobwatch tab's origin", () => {
  assert.equal(targetUrl({ link: "/?told=20261231101507abcd" }, ORIGIN), `${ORIGIN}/?told=20261231101507abcd`);
  assert.equal(targetUrl({ link: "/job/3" }, "http://localhost:9000"), "http://localhost:9000/job/3");
  for (const link of ["//evil.example/x", "https://example.com", "javascript:alert(1)", "", undefined]) {
    assert.equal(targetUrl({ link }, ORIGIN), `${ORIGIN}/`, String(link));
  }
});

test("de-duplication: the first tab to claim an alert shows it, every other tab and a second try do not", () => {
  const shared = memoryStorage();
  const tabA = createShownLog(shared);
  const tabB = createShownLog(shared);
  assert.equal(tabA.claim("7@1"), true);
  assert.equal(tabB.claim("7@1"), false);
  assert.equal(tabA.claim("7@1"), false);
  assert.equal(tabB.claim("8@1"), true);
  assert.equal(tabA.claim(""), false);
  for (let i = 0; i < SHOWN_MAX + 10; i++) tabA.claim(`k${i}`);
  assert.equal(JSON.parse(shared.getItem(SHOWN_KEY)).length, SHOWN_MAX, "the list stays short");
  const broken = createShownLog({ getItem: () => "not json", setItem: () => { throw new Error("full"); } });
  assert.equal(broken.claim("9@1"), true, "a broken store never stops the notification");
});

test("on only with the switch on and the permission granted; the stream address says so", () => {
  FakeNotification.reset("granted");
  assert.equal(browserAlertsOn(memoryStorage({ [KEY]: "on" }), FakeNotification), true);
  assert.equal(browserAlertsOn(memoryStorage({ [KEY]: "off" }), FakeNotification), false);
  assert.equal(browserAlertsOn(memoryStorage(), FakeNotification), false);
  FakeNotification.reset("denied");
  assert.equal(browserAlertsOn(memoryStorage({ [KEY]: "on" }), FakeNotification), false);
  assert.equal(browserAlertsOn(memoryStorage({ [KEY]: "on" }), undefined), false);
  assert.equal(streamUrl("/api/events", true), "/api/events?notify=1");
  assert.equal(streamUrl("/api/events?since=3", true), "/api/events?since=3&notify=1");
  assert.equal(streamUrl("/api/events", false), "/api/events");
});

test("turning it on asks for the permission once and stays off when it is refused", async () => {
  const storage = memoryStorage();
  FakeNotification.reset("default");
  assert.equal(await setBrowserAlerts(true, { N: FakeNotification, storage }), true);
  assert.deepEqual([FakeNotification.asked, storage.getItem(KEY)], [1, "on"]);
  FakeNotification.reset("default");
  FakeNotification.answer = "denied";
  assert.equal(await setBrowserAlerts(true, { N: FakeNotification, storage }), false);
  assert.equal(storage.getItem(KEY), "off");
  FakeNotification.reset("denied");
  assert.equal(await setBrowserAlerts(true, { N: FakeNotification, storage }), false);
  assert.equal(FakeNotification.asked, 0, "a refused permission is not asked again");
  FakeNotification.reset("granted");
  assert.equal(await setBrowserAlerts(false, { N: FakeNotification, storage }), false);
  assert.equal(storage.getItem(KEY), "off");
  assert.match(switchNote("denied", false), /site settings/);
  assert.match(switchNote("granted", true), /^On\./);
  assert.equal(switchNote("default", false), "");
});

test("showBrowserAlert: shown once across tabs, and a click focuses the tab and opens the link in it", () => {
  FakeNotification.reset("granted");
  const storage = memoryStorage({ [KEY]: "on" });
  const win = fakeWin();
  const n = showBrowserAlert(strong, { N: FakeNotification, storage, win });
  assert.equal(n.title, strong.title);
  assert.equal(n.options.tag, "jobwatch-7@1767000000.5");
  assert.equal(showBrowserAlert(strong, { N: FakeNotification, storage, win: fakeWin() }), null, "another tab: already shown");
  let prevented = false;
  n.onclick({ preventDefault: () => { prevented = true; } });
  assert.deepEqual([prevented, win.focused, win.opened, n.closed], [true, 1, [`${ORIGIN}/job/42`], true]);
  assert.equal(FakeNotification.made.length, 1);
  assert.equal(showBrowserAlert({ ...strong, id: 8, pop: false }, { N: FakeNotification, storage, win }), null);
  const off = memoryStorage();
  assert.equal(showBrowserAlert({ ...strong, id: 9 }, { N: FakeNotification, storage: off, win }), null, "switch off");
  FakeNotification.reset("denied");
  assert.equal(showBrowserAlert({ ...strong, id: 10 }, { N: FakeNotification, storage, win }), null, "no permission");
});
