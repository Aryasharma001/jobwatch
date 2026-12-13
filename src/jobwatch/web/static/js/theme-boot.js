/* jobwatch theme bootstrap. Classic script, loaded in <head> before first paint so there is no flash of the wrong theme.
   Sets <html data-theme="auto|light|dark">.
   Order: ?theme=dark|light|auto in the URL (NOT persisted, used by screenshot tooling), then localStorage "jw_theme", then "auto".
   modules/theme.js holds the same rules for the toggle; keep the two in step. */
(function () {
  "use strict";
  var ok = { auto: 1, light: 1, dark: 1 };
  var theme = "auto";
  try {
    var q = new URLSearchParams(window.location.search).get("theme");
    var saved = window.localStorage.getItem("jw_theme");
    if (q && ok[q]) { theme = q; } else if (saved && ok[saved]) { theme = saved; }
  } catch (e) { /* storage or URL access blocked: stay on auto */ }
  document.documentElement.setAttribute("data-theme", theme);
})();
