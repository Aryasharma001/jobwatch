import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { CONTENT_ENTRY, CONTENT_FILES } from "../../extension/src/background/injector.js";
import "../../extension/src/shared/denylist.js";

const { isDeniedHost } = globalThis.JobwatchHelper.denylist;

const ROOT = fileURLToPath(new URL("../../extension/", import.meta.url));
const manifest = JSON.parse(readFileSync(join(ROOT, "manifest.json"), "utf8"));

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

const FILES = walk(ROOT);
const SOURCES = FILES.filter((p) => /\.(?:js|html|css|json)$/.test(p));
const JS = FILES.filter((p) => p.endsWith(".js"));
const rel = (p) => relative(ROOT, p).split("\\").join("/");

function staticImports(file) {
  const src = readFileSync(file, "utf8");
  return [...src.matchAll(/^\s*import\s[^"']*["']([^"']+)["']/gm)].map((m) => resolve(dirname(file), m[1]));
}

function closure(entry) {
  const seen = new Set();
  const stack = [entry];
  while (stack.length) {
    const f = stack.pop();
    if (seen.has(f)) continue;
    seen.add(f);
    stack.push(...staticImports(f));
  }
  return seen;
}

test("manifest is MV3 for Chrome and Edge with the expected identity", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.name, "jobwatch");
  assert.equal(manifest.minimum_chrome_version, "120");
  assert.match(manifest.version, /^\d+\.\d+\.\d+$/);
  assert.equal(manifest.background.type, "module");
  assert.equal(manifest.browser_specific_settings, undefined, "no Firefox settings");
  assert.equal(manifest.key, undefined, "no invented key; the README explains how to add one");
});

test("permissions are minimal: local server and the vendor application sites, other sites optional, one content script for jobwatch's pages", () => {
  assert.deepEqual(manifest.permissions, ["storage", "scripting", "alarms", "webNavigation", "sidePanel", "activeTab"]);
  assert.deepEqual(manifest.host_permissions, [
    "http://127.0.0.1:8765/*", "https://*.ashbyhq.com/*", "https://*.greenhouse.io/*", "https://*.lever.co/*", "https://*.recruitee.com/*",
    "https://*.workable.com/*",
  ]);
  for (const p of manifest.host_permissions.slice(1)) {
    assert.match(p, /^https:\/\/\*\.[a-z0-9-]+\.[a-z]{2,}\/\*$/);
    const host = p.slice("https://*.".length, -2);
    assert.equal(isDeniedHost(`jobs.${host}`), false, `${p} is on the deny list`);
  }
  assert.deepEqual(manifest.host_permissions.slice(1).map((p) => p.replace("https://*.", "").replace("/*", "")),
    [...globalThis.JobwatchHelper.denylist.ATS_HOSTS], "the vendor hosts a run may follow are the manifest's");
  assert.deepEqual(manifest.optional_host_permissions, ["https://*/*"]);
  assert.deepEqual(manifest.content_scripts, [{
    matches: ["http://127.0.0.1:8765/*", "http://localhost:8765/*"], js: ["src/shared/messages.js", "src/bridge/page.js", "src/bridge/boot.js"],
    run_at: "document_start", all_frames: false,
  }], "only the jobwatch app's own pages get a declared script; job sites are injected after a click on Assisted apply");
  assert.equal(manifest.externally_connectable, undefined);
  assert.equal(manifest.content_security_policy.extension_pages, "script-src 'self'; object-src 'self'");
});

test("every file the manifest references exists", () => {
  const refs = [manifest.background.service_worker, manifest.action.default_popup, manifest.side_panel.default_path, ...CONTENT_FILES,
    ...manifest.content_scripts.flatMap((c) => c.js)];
  for (const r of refs) {
    assert.ok(!r.includes("*"), `${r}: list files, not globs`);
    assert.ok(existsSync(join(ROOT, r)), `${r} is missing`);
  }
  for (const page of [manifest.action.default_popup, manifest.side_panel.default_path]) {
    const html = readFileSync(join(ROOT, page), "utf8");
    for (const m of html.matchAll(/(?:src|href)="([^"]+)"/g)) assert.ok(existsSync(resolve(dirname(join(ROOT, page)), m[1])), `${page} -> ${m[1]}`);
  }
});

test("every module the service worker and pages import exists", () => {
  for (const entry of [manifest.background.service_worker, "src/ui/popup.js", "src/ui/panel.js"]) {
    for (const f of closure(join(ROOT, entry))) assert.ok(existsSync(f), `${rel(f)} (from ${entry})`);
  }
});

test("nothing is web-accessible, so a page cannot probe for the helper; content parts load in dependency order", () => {
  assert.equal(manifest.web_accessible_resources, undefined);
  const parts = JS.map(rel).filter((r) => /^src\/(?:content|shared)\//.test(r)).sort();
  assert.deepEqual([...CONTENT_FILES].sort(), parts, "every content and shared script is injected, and only those");
  assert.equal(CONTENT_FILES.at(-1), CONTENT_ENTRY);
  const defined = new Set();
  for (const f of CONTENT_FILES) {
    const src = readFileSync(join(ROOT, f), "utf8");
    for (const m of src.matchAll(/= ns\.(\w+);/g)) assert.ok(defined.has(m[1]), `${f} uses ns.${m[1]} before it is injected`);
    if (f === CONTENT_ENTRY) continue;
    const own = [...src.matchAll(/\bns\.(\w+) = /g)].map((m) => m[1]);
    assert.deepEqual(own, [f.split("/").at(-1).replace(/\.js$/, "")], `${f} adds exactly its own part`);
    defined.add(own[0]);
  }
});

test("the injected files are classic scripts that load nothing at run time; everything parses", () => {
  for (const f of [...CONTENT_FILES, ...manifest.content_scripts.flatMap((c) => c.js)]) {
    const src = readFileSync(join(ROOT, f), "utf8");
    assert.ok(!/^\s*(?:import|export)\s/m.test(src), `${f}: executeScript cannot inject ES module syntax`);
    assert.ok(!/\bimport\s*\(|runtime\.getURL/.test(src), `${f}: loads extension files at run time`);
  }
  for (const f of JS) execFileSync(process.execPath, ["--check", f]);
});

test("no remote code, eval, inline scripts or remote scripts anywhere in the package", () => {
  for (const f of SOURCES) {
    const src = readFileSync(f, "utf8");
    const name = rel(f);
    assert.ok(!/\beval\s*\(/.test(src), `${name}: eval`);
    assert.ok(!/new\s+Function\s*\(/.test(src), `${name}: new Function`);
    assert.ok(!/importScripts\s*\(/.test(src), `${name}: importScripts`);
    assert.ok(!/setTimeout\s*\(\s*["'`]/.test(src), `${name}: string timer`);
    assert.ok(!/\binnerHTML\b|outerHTML|insertAdjacentHTML|document\.write/.test(src), `${name}: HTML injection`);
    if (f.endsWith(".html")) {
      for (const m of src.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
        assert.match(m[1], /\bsrc="[^"]+"/, `${name}: inline script`);
        assert.ok(!/src="(?:https?:)?\/\//.test(m[1]), `${name}: remote script`);
        assert.equal(m[2].trim(), "", `${name}: inline script body`);
      }
      assert.ok(!/\son[a-z]+=/i.test(src), `${name}: inline event handler`);
    }
    for (const m of src.matchAll(/https?:\/\/[^\s"'`)]+/g)) {
      if (name.startsWith("src/shared/harvest.js") || name === "README.md" || name === "manifest.json") continue;
      assert.match(m[0], /^http:\/\/(?:127\.0\.0\.1|localhost):8765(?:$|\/)|^https:\/\/\*\/\*$|^https:\/\/\$\{|^https:\/\/$/, `${name}: unexpected URL ${m[0]}`);
    }
  }
});

test("denied job boards are named only in the deny list; no placeholder or vendor names", () => {
  const denied = /linkedin|indeed|naukri|glassdoor|instahyre|wellfound|cutshort/i;
  for (const f of FILES) {
    const src = readFileSync(f, "utf8");
    const name = rel(f);
    if (name !== "src/shared/denylist.js") assert.ok(!denied.test(src), `${name} names a denied site`);
    assert.ok(!/\b(?:TODO|FIXME|XXX|HACK)\b|console\.log|debugger/.test(src), `${name}: leftover marker`);
  }
});

test("the content side never touches the token and only the service worker uses fetch", () => {
  for (const f of JS) {
    const src = readFileSync(f, "utf8");
    const name = rel(f);
    if (!name.startsWith("src/background/")) {
      assert.ok(!/\bfetch\s*\(/.test(src), `${name}: fetch outside the service worker`);
      assert.ok(!/\btoken\b/.test(src), `${name}: mentions the token`);
      assert.ok(!/storage\.local\.get/.test(src), `${name}: reads local storage`);
    }
  }
});

test("the extension never presses Submit: no content script clicks a submit control or calls a form's submit", () => {
  for (const f of JS.filter((p) => /src\/(?:content|bridge|shared)\//.test(rel(p)))) {
    const src = readFileSync(f, "utf8");
    const name = rel(f);
    assert.ok(!/\.(?:requestSubmit|submit)\s*\(/.test(src), `${name}: submits a form`);
    assert.ok(!/decideSubmit|findSubmit|findNext|submit_allowed|submitAllowed/.test(src), `${name}: a submit decision`);
  }
  const run = readFileSync(join(ROOT, "src/content/run.js"), "utf8");
  const clicks = [...run.matchAll(/env\.click\(([^)]*)\)/g)].map((m) => m[1]);
  assert.deepEqual(clicks, ["page.click"], "the only click is the posting's one Apply control that shows the form");
});

test("the page bridge talks only to the service worker and touches no token or storage", () => {
  const src = readFileSync(join(ROOT, "src/bridge/page.js"), "utf8");
  assert.ok(!/\bfetch\s*\(|storage\.|\btoken\b|innerHTML|\beval\b/.test(src));
  assert.match(src, /event\.source !== win \|\| event\.origin !== origin/);
});
