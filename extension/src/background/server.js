export const SERVER = "http://127.0.0.1:8765";
export const MAX_WAIT_S = 20;
export const PHASES = Object.freeze(["idle", "permission", "running", "paused"]);
const HOST = /^(?=.{1,253}$)(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}$/;
const DEFAULT_TIMEOUT_MS = 10000;
const DEFAULT_RETRY_MS = 30000;
const MAX_RETRY_MS = 10 * 60 * 1000;

export class ServerError extends Error {
  constructor(message, status = 0, code = "http") {
    super(message);
    this.name = "ServerError";
    this.status = status;
    this.code = code;
  }
}

export function clampWait(wait) {
  const n = Math.floor(Number(wait));
  return Number.isFinite(n) ? Math.min(MAX_WAIT_S, Math.max(0, n)) : MAX_WAIT_S;
}

export function retryAfterMs(header, nowMs) {
  const raw = String(header ?? "").trim();
  let ms = DEFAULT_RETRY_MS;
  if (/^\d+(?:\.\d+)?$/.test(raw)) ms = Number(raw) * 1000;
  else if (raw && !Number.isNaN(Date.parse(raw))) ms = Date.parse(raw) - nowMs;
  return Math.min(MAX_RETRY_MS, Math.max(1000, ms));
}

// What the helper is doing, as the query string of the 30 s ping: the app shows it and knows the helper is alive. Nothing else is sent.
export function pingQuery(info) {
  if (!PHASES.includes(info?.phase)) return "";
  const q = new URLSearchParams({ phase: info.phase });
  const host = String(info.host ?? "").toLowerCase();
  if (HOST.test(host)) q.set("host", host);
  if (Number.isSafeInteger(info.job) && info.job > 0) q.set("job", String(info.job));
  return `?${q}`;
}

const arr = (v) => (Array.isArray(v) ? v : []);

export function normalizePlan(json) {
  const verdict = ["auto", "assist", "alert"].includes(json?.verdict) ? json.verdict : "alert";
  return {
    fills: arr(json?.fills).filter((f) => f && typeof f.ref === "string"),
    missing: arr(json?.missing).filter((m) => m && typeof m.ref === "string"),
    verdict,
    reason: String(json?.reason ?? ""),
    submit_allowed: json?.submit_allowed === true,
  };
}

export function createServer({ fetch: doFetch, storage, now = Date.now, base = SERVER }) {
  async function token() {
    const { token: t } = await storage.local.get("token");
    return typeof t === "string" && t ? t : null;
  }

  async function call(method, path, { body, auth = true, timeoutMs = DEFAULT_TIMEOUT_MS } = {}) {
    const { backoffUntil = 0 } = await storage.session.get("backoffUntil");
    if (now() < backoffUntil) throw new ServerError("Jobwatch asked the helper to slow down.", 429, "rate_limited");
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (auth) {
      const t = await token();
      if (!t) throw new ServerError("The helper is not paired with Jobwatch.", 401, "unpaired");
      headers.Authorization = `Bearer ${t}`;
    }
    let res;
    try {
      res = await doFetch(`${base}${path}`, {
        method, headers, body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(timeoutMs),
      });
    } catch {
      throw new ServerError("Jobwatch is not reachable on this computer.", 0, "offline");
    }
    if (res.status === 401 && auth) {
      await storage.local.remove(["token"]);
      throw new ServerError("Jobwatch ended the pairing. Pair again from the popup.", 401, "unpaired");
    }
    if (res.status === 429) {
      await storage.session.set({ backoffUntil: now() + retryAfterMs(res.headers.get("Retry-After"), now()) });
      throw new ServerError("Jobwatch asked the helper to slow down.", 429, "rate_limited");
    }
    if (!res.ok) throw new ServerError(`Jobwatch answered ${res.status}.`, res.status, "http");
    try {
      return await res.json();
    } catch {
      throw new ServerError("Jobwatch sent a reply the helper could not read.", res.status, "bad_json");
    }
  }

  return {
    async isPaired() {
      return (await token()) !== null;
    },
    async unpair() {
      await storage.local.remove(["token", "pairing"]);
    },
    async pair(code) {
      const clean = String(code ?? "").trim();
      if (!clean) throw new ServerError("Enter the pairing code shown in Jobwatch.", 400, "bad_code");
      let json;
      try {
        json = await call("POST", "/api/ext/pair", { body: { code: clean }, auth: false });
      } catch (e) {
        if (e.code === "http" && e.status >= 400 && e.status < 500) throw new ServerError("That pairing code did not work.", e.status, "bad_code");
        throw e;
      }
      if (typeof json?.token !== "string" || !json.token) throw new ServerError("Jobwatch did not send a pairing token.", 200, "bad_json");
      const info = { version: String(json.version ?? ""), origin_pinned: Boolean(json.origin_pinned) };
      await storage.local.set({ token: json.token, pairing: info });
      return info;
    },
    ping: (info) => call("GET", `/api/ext/ping${pingQuery(info)}`),
    async next(wait = MAX_WAIT_S) {
      const w = clampWait(wait);
      const json = await call("GET", `/api/ext/next?wait=${w}`, { timeoutMs: (w + 5) * 1000 });
      return json?.job && typeof json.job === "object" && json.job.id !== undefined && typeof json.job.url === "string" ? json.job : null;
    },
    async plan(body) {
      return normalizePlan(await call("POST", "/api/ext/plan", { body }));
    },
    resume: (jobId) => call("GET", `/api/ext/resume?job_id=${encodeURIComponent(String(jobId ?? ""))}`, { timeoutMs: 20000 }),
    result: (body) => call("POST", "/api/ext/result", { body }),
    harvest: (body) => call("POST", "/api/ext/harvest", { body }),
    learn: (body) => call("POST", "/api/ext/learn", { body }),
  };
}
