// Lets `node --test tests/extension` (a directory argument) work on node 24, where directories are no longer expanded to their test files.
import { readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
for (const name of readdirSync(here).filter((f) => f.endsWith(".test.mjs")).sort()) await import(`./${name}`);
