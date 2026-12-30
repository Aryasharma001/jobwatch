export const SERVER = "http://127.0.0.1:8765";
export const PHASES = Object.freeze(["idle", "permission", "running"]);
const HOST = /^(?=.{1,253}$)(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}$/;
const DEFAULT_TIMEOUT_MS = 10000;
const NOT_CONNECTED = "The extension is not connected to jobwatch yet: press Connect in jobwatch's Settings.";
const BAD_CODE = "That connection code did not work: make a new one in jobwatch.";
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

export function retryAfterMs(header, nowMs) {
  const raw = String(header ?? "").trim();
  let ms = DEFAULT_RETRY_MS;
  if (/^\d+(?:\.\d+)?$/.test(raw)) ms = Number(raw) * 1000;
  else if (raw && !Number.isNaN(Date.parse(raw))) ms = Date.parse(raw) - nowMs;
  return Math.min(MAX_RETRY_MS, Math.max(1000, ms));
}

// What the extension is doing, as the query string of the 30 s ping: the app shows it and knows the extension is alive.
// Nothing else is sent.
export function pingQuery(info) {
  if (!PHASES.includes(info?.phase)) return "";
  const q = new URLSearchParams({ phase: info.phase });
  const host = String(info.host ?? "").toLowerCase();
  if (HOST.test(host)) q.set("host", host);
  if (Number.isSafeInteger(info.job) && info.job > 0) q.set("job", String(info.job));
  return `?${q}`;
}

const arr = (v) => (Array.isArray(v) ? v : []);

// The extension only fills: whatever a plan says about submitting is dropped here.
export function normalizePlan(json) {
  const verdict = json?.verdict === "assist" ? "assist" : "alert";
  return {
    fills: arr(json?.fills).filter((f) => f && typeof f.ref === "string"),
    missing: arr(json?.missing).filter((m) => m && typeof m.ref === "string"),
    verdict,
    reason: String(json?.reason ?? ""),
  };
}

const text = (v) => (typeof v === "string" ? v : "");

// The job you pressed Assisted apply on, as GET /api/ext/job gives it; null when the reply is not one job.
export function normalizeJob(json, id) {
  if (!json || json.id !== id || (typeof json.url !== "string" && typeof json.apply_url !== "string")) return null;
  return {
    id, title: text(json.title).slice(0, 300), company: text(json.company).slice(0, 300), url: text(json.url),
    apply_url: text(json.apply_url),
  };
}

export function createServer({ fetch: doFetch, storage, now = Date.now, base = SERVER }) {
  async function token() {
    const { token: t } = await storage.local.get("token");
    return typeof t === "string" && t ? t : null;
  }

  async function call(method, path, { body, auth = true, timeoutMs = DEFAULT_TIMEOUT_MS } = {}) {
    const { backoffUntil = 0 } = await storage.session.get("backoffUntil");
    if (now() < backoffUntil) throw new ServerError("jobwatch asked the extension to slow down.", 429, "rate_limited");
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (auth) {
      const t = await token();
      if (!t) throw new ServerError(NOT_CONNECTED, 401, "unpaired");
      headers.Authorization = `Bearer ${t}`;
    }
    let res;
    try {
      res = await doFetch(`${base}${path}`, {
        method, headers, body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(timeoutMs),
      });
    } catch {
      throw new ServerError("jobwatch is not running on this computer.", 0, "offline");
    }
    if (res.status === 401 && auth) {
      await storage.local.remove(["token"]);
      throw new ServerError("jobwatch ended the connection: press Connect in jobwatch's Settings again.", 401, "unpaired");
    }
    if (res.status === 429) {
      await storage.session.set({ backoffUntil: now() + retryAfterMs(res.headers.get("Retry-After"), now()) });
      throw new ServerError("jobwatch asked the extension to slow down.", 429, "rate_limited");
    }
    if (!res.ok) throw new ServerError(`jobwatch answered ${res.status}.`, res.status, "http");
    try {
      return await res.json();
    } catch {
      throw new ServerError("jobwatch sent a reply the extension could not read.", res.status, "bad_json");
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
      if (!clean) throw new ServerError("Enter the connection code shown in jobwatch.", 400, "bad_code");
      let json;
      try {
        json = await call("POST", "/api/ext/pair", { body: { code: clean }, auth: false });
      } catch (e) {
        if (e.code === "http" && e.status >= 400 && e.status < 500) throw new ServerError(BAD_CODE, e.status, "bad_code");
        throw e;
      }
      if (typeof json?.token !== "string" || !json.token) throw new ServerError("jobwatch sent no token.", 200, "bad_json");
      const info = { version: String(json.version ?? ""), origin_pinned: Boolean(json.origin_pinned) };
      await storage.local.set({ token: json.token, pairing: info });
      return info;
    },
    ping: (info) => call("GET", `/api/ext/ping${pingQuery(info)}`),
    async job(id) {
      if (!Number.isSafeInteger(id) || id <= 0) throw new ServerError("That is not a job number.", 400, "bad_job");
      const json = await call("GET", `/api/ext/job?id=${id}`);
      const job = normalizeJob(json, id);
      if (!job) throw new ServerError("jobwatch sent a job the extension could not read.", 200, "bad_json");
      return job;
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
