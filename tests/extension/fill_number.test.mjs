import test from "node:test";
import assert from "node:assert/strict";
import { makeDom, makeEnv, parseHTML } from "./_dom.mjs";
import { ns } from "./_ns.mjs";

const { scanFields } = ns.scan;
const { fillText } = ns.fill;

function numberForm() {
  const doc = parseHTML(`<!doctype html><html><body><form>
    <label for="phone">Phone *</label><input id="phone" type="number">
    <label for="years">Years of experience</label><input id="years" type="number">
    <label for="count">Team size</label><input id="count" type="number">
    </form></body></html>`);
  for (const el of doc.querySelectorAll("input")) {
    Object.defineProperty(el, "value", { configurable: true, get() { return this._v ?? ""; }, set(v) { this._v = /^-?\d+(?:\.\d+)?$/.test(String(v)) ? String(v) : ""; } });
  }
  const scan = scanFields(doc, makeDom(doc));
  return { doc, env: makeEnv(doc), entry: (id) => scan.lookup.get(`id:${id}`) };
}

test("a number input gets a formatted phone number as digits only, and a plain number as given", async () => {
  const { doc, env, entry } = numberForm();
  assert.equal((await fillText(entry("phone"), "+1 555 010 0100", env)).status, "filled");
  assert.equal(doc.getElementById("phone").value, "15550100100");
  assert.equal((await fillText(entry("years"), "3.5", env)).status, "filled");
  assert.equal(doc.getElementById("years").value, "3.5");
  assert.equal((await fillText(entry("count"), " 12 ", env)).status, "filled");
  assert.equal(doc.getElementById("count").value, "12");
  assert.deepEqual(env.log.filter((x) => x[0] === "set").map((x) => x[2]), ["15550100100", "3.5", "12"]);
});

test("a number input with no digits to give is left alone, and a page that drops the number is caught by the read-back", async () => {
  const { doc, env, entry } = numberForm();
  const none = await fillText(entry("years"), "N/A", env);
  assert.deepEqual([none.status, none.reason], ["unconfirmed", "The field takes a number only."]);
  assert.deepEqual(env.log, []);
  const phone = doc.getElementById("phone");
  phone.addEventListener("blur", () => { phone.value = ""; });
  const dropped = await fillText(entry("phone"), "+1 555 010 0100", env);
  assert.deepEqual([dropped.status, dropped.reason], ["unconfirmed", "The page did not keep the value."]);
});
