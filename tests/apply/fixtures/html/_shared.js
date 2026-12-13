// Behaviour shared by the local Greenhouse/Ashby-style fixture pages (no network, no framework).
(function () {
  // react-select style comboboxes: click opens the menu, typing filters it, clicking an option shows it as the value.
  document.querySelectorAll('.select-shell').forEach(function (shell) {
    var input = shell.querySelector('input[role=combobox]'), menu = shell.querySelector('.select__menu');
    var vc = shell.querySelector('.select__value-container'), multi = shell.dataset.multi === 'true';
    function opts() { return Array.prototype.slice.call(menu.querySelectorAll('[role=option]')); }
    function filter() { var q = input.value.toLowerCase(); opts().forEach(function (o) { o.hidden = o.textContent.toLowerCase().indexOf(q) < 0; }); }
    input.addEventListener('click', function () { menu.hidden = false; filter(); });
    input.addEventListener('input', function () { menu.hidden = false; filter(); });
    input.addEventListener('keydown', function (e) { if (e.key === 'Escape') { menu.hidden = true; input.value = ''; } });
    opts().forEach(function (o) {
      o.addEventListener('click', function () {
        if (!multi) { var old = vc.querySelector('.select__single-value'); if (old) old.remove(); }
        var d = document.createElement('div');
        d.className = multi ? 'select__multi-value' : 'select__single-value';
        d.textContent = o.textContent;
        vc.insertBefore(d, input);
        input.value = ''; menu.hidden = true;
      });
    });
  });
  // free-text autocomplete (location): suggestions are filtered from data-suggestions
  document.querySelectorAll('input[data-suggestions]').forEach(function (input) {
    var list = document.getElementById(input.dataset.list), all = JSON.parse(input.dataset.suggestions);
    input.addEventListener('input', function () {
      var q = input.value.toLowerCase();
      list.innerHTML = '';
      all.filter(function (s) { return q && s.toLowerCase().indexOf(q) >= 0; }).forEach(function (s) {
        var li = document.createElement('li'); li.setAttribute('role', 'option'); li.textContent = s;
        li.addEventListener('click', function () { input.value = s; list.hidden = true; });
        list.appendChild(li);
      });
      list.hidden = !list.children.length;
    });
  });
  // Yes/No button pairs (Ashby)
  document.querySelectorAll('.yesno').forEach(function (box) {
    box.querySelectorAll('button').forEach(function (b) {
      b.addEventListener('click', function () {
        box.querySelectorAll('button').forEach(function (x) { x.classList.remove('_active'); });
        b.classList.add('_active');
      });
    });
  });
  document.querySelectorAll('input[type=file]').forEach(function (f) {
    f.addEventListener('change', function () { var n = document.getElementById(f.id + '_name'); if (n) n.textContent = f.files[0] ? f.files[0].name : ''; });
  });
  // Lever-style location box (same behaviour as jobs.lever.co/js/retrieveLocations.js, with local suggestions): keydown searches
  // after a debounce, a .dropdown-location must be chosen (mousedown), leaving the box without choosing clears it.
  document.querySelectorAll('input[data-lever-locations]').forEach(function (input) {
    var box = document.getElementById(input.dataset.results), all = JSON.parse(input.dataset.leverLocations);
    var sel = document.getElementById('selected-location'), timer = null;
    input.addEventListener('keydown', function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        box.innerHTML = ''; var q = input.value.toLowerCase();
        all.forEach(function (s, i) {
          if (!q || s.toLowerCase().indexOf(q) < 0) return;
          var d = document.createElement('div'); d.className = 'break-word dropdown-location'; d.id = 'location-' + i; d.textContent = s;
          box.appendChild(d);
        });
      }, 500);
    });
    input.addEventListener('input', function () { if (sel) sel.value = ''; });
    document.addEventListener('mousedown', function (e) {
      if (!e.target.classList || !e.target.classList.contains('dropdown-location')) return;
      input.value = e.target.textContent; if (sel) sel.value = JSON.stringify({name: e.target.textContent}); box.innerHTML = '';
    });
    input.addEventListener('blur', function () { if (box.children.length || (sel && !sel.value)) { input.value = ''; box.innerHTML = ''; } });
  });
  // Submit: the outcome is chosen by the page, so tests can exercise success / security code / captcha / validation errors.
  var form = document.getElementById('application-form') || document.getElementById('offer-application-form');
  document.querySelectorAll('[data-fixture-submit]').forEach(function (b) {      // Lever: a type=button Submit that submits via JS
    b.addEventListener('click', function () { form.requestSubmit(); });
  });
  form.addEventListener('submit', function (e) {
    e.preventDefault();
    window.__submits = (window.__submits || 0) + 1;
    var o = form.dataset.outcome;
    if (o === 'success') document.getElementById('result').hidden = false;
    else if (o === 'code') document.getElementById('code-step').hidden = false;
    else if (o === 'captcha') document.getElementById('captcha-frame').hidden = false;
    else if (o === 'errors') { document.getElementById('errors').hidden = false; }
    else if (o === 'vanish') { form.hidden = true; }
    else if (o === 'thanks') { form.hidden = true; history.pushState({}, '', location.pathname.replace(/\/apply\/?$/, '') + '/thanks'); }
  });
})();
