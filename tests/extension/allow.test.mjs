import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { ALL_SITES, ALL_SITES_NOTE, allowState, bindAllow, renderAllow } from "../../extension/src/ui/allow.js";
import { pendingOrigins } from "../../extension/src/ui/view.js";

const ORIGIN = "https://jobs.example.com/*";
const asking = { tasks: [{ tabId: 100, phase: "permission", origins: [ORIGIN], blocked: [], job: { id: 1, url: "https://jobs.example.com/1" } }] };

function button() {
  const handlers = [];
  return { hidden: true, textContent: "", addEventListener: (type, fn) => type === "click" && handlers.push(fn), click: () => handlers.forEach((fn) => fn()) };
}

function setup(status) {
  const els = { allow: button(), allowAll: button(), note: button() };
  const requests = [];
  let granted = true;
  const refreshed = [];
  let current = status;
  bindAllow({
    ...els, getStatus: () => current,
    permissions: { request: (arg) => (requests.push(arg), Promise.resolve(granted)) },
    onGranted: () => refreshed.push(true),
  });
  return { els, requests, refreshed, set: (s) => { current = s; }, deny: () => { granted = false; } };
}

test("the Allow button shows when the phase is permission and names the host", () => {
  const els = { allow: button(), allowAll: button(), note: button() };
  const state = renderAllow(els, asking);
  assert.equal(state.show, true);
  assert.equal(els.allow.hidden, false);
  assert.equal(els.allow.textContent, "Allow jobs.example.com");
  assert.equal(els.allowAll.hidden, false);
  assert.equal(els.note.hidden, false);
  renderAllow(els, { tasks: [{ phase: "running", origins: [], blocked: [] }, { phase: "handed", origins: [], blocked: [] }] });
  assert.deepEqual([els.allow.hidden, els.allowAll.hidden, els.note.hidden], [true, true, true]);
  renderAllow(els, null);
  assert.equal(allowState({}).show, false);
});

test("a form inside another site's frame offers Allow for that site", () => {
  const els = { allow: button(), allowAll: button(), note: button() };
  renderAllow(els, { tasks: [{ phase: "running", origins: [], blocked: ["https://forms.example.org/*"] }] });
  assert.equal(els.allow.textContent, "Allow forms.example.org");
});

test("several tabs waiting for access are allowed with one click, each site once", () => {
  const els = { allow: button(), allowAll: button(), note: button() };
  const status = { tasks: [{ phase: "permission", origins: [ORIGIN] }, { phase: "permission", origins: ["https://careers.example.org/*", ORIGIN] },
    { phase: "running", blocked: ["https://forms.example.net/*"] }] };
  assert.deepEqual(pendingOrigins(status), [ORIGIN, "https://careers.example.org/*", "https://forms.example.net/*"]);
  assert.equal(renderAllow(els, status).label, "Allow jobs.example.com, careers.example.org, forms.example.net");
});

test("permissions.request is called only from a click, once per click, with exactly the pending site", async () => {
  const s = setup(asking);
  renderAllow(s.els, asking);
  assert.equal(s.requests.length, 0, "rendering and binding never ask");
  s.els.allow.click();
  assert.deepEqual(s.requests, [{ origins: [ORIGIN] }]);
  await Promise.resolve();
  assert.equal(s.refreshed.length, 1, "a grant refreshes the popup and fills the waiting tabs");
  s.deny();
  s.els.allow.click();
  await Promise.resolve();
  assert.equal(s.requests.length, 2);
  assert.equal(s.refreshed.length, 1, "a refusal changes nothing");
});

test("a paired extension without access to every site offers Allow all job sites from the start, and only that", () => {
  const els = { allow: button(), allowAll: button(), note: button() };
  renderAllow(els, { paired: true, allSites: false });
  assert.deepEqual([els.allow.hidden, els.allowAll.hidden, els.note.hidden], [true, false, false]);
  assert.equal(els.note.textContent, ALL_SITES_NOTE);
  const s = setup({ paired: true, allSites: false });
  s.els.allow.click();
  s.els.allowAll.click();
  assert.deepEqual(s.requests, [{ origins: [ALL_SITES] }]);
  renderAllow(els, { paired: true, allSites: true });
  assert.deepEqual([els.allow.hidden, els.allowAll.hidden, els.note.hidden], [true, true, true]);
});

test("with nothing pending a click asks for nothing", () => {
  const s = setup({});
  s.els.allow.click();
  s.els.allowAll.click();
  assert.equal(s.requests.length, 0);
});

test("Allow all job sites is a separate click, asks for https://*/* only, and says what it covers", () => {
  const s = setup(asking);
  s.els.allowAll.click();
  assert.deepEqual(s.requests, [{ origins: [ALL_SITES] }]);
  assert.equal(ALL_SITES, "https://*/*");
  for (const part of [/any https page/, /Assisted apply/, /deny list/, /never presses Submit/, /never adds anything to a page/, /only to jobwatch on this computer/, /Site access/]) assert.match(ALL_SITES_NOTE, part);
  assert.deepEqual(pendingOrigins({ tasks: [{ phase: "permission", origins: [ALL_SITES, ORIGIN] }] }), [ORIGIN], "per site stays the default: the wildcard is never in the per-site list");
});

test("permissions.request appears in one place only: the click handlers of allow.js", () => {
  const root = fileURLToPath(new URL("../../extension/src/", import.meta.url));
  const walk = (dir) => readdirSync(dir).flatMap((n) => (statSync(join(dir, n)).isDirectory() ? walk(join(dir, n)) : [join(dir, n)]));
  const users = walk(root).filter((p) => p.endsWith(".js") && /permissions\??\.request\(/.test(readFileSync(p, "utf8")));
  assert.deepEqual(users.map((p) => p.slice(root.length)), ["ui/allow.js"]);
});
