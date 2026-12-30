/* main.js: entry point (type="module"). Initialises every module once the DOM is ready and again after in-place swaps.
   Module hook lists live at the top of each file in ./modules/. Nothing here touches the network except through those modules.

   Lifecycle: DOMContentLoaded -> init; "jw:swap" (enhance.js) -> re-init the per-page bits; "pagehide" -> stop timers and the event stream;
   "pageshow" with event.persisted (back/forward cache) -> start live updates again. */

import { initAssist } from "./modules/assist.js";
import { initCopy } from "./modules/copy.js";
import { initEnhance } from "./modules/enhance.js";
import { initForms, stopForms } from "./modules/forms.js";
import { initKeys } from "./modules/keys.js";
import { initLive, leaveLive, refreshLive, restartLive, stopLive } from "./modules/live.js";
import { initBrowserAlerts } from "./modules/notifications.js";
import { initPalette, togglePalette } from "./modules/palette.js";
import { initProgress } from "./modules/progress.js";
import { $, lightDismiss, openDialog } from "./modules/dom.js";
import { cycleTheme, initTheme, syncThemeToggle } from "./modules/theme.js";
import { initSound, setSoundEnabled, soundEnabled, syncSoundButton } from "./modules/sound.js";
import { initUpload } from "./modules/upload.js";

function builtins() {
  return [
    { label: "Change theme", hint: "system, light, dark", run: () => cycleTheme() },
    { label: "Keyboard shortcuts", hint: "?", run: () => openDialog($("#shortcuts")) },
    { label: "Toggle sound", hint: "alerts", run: () => setSoundEnabled(!soundEnabled()) },
  ];
}

function init() {
  initTheme();
  initSound();
  initEnhance();
  initProgress({ onLeave: leaveLive });
  initForms();
  initCopy();
  initAssist();
  initUpload();
  initKeys({ onPalette: togglePalette });
  initPalette(builtins());
  lightDismiss($("#shortcuts"));
  initLive();
  initBrowserAlerts({ onChange: restartLive });
}

function boot() {
  init();
  document.addEventListener("jw:swap", (event) => {
    initForms();
    syncThemeToggle();
    syncSoundButton();
    initBrowserAlerts({ onChange: restartLive });
    if (event.detail?.preview) refreshLive(false); else refreshLive();
  });
  globalThis.addEventListener("pagehide", () => { stopLive(); stopForms(); });
  globalThis.addEventListener("pageshow", (event) => { if (event.persisted) { initLive(); initForms(); } });
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot, { once: true });
else boot();
