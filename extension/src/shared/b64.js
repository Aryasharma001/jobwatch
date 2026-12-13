(function (ns) {
  "use strict";
  const CHUNK_CHARS = 512 * 1024;

  function chunkString(text, size = CHUNK_CHARS) {
    const s = String(text ?? "");
    if (!Number.isInteger(size) || size <= 0 || size % 4 !== 0) throw new RangeError("chunk size must be a positive multiple of 4");
    const out = [];
    for (let i = 0; i < s.length; i += size) out.push(s.slice(i, i + size));
    return out;
  }

  function chunkCount(length, size = CHUNK_CHARS) {
    return Math.ceil(Math.max(0, length) / size);
  }

  function joinChunks(chunks) {
    return chunks.join("");
  }

  function base64ToBytes(b64) {
    const bin = atob(String(b64).replace(/\s+/g, ""));
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return bytes;
  }

  function bytesToBase64(bytes) {
    let bin = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) bin += String.fromCharCode(...bytes.subarray(i, i + step));
    return btoa(bin);
  }

  ns.b64 = Object.freeze({ CHUNK_CHARS, chunkString, chunkCount, joinChunks, base64ToBytes, bytesToBase64 });
})((globalThis.JobwatchHelper ??= {}));
