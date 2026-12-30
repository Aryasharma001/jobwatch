(function (ns) {
  "use strict";
  const { base64ToBytes, joinChunks } = ns.b64;
  const { sendsForm } = ns.gate;

  function protoFor(win, el) {
    if (el instanceof win.HTMLTextAreaElement) return win.HTMLTextAreaElement.prototype;
    if (el instanceof win.HTMLSelectElement) return win.HTMLSelectElement.prototype;
    return win.HTMLInputElement.prototype;
  }

  function makeEvent(win, type, init = {}) {
    const base = { bubbles: true, cancelable: true, composed: true, ...init };
    if (type === "input") return new win.InputEvent("input", base);
    if (type === "mousedown" || type === "mouseup" || type === "click") return new win.MouseEvent(type, { ...base, view: win, button: 0 });
    if (type === "keydown" || type === "keyup") return new win.KeyboardEvent(type, base);
    if (type === "focus" || type === "blur") return new win.FocusEvent(type, { ...base, bubbles: false });
    if (type === "focusin" || type === "focusout") return new win.FocusEvent(type, base);
    return new win.Event(type, base);
  }

  function makeBrowserDom(win) {
    const doc = win.document;
    return {
      root: doc,
      isVisible: (el) => (typeof el.checkVisibility === "function" ? el.checkVisibility({ checkVisibilityCSS: true }) : el.getClientRects().length > 0),
      rect: (el) => {
        const r = el.getBoundingClientRect();
        return { x: r.x + win.scrollX, y: r.y + win.scrollY, width: r.width, height: r.height };
      },
      visibleText: (el) => (el === doc ? doc.body?.innerText ?? "" : el.innerText ?? el.textContent ?? ""),
      getById: (id) => doc.getElementById(id),
    };
  }

  function makeBrowserEnv(win, wait = ns.wait.createWaiter({ observe: makeObserver(win) })) {
    const doc = win.document;
    // Writing through the prototype setter bypasses value trackers that frameworks install on the element itself.
    const setValue = (el, value) => Object.getOwnPropertyDescriptor(protoFor(win, el), "value").set.call(el, value);
    // A click (or a click event) on a control that sends a form would send it: those presses are the person's alone.
    return {
      setValue,
      dispatch: (el, type, init) => (type === "click" && sendsForm(el) ? false : el.dispatchEvent(makeEvent(win, type, init))),
      click: (el) => (sendsForm(el) ? false : (el.click(), true)),
      focus: (el) => el.focus({ preventScroll: true }),
      blur: (el) => {
        if (doc.activeElement === el) el.blur();
        else {
          el.dispatchEvent(makeEvent(win, "blur"));
          el.dispatchEvent(makeEvent(win, "focusout"));
        }
      },
      key: (el, key) => {
        el.dispatchEvent(makeEvent(win, "keydown", { key, code: key }));
        el.dispatchEvent(makeEvent(win, "keyup", { key, code: key }));
      },
      tick: () =>
        new Promise((resolve) => {
          // A MessageChannel task is not throttled in background tabs the way setTimeout is.
          const ch = new win.MessageChannel();
          ch.port1.onmessage = () => {
            ch.port1.close();
            resolve();
          };
          ch.port2.postMessage(0);
        }),
      assignFiles: (input, files) => {
        const dt = new win.DataTransfer();
        for (const f of files) dt.items.add(f);
        input.files = dt.files;
      },
      waitFor: wait.waitFor,
      settle: wait.settle,
    };
  }

  function makeObserver(win) {
    return (callback) => {
      const mo = new win.MutationObserver(() => callback());
      mo.observe(win.document, { subtree: true, childList: true, attributes: true, characterData: true });
      win.addEventListener("popstate", callback);
      win.addEventListener("hashchange", callback);
      return () => {
        mo.disconnect();
        win.removeEventListener("popstate", callback);
        win.removeEventListener("hashchange", callback);
      };
    };
  }

  async function fileFromChunks(meta, readChunk, FileCtor) {
    const chunks = [];
    for (let i = 0; i < meta.chunks; i++) chunks.push(await readChunk(i));
    return new FileCtor([base64ToBytes(joinChunks(chunks))], meta.name, { type: meta.type });
  }

  ns.browser = Object.freeze({ makeEvent, makeBrowserDom, makeBrowserEnv, makeObserver, fileFromChunks });
})((globalThis.JobwatchHelper ??= {}));
