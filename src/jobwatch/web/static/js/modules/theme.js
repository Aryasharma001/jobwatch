/* theme.js: auto / light / dark. theme-boot.js already set <html data-theme> before paint; this adds the toggle.

   Exports: THEMES, normalizeTheme, nextTheme, themeFromQuery, readStoredTheme, applyTheme, cycleTheme, themeLabel, initTheme, syncThemeToggle.
   Hooks:
     [data-theme-toggle]   button; click cycles auto -> light -> dark. Gets aria-label "Theme: <name>. Change theme", data-theme-state="<name>".
     [data-theme-label]    optional element inside the toggle whose text becomes "Theme: <name>" ("Theme: System", "Theme: Light", "Theme: Dark").
   Hook additions: [data-theme-label] (optional).
   Storage key: localStorage "jw_theme". A ?theme= query value is applied but never stored. */

export const THEMES = ["auto", "light", "dark"];
const KEY = "jw_theme";

export const normalizeTheme = (value) => (THEMES.includes(value) ? value : "auto");

export function nextTheme(current) {
  return THEMES[(THEMES.indexOf(normalizeTheme(current)) + 1) % THEMES.length];
}

export const themeLabel = (theme) => ({ auto: "System", light: "Light", dark: "Dark" })[normalizeTheme(theme)];

/** Returns "light" | "dark" | "auto" for a ?theme= override, or null when absent or invalid. */
export function themeFromQuery(search) {
  const value = new URLSearchParams(search || "").get("theme");
  return THEMES.includes(value) ? value : null;
}

export function readStoredTheme(storage) {
  try { return normalizeTheme(storage?.getItem(KEY)); } catch { return "auto"; }
}

export function applyTheme(root, theme) {
  root.setAttribute("data-theme", normalizeTheme(theme));
}

/** Advance from the stored theme, persist, apply. Returns the new theme. */
export function cycleTheme(root = globalThis.document.documentElement, storage = globalThis.localStorage) {
  const next = nextTheme(readStoredTheme(storage));
  try { storage?.setItem(KEY, next); } catch { /* private mode: still apply for this page */ }
  applyTheme(root, next);
  syncThemeToggle();
  return next;
}

export function syncThemeToggle(doc = globalThis.document) {
  if (!doc) return;
  const shown = doc.documentElement.getAttribute("data-theme") || "auto";
  for (const button of doc.querySelectorAll("[data-theme-toggle]")) {
    button.dataset.themeState = shown;
    button.setAttribute("aria-label", `Theme: ${themeLabel(shown)}. Change theme`);
    const label = button.querySelector("[data-theme-label]");
    if (label) label.textContent = `Theme: ${themeLabel(shown)}`;
  }
}

let bound = false;
export function initTheme(doc = globalThis.document) {
  const root = doc.documentElement;
  const forced = themeFromQuery(globalThis.location?.search);
  applyTheme(root, forced ?? readStoredTheme(globalThis.localStorage));
  syncThemeToggle(doc);
  if (bound) return;
  bound = true;
  doc.addEventListener("click", (event) => {
    if (event.target.closest?.("[data-theme-toggle]")) cycleTheme(root);
  });
}
