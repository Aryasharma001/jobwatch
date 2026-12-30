// Test doubles for chrome.storage, the local server and the browser adapter. Not a test file.
const clone = (v) => (v === undefined ? undefined : structuredClone(v));

export function fakeArea(initial = {}) {
  const data = clone(initial);
  const writes = [];
  return {
    data,
    writes,
    accessLevel: null,
    async setAccessLevel({ accessLevel }) {
      this.accessLevel = accessLevel;
    },
    async get(keys) {
      const list = keys === null || keys === undefined ? Object.keys(data) : Array.isArray(keys) ? keys : [keys];
      const out = {};
      for (const k of list) if (k in data) out[k] = clone(data[k]);
      return out;
    },
    async set(obj) {
      writes.push(Object.keys(obj));
      for (const [k, v] of Object.entries(obj)) data[k] = clone(v);
    },
    async remove(keys) {
      for (const k of Array.isArray(keys) ? keys : [keys]) delete data[k];
    },
  };
}

export function fakeStorage({ local = {}, session = {} } = {}) {
  return { local: fakeArea(local), session: fakeArea(session) };
}

export function jsonResponse(status, body, headers = {}) {
  return new Response(body === undefined ? "" : JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

export function fakeFetch(routes) {
  const calls = [];
  const fn = async (url, init = {}) => {
    const u = new URL(url);
    calls.push({ url, path: u.pathname, search: u.search, method: init.method ?? "GET", headers: init.headers ?? {}, body: init.body ? JSON.parse(init.body) : undefined, signal: init.signal });
    const key = `${init.method ?? "GET"} ${u.pathname}`;
    const handler = routes[key];
    if (!handler) return jsonResponse(404, { error: "not found" });
    const out = typeof handler === "function" ? await handler(calls[calls.length - 1]) : handler;
    return out instanceof Response ? out : jsonResponse(200, out);
  };
  fn.calls = calls;
  return fn;
}

export function fakeServer(overrides = {}) {
  const calls = [];
  const record = (name, value) => async (...args) => {
    calls.push([name, ...args]);
    const v = typeof value === "function" ? await value(...args) : value;
    return structuredClone(v);
  };
  const server = {
    isPaired: record("isPaired", true),
    unpair: record("unpair", undefined),
    pair: record("pair", { version: "1.0", origin_pinned: true }),
    ping: record("ping", { ok: true, version: "1.0", paired: true }),
    job: record("job", (id) => ({ id, title: "Backend Engineer", company: "Acme Corp", url: `https://jobs.example.com/acme/${id}`, apply_url: `https://jobs.example.com/acme/${id}/apply` })),
    plan: record("plan", { fills: [], missing: [], verdict: "assist", reason: "" }),
    resume: record("resume", { name: "resume.pdf", type: "application/pdf", size: 3, data_b64: "AAEC" }),
    result: record("result", { ok: true }),
    harvest: record("harvest", { added: 1, jobs: 1, skipped: 0, message: "Added 1 job from careers pages." }),
    learn: record("learn", { queued: 1, skipped: 0 }),
  };
  for (const [k, v] of Object.entries(overrides)) server[k] = record(k, v);
  server.calls = calls;
  server.callsOf = (name) => calls.filter((c) => c[0] === name).map((c) => c.slice(1));
  return server;
}

// Tabs the extension opened, with what Chrome would say about each one (tabInfo); close(tabId) makes one vanish.
export function fakeBrowser({ granted = [], frames = [], loaded = false } = {}) {
  const calls = [];
  let nextTab = 100;
  const grantedSet = new Set(granted);
  const tabs = new Map();
  return {
    calls,
    tabs,
    grant: (o) => grantedSet.add(o),
    close: (tabId) => tabs.delete(tabId),
    hasOrigins: async (origins) => {
      calls.push(["hasOrigins", origins]);
      return origins.every((o) => grantedSet.has(o));
    },
    openTab: async (props) => {
      calls.push(["openTab", props]);
      const id = nextTab++;
      tabs.set(id, { status: loaded ? "complete" : "loading", url: loaded ? props.url : "" });
      return id;
    },
    tabInfo: async (tabId) => (tabs.has(tabId) ? { ...tabs.get(tabId) } : null),
    focusTab: async (tabId) => calls.push(["focusTab", tabId]),
    injectFrames: async (tabId, only = null) => {
      calls.push(["injectFrames", tabId, only]);
      const list = frames.filter((f) => only === null || f.frameId === only);
      const blocked = list.filter((f) => !grantedSet.has(f.origin)).map((f) => f.origin);
      return { injected: list.filter((f) => grantedSet.has(f.origin)).map((f) => f.frameId), blocked: [...new Set(blocked)] };
    },
    injectTop: async (tabId) => {
      calls.push(["injectTop", tabId]);
      return true;
    },
    setBadge: async (text, tabId) => calls.push(["setBadge", text, tabId]),
  };
}

export function clock(start = 1_000_000) {
  const c = { t: start };
  c.now = () => c.t;
  c.advance = (ms) => { c.t += ms; };
  return c;
}
