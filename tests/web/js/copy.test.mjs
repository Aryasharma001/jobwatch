import test from "node:test";
import assert from "node:assert/strict";
import { copyText } from "../../../src/jobwatch/web/static/js/modules/copy.js";

test("copyText writes to the clipboard and says whether it could", async () => {
  const seen = [];
  assert.equal(await copyText("Email: test@example.com", { writeText: async (t) => { seen.push(t); } }), true);
  assert.deepEqual(seen, ["Email: test@example.com"]);
  assert.equal(await copyText("x", { writeText: async () => { throw new Error("denied"); } }), false);
  assert.equal(await copyText("x", undefined), false, "no clipboard: the text is selected instead");
  assert.equal(await copyText(null, { writeText: async (t) => { seen.push(t); } }), true);
  assert.equal(seen.at(-1), "");
});
