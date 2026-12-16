import "../shared/denylist.js";

const { isSitePattern } = globalThis.JobwatchHelper.denylist;
const STAGE_TEXT = {
  opened: "Opened",
  filled: "Filled",
  submitted: "Submitted",
  needs_human: "Needs you",
  failed: "Failed",
};

export const DISCLOSURE = "When you click Send, the helper reads only the title, link and snippet of the visible results on this page and sends them to the Jobwatch app on this computer (127.0.0.1). Nothing is sent anywhere else.";

export function hostLabel(pattern) {
  return String(pattern ?? "").replace(/^https:\/\//, "").replace(/\/\*$/, "");
}

export function jobLine(job) {
  if (!job) return "";
  return [job.title, job.company].filter(Boolean).join(" at ") || job.url || "";
}

export function describe(status) {
  if (!status) return { headline: "Starting…", tone: "muted", lines: [] };
  if (!status.paired) return { headline: "Not paired", tone: "warn", lines: [status.error || "Enter the pairing code shown in Jobwatch."] };
  const lines = [];
  let headline = "Waiting for the next job";
  let tone = "ok";
  if (status.online === false) {
    headline = "Jobwatch is not running";
    tone = "warn";
  } else if (status.paused) {
    headline = "Paused";
    tone = "muted";
  }
  const task = status.task;
  if (task) {
    if (task.phase === "permission") {
      headline = "Needs site access";
      tone = "warn";
      lines.push(`Allow the helper on ${task.origins.map(hostLabel).join(", ")} to work on ${jobLine(task.job)}.`);
    } else {
      headline = "Working on an application";
      lines.push(jobLine(task.job));
      if (task.blocked?.length) lines.push(`The form is inside ${task.blocked.map(hostLabel).join(", ")}; allow it to continue.`);
      if (task.note) lines.push(task.note);
    }
  }
  const parked = status.parked ?? [];
  if (parked.length) {
    if (!task && headline === "Waiting for the next job") {
      headline = "Needs site access";
      tone = "warn";
    }
    const hosts = [...new Set(parked.flatMap((p) => p.origins ?? []).filter(isSitePattern).map(hostLabel))].join(", ");
    lines.push(`${parked.length} job(s) wait in Needs you for site access. Allow ${hosts || "the site"} and the helper tries them again.`);
  }
  if (status.last) {
    const label = STAGE_TEXT[status.last.stage] ?? status.last.stage;
    const confirm = status.last.stage === "submitted" && !status.last.confirmation ? " (no confirmation seen)" : "";
    lines.push(`Last: ${label}${confirm}: ${jobLine(status.last.job)}`);
    if (status.last.note) lines.push(status.last.note);
  }
  if (status.error && status.online !== false) lines.push(status.error);
  return { headline, tone, lines: lines.filter(Boolean) };
}

export function pendingOrigins(status) {
  const task = status?.task;
  const own = task ? (task.phase === "permission" ? task.origins : task.blocked ?? []) : [];
  const parked = (status?.parked ?? []).flatMap((p) => p.origins ?? []);
  // permissions.request is called with exactly this list, so a pattern that is not one plain https site is never offered.
  return [...new Set([...own, ...parked])].filter(isSitePattern);
}
