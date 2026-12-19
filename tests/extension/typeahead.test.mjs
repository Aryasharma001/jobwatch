import test from "node:test";
import assert from "node:assert/strict";
import { makeDom, makeEnv, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { comboDisplay, scanFields } = ns.scan;
const { applyAction, fillCombobox } = ns.fill;
const { runApply } = ns.run;

const SHELL = (id, label) => `<label for="${id}">${label}</label><div class="select-shell"><div class="select__control"><div class="select__value-container"><div class="select__placeholder">Select...</div><div class="select__input-container"><input id="${id}" class="select__input" role="combobox" aria-autocomplete="list" type="text"></div></div></div></div>`;
const AMBIGUOUS_PLACE = "More than one place matches your city: add your state or region to your answers.";
const AMBIGUOUS_REGION = "More than one place matches your city and region.";
const STUCK = "The choice did not stick.";

// A search-as-you-type picker: ArrowDown opens an empty list, typing shows at most `limit` suggestions containing the text on the
// next task, a click on a suggestion shows it as the value (the first `ignoreClicks` clicks do nothing), Escape closes.
function searchPicker(doc, id, items, { limit = 5, ignoreClicks = 0 } = {}) {
  const input = doc.getElementById(id);
  const shell = input.closest(".select-shell");
  const listId = `${id}-listbox`;
  const menu = () => doc.getElementById(listId);
  let ignored = 0;
  const clicked = [];
  const close = () => {
    menu()?.remove();
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-controls");
  };
  const choose = (text) => {
    const vc = shell.querySelector(".select__value-container");
    vc.querySelector(".select__placeholder")?.remove();
    vc.querySelector(".select__single-value")?.remove();
    const d = doc.createElement("div");
    d.setAttribute("class", "select__single-value");
    d.textContent = text;
    vc.insertBefore(d, vc.children[0] ?? null);
    input.value = "";
    close();
  };
  const render = (texts) => {
    menu()?.remove();
    const box = doc.createElement("div");
    box.setAttribute("role", "listbox");
    box.setAttribute("id", listId);
    for (const t of texts) {
      const o = doc.createElement("div");
      o.setAttribute("role", "option");
      o.textContent = t;
      o.addEventListener("click", () => {
        clicked.push(t);
        if (ignored < ignoreClicks) ignored++;
        else choose(t);
      });
      box.appendChild(o);
    }
    shell.appendChild(box);
    input.setAttribute("aria-expanded", "true");
    input.setAttribute("aria-controls", listId);
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && !menu()) setImmediate(() => render([]));
    if (e.key === "Escape") close();
  });
  input.addEventListener("input", () => {
    const q = input.value.toLowerCase();
    if (menu() && q) setImmediate(() => render(items.filter((t) => t.toLowerCase().includes(q)).slice(0, limit)));
  });
  return { input, clicked };
}

function picker(items, opts) {
  const doc = parseHTML(`<!doctype html><html><body><form>${SHELL("candidate-location", "Location (City)")}<button type="submit">Submit application</button></form></body></html>`);
  const dom = makeDom(doc);
  const widget = searchPicker(doc, "candidate-location", items, opts);
  const env = makeEnv(doc);
  return { doc, dom, env, ...widget, entry: scanFields(doc, dom).lookup.get("id:candidate-location") };
}

const typed = (env) => env.log.filter((x) => x[0] === "set" && x[2] !== "").map((x) => x[2]);
const MANY = ["IL", "MO", "OR", "OH", "VA", "MA", "TN", "KY"].map((s) => `Springfield, ${s}, USA`);

test("location: a capped list without the profile region is searched again as 'City, Region' and the one fitting suggestion picked", async () => {
  const p = picker(MANY, { limit: 3 });
  const res = await fillCombobox(p.entry, "Springfield", p.env, p.dom, { city: "Springfield", country: "United States", region: "MA" });
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(p.input), "Springfield, MA, USA");
  assert.deepEqual(typed(p.env), ["Springfield", "Springfield, MA"], "the city first, then city and region");
  assert.deepEqual(p.clicked, ["Springfield, MA, USA"], "only the winner is clicked");
});

test("location: the plan's ordered queries are tried in turn after the city alone is ambiguous", async () => {
  const p = picker(MANY, { limit: 3 });
  const context = { city: "Springfield", country: "United States", queries: ["Springfield, Massachusetts", "Springfield, MA"] };
  const res = await applyAction({ action: "fill", value: "Springfield", context }, p.entry, { env: p.env, dom: p.dom, getFile: async () => null });
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(p.input), "Springfield, MA, USA");
  assert.deepEqual(typed(p.env), ["Springfield", "Springfield, Massachusetts", "Springfield, MA"]);
});

test("location: still ambiguous after the retry, nothing is clicked, the reason is kept and the suggestions seen are named", async () => {
  const counties = ["Springfield, Clark County, Illinois, United States", "Springfield, Sangamon County, Illinois, United States"];
  const p = picker(counties);
  const res = await fillCombobox(p.entry, "Springfield", p.env, p.dom, { city: "Springfield", country: "United States", region: "IL" });
  assert.deepEqual([res.status, res.reason], ["unconfirmed", AMBIGUOUS_REGION]);
  assert.deepEqual(res.seen, counties);
  assert.deepEqual(p.clicked, []);
  assert.equal(p.input.value, "", "the typed text is cleared");
  assert.equal(p.doc.querySelector(".select__single-value"), null, "no suggestion was chosen");
  assert.deepEqual(typed(p.env), ["Springfield", "Springfield, IL"]);

  const bare = picker(MANY, { limit: 3 });
  const none = await fillCombobox(bare.entry, "Springfield", bare.env, bare.dom, { city: "Springfield", country: "United States" });
  assert.deepEqual([none.status, none.reason], ["unconfirmed", AMBIGUOUS_PLACE]);
  assert.deepEqual(none.seen, MANY.slice(0, 3));
  assert.deepEqual(typed(bare.env), ["Springfield"], "without a region or queries there is nothing else to type");
});

test("location: suggestions that name only the state are resolved by the profile region, never by first-wins", async () => {
  const short = ["Springfield, IL", "Springfield, MO"];
  const a = picker(short);
  const ok = await fillCombobox(a.entry, "Springfield", a.env, a.dom, { city: "Springfield", country: "United States", region: "Illinois" });
  assert.equal(ok.status, "filled", ok.reason);
  assert.equal(comboDisplay(a.input), "Springfield, IL");
  const b = picker(short);
  const amb = await fillCombobox(b.entry, "Springfield", b.env, b.dom, { city: "Springfield", country: "United States" });
  assert.deepEqual([amb.status, amb.reason], ["unconfirmed", AMBIGUOUS_PLACE]);
  assert.deepEqual(b.clicked, []);
});

test("location: a two-part suggestion is never taken when a suggestion names another country's state or region", async () => {
  const OTHER_PLACE = "The places offered for your city name other countries or regions: choose yours yourself.";
  for (const [items, context] of [
    [["London, ON", "London, Greater London"], { city: "London", country: "United Kingdom" }],
    [["Cambridge, MA", "Cambridge, Cambridgeshire"], { city: "Cambridge", country: "United Kingdom" }],
    [["Hyderabad, Pakistan", "Hyderabad, Sindh"], { city: "Hyderabad", country: "India" }],
  ]) {
    const p = picker(items);
    const res = await fillCombobox(p.entry, context.city, p.env, p.dom, context);
    assert.deepEqual([res.status, res.reason], ["unconfirmed", OTHER_PLACE], items.join(" / "));
    assert.deepEqual(res.seen, items);
    assert.deepEqual(p.clicked, []);
    assert.equal(p.doc.querySelector(".select__single-value"), null);
  }
  for (const [items, context] of [
    [["London, ON", "London, Greater London, England"], { city: "London", country: "United Kingdom" }],
    [["Cambridge, MA", "Cambridge, Cambridgeshire, England"], { city: "Cambridge", country: "United Kingdom" }],
  ]) {
    const p = picker(items);
    const res = await fillCombobox(p.entry, context.city, p.env, p.dom, context);
    assert.equal(res.status, "filled", "a suggestion naming one of the UK's nations names the UK");
    assert.equal(comboDisplay(p.input), items[1]);
  }
  const us = picker(["Portland, OR", "Portland, ME"]);
  const ok = await fillCombobox(us.entry, "Portland", us.env, us.dom, { city: "Portland", country: "United States", region: "Maine" });
  assert.equal(ok.status, "filled", ok.reason);
  assert.equal(comboDisplay(us.input), "Portland, ME");
});

test("foreignPlace: another country's state codes and names, never the person's own", () => {
  const { foreignPlace } = ns.options;
  assert.equal(foreignPlace("ON", "United Kingdom"), true);
  assert.equal(foreignPlace("Massachusetts", "United Kingdom"), true);
  assert.equal(foreignPlace("IN", "India"), false, "the profile country settles a code shared with a US state");
  assert.equal(foreignPlace("Indiana", "India"), true);
  assert.equal(foreignPlace("USA", "India"), true);
  assert.equal(foreignPlace("UK", "United Kingdom"), false);
  assert.equal(foreignPlace("WA", "Australia"), false);
  assert.equal(foreignPlace("Telangana", "India"), false);
  assert.equal(foreignPlace("England", "United Kingdom"), false);
  assert.equal(foreignPlace("Greater London", "United Kingdom"), false);
});

test("custom dropdown: a choice that does not take on the first click is tried once more and read back; one that never takes stops after two tries", async () => {
  const once = picker(["Bengaluru, Karnataka, India"], { ignoreClicks: 1 });
  const res = await fillCombobox(once.entry, "Bengaluru", once.env, once.dom);
  assert.equal(res.status, "filled", res.reason);
  assert.equal(comboDisplay(once.input), "Bengaluru, Karnataka, India");
  assert.deepEqual(once.clicked, ["Bengaluru, Karnataka, India", "Bengaluru, Karnataka, India"]);

  const never = picker(["Bengaluru, Karnataka, India"], { ignoreClicks: 99 });
  const bad = await fillCombobox(never.entry, "Bengaluru", never.env, never.dom);
  assert.deepEqual([bad.status, bad.reason], ["unconfirmed", STUCK]);
  assert.equal(never.clicked.length, 2, "one retry, no more");
  assert.equal(never.input.value, "");
});

test("the hand-off note names the suggestions the person has to choose from", async () => {
  const doc = parseHTML(`<!doctype html><html><body><form><label for="email">Email *</label><input id="email" type="email" required>
    <label for="resume">Resume</label><input id="resume" type="file">${SHELL("candidate-location", "Location (City)")}
    <button type="submit">Submit application</button></form></body></html>`);
  searchPicker(doc, "candidate-location", MANY, { limit: 2 });
  const dom = makeDom(doc);
  const env = makeEnv(doc);
  const reports = [];
  const plan = { fills: [{ ref: "id:email", action: "fill", value: "test@example.com" },
    { ref: "id:candidate-location", action: "fill", value: "Springfield", context: { city: "Springfield", country: "United States" } }],
  missing: [], verdict: "auto", reason: "", submit_allowed: true };
  const rpc = { plan: async () => plan, resumeFile: async () => null, report: async (r) => reports.push(r) };
  const wait = { settle: env.settle, waitFor: (check, ms) => env.waitFor(check, Math.min(ms, 300)) };
  await runApply({ root: doc, dom, env, wait, rpc, location: new URL("https://acme.example.com/jobs/1"), job: { id: 7 } });
  const last = reports.at(-1);
  assert.equal(last.stage, "needs_human");
  assert.match(last.note, /Did not stick: Location \(City\) \(suggestions: Springfield, IL, USA; Springfield, MO, USA\)\./);
  assert.deepEqual(last.detail.unconfirmed, ["Location (City)"], "the detail list keeps the bare label");
});
