import test from "node:test";
import assert from "node:assert/strict";
import { MAX_BYTES, readAsBase64, tooBig } from "../../../src/jobwatch/web/static/js/modules/upload.js";

class FakeReader {
  readAsDataURL(file) {
    queueMicrotask(() => {
      if (file.fail) { this.error = new Error("unreadable"); this.onerror(); return; }
      this.result = "data:application/pdf;base64," + Buffer.from(file.bytes).toString("base64");
      this.onload();
    });
  }
}

test("a file over the limit is refused before it is read", () => {
  assert.equal(MAX_BYTES, 700000);
  assert.equal(tooBig({ size: MAX_BYTES }), false);
  assert.equal(tooBig({ size: MAX_BYTES + 1 }), true);
  assert.equal(tooBig(null), false);
});

test("readAsBase64 gives the bytes without the data: prefix", async () => {
  const b64 = await readAsBase64({ bytes: "%PDF-1.4 test" }, FakeReader);
  assert.equal(Buffer.from(b64, "base64").toString(), "%PDF-1.4 test");
  await assert.rejects(readAsBase64({ fail: true }, FakeReader), /unreadable/);
});
