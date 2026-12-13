/* jobwatch UI: live status + countdown, alert polling with a browser beep, onboarding wizard, guided first run progress, small helpers.
   All dynamic text is inserted with textContent (never innerHTML). */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var meta = function (n) { var m = $('meta[name="' + n + '"]'); return m ? m.content : ""; };
  var csrf = meta("csrf");
  var lastAlert = parseInt(meta("last-alert") || "0", 10);
  var status = null, offset = 0;

  function post(url, params) {
    var body = new URLSearchParams(params || {});
    return fetch(url, { method: "POST", headers: { "X-CSRF-Token": csrf, "Content-Type": "application/x-www-form-urlencoded" },
                        body: body.toString(), keepalive: true });
  }

  /* ------------------------------------------------------------------------------------------ sound */
  var actx = null;
  function soundOn() { return localStorage.getItem("jw_sound") !== "off"; }
  function ensureAudio() {
    var A = window.AudioContext || window.webkitAudioContext;
    if (!A) { return null; }
    if (!actx) { actx = new A(); }
    if (actx.state === "suspended") { actx.resume(); }
    return actx;
  }
  function showSoundBar(on) { var b = $("#sound-bar"); if (b) { b.hidden = !on; } }
  function beep(loud) {
    if (!soundOn()) { return; }
    var c = actx;
    if (!c || c.state !== "running") { showSoundBar(true); return; }
    var seq = loud ? [880, 1175, 880, 1175, 880, 1175] : [1000], t = c.currentTime;
    seq.forEach(function (f) {
      var o = c.createOscillator(), g = c.createGain();
      o.type = "sine"; o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.35, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.26);
      o.connect(g); g.connect(c.destination); o.start(t); o.stop(t + 0.28); t += 0.3;
    });
  }
  function unlock() {
    ensureAudio();
    if (actx && actx.state === "running") { showSoundBar(false); }
    else if (actx) { actx.resume().then(function () { showSoundBar(false); }); }
  }
  ["click", "keydown", "touchstart"].forEach(function (ev) { document.addEventListener(ev, unlock, { passive: true }); });
  function syncSoundButton() {
    var b = $("#sound-toggle"); if (b) { b.textContent = "Sound: " + (soundOn() ? "on" : "off"); }
  }
  var tog = $("#sound-toggle");
  if (tog) { tog.addEventListener("click", function () { localStorage.setItem("jw_sound", soundOn() ? "off" : "on"); syncSoundButton(); }); }
  var tst = $("#sound-test");
  if (tst) { tst.addEventListener("click", function () { ensureAudio(); setTimeout(function () { beep(true); }, 50); }); }
  syncSoundButton();

  /* ----------------------------------------------------------------------------------------- alerts */
  function toast(a) {
    var box = $("#toasts"); if (!box) { return; }
    var d = document.createElement("div");
    d.className = "toast " + (a.loud ? "loud" : "soft");
    var s = document.createElement("strong"); s.textContent = a.title; d.appendChild(s);
    d.appendChild(document.createTextNode(" " + a.message));
    d.addEventListener("click", function () { d.remove(); });
    box.appendChild(d);
    setTimeout(function () { d.remove(); }, a.loud ? 20000 : 9000);
  }
  function addToFeed(a) {
    var ul = $("#alert-feed"); if (!ul) { return; }
    $$(".empty", ul).forEach(function (e) { e.remove(); });
    var li = document.createElement("li"); li.className = "alert " + (a.loud ? "loud" : "soft"); li.dataset.id = a.id;
    var w = document.createElement("span"); w.className = "when";
    var dt = new Date(a.ts * 1000); w.textContent = ("0" + dt.getHours()).slice(-2) + ":" + ("0" + dt.getMinutes()).slice(-2);
    li.appendChild(w); li.appendChild(document.createTextNode(" "));
    var st = document.createElement("strong");
    if (a.link && a.link.charAt(0) === "/" && a.link.charAt(1) !== "/") {
      var an = document.createElement("a"); an.href = a.link; an.textContent = a.title; st.appendChild(an);
    } else { st.textContent = a.title; }
    li.appendChild(st); li.appendChild(document.createTextNode(" "));
    var m = document.createElement("span"); m.textContent = a.message; li.appendChild(m);
    ul.insertBefore(li, ul.firstChild);
  }
  function pollAlerts() {
    fetch("/api/alerts?after=" + lastAlert, { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
      var loud = false, any = false;
      (j.alerts || []).forEach(function (a) {
        lastAlert = Math.max(lastAlert, a.id); any = true; if (a.loud) { loud = true; }
        addToFeed(a); toast(a);
      });
      if (any) { beep(loud); pollStatus(); }
    }).catch(function () {});
  }

  /* ----------------------------------------------------------------------------------------- status */
  function mmss(sec) {
    sec = Math.max(0, Math.round(sec)); var m = Math.floor(sec / 60), s = sec % 60;
    if (m >= 60) { var h = Math.floor(m / 60); m = m % 60; return h + ":" + ("0" + m).slice(-2) + ":" + ("0" + s).slice(-2); }
    return ("0" + m).slice(-2) + ":" + ("0" + s).slice(-2);
  }
  function now() { return Date.now() / 1000 + offset; }
  function clock(ts) { var d = new Date(ts * 1000); return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }
  function setText(sel, txt) { var e = $(sel); if (e) { e.textContent = txt; } }
  function render() {
    if (!status) { return; }
    var sc = status.scheduler || {}, ap = status.applying || {}, state = "idle", big = "", count = "", detail = "";
    if (ap.current) {
      state = "applying"; big = "Applying: " + ap.current.label; detail = ap.detail ? ap.detail : "working in your browser";
      if (ap.queued) { detail += " (" + ap.queued + " more waiting)"; }
    } else if (sc.state === "checking") {
      state = "checking"; big = "Checking " + (sc.what || "") + " now...";
      if (sc.progress) { count = sc.progress[0] + " / " + sc.progress[1]; }
      detail = "Looking for new jobs. You will be alerted if something fits.";
    } else if (sc.running && sc.next_watch_at) {
      state = "waiting"; big = "Waiting for the next check"; count = mmss(sc.next_watch_at - now());
      detail = "Next check at " + clock(sc.next_watch_at);
      if (sc.next_market_at) { detail += ". Whole-market sweep in " + mmss(sc.next_market_at - now()); }
    } else { big = "Automatic checking is paused"; detail = "Press Check now on the dashboard."; }
    var pill = $("#live-pill"); if (pill) { pill.className = "live " + state; }
    setText("#live-text", state === "waiting" ? "Next check in " + count : state === "checking" ? "Checking" + (count ? " " + count : "") + "..." :
      state === "applying" ? "Applying..." : "Paused");
    setText("#hero-state", big); setText("#hero-count", count); setText("#hero-detail", detail);
    var hero = $("#hero"); if (hero) { hero.className = "hero " + state; }
    var c = status.counts || {};
    setText("#c-new", c.new_today); setText("#c-strong", c.strong_total); setText("#c-needs", c.needs_you);
    setText("#c-applied", (c.applied_today || 0) + "/" + (c.cap || 0)); setText("#c-total", c.total);
    var badge = $("#needs-badge"); if (badge) { badge.textContent = c.needs_you || 0; badge.hidden = !c.needs_you; }
  }
  function pollStatus() {
    fetch("/api/status", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
      status = j; offset = j.server_time - Date.now() / 1000; render();
    }).catch(function () { setText("#live-text", "Cannot reach jobwatch (is it still running?)"); });
  }

  /* --------------------------------------------------------------------------------------- helpers */
  $$("form[data-confirm]").forEach(function (f) {
    f.addEventListener("submit", function (e) { if (!window.confirm(f.dataset.confirm)) { e.preventDefault(); } });
  });
  $$("a[data-open]").forEach(function (a) {
    a.addEventListener("click", function () {
      var card = a.closest("article.job"), m = card && card.id.match(/^job-(\d+)$/);
      if (m && $(".newtag", card)) { post("/job/" + m[1] + "/seen", { next: "/" }); }
    });
  });
  var pc = $("[data-check]");
  if (pc) {
    var timer = null, out = $("#resume_status");
    var check = function () {
      post("/api/check-path", { path: pc.value }).then(function (r) { return r.json(); }).then(function (j) {
        var s = $(".pathcheck", out) || document.createElement("span"); s.className = "pathcheck " + (j.empty ? "warn" : j.exists ? "ok" : "bad");
        s.textContent = j.empty ? "not set" : j.exists ? "file found" : "file NOT found at that path";
        if (!s.parentNode) { out.insertBefore(s, out.firstChild); }
      }).catch(function () {});
    };
    pc.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(check, 400); });
  }
  var wiz = $("#wizard");
  if (wiz) {
    var steps = $$("fieldset.step", wiz), idx = 0;
    var back = $("#wiz-back"), next = $("#wiz-next"), fin = $("#wiz-finish");
    var show = function () {
      steps.forEach(function (s, i) { s.hidden = i !== idx; });
      back.hidden = idx === 0; next.hidden = idx === steps.length - 1; fin.hidden = idx !== steps.length - 1;
      var n = $("#wiz-count"); if (n) { n.textContent = "Step " + (idx + 1) + " of " + steps.length; }
    };
    var counter = document.createElement("div"); counter.id = "wiz-count"; counter.className = "muted"; wiz.insertBefore(counter, wiz.firstChild);
    next.addEventListener("click", function () {
      var ok = true;
      $$("input,select,textarea", steps[idx]).forEach(function (el) { if (ok && !el.checkValidity()) { el.reportValidity(); ok = false; } });
      if (ok && idx < steps.length - 1) { idx++; show(); window.scrollTo(0, 0); }
    });
    back.addEventListener("click", function () { if (idx > 0) { idx--; show(); window.scrollTo(0, 0); } });
    wiz.classList.add("js"); show();
  }
  /* Guided first run: progress polling is an enhancement; the page works (and can be reloaded) without it. */
  var jr = $("#journey");
  if (jr && jr.dataset.poll) {
    var bar = $("#sweep-bar"), txt = $("#sweep-text");
    var tick = function () {
      fetch("/api/journey", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
        if (j.sweep_done) { window.location.reload(); return; }
        var p = j.progress;
        if (p && p[1] > 0 && bar) { bar.max = p[1]; bar.value = p[0]; }
        if (txt) { txt.textContent = p && p[1] > 0 ? p[0] + " of " + p[1] + " companies checked" : (j.sweep_running ? "Sweep running..." : "Waiting for the sweep to start..."); }
        setTimeout(tick, 2000);
      }).catch(function () { setTimeout(tick, 4000); });
    };
    setTimeout(tick, 2000);
  }
  var fl = $(".flash.ok, .flash.info");
  if (fl) { setTimeout(function () { fl.style.display = "none"; }, 12000); }

  pollStatus(); pollAlerts();
  setInterval(pollStatus, 5000); setInterval(pollAlerts, 3000); setInterval(render, 1000);
})();
