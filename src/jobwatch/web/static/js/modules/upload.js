/* upload.js: the server reads no multipart bodies, so a file chosen in input[type=file][data-upload] travels in its form's hidden
   resume_b64 (base64) and resume_name fields, sent with a plain POST. A file over MAX_BYTES is refused at once and nothing is
   kept. Without this script the form still works with its typed path.

   Exports: MAX_BYTES, tooBig, readAsBase64, initUpload.
   Hooks: input[type=file][data-upload] inside a form with input[name=resume_b64] and input[name=resume_name].
   Hook additions: none. */

export const MAX_BYTES = 700000;

export function tooBig(file) {
  return Boolean(file) && Number(file.size) > MAX_BYTES;
}

/** The file's bytes as base64 (no data: prefix). */
export function readAsBase64(file, ReaderCtor = globalThis.FileReader) {
  return new Promise((resolve, reject) => {
    const reader = new ReaderCtor();
    reader.onload = () => resolve(String(reader.result || "").replace(/^data:[^,]*,/, ""));
    reader.onerror = () => reject(reader.error || new Error("read failed"));
    reader.readAsDataURL(file);
  });
}

async function onChange(event) {
  const input = event.target;
  if (!input?.matches?.("input[type=file][data-upload]") || !input.form) return;
  const data = input.form.querySelector('input[name="resume_b64"]');
  const name = input.form.querySelector('input[name="resume_name"]');
  if (!data || !name) return;
  data.value = "";
  name.value = "";
  const file = input.files?.[0];
  if (!file) return;
  if (tooBig(file)) {
    input.setCustomValidity("This file is over 700 KB. Save a smaller PDF, or type its path below.");
    input.reportValidity();
    return;
  }
  input.setCustomValidity("");
  try {
    data.value = await readAsBase64(file);
    name.value = file.name;
  } catch {
    input.setCustomValidity("This file could not be read. Type its path below instead.");
    input.reportValidity();
  }
}

let bound = false;
export function initUpload() {
  if (bound) return;
  bound = true;
  document.addEventListener("change", onChange);
}
