(function (ns) {
  "use strict";
  const DENIED_BRANDS = Object.freeze(["linkedin", "indeed", "naukri", "glassdoor", "instahyre", "wellfound", "cutshort"]);
  const DENIED_HOSTS = Object.freeze(["lnkd.in", "angel.co"]);

  function hostOf(urlOrHost) {
    const raw = String(urlOrHost ?? "").trim();
    if (!raw) return "";
    try {
      return new URL(raw.includes("://") ? raw : `https://${raw}`).hostname.toLowerCase().replace(/\.$/, "");
    } catch {
      return "";
    }
  }

  function isDeniedHost(urlOrHost) {
    const host = hostOf(urlOrHost);
    if (!host) return true;
    if (DENIED_HOSTS.some((h) => host === h || host.endsWith(`.${h}`))) return true;
    const labels = host.split(".");
    // Every label except the TLD is checked so country domains (in.indeed.com, glassdoor.co.in) are refused too.
    return labels.slice(0, -1).some((label) => DENIED_BRANDS.includes(label));
  }

  const DNS_NAME = /^(?=.{1,253}$)(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}$/;

  // A host permission is granted from this value, so anything but a plain DNS name (a wildcard, an IP, a port) is refused.
  function siteHost(url) {
    let u;
    try {
      u = new URL(String(url ?? ""));
    } catch {
      return "";
    }
    const host = u.hostname.toLowerCase();
    if (u.protocol !== "https:" || u.port || u.username || u.password) return "";
    if (!DNS_NAME.test(host) || host === "localhost" || host.endsWith(".localhost")) return "";
    return host;
  }

  function isSitePattern(pattern) {
    const m = /^https:\/\/([^/]+)\/\*$/.exec(String(pattern ?? ""));
    return Boolean(m) && siteHost(`https://${m[1]}/`) === m[1];
  }

  ns.denylist = Object.freeze({ DENIED_BRANDS, DENIED_HOSTS, hostOf, isDeniedHost, siteHost, isSitePattern });
})((globalThis.JobwatchHelper ??= {}));
