// Test-only HTML parser and DOM subset: just the surface the extension's scanner, filler and gate use. Not a test file.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
const RAW = new Set(["script", "style", "textarea", "title"]);
const ENTITIES = { lt: "<", gt: ">", amp: "&", quot: '"', apos: "'", nbsp: "\u00a0", "#39": "'" };

export function decode(s) {
  return s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+\d*);/gi, (m, e) => {
    if (e[0] === "#") return String.fromCodePoint(e[1] === "x" || e[1] === "X" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
    return ENTITIES[e.toLowerCase()] ?? m;
  });
}

export class FakeEvent {
  constructor(type, init = {}) {
    Object.assign(this, init);
    this.type = type;
    this.bubbles = Boolean(init.bubbles);
    this.target = null;
    this.defaultPrevented = false;
  }
  preventDefault() { this.defaultPrevented = true; }
}

export class FakeNodeList {
  constructor(items) {
    items.forEach((item, i) => { this[i] = item; });
    Object.defineProperty(this, "length", { value: items.length });
  }
  item(i) { return this[i] ?? null; }
  forEach(fn, thisArg) { for (let i = 0; i < this.length; i++) fn.call(thisArg, this[i], i, this); }
  *[Symbol.iterator]() { for (let i = 0; i < this.length; i++) yield this[i]; }
  keys() { return Array.from({ length: this.length }, (_, i) => i)[Symbol.iterator](); }
  values() { return this[Symbol.iterator](); }
  entries() { return Array.from(this, (v, i) => [i, v])[Symbol.iterator](); }
}

class TextNode {
  constructor(text, doc) { this.nodeType = 3; this._text = text; this.parentElement = null; this.ownerDocument = doc; }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v); this.ownerDocument?._notify(); }
}

export class Element {
  constructor(tagName, attrs = [], doc = null) {
    this.nodeType = 1;
    this.tagName = tagName.toUpperCase();
    this.attributes = new Map(attrs);
    this.childNodes = [];
    this.parentElement = null;
    this.ownerDocument = doc;
    this.listeners = new Map();
  }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get id() { return this.getAttribute("id") ?? ""; }
  get className() { return this.getAttribute("class") ?? ""; }
  get classList() {
    const el = this;
    const list = () => el.className.split(/\s+/).filter(Boolean);
    return {
      contains: (c) => list().includes(c),
      add: (c) => { if (!list().includes(c)) el.setAttribute("class", [...list(), c].join(" ")); },
      remove: (c) => el.setAttribute("class", list().filter((x) => x !== c).join(" ")),
    };
  }
  get hidden() { return this.hasAttribute("hidden"); }
  set hidden(v) { if (v) this.setAttribute("hidden", ""); else this.removeAttribute("hidden"); }
  getAttribute(n) { const v = this.attributes.get(n.toLowerCase()); return v === undefined ? null : v; }
  hasAttribute(n) { return this.attributes.has(n.toLowerCase()); }
  setAttribute(n, v) { this.attributes.set(n.toLowerCase(), String(v)); this.ownerDocument?._notify(); }
  removeAttribute(n) { this.attributes.delete(n.toLowerCase()); this.ownerDocument?._notify(); }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(v) {
    this.childNodes.forEach((n) => { n.parentElement = null; });
    this.childNodes = v === "" ? [] : [Object.assign(new TextNode(String(v), this.ownerDocument), { parentElement: this })];
    this.ownerDocument?._notify();
  }
  appendChild(node) {
    if (node.parentElement) node.parentElement.removeChild(node);
    node.parentElement = this;
    node.ownerDocument = this.ownerDocument;
    this.childNodes.push(node);
    this.ownerDocument?._notify();
    return node;
  }
  insertBefore(node, ref) {
    if (node.parentElement) node.parentElement.removeChild(node);
    const i = this.childNodes.indexOf(ref);
    node.parentElement = this;
    this.childNodes.splice(i < 0 ? this.childNodes.length : i, 0, node);
    this.ownerDocument?._notify();
    return node;
  }
  removeChild(node) {
    this.childNodes = this.childNodes.filter((n) => n !== node);
    node.parentElement = null;
    this.ownerDocument?._notify();
    return node;
  }
  remove() { this.parentElement?.removeChild(this); }
  contains(node) { for (let n = node; n; n = n.parentElement) if (n === this) return true; return false; }
  get type() {
    const t = this.tagName;
    if (t === "INPUT") return (this.getAttribute("type") || "text").toLowerCase();
    if (t === "BUTTON") return (this.getAttribute("type") || "submit").toLowerCase();
    if (t === "SELECT") return this.hasAttribute("multiple") ? "select-multiple" : "select-one";
    return "";
  }
  get multiple() { return this.hasAttribute("multiple"); }
  get options() { return this.tagName === "SELECT" ? this.querySelectorAll("option") : undefined; }
  get selected() { return this._selected ?? this.hasAttribute("selected"); }
  set selected(v) { this._selected = Boolean(v); }
  get checked() { return this._checked ?? this.hasAttribute("checked"); }
  set checked(v) { this._checked = Boolean(v); }
  get value() {
    const t = this.tagName;
    if (t === "OPTION") return this.getAttribute("value") ?? this.textContent.replace(/\s+/g, " ").trim();
    if (t === "SELECT") {
      const opts = [...this.options];
      const sel = opts.find((o) => o.selected) ?? opts[0];
      return sel ? sel.value : "";
    }
    if (t === "TEXTAREA") return this._value ?? this.textContent;
    if (this.type === "file") return this.files.length ? `C:\\fakepath\\${this.files[0].name}` : "";
    return this._value ?? this.getAttribute("value") ?? (this.type === "checkbox" || this.type === "radio" ? "on" : "");
  }
  set value(v) {
    if (this.tagName === "SELECT") {
      for (const o of this.options) o.selected = o.value === String(v);
      return;
    }
    this._value = String(v);
  }
  get files() { return this._files ?? []; }
  set files(list) { this._files = list; }
  get labels() {
    if (!["INPUT", "SELECT", "TEXTAREA"].includes(this.tagName)) return undefined;
    const out = [];
    const doc = this.ownerDocument;
    if (this.id && doc) for (const l of doc.querySelectorAll("label")) if (l.getAttribute("for") === this.id) out.push(l);
    for (let n = this.parentElement; n; n = n.parentElement) if (n.tagName === "LABEL" && !out.includes(n)) out.push(n);
    return out;
  }
  addEventListener(type, fn) { if (!this.listeners.has(type)) this.listeners.set(type, []); this.listeners.get(type).push(fn); }
  removeEventListener(type, fn) { this.listeners.set(type, (this.listeners.get(type) ?? []).filter((f) => f !== fn)); }
  dispatchEvent(evt) {
    evt.target = evt.target ?? this;
    this.ownerDocument?.events.push({ type: evt.type, target: this, event: evt });
    for (let n = this; n; n = evt.bubbles ? n.parentElement : null) {
      evt.currentTarget = n;
      for (const fn of n.listeners.get(evt.type) ?? []) fn.call(n, evt);
      if (!evt.bubbles) break;
    }
    return !evt.defaultPrevented;
  }
  click() {
    if (this.tagName === "INPUT" && this.type === "checkbox") this.checked = !this.checked;
    if (this.tagName === "INPUT" && this.type === "radio" && !this.checked) {
      const name = this.getAttribute("name");
      if (name && this.ownerDocument) for (const r of this.ownerDocument.querySelectorAll("input")) if (r.type === "radio" && r.getAttribute("name") === name) r.checked = false;
      this.checked = true;
    }
    this.dispatchEvent(new FakeEvent("click", { bubbles: true }));
    if (this.tagName === "INPUT" && (this.type === "checkbox" || this.type === "radio")) {
      this.dispatchEvent(new FakeEvent("input", { bubbles: true }));
      this.dispatchEvent(new FakeEvent("change", { bubbles: true }));
    }
  }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
  blur() { if (this.ownerDocument?.activeElement === this) this.ownerDocument.activeElement = null; }
  querySelectorAll(sel) {
    const list = parseSelectorList(sel);
    const out = [];
    const walk = (el) => {
      for (const c of el.children) {
        if (list.some((s) => matchComplex(c, s, this))) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return new FakeNodeList(out);
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] ?? null; }
  matches(sel) { return parseSelectorList(sel).some((s) => matchComplex(this, s, null)); }
  closest(sel) { for (let n = this; n && n.nodeType === 1 && n.tagName !== "#DOCUMENT"; n = n.parentElement) if (n.matches(sel)) return n; return null; }
}

export class Document extends Element {
  constructor() {
    super("#document", [], null);
    this.ownerDocument = this;
    this.events = [];
    this.observers = new Set();
    this.activeElement = null;
  }
  _notify() { for (const cb of [...this.observers]) cb(); }
  getElementById(id) { return [...this.querySelectorAll(`[id]`)].find((e) => e.id === id) ?? null; }
  createElement(tag) { return new Element(tag, [], this); }
  createTextNode(text) { return new TextNode(text, this); }
  get body() { return this.querySelector("body") ?? this; }
}

function splitTop(str, sep) {
  const out = [];
  let depth = 0;
  let quote = null;
  let cur = "";
  for (const ch of str) {
    if (quote) { if (ch === quote) quote = null; cur += ch; continue; }
    if (ch === '"' || ch === "'") { quote = ch; cur += ch; continue; }
    if (ch === "[" || ch === "(") depth++;
    if (ch === "]" || ch === ")") depth--;
    if (ch === sep && depth === 0) { out.push(cur); cur = ""; continue; }
    cur += ch;
  }
  out.push(cur);
  return out.map((s) => s.trim()).filter(Boolean);
}

const cache = new Map();
function parseSelectorList(sel) {
  if (cache.has(sel)) return cache.get(sel);
  const list = splitTop(sel, ",").map((complex) => {
    const parts = [];
    const tokens = [];
    let buf = "";
    let depth = 0;
    let quote = null;
    for (let i = 0; i < complex.length; i++) {
      const ch = complex[i];
      if (quote) { buf += ch; if (ch === quote) quote = null; continue; }
      if (ch === '"' || ch === "'") { quote = ch; buf += ch; continue; }
      if (ch === "[") depth++;
      if (ch === "]") depth--;
      if (depth === 0 && (ch === " " || ch === ">")) {
        if (buf) { tokens.push(buf); buf = ""; }
        if (ch === ">") tokens.push(">");
        continue;
      }
      buf += ch;
    }
    if (buf) tokens.push(buf);
    let combinator = " ";
    for (const t of tokens) {
      if (t === ">") { combinator = ">"; continue; }
      parts.push({ combinator, compound: parseCompound(t) });
      combinator = " ";
    }
    return parts;
  });
  cache.set(sel, list);
  return list;
}

function parseCompound(text) {
  const c = { tag: null, ids: [], classes: [], attrs: [] };
  const re = /^([a-zA-Z][\w-]*|\*)|#([\w-]+)|\.([\w-]+)|\[\s*([\w-]+)\s*(?:([~^$*|]?=)\s*(?:"([^"]*)"|'([^']*)'|([^\]\s]+)))?\s*\]/g;
  let m;
  while ((m = re.exec(text))) {
    if (m[1]) c.tag = m[1] === "*" ? null : m[1].toUpperCase();
    else if (m[2]) c.ids.push(m[2]);
    else if (m[3]) c.classes.push(m[3]);
    else if (m[4]) c.attrs.push({ name: m[4].toLowerCase(), op: m[5] ?? null, value: m[6] ?? m[7] ?? m[8] ?? "" });
  }
  return c;
}

function matchCompound(el, c) {
  if (!el || el.nodeType !== 1 || el.tagName === "#DOCUMENT") return false;
  if (c.tag && el.tagName !== c.tag) return false;
  if (c.ids.some((id) => el.id !== id)) return false;
  const classes = el.className.split(/\s+/);
  if (c.classes.some((k) => !classes.includes(k))) return false;
  for (const a of c.attrs) {
    const v = el.getAttribute(a.name);
    if (v === null) return false;
    if (a.op === "=" && v !== a.value) return false;
    if (a.op === "^=" && !v.startsWith(a.value)) return false;
    if (a.op === "$=" && !v.endsWith(a.value)) return false;
    if (a.op === "*=" && !v.includes(a.value)) return false;
    if (a.op === "~=" && !v.split(/\s+/).includes(a.value)) return false;
  }
  return true;
}

function matchComplex(el, parts, scope) {
  let i = parts.length - 1;
  if (!matchCompound(el, parts[i].compound)) return false;
  let node = el;
  while (i > 0) {
    const comb = parts[i].combinator;
    i--;
    if (comb === ">") {
      node = node.parentElement;
      if (!matchCompound(node, parts[i].compound)) return false;
    } else {
      node = node.parentElement;
      while (node && node !== scope && !matchCompound(node, parts[i].compound)) node = node.parentElement;
      if (!node || node === scope) return false;
    }
  }
  return true;
}

export function parseHTML(html) {
  const doc = new Document();
  const stack = [doc];
  const top = () => stack[stack.length - 1];
  const re = /<!--[\s\S]*?-->|<!doctype[^>]*>|<\/([a-zA-Z][\w-]*)\s*>|<([a-zA-Z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>|([^<]+|<)/gi;
  let m;
  while ((m = re.exec(html))) {
    if (m[1]) {
      const name = m[1].toUpperCase();
      const idx = stack.map((n) => n.tagName).lastIndexOf(name);
      if (idx > 0) stack.length = idx;
    } else if (m[2]) {
      const name = m[2].toLowerCase();
      let inner = m[3] ?? "";
      const selfClosing = /\/\s*$/.test(inner);
      if (selfClosing) inner = inner.replace(/\/\s*$/, "");
      const attrs = [];
      const ar = /([^\s"'>\/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
      let a;
      while ((a = ar.exec(inner))) attrs.push([a[1].toLowerCase(), decode(a[2] ?? a[3] ?? a[4] ?? "")]);
      if ((name === "li" || name === "option") && top().tagName === name.toUpperCase()) stack.pop();
      const el = new Element(name, attrs, doc);
      el.parentElement = top() === doc ? doc : top();
      top().childNodes.push(el);
      if (RAW.has(name)) {
        const end = html.toLowerCase().indexOf(`</${name}`, re.lastIndex);
        const raw = html.slice(re.lastIndex, end < 0 ? html.length : end);
        if (raw) el.childNodes.push(Object.assign(new TextNode(name === "textarea" || name === "title" ? decode(raw) : raw, doc), { parentElement: el }));
        re.lastIndex = end < 0 ? html.length : html.indexOf(">", end) + 1;
      } else if (!VOID.has(name) && !selfClosing) stack.push(el);
    } else if (m[4] !== undefined) {
      const text = decode(m[4]);
      top().childNodes.push(Object.assign(new TextNode(text, doc), { parentElement: top() === doc ? doc : top() }));
    }
  }
  return doc;
}

const FIXTURES = fileURLToPath(new URL("./fixtures/", import.meta.url));
export const fixturePath = (name) => `${FIXTURES}${name}`;
export const loadFixture = (name) => parseHTML(readFileSync(fixturePath(name), "utf8"));

function styleOf(el) {
  const out = {};
  for (const part of (el.getAttribute("style") ?? "").split(";")) {
    const [k, v] = part.split(":").map((s) => s?.trim().toLowerCase());
    if (k && v) out[k] = v;
  }
  return out;
}

export function makeDom(doc, { hiddenClasses = ["hidden"] } = {}) {
  const isVisible = (el) => {
    if (el.tagName === "INPUT" && el.type === "hidden") return false;
    for (let n = el; n && n.tagName !== "#DOCUMENT"; n = n.parentElement) {
      if (n.hasAttribute("hidden")) return false;
      const s = styleOf(n);
      if (s.display === "none" || s.visibility === "hidden") return false;
      if (hiddenClasses.some((c) => n.className.split(/\s+/).includes(c))) return false;
    }
    return true;
  };
  const px = (v) => (v === undefined ? undefined : parseFloat(v));
  const rect = (el) => {
    if (!isVisible(el)) return { x: 0, y: 0, width: 0, height: 0 };
    const s = styleOf(el);
    const width = px(s.width) ?? px(el.getAttribute("width") ?? undefined) ?? 100;
    const height = px(s.height) ?? px(el.getAttribute("height") ?? undefined) ?? 20;
    return { x: px(s.left) ?? 10, y: px(s.top) ?? 10, width, height };
  };
  const visibleText = (el) => {
    let out = "";
    const visit = (n) => {
      if (n.nodeType === 3) { out += n.textContent; return; }
      if (["SCRIPT", "STYLE", "TITLE", "HEAD"].includes(n.tagName)) return;
      if (n.tagName !== "#DOCUMENT" && !isVisible(n)) return;
      for (const c of n.childNodes) visit(c);
      out += " ";
    };
    visit(el);
    return out.replace(/\s+/g, " ").trim();
  };
  return { root: doc, isVisible, rect, visibleText, getById: (id) => doc.getElementById(id) };
}

export class FakeFile {
  constructor(parts, name, { type = "" } = {}) {
    this.name = name;
    this.type = type;
    this.bytes = parts[0];
    this.size = parts[0]?.length ?? 0;
  }
}

export class FakeDataTransfer {
  constructor() {
    const files = [];
    this.files = files;
    this.items = { add: (f) => files.push(f) };
  }
}

export function makeEnv(doc, { optionWaitScale = 1 } = {}) {
  const log = [];
  const name = (el) => el.id || el.getAttribute("name") || el.tagName.toLowerCase();
  const fire = (el, type, init = {}) => {
    log.push([type, name(el)]);
    el.dispatchEvent(new FakeEvent(type, { bubbles: !["focus", "blur"].includes(type), ...init }));
  };
  const waitFor = async (check, timeoutMs) => {
    const rounds = Math.max(1, Math.ceil((timeoutMs / 100) * optionWaitScale));
    for (let i = 0; i < rounds; i++) {
      const v = check();
      if (v) return v;
      await new Promise((r) => setImmediate(r));
    }
    return check() || null;
  };
  return {
    log,
    setValue: (el, v) => { log.push(["set", name(el), v]); el.value = v; },
    dispatch: fire,
    // The browser env's own guard (gate.sendsForm) applies here too; the log keeps every press the extension tried.
    click: (el) => {
      log.push(["click", name(el)]);
      if (globalThis.JobwatchHelper?.gate?.sendsForm?.(el)) return false;
      el.click();
      return true;
    },
    focus: (el) => { log.push(["focus", name(el)]); el.focus(); },
    blur: (el) => { fire(el, "blur"); fire(el, "focusout"); el.blur(); },
    key: (el, key) => { fire(el, "keydown", { key }); fire(el, "keyup", { key }); },
    tick: () => new Promise((r) => setImmediate(r)),
    waitFor,
    settle: async () => { await new Promise((r) => setImmediate(r)); return "quiet"; },
    assignFiles: (input, files) => { const dt = new FakeDataTransfer(); files.forEach((f) => dt.items.add(f)); input.files = dt.files; },
  };
}
