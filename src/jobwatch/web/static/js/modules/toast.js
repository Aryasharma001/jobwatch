/* toast.js: transient messages in the #toasts live region.

   Exports: toastDuration, normalizeAlert, normalizeUndo, safeLink, trimOldest, showToast, showAlertToast, showFlashToast, MAX_TOASTS,
     UNDO_MS.
   Hooks:
     #toasts   region with aria-live="polite". Quiet toasts are plain children. Loud alerts get role="alert" (announced immediately).
   Class names created (for the css agent): .toast with one of .toast--loud .toast--soft .toast--ok .toast--info .toast--warn,
     children .toast__title (strong), .toast__msg, .toast__link (a), .toast__close (button, aria-label "Dismiss").
   A toast can carry an Undo: form.toast__undo[data-enhance][method=post] (hidden fields + button.toast__undo-btn). enhance.js submits it
   in place; the toast hides at once and an undo toast stays for UNDO_MS.
   Hook additions: class names above. Toasts never auto-dismiss while hovered or focused. Clicking the body of a toast with a
   link opens the link (its Open link does the same); otherwise, and with the close button, it dismisses.
   No scripted animation: entry/exit transitions are css-only (and css must honour prefers-reduced-motion). */

export const MAX_TOASTS = 5;

export const UNDO_MS = 10000;

export const toastDuration = (kind, undo = false) => {
  const base = kind === "loud" ? 20000 : kind === "warn" ? 15000 : 9000;
  return undo ? Math.max(base, UNDO_MS) : base;
};

/** Local absolute paths only. */
export const safeLink = (link) => (typeof link === "string" && link.startsWith("/") && !link.startsWith("//") && !link.startsWith("/\\") ? link : "");

/** { action, fields: [[name, value], ...], label } from a server-provided undo, or null unless the action is a local path. Pure. */
export function normalizeUndo(undo) {
  const u = undo && typeof undo === "object" ? undo : null;
  const action = safeLink(u?.action);
  if (!action) return null;
  const fields = (Array.isArray(u.fields) ? u.fields : []).filter((p) => Array.isArray(p) && typeof p[0] === "string" && typeof p[1] === "string" && p[0]);
  return { action, fields: fields.map(([n, v]) => [n, v]), label: String(u.label || "Undo") };
}

/** Coerce a server alert object into what the UI needs. Pure. */
export function normalizeAlert(a) {
  const alert = a && typeof a === "object" ? a : {};
  return {
    id: Number.isFinite(Number(alert.id)) ? Number(alert.id) : 0,
    ts: Number(alert.ts) || 0,
    title: String(alert.title ?? ""),
    message: String(alert.message ?? ""),
    loud: Boolean(alert.loud),
    link: safeLink(alert.link),
  };
}

/** Which toasts to drop so at most `max` remain (oldest first). Pure on a length. */
export const trimOldest = (count, max = MAX_TOASTS) => Math.max(0, count - max);

export function showToast({ title = "", message = "", kind = "soft", link = "", undo = null } = {}, doc = globalThis.document) {
  const box = doc.getElementById("toasts");
  if (!box) return null;
  const node = doc.createElement("div");
  node.className = `toast toast--${kind}`;
  if (kind === "loud") node.setAttribute("role", "alert");
  if (title) {
    const strong = doc.createElement("strong");
    strong.className = "toast__title";
    strong.textContent = title;
    node.append(strong, " ");
  }
  const msg = doc.createElement("span");
  msg.className = "toast__msg";
  msg.textContent = message;
  node.append(msg);
  const href = safeLink(link);
  let open = null;
  if (href) {
    open = doc.createElement("a");
    open.className = "toast__link";
    open.href = href;
    open.textContent = "Open";
    node.append(" ", open);
  }
  const undoSpec = normalizeUndo(undo);
  let undoForm = null;
  if (undoSpec) {
    undoForm = doc.createElement("form");
    undoForm.method = "post";
    undoForm.action = undoSpec.action;
    undoForm.className = "toast__undo";
    undoForm.setAttribute("data-enhance", "");
    for (const [name, value] of undoSpec.fields) {
      const input = doc.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      undoForm.append(input);
    }
    const button = doc.createElement("button");
    button.type = "submit";
    button.className = "btn btn--ghost btn--sm toast__undo-btn";
    button.textContent = undoSpec.label;
    undoForm.append(button);
    node.append(undoForm);
  }
  const close = doc.createElement("button");
  close.type = "button";
  close.className = "toast__close";
  close.setAttribute("aria-label", "Dismiss");
  close.textContent = "x";
  node.append(close);

  let timer = null;
  let paused = false;
  const remove = () => { clearTimeout(timer); node.remove(); };
  const arm = () => { clearTimeout(timer); timer = setTimeout(() => (paused ? arm() : remove()), toastDuration(kind, Boolean(undoSpec))); };
  node.addEventListener("click", (event) => {
    if (event.target.closest("a, form")) return;
    if (open && !event.target.closest(".toast__close")) open.click();
    remove();
  });
  undoForm?.addEventListener("submit", () => { node.hidden = true; });
  node.addEventListener("pointerenter", () => { paused = true; });
  node.addEventListener("pointerleave", () => { paused = false; });
  node.addEventListener("focusin", () => { paused = true; });
  node.addEventListener("focusout", () => { paused = false; });
  box.append(node);
  arm();
  const extra = trimOldest(box.children.length);
  for (let i = 0; i < extra; i++) box.firstElementChild?.remove();
  return node;
}

export function showAlertToast(alert, doc) {
  const a = normalizeAlert(alert);
  return showToast({ title: a.title, message: a.message, kind: a.loud ? "loud" : "soft", link: a.link }, doc);
}

/** Flash kinds from the server: ok, info, warn (anything else becomes info). `undo`: see normalizeUndo. */
export function showFlashToast(text, kind = "info", doc, undo = null) {
  if (!text) return null;
  return showToast({ message: text, kind: ["ok", "info", "warn"].includes(kind) ? kind : "info", undo }, doc);
}
