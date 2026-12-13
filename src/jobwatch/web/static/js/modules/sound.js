/* sound.js: Web Audio beeps for new alerts, with the "click once to enable sound" bar browsers force on us.

   Exports: beepPlan, soundEnabled, setSoundEnabled, beep, unlockAudio, initSound, syncSoundButton.
   Hooks:
     #sound-bar            banner, hidden by default; JS un-hides it when a beep is blocked by autoplay policy, hides it after any user gesture.
     [data-sound-toggle]   button; click flips sound on/off. Gets aria-pressed ("true" = sound on) and data-sound-state="on|off".
     [data-sound-label]    optional element inside the toggle whose text becomes "Sound: on" / "Sound: off".
     [data-sound-test]     button; plays the loud pattern once.
   Hook additions: [data-sound-label] (optional), data-sound-state on the toggle.
   Storage key: localStorage "jw_sound" ("off" disables; anything else is on). */

const KEY = "jw_sound";

/** Frequencies (Hz) to play in sequence. Pure. */
export const beepPlan = (loud) => (loud ? [880, 1175, 880, 1175, 880, 1175] : [1000]);

export function soundEnabled(storage = globalThis.localStorage) {
  try { return storage?.getItem(KEY) !== "off"; } catch { return true; }
}

export function setSoundEnabled(on, storage = globalThis.localStorage) {
  try { storage?.setItem(KEY, on ? "on" : "off"); } catch { /* ignore */ }
  syncSoundButton();
}

let ctx = null;

function ensureAudio() {
  const Ctor = globalThis.AudioContext || globalThis.webkitAudioContext;
  if (!Ctor) return null;
  try { ctx ??= new Ctor(); } catch { return null; }
  if (ctx.state === "suspended") ctx.resume?.().catch?.(() => {});
  return ctx;
}

function showSoundBar(visible) {
  const bar = globalThis.document?.getElementById("sound-bar");
  if (bar) bar.hidden = !visible;
}

export function beep(loud = false) {
  if (!soundEnabled()) return;
  if (!ctx || ctx.state !== "running") { showSoundBar(true); return; }
  let t = ctx.currentTime;
  for (const freq of beepPlan(loud)) {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, t);
    gain.gain.exponentialRampToValueAtTime(0.35, t + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.26);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(t);
    osc.stop(t + 0.28);
    t += 0.3;
  }
}

export function unlockAudio() {
  ensureAudio();
  if (!ctx) return;
  if (ctx.state === "running") showSoundBar(false);
  else ctx.resume?.().then(() => showSoundBar(false)).catch(() => {});
}

export function syncSoundButton(doc = globalThis.document) {
  const on = soundEnabled();
  for (const button of doc.querySelectorAll("[data-sound-toggle]")) {
    button.setAttribute("aria-pressed", String(on));
    button.dataset.soundState = on ? "on" : "off";
    const label = button.querySelector("[data-sound-label]");
    if (label) label.textContent = `Sound: ${on ? "on" : "off"}`;
  }
}

let bound = false;
export function initSound(doc = globalThis.document) {
  syncSoundButton(doc);
  if (bound) return;
  bound = true;
  for (const type of ["click", "keydown", "touchstart"]) doc.addEventListener(type, unlockAudio, { passive: true });
  doc.addEventListener("click", (event) => {
    if (event.target.closest?.("[data-sound-toggle]")) setSoundEnabled(!soundEnabled());
    const test = event.target.closest?.("[data-sound-test]");
    if (test) { ensureAudio(); setTimeout(() => beep(true), 50); }
  });
}
