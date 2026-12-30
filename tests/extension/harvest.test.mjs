import test from "node:test";
import assert from "node:assert/strict";
import { loadFixture, makeDom } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { collectResults, engineFor, unwrapResultUrl } = ns.harvest;
const { runHarvest } = ns.run;

const GOOGLE = "https://www.google.com/search?q=backend+engineer+jobs";
const BING = "https://www.bing.com/search?q=data+engineer";

test("engine detection needs a known engine, a results path, https and a query", () => {
  assert.deepEqual(engineFor(GOOGLE), { engine: "google", query: "backend engineer jobs", host: "www.google.com" });
  assert.equal(engineFor("https://www.google.co.in/search?q=x").engine, "google");
  assert.equal(engineFor("https://duckduckgo.com/?q=x").engine, "duckduckgo");
  assert.equal(engineFor("https://html.duckduckgo.com/html/?q=x").engine, "duckduckgo");
  assert.equal(engineFor("https://search.brave.com/search?q=x").engine, "brave");
  assert.equal(engineFor("https://search.yahoo.com/search?p=x").engine, "yahoo");
  assert.equal(engineFor("https://www.ecosia.org/search?q=x").engine, "ecosia");
  assert.equal(engineFor("https://www.google.com/maps?q=x"), null);
  assert.equal(engineFor("https://www.google.com/search"), null, "no query");
  assert.equal(engineFor("http://www.bing.com/search?q=x"), null);
  assert.equal(engineFor("https://google.evil.example/search?q=x"), null);
  assert.equal(engineFor("not a url"), null);
});

test("redirect wrappers are unwrapped to the real result URL", () => {
  assert.equal(unwrapResultUrl("/url?q=https://jobs.lever.co/acme/1&sa=U", GOOGLE), "https://jobs.lever.co/acme/1");
  assert.equal(unwrapResultUrl("https://www.bing.com/ck/a?!&u=a1aHR0cHM6Ly9qb2JzLmFzaGJ5aHEuY29tL2FjbWUvMTIz&ntb=1", BING), "https://jobs.ashbyhq.com/acme/123");
  assert.equal(unwrapResultUrl("https://duckduckgo.com/l/?uddg=https%3A%2F%2Facme.example%2Fjobs", "https://duckduckgo.com/?q=x"), "https://acme.example/jobs");
  assert.equal(unwrapResultUrl("https://r.search.yahoo.com/_ylt=x/RU=https%3a%2f%2facme.example%2fjob/RK=2/RS=y", "https://search.yahoo.com/search?p=x"), "https://acme.example/job");
  assert.equal(unwrapResultUrl("https://acme.example/jobs#apply", GOOGLE), "https://acme.example/jobs");
  assert.equal(unwrapResultUrl("javascript:void(0)", GOOGLE), null);
  assert.equal(unwrapResultUrl("mailto:test@example.com", GOOGLE), null);
});

test("google fixture: only visible, headed, external, unique results, those on never-opened sites included", () => {
  const doc = loadFixture("search_google.html");
  const res = collectResults(doc, makeDom(doc), GOOGLE);
  assert.equal(res.engine, "google");
  assert.equal(res.query, "backend engineer jobs");
  assert.deepEqual(res.hits.map((h) => h.url), ["https://boards.greenhouse.io/acmecorp/jobs/123",
    "https://jobs.lever.co/acmecorp/abc", "https://in.linkedin.com/jobs/view/backend-engineer-at-acme-corp-4100000001",
    "https://in.indeed.com/viewjob?jk=1"]);
  assert.deepEqual(res.hits.map((h) => h.title).slice(0, 3), ["Backend Engineer - Acme Corp", "Senior Backend Engineer (Remote)",
    "Acme Corp hiring Backend Engineer in Bengaluru, Karnataka, India | LinkedIn"]);
  assert.match(res.hits[2].snippet, /^Posted 2 days ago\. A result on a site the extension never opens/);
  assert.match(res.hits[0].snippet, /hiring a Backend Engineer in Bengaluru/);
  assert.ok(!res.hits[0].snippet.includes("Backend Engineer - Acme Corp"), "the title is not repeated in the snippet");
  assert.match(res.hits[1].snippet, /platform team/);
  for (const h of res.hits) assert.deepEqual(Object.keys(h), ["url", "title", "snippet"], "nothing else is read");
  assert.ok(!JSON.stringify(res).match(/hidden-job|no-heading|start=10|People also/));
});

test("bing fixture: headings wrap the links", () => {
  const doc = loadFixture("search_bing.html");
  const res = collectResults(doc, makeDom(doc), BING);
  assert.deepEqual(res.hits.map((h) => h.url), ["https://jobs.ashbyhq.com/acme/123", "https://www.glassdoor.co.in/job-listing/1",
    "https://acme.example.com/careers/data-engineer"]);
  assert.match(res.hits[2].snippet, /careers page/);
});

test("collection is capped and refuses non-search pages", () => {
  const doc = loadFixture("search_google.html");
  assert.equal(collectResults(doc, makeDom(doc), GOOGLE, { limit: 1 }).hits.length, 1);
  const refused = collectResults(doc, makeDom(doc), "https://jobs.example.com/list");
  assert.deepEqual(refused.hits, []);
  assert.match(refused.error, /not a search results page/);
});

test("runHarvest reports the hits once and refuses a denied page outright", async () => {
  const doc = loadFixture("search_google.html");
  const sent = [];
  const rpc = { harvestHits: async (r) => sent.push(r) };
  await runHarvest({ root: doc, dom: makeDom(doc), location: new URL(GOOGLE), rpc });
  assert.equal(sent.length, 1);
  assert.equal(sent[0].hits.length, 4);
  await runHarvest({ root: doc, dom: makeDom(doc), location: new URL("https://www.linkedin.com/search/results/all/?q=x"), rpc });
  assert.deepEqual(sent[1].hits, []);
  assert.match(sent[1].error, /deny list/);
});
