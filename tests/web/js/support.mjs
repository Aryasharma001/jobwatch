// Shared test doubles: fake timers and a fake EventSource. Not a test file (no .test.mjs suffix).
export class FakeTimers {
  constructor() { this.now = 0; this.seq = 0; this.queue = []; }
  setTimeout = (fn, ms) => { const id = ++this.seq; this.queue.push({ id, at: this.now + ms, fn }); return id; };
  clearTimeout = (id) => { this.queue = this.queue.filter((t) => t.id !== id); };
  pending() { return this.queue.length; }
  async flush() { for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r)); }
  async advance(ms) {
    const end = this.now + ms;
    for (;;) {
      const due = this.queue.filter((t) => t.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      this.queue = this.queue.filter((t) => t !== due);
      this.now = Math.max(this.now, due.at);
      due.fn();
      await this.flush();
    }
    this.now = end;
  }
}

export class FakeES {
  static instances = [];
  constructor(url) { this.url = url; this.readyState = 0; this.closed = false; this.handlers = {}; FakeES.instances.push(this); }
  addEventListener(type, fn) { (this.handlers[type] ??= []).push(fn); }
  close() { this.closed = true; this.readyState = 2; }
  emit(type, data) { for (const fn of this.handlers[type] ?? []) fn(data === undefined ? {} : { data: typeof data === "string" ? data : JSON.stringify(data) }); }
  static reset() { FakeES.instances = []; }
  static last() { return FakeES.instances[FakeES.instances.length - 1]; }
}

export const memoryStorage = (initial = {}) => {
  const map = new Map(Object.entries(initial));
  return { getItem: (k) => (map.has(k) ? map.get(k) : null), setItem: (k, v) => { map.set(k, String(v)); } };
};
