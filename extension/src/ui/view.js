import "../shared/denylist.js";

const { isSitePattern } = globalThis.JobwatchHelper.denylist;
const STAGE_TEXT = {
  opened: "Opened",
  filled: "Filled",
  needs_human: "Over to you",
  failed: "Stopped",
  submitted_by_you: "You pressed Submit",
  confirmed: "Confirmed by the site",
  closed: "Tab closed",
};

export const DISCLOSURE = "When you click Send, the extension reads only the title, link and snippet of the visible results on "
  + "this page and sends them to the jobwatch app on this computer (127.0.0.1). Nothing is sent anywhere else. A result on a "
  + "job site jobwatch never opens is kept as the text shown here, and you open that job on its site.";
export const IDLE_LINE = "Press Assisted apply on a job in jobwatch: its application opens in a new tab next to jobwatch and "
  + "your details are typed in. You check them and press Submit.";
const NOT_CONNECTED = "In jobwatch, press Connect in Settings, or type the connection code it shows here.";

export function hostLabel(pattern) {
  return String(pattern ?? "").replace(/^https:\/\//, "").replace(/\/\*$/, "");
}

export function jobLine(job) {
  if (!job) return "";
  return [job.title, job.company].filter(Boolean).join(" at ") || job.url || "";
}

export function taskLine(task) {
  const job = jobLine(task.job);
  const hosts = (task.origins ?? []).map(hostLabel).join(", ");
  if (task.phase === "permission") return `Needs site access: ${job}. Allow ${hosts} and it is filled.`;
  if (task.phase === "running") return `Filling: ${job}.`;
  if (task.phase === "submitted") return `You pressed Submit: ${job}. Waiting for the site to confirm it.`;
  return `Filled: ${job}. Check it and press Submit yourself.`;
}

export function describe(status) {
  if (!status) return { headline: "Starting…", tone: "muted", lines: [] };
  if (!status.paired) {
    return { headline: "Not connected", tone: "warn", lines: [status.error || NOT_CONNECTED] };
  }
  const tasks = status.tasks ?? [];
  const lines = [];
  let headline = tasks.length ? `${tasks.length} application(s) open` : "Ready";
  let tone = "ok";
  if (tasks.some((t) => t.phase === "running")) headline = "Filling";
  if (tasks.some((t) => t.phase === "permission" || t.blocked?.length)) {
    headline = "Needs site access";
    tone = "warn";
  }
  if (status.online === false) {
    headline = "jobwatch is not running";
    tone = "warn";
  }
  for (const task of tasks) {
    lines.push(taskLine(task));
    if (task.blocked?.length) lines.push(`The form is inside ${task.blocked.map(hostLabel).join(", ")}: allow it to fill it.`);
    if (task.phase !== "permission" && task.note) lines.push(task.note);
  }
  if (!tasks.length && status.online !== false) lines.push(IDLE_LINE);
  if (status.last) {
    lines.push(`Last: ${STAGE_TEXT[status.last.stage] ?? status.last.stage}: ${jobLine(status.last.job)}`);
    if (status.last.note) lines.push(status.last.note);
  }
  if (status.error && status.online !== false) lines.push(status.error);
  return { headline, tone, lines: lines.filter(Boolean) };
}

export function pendingOrigins(status) {
  const own = (status?.tasks ?? []).flatMap((t) => (t.phase === "permission" ? t.origins ?? [] : t.blocked ?? []));
  // permissions.request is called with exactly this list, so a pattern that is not one plain https site is never offered.
  return [...new Set(own)].filter(isSitePattern);
}
