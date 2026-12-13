import test from "node:test";
import assert from "node:assert/strict";
import { scoreMatch, rank, dedupeItems, BUILTIN_PAGES } from "../../../src/jobwatch/web/static/js/modules/palette.js";

test("scoreMatch: empty query matches everything neutrally", () => {
  assert.equal(scoreMatch("", "Anything"), 1);
  assert.equal(scoreMatch("   ", "Anything"), 1);
});

test("scoreMatch: tiers exact > prefix > word start > substring > tokens > fuzzy > hint > none", () => {
  const s = (q, l, h) => scoreMatch(q, l, h);
  assert.ok(s("jobs", "Jobs") > s("jobs", "Jobs and more"));
  assert.ok(s("jo", "Jobs and more") > s("ob", "Jobs and more"));
  assert.ok(s("more", "Jobs and more") > s("ob", "Jobs and more"), "word start beats inner substring");
  assert.ok(s("ob", "Jobs and more") > s("jbs", "Jobs and more"), "substring beats subsequence");
  assert.ok(s("jbs", "Jobs and more") > s("zzz", "Jobs and more", "zzz hint"), "subsequence beats hint-only");
  assert.equal(s("zzz", "Jobs"), -1);
  assert.equal(s("secret", "Jobs", "my secret hint"), 50);
  assert.ok(s("jbs", "Jobs") > 100 && s("jbs", "Jobs") < 200);
});

test("scoreMatch: case and whitespace insensitive, multi-token", () => {
  assert.equal(scoreMatch("  NEEDS   you ", "Needs you"), 1000);
  assert.equal(scoreMatch("you needs", "Go to Needs you"), 300);
  assert.equal(scoreMatch("ndy", "Needs you") > 0, true);
});

test("scoreMatch: subsequence must be in order", () => {
  assert.equal(scoreMatch("bj", "jobs"), -1);
  assert.ok(scoreMatch("js", "jobs") > 0);
});

test("rank: filters, orders by score, stable on ties, honours limit", () => {
  const items = [
    { label: "Go to Settings" }, { label: "Settings" }, { label: "Sort settings list" }, { label: "Dashboard" },
  ];
  assert.deepEqual(rank(items, "settings").map((i) => i.label), ["Settings", "Sort settings list", "Go to Settings"]);
  assert.deepEqual(rank(items, "").map((i) => i.label), items.map((i) => i.label), "empty query keeps order");
  assert.equal(rank(items, "", 2).length, 2);
  assert.deepEqual(rank(items, "nomatch"), []);
});

test("rank: hint-only matches come last", () => {
  const items = [{ label: "Export", hint: "csv download" }, { label: "CSV import" }];
  assert.deepEqual(rank(items, "csv").map((i) => i.label), ["CSV import", "Export"]);
});

test("dedupeItems: first href wins, labels dedupe when no href", () => {
  const out = dedupeItems([
    { label: "Jobs", href: "/jobs" }, { label: "Go to Jobs", href: "/jobs" },
    { label: "Change theme" }, { label: "change  theme" }, { label: "Settings", href: "/settings" },
  ]);
  assert.deepEqual(out.map((i) => i.label), ["Jobs", "Change theme", "Settings"]);
});

test("BUILTIN_PAGES cover the main destinations with local hrefs", () => {
  assert.ok(BUILTIN_PAGES.length >= 7);
  for (const p of BUILTIN_PAGES) assert.ok(p.href.startsWith("/") && !p.href.startsWith("//"));
});
