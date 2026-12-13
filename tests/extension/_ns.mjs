// Loads the content scripts in the order the worker injects them (minus the entry that boots) and returns their namespace. Not a test file.
import { CONTENT_ENTRY, CONTENT_FILES } from "../../extension/src/background/injector.js";

for (const f of CONTENT_FILES) if (f !== CONTENT_ENTRY) await import(new URL(`../../extension/${f}`, import.meta.url));

export const ns = globalThis.JobwatchHelper;
