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

  // The application vendors whose sites the manifest grants access to (its host_permissions).
  const ATS_HOSTS = Object.freeze(["ashbyhq.com", "greenhouse.io", "lever.co", "recruitee.com", "workable.com"]);
  // Shared hosting, where the whole host name is the site (names can sit several labels deep). Kept equal to runner.HOSTING_SUFFIXES.
  const HOSTING_SUFFIXES = new Set(("github.io gitlab.io netlify.app vercel.app now.sh herokuapp.com pages.dev web.app " +
    "firebaseapp.com azurewebsites.net azurestaticapps.net blogspot.com wixsite.com myshopify.com workers.dev onrender.com " +
    "glitch.me fly.dev amazonaws.com cloudfront.net appspot.com notion.site webflow.io ghost.io carrd.co repl.co surge.sh " +
    "railway.app myworkdayjobs.com sharepoint.com wordpress.com zohorecruit.com zohorecruit.in bamboohr.com breezy.hr personio.de " +
    "personio.com teamtailor.com smartrecruiters.com jobvite.com icims.com taleo.net successfactors.com oraclecloud.com " +
    "ultipro.com paylocity.com applytojob.com jazz.co pinpointhq.com keka.com freshteam.com").split(" "));
  // Country second levels, under which every name has a different owner. Kept equal to runner.SHARED_SUFFIXES.
  const SHARED_SUFFIXES = new Set(("co.uk org.uk ac.uk gov.uk " +
    "ltd.uk plc.uk me.uk com.au net.au org.au edu.au gov.au co.in firm.in org.in net.in gen.in ind.in ac.in edu.in gov.in res.in " +
    "co.nz org.nz net.nz com.br net.br org.br com.mx co.jp ne.jp or.jp co.za com.sg com.cn co.kr com.tr com.ar com.hk com.tw " +
    "co.il com.my com.ph co.id com.pk com.ng co.ke").split(" "));

  function siteOf(host) {
    const h = hostOf(host);
    if (!h || /^[\d.]+$/.test(h) || h.includes(":")) return h;
    if ([...HOSTING_SUFFIXES].some((s) => h === s || h.endsWith(`.${s}`))) return h;
    const parts = h.split(".");
    const shared = SHARED_SUFFIXES.has(parts.slice(-2).join(".")) ||
      (parts.at(-1).length === 2 && ["co", "com", "org", "net", "ac", "gov", "edu"].includes(parts.at(-2)));
    return parts.slice(parts.length >= 3 && shared ? -3 : -2).join(".");
  }

  // May the run continue on `toUrl` after starting from `fromUrl`: the same origin, or over https on the default port the same
  // site (a name under a shared host is its own site) or an application vendor; never a site on the deny list. A backslash or a
  // control character is refused before parsing, since parsers disagree on where such a host ends.
  function followable(fromUrl, toUrl) {
    if (/[\\\u0000-\u001f\u007f]/.test(`${fromUrl ?? ""}${toUrl ?? ""}`)) return false;
    let a, b;
    try {
      a = new URL(String(fromUrl ?? ""));
      b = new URL(String(toUrl ?? ""));
    } catch {
      return false;
    }
    const to = hostOf(b.hostname);
    if (!to || isDeniedHost(to)) return false;
    if (a.origin === b.origin) return true;
    if (b.protocol !== "https:" || b.port || b.username || b.password) return false;
    if (ATS_HOSTS.some((d) => to === d || to.endsWith(`.${d}`))) return true;
    return siteOf(a.hostname) === siteOf(to);
  }

  ns.denylist = Object.freeze({ ATS_HOSTS, DENIED_BRANDS, DENIED_HOSTS, followable, hostOf, isDeniedHost, siteHost, siteOf,
    isSitePattern });
})((globalThis.JobwatchHelper ??= {}));
