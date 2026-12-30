/* copy.js: button[data-copy] puts the text of the textarea next to it on the clipboard and says "Copied" for a moment; where the
   clipboard is not available the text is selected for the person to copy.

   Exports: copyText, initCopy.
   Hooks: button[data-copy] with a textarea in the same parent.
   Hook additions: none. */

/** True when the text reached the clipboard. */
export async function copyText(text, clipboard = globalThis.navigator?.clipboard) {
  if (!clipboard || typeof clipboard.writeText !== "function") return false;
  try {
    await clipboard.writeText(String(text ?? ""));
    return true;
  } catch {
    return false;
  }
}

async function onClick(event) {
  const button = event.target?.closest?.("button[data-copy]");
  if (!button) return;
  const area = button.parentElement?.querySelector("textarea");
  if (!area) return;
  const label = button.querySelector(".btn__label") ?? button;
  if (await copyText(area.value)) {
    const was = label.textContent;
    label.textContent = "Copied";
    setTimeout(() => { label.textContent = was; }, 2000);
  } else {
    area.focus();
    area.select();
  }
}

let bound = false;
export function initCopy() {
  if (bound) return;
  bound = true;
  document.addEventListener("click", onClick);
}
