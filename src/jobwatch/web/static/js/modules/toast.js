/* toast.js: transient messages in the #toasts live region.

   Exports: toastDuration, normalizeAlert, safeLink, trimOldest, showToast, showAlertToast, showFlashToast, MAX_TOASTS.
   Hooks:
     #toasts   region with aria-live="polite". Quiet toasts are plain children. Loud alerts get role="alert" (announced immediately).
   Class names created (for the css agent): .toast with one of .toast--loud .toast--soft .toast--ok .toast--info .toast--warn,
     children .toast__title (strong), .toast__msg, .toast__link (a), .toast__close (button, aria-label "Dismiss").
   Hook additions: class names above. Toasts never auto-dismiss while hovered or focused, and clicking the body dismisses.
   No scripted animation: entry/exit transitions are css-only (and css must honour prefers-reduced-motion). */

export const MAX_TOASTS = 5;

export const toastDuration = (kind) => (kind === "loud" ? 20000 : kind === "warn" ? 15000 : 9000);

/** Local absolute paths only. */
export const safeLink = (link) => (typeof link === "string" && link.startsWith("/") && !link.startsWith("//") && !link.startsWith("/\\") ? link : "");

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

export function showToast({ title = "", message = "", kind = "soft", link = "" } = {}, doc = globalThis.document) {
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
  if (href) {
    const a = doc.createElement("a");
    a.className = "toast__link";
    a.href = href;
    a.textContent = "Open";
    node.append(" ", a);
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
  const arm = () => { clearTimeout(timer); timer = setTimeout(() => (paused ? arm() : remove()), toastDuration(kind)); };
  node.addEventListener("click", (event) => {
    if (event.target.closest("a")) return;
    remove();
  });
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

/** Flash kinds from the server: ok, info, warn (anything else becomes info). */
export function showFlashToast(text, kind = "info", doc) {
  if (!text) return null;
  return showToast({ message: text, kind: ["ok", "info", "warn"].includes(kind) ? kind : "info" }, doc);
}
