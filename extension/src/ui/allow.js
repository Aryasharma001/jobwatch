import { hostLabel, pendingOrigins } from "./view.js";

export const ALL_SITES = "https://*/*";
export const ALL_SITES_NOTE = "Allow all job sites lets the extension read and fill any https page it opens for a job when you "
  + "press Assisted apply, instead of asking once per site. It still never fills the job boards on its deny list, never presses "
  + "Submit, never adds anything to a page, and talks only to jobwatch on this computer. Remove it any time on the browser's "
  + "extensions page under Site access.";

// A paired extension that cannot reach every https site offers that one click from the start, so jobs on other sites never wait.
const offerAll = (status) => status?.paired === true && status?.allSites === false;

export function allowState(status) {
  const origins = pendingOrigins(status);
  return {
    origins,
    show: origins.length > 0,
    all: origins.length > 0 || offerAll(status),
    label: origins.length ? `Allow ${origins.map(hostLabel).join(", ")}` : "Allow site",
  };
}

export function renderAllow({ allow, allowAll, note }, status) {
  const state = allowState(status);
  allow.hidden = !state.show;
  allow.textContent = state.label;
  allowAll.hidden = !state.all;
  note.hidden = !state.all;
  note.textContent = state.all ? ALL_SITES_NOTE : "";
  return state;
}

// permissions.request only counts as a user gesture when it runs synchronously inside the click, so it is called here and nowhere else.
export function bindAllow({ allow, allowAll, getStatus, permissions, onGranted }) {
  const ask = (origins) => {
    if (!origins.length) return;
    permissions.request({ origins }).then((granted) => {
      if (granted) onGranted();
    });
  };
  allow.addEventListener("click", () => ask(pendingOrigins(getStatus())));
  allowAll.addEventListener("click", () => ask(allowState(getStatus()).all ? [ALL_SITES] : []));
}
