import test from "node:test";
import assert from "node:assert/strict";
import { THEMES, normalizeTheme, nextTheme, themeFromQuery, readStoredTheme, applyTheme, cycleTheme, themeLabel } from "../../../src/jobwatch/web/static/js/modules/theme.js";
import { memoryStorage } from "./support.mjs";

test("themes cycle auto -> light -> dark -> auto", () => {
  assert.deepEqual(THEMES, ["auto", "light", "dark"]);
  assert.equal(nextTheme("auto"), "light");
  assert.equal(nextTheme("light"), "dark");
  assert.equal(nextTheme("dark"), "auto");
  assert.equal(nextTheme("garbage"), "light", "unknown counts as auto");
  assert.equal(nextTheme(undefined), "light");
});

test("normalizeTheme and labels", () => {
  assert.equal(normalizeTheme("dark"), "dark");
  assert.equal(normalizeTheme("<script>"), "auto");
  assert.equal(themeLabel("dark"), "Dark");
  assert.equal(themeLabel("zzz"), "Auto");
});

test("themeFromQuery accepts only known values", () => {
  assert.equal(themeFromQuery("?theme=dark"), "dark");
  assert.equal(themeFromQuery("?a=1&theme=light"), "light");
  assert.equal(themeFromQuery("?theme=auto"), "auto");
  assert.equal(themeFromQuery("?theme=neon"), null);
  assert.equal(themeFromQuery(""), null);
  assert.equal(themeFromQuery(undefined), null);
});

test("readStoredTheme tolerates missing or throwing storage", () => {
  assert.equal(readStoredTheme(memoryStorage({ jw_theme: "dark" })), "dark");
  assert.equal(readStoredTheme(memoryStorage()), "auto");
  assert.equal(readStoredTheme(null), "auto");
  assert.equal(readStoredTheme({ getItem() { throw new Error("blocked"); } }), "auto");
});

test("cycleTheme persists and applies; a query override is never written", () => {
  const attrs = {};
  const root = { setAttribute: (k, v) => { attrs[k] = v; } };
  const storage = memoryStorage();
  assert.equal(cycleTheme(root, storage), "light");
  assert.equal(attrs["data-theme"], "light");
  assert.equal(storage.getItem("jw_theme"), "light");
  assert.equal(cycleTheme(root, storage), "dark");
  assert.equal(cycleTheme(root, storage), "auto");
  applyTheme(root, "dark");   // what the ?theme override does: apply only
  assert.equal(attrs["data-theme"], "dark");
  assert.equal(storage.getItem("jw_theme"), "auto");
});
