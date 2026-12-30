(function (ns) {
  "use strict";
  const { collapse } = ns.labels;

  const ENGINES = [
    { engine: "google", host: /(?:^|\.)google\.(?:com|[a-z]{2,3}|co\.[a-z]{2}|com\.[a-z]{2})$/, path: /^\/search/, param: "q" },
    { engine: "bing", host: /(?:^|\.)bing\.com$/, path: /^\/search/, param: "q" },
    { engine: "duckduckgo", host: /(?:^|\.)duckduckgo\.com$/, path: /^\/(?:html\/?)?$/, param: "q" },
    { engine: "brave", host: /^search\.brave\.com$/, path: /^\/search/, param: "q" },
    { engine: "yahoo", host: /^search\.yahoo\.com$/, path: /^\/search/, param: "p" },
    { engine: "ecosia", host: /(?:^|\.)ecosia\.org$/, path: /^\/search/, param: "q" },
  ];

  const MAX_HITS = 50;
  const SNIPPET_CHARS = 300;

  function engineFor(pageUrl) {
    let u;
    try {
      u = new URL(pageUrl);
    } catch {
      return null;
    }
    if (u.protocol !== "https:") return null;
    const e = ENGINES.find((x) => x.host.test(u.hostname) && x.path.test(u.pathname));
    const query = e ? collapse(u.searchParams.get(e.param) ?? "") : "";
    return e && query ? { engine: e.engine, query, host: u.hostname } : null;
  }

  function decodeBingTarget(u) {
    const raw = u.searchParams.get("u");
    if (!raw || !raw.startsWith("a1")) return null;
    try {
      const b64 = raw.slice(2).replace(/-/g, "+").replace(/_/g, "/");
      return atob(b64 + "=".repeat((4 - (b64.length % 4)) % 4));
    } catch {
      return null;
    }
  }

  function unwrapResultUrl(href, pageUrl) {
    let u;
    try {
      u = new URL(href, pageUrl);
    } catch {
      return null;
    }
    const host = u.hostname;
    let target = null;
    if (/(?:^|\.)google\./.test(host) && u.pathname === "/url") target = u.searchParams.get("q") || u.searchParams.get("url");
    else if (/(?:^|\.)bing\.com$/.test(host) && u.pathname.startsWith("/ck/")) target = decodeBingTarget(u);
    else if (/(?:^|\.)duckduckgo\.com$/.test(host) && u.pathname.startsWith("/l/")) target = u.searchParams.get("uddg");
    else if (/(?:^|\.)r\.search\.yahoo\.com$/.test(host)) {
      const m = u.pathname.match(/\/RU=([^/]+)\//);
      target = m ? decodeURIComponent(m[1]) : null;
    }
    if (target) {
      try {
        u = new URL(target);
      } catch {
        return null;
      }
    }
    if (u.protocol !== "https:" && u.protocol !== "http:") return null;
    u.hash = "";
    return u.href;
  }

  function sameSiteAsEngine(url, engineHost) {
    const host = new URL(url).hostname;
    const base = (h) => h.split(".").slice(-2).join(".");
    return host === engineHost || base(host) === base(engineHost) || /(?:^|\.)(?:google|bing|duckduckgo|yahoo|brave|ecosia|microsoft)\./.test(host);
  }

  function headingOf(a) {
    const inner = a.querySelector("h1, h2, h3, h4");
    if (inner) return inner;
    return a.closest("h1, h2, h3, h4");
  }

  function containerFor(start, titleText, dom) {
    let node = start;
    for (let depth = 0; depth < 6 && node.parentElement; depth++) {
      const parent = node.parentElement;
      if (parent.querySelectorAll("h1, h2, h3, h4").length > 1) break;
      node = parent;
      if (collapse(dom.visibleText(node)).length >= titleText.length + 40) break;
    }
    return node;
  }

  function collectResults(root, dom, pageUrl, { limit = MAX_HITS } = {}) {
    const info = engineFor(pageUrl);
    if (!info) return { error: "This tab is not a search results page.", hits: [] };
    const seen = new Set();
    const hits = [];
    for (const a of root.querySelectorAll("a[href]")) {
      if (hits.length >= limit) break;
      if (!dom.isVisible(a)) continue;
      const heading = headingOf(a);
      if (!heading || !dom.isVisible(heading)) continue;
      const title = collapse(dom.visibleText(heading));
      const url = unwrapResultUrl(a.getAttribute("href"), pageUrl);
      if (!title || !url || seen.has(url)) continue;
      // A result on a job site the extension never opens is kept too: jobwatch stores only the text shown here for it.
      if (sameSiteAsEngine(url, info.host)) continue;
      seen.add(url);
      const box = containerFor(heading.contains(a) ? heading : a, title, dom);
      const snippet = collapse(collapse(dom.visibleText(box)).replace(title, "")).slice(0, SNIPPET_CHARS);
      hits.push({ url, title: title.slice(0, 300), snippet });
    }
    return { engine: info.engine, query: info.query, hits };
  }

  ns.harvest = Object.freeze({ MAX_HITS, engineFor, unwrapResultUrl, collectResults });
})((globalThis.JobwatchHelper ??= {}));
