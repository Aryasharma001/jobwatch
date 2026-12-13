import test from "node:test";
import assert from "node:assert/strict";
import { beepPlan, soundEnabled } from "../../../src/jobwatch/web/static/js/modules/sound.js";
import { memoryStorage } from "./support.mjs";

test("beepPlan: one tone quiet, six alternating loud", () => {
  assert.deepEqual(beepPlan(false), [1000]);
  assert.deepEqual(beepPlan(true), [880, 1175, 880, 1175, 880, 1175]);
});

test("soundEnabled is on unless stored as off", () => {
  assert.equal(soundEnabled(memoryStorage()), true);
  assert.equal(soundEnabled(memoryStorage({ jw_sound: "on" })), true);
  assert.equal(soundEnabled(memoryStorage({ jw_sound: "off" })), false);
  assert.equal(soundEnabled({ getItem() { throw new Error("x"); } }), true);
});
