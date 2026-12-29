"""A small, deliberately strict stand-in for Playwright's sync API, driven by the real HTML fixtures in tests/apply/fixtures/html.

NOT a browser: it parses the fixture HTML into a tiny DOM and re-implements the page behaviour that fixtures/html/_shared.js gives a
real browser (react-select style menus, autocomplete lists, Yes/No buttons, submit outcomes). It is strict where Playwright is strict
(strict-mode violations, actions on hidden elements fail, get_by_role ignores hidden elements, exact=True is case sensitive) so that
selector mistakes in the runner surface here. Real-browser behaviour is only covered by the JOBWATCH_BROWSER=1 tests.
"""
from __future__ import annotations

import json
import re
import types
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

HTML_DIR = Path(__file__).parent / "fixtures" / "html"
_VOID = {"input", "br", "img", "meta", "link", "hr"}


class PWTimeout(Exception):
    """Stands in for playwright's TimeoutError (element never became actionable)."""


class StrictModeViolation(Exception):
    pass


# ------------------------------------------------------------------------------------------------------------------ DOM
class Node:
    def __init__(self, tag: str, attrs: Dict[str, str], parent: Optional["Node"]):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: List[Any] = []            # Node | str
        self.value = attrs.get("value", "")
        self.checked = "checked" in attrs
        self.files: List[str] = []
        self.pending_suggest = 0                 # waits left before async suggestions appear

    def walk(self):
        yield self
        for c in self.children:
            if isinstance(c, Node):
                yield from c.walk()

    def ancestors(self):
        n = self.parent
        while n is not None:
            yield n
            n = n.parent

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)

    def visible_text(self) -> str:
        if "hidden" in self.attrs or self.tag in ("script", "style", "option"):
            return ""
        out = [c if isinstance(c, str) else c.visible_text() for c in self.children]
        return ("\n" if self.tag in ("div", "p", "h1", "h2", "li", "label") else "") + "".join(out)

    @property
    def hidden(self) -> bool:
        return any("hidden" in n.attrs for n in [self, *self.ancestors()])

    @property
    def classes(self) -> List[str]:
        return (self.attrs.get("class") or "").split()

    def find(self, pred: Callable[["Node"], bool]) -> List["Node"]:
        return [n for n in self.walk() if pred(n)]


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur)
        self.cur.children.append(n)
        if tag not in _VOID:
            self.cur = n
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        if not self._skip:
            self.cur.children.append(data)


def parse_html(path: Path) -> Node:
    b = _Builder()
    b.feed(path.read_text(encoding="utf-8"))
    return b.root


# ------------------------------------------------------------------------------------------------------------------ clock
class FakeClock:
    """Virtual time: sleeping advances it instantly and fires scheduled 'human' actions that fall due."""

    def __init__(self):
        self.now = 0.0
        self._events: List[tuple] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        end = self.now + max(seconds, 0)
        while True:
            due = sorted([e for e in self._events if e[0] <= end], key=lambda e: e[0])
            if not due:
                break
            t, fn = due[0]
            self._events.remove(due[0])
            self.now = max(self.now, t)
            fn()
        self.now = end

    def at(self, t: float, fn: Callable[[], None]) -> None:
        self._events.append((t, fn))


# --------------------------------------------------------------------------------------------------------------- selectors
_ATTR_RE = re.compile(r'\[([\w-]+)(?:="((?:[^"\\]|\\.)*)")?\]')
_SIMPLE_RE = re.compile(r'^([a-zA-Z0-9*]*)((?:\.[\w-]+)*)((?:\[[\w-]+(?:="(?:[^"\\]|\\.)*")?\])*)$')


def _unescape(v: str) -> str:
    return re.sub(r'\\(.)', r'\1', v)


def _split_selector_list(selector: str) -> List[str]:
    """Split "a, b" on commas outside quoted attribute values (option values such as "Yes, I can" contain commas)."""
    parts, cur, quoted = [], "", False
    for i, ch in enumerate(selector):
        if ch == '"' and (i == 0 or selector[i - 1] != "\\"):
            quoted = not quoted
        if ch == "," and not quoted:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return [p for p in parts if p.strip()]


def _match_simple(n: Node, sel: str) -> bool:
    m = _SIMPLE_RE.match(sel.strip())
    if not m:
        raise NotImplementedError(f"fake page does not support selector: {sel}")
    tag, classes, attrs = m.group(1), m.group(2), m.group(3)
    if tag not in ("", "*") and n.tag != tag:
        return False
    if any(c not in n.classes for c in classes.split(".") if c):
        return False
    for am in _ATTR_RE.finditer(attrs):
        k, v = am.group(1), am.group(2)
        if k not in n.attrs or (v is not None and n.attrs[k] != _unescape(v)):
            return False
    return True


def query(root: Node, selector: str) -> List[Node]:
    parts = _split_selector_list(selector)
    return [n for n in root.walk() if n is not root and any(_match_simple(n, p) for p in parts)]


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _name_ok(text: str, name: Any, exact: bool) -> bool:
    text = _norm_ws(text)
    if name is None:
        return True
    if hasattr(name, "search"):
        return bool(name.search(text))
    return text == _norm_ws(name) if exact else _norm_ws(name).lower() in text.lower()


def _text_no_aria_hidden(n: Node) -> str:
    if n.attrs.get("aria-hidden") == "true":
        return ""
    return "".join(c if isinstance(c, str) else _text_no_aria_hidden(c) for c in n.children)


# ------------------------------------------------------------------------------------------------------------------ locator
class FakeLocator:
    def __init__(self, page: "FakePage", fn: Callable[[], List[Node]]):
        self.page, self._fn = page, fn

    # resolution
    def _nodes(self) -> List[Node]:
        return self._fn()

    def _one(self) -> Node:
        nodes = self._nodes()
        if not nodes:
            raise PWTimeout("locator resolved to no elements")
        if len(nodes) > 1:
            raise StrictModeViolation(f"locator resolved to {len(nodes)} elements")
        return nodes[0]

    def _actionable(self) -> Node:
        n = self._one()
        if n.hidden:
            raise PWTimeout("element is not visible")
        return n

    def count(self) -> int:
        return len(self._nodes())

    @property
    def first(self) -> "FakeLocator":
        return FakeLocator(self.page, lambda: self._nodes()[:1])

    @property
    def last(self) -> "FakeLocator":
        return FakeLocator(self.page, lambda: self._nodes()[-1:])

    def nth(self, i: int) -> "FakeLocator":
        return FakeLocator(self.page, lambda: self._nodes()[i:i + 1])

    # sub-queries
    def locator(self, selector: str) -> "FakeLocator":
        if selector.startswith("xpath=ancestor::*[.//button][1]"):
            def up():
                n = self._one()
                for a in n.ancestors():
                    if a.find(lambda x: x.tag == "button"):
                        return [a]
                return []
            return FakeLocator(self.page, up)
        return FakeLocator(self.page, lambda: [x for n in self._nodes() for x in query(n, selector)])

    def get_by_role(self, role, name=None, exact=False):
        return FakeLocator(self.page, lambda: [x for n in self._nodes() for x in self.page._by_role(n, role, name, exact)])

    def get_by_text(self, text, exact=False):
        return FakeLocator(self.page, lambda: [x for n in self._nodes() for x in self.page._by_text(n, text, exact)])

    def get_by_label(self, text, exact=False):
        return FakeLocator(self.page, lambda: [x for n in self._nodes() for x in self.page._by_label(n, text, exact)])

    # reads
    def get_attribute(self, name, **kw):
        n = self._one()
        return n.attrs.get(name)

    def input_value(self, **kw):
        n = self._one()
        if n.tag not in ("input", "textarea", "select"):
            raise PWTimeout("not an input element")
        return n.value

    def inner_text(self, timeout=None):
        return _norm_ws(self._one().visible_text())

    def is_visible(self, **kw):
        nodes = self._nodes()
        return bool(nodes) and not nodes[0].hidden

    def is_enabled(self, **kw):
        return "disabled" not in self._one().attrs

    def is_checked(self, **kw):
        return self._one().checked

    def evaluate(self, expr, arg=None, **kw):
        return self.page._evaluate_on(self._one(), expr)

    # actions
    def click(self, **kw):
        self.page._click(self._actionable())

    def fill(self, value, **kw):
        n = self._actionable()
        if n.tag not in ("input", "textarea") or n.attrs.get("type") in ("file", "checkbox", "radio"):
            raise PWTimeout("element is not fillable")
        self.page._set_focus(n)
        if self.page.refuse_fill and n.attrs.get("id") in self.page.refuse_fill:
            return                               # fault injection: framework resets the value
        n.value = value
        self.page._on_input(n)

    def press_sequentially(self, text, delay=0, **kw):
        n = self._actionable()
        if n.tag not in ("input", "textarea"):
            raise PWTimeout("element is not editable")
        self.page._set_focus(n)
        self.page.keyboard.type(text)

    def check(self, **kw):
        n = self._actionable()
        if n.attrs.get("type") not in ("checkbox", "radio"):
            raise PWTimeout("not a checkbox or radio")
        self.page._set_focus(n)
        self.page._set_checked(n)

    def uncheck(self, **kw):
        n = self._actionable()
        n.checked = False

    def select_option(self, label=None, **kw):
        n = self._actionable()
        if n.tag != "select":
            raise PWTimeout("not a <select>")
        self.page._set_focus(n)
        labels = [label] if isinstance(label, str) else list(label)
        have = [_norm_ws(o.text()) for o in n.find(lambda x: x.tag == "option")]
        for lab in labels:
            if lab not in have:
                raise PWTimeout(f"no option labelled {lab!r}")
        n.value = labels[0]
        n.selected = labels                      # type: ignore[attr-defined]

    def set_input_files(self, path, **kw):
        n = self._one()                          # file inputs are normally hidden; Playwright does not require visibility
        if n.attrs.get("type") != "file":
            raise PWTimeout("not a file input")
        n.files = [Path(path).name]
        span = self.page.root.find(lambda x: x.attrs.get("id") == n.attrs.get("id", "") + "_name")
        if span:
            span[0].children = [n.files[0]]


class _Keyboard:
    def __init__(self, page):
        self.page = page

    def type(self, text, **kw):
        n = self.page.focus
        if n is None:
            raise PWTimeout("no focused element")
        n.value += text
        self.page._on_input(n)

    def press(self, key, **kw):
        n = self.page.focus
        if n is None:
            return
        shell = self.page._shell(n)
        if key == "Escape":
            if shell:
                self.page._menu(shell).attrs["hidden"] = ""
            n.value = ""
        elif key == "Enter":
            opts = [o for o in self.page._open_options() if not o.hidden]
            if opts:
                self.page._choose(opts[0])


# ---------------------------------------------------------------------------------------------------------------- the page
class FakePage:
    def __init__(self, html_name: str, clock: Optional[FakeClock] = None, outcome: Optional[str] = None, url: str = "http://local/job"):
        self.root = parse_html(HTML_DIR / html_name)
        self.clock = clock or FakeClock()
        self.url = url
        self.focus: Optional[Node] = None
        self.keyboard = _Keyboard(self)
        self.submits = 0
        self.closed = False
        self.refuse_fill: set = set()          # element ids whose fill() silently does not stick
        self.suggest_delay = 0                  # location suggestions appear after this many wait_for_timeout calls
        self.goto_calls: List[str] = []
        self.screenshots: List[str] = []
        self.clicks: List[str] = []
        self.listeners: Dict[str, List[Any]] = {}
        form = self._form()
        if outcome and form is not None:
            form.attrs["data-outcome"] = outcome

    def on(self, event, fn):
        self.listeners.setdefault(event, []).append(fn)

    def remove_listener(self, event, fn):
        self.listeners[event] = [f for f in self.listeners.get(event, []) if f is not fn]

    def emit(self, event, payload) -> None:
        for fn in list(self.listeners.get(event, [])):
            fn(payload)

    def _form(self) -> Optional[Node]:
        return self.by_id("application-form") or self.by_id("offer-application-form")

    # helpers for tests
    def by_id(self, i: str) -> Optional[Node]:
        r = self.root.find(lambda n: n.attrs.get("id") == i)
        return r[0] if r else None

    def reveal(self, i: str) -> None:
        self.by_id(i).attrs.pop("hidden", None)

    def hide(self, i: str) -> None:
        self.by_id(i).attrs["hidden"] = ""

    def shown_value(self, i: str) -> str:
        """What the user would see as the value of the control with this id."""
        n = self.by_id(i)
        shell = self._shell(n)
        if shell is not None:
            return "|".join(x.text() for x in shell.find(lambda c: "select__single-value" in c.classes or "select__multi-value" in c.classes))
        if n.tag == "select":
            return getattr(n, "selected", [""])[0] if hasattr(n, "selected") else ""
        return n.value

    def active_buttons(self, container_id: str) -> List[str]:
        box = self.by_id(container_id)
        return [b.text() for b in box.find(lambda x: x.tag == "button" and "_active" in x.classes)]

    def click_submit(self) -> None:
        """What a human clicking the Submit button does."""
        self._click(self.root.find(lambda n: n.tag == "button" and n.attrs.get("type") == "submit")[0])

    # Playwright surface
    def goto(self, url, **kw):
        self.goto_calls.append(url)

    def wait_for_selector(self, selector, timeout=None, **kw):
        found = [n for n in query(self.root, selector) if not n.hidden]
        if not found:
            raise PWTimeout(f"selector never appeared: {selector}")
        return found[0]

    def wait_for_timeout(self, ms):
        self.clock.sleep(ms / 1000.0)
        for n in self.root.find(lambda x: x.pending_suggest > 0):
            n.pending_suggest -= 1
            if n.pending_suggest == 0:
                self._build_lever_results(n) if "data-lever-locations" in n.attrs else self._build_suggestions(n)

    def screenshot(self, path=None, **kw):
        self.screenshots.append(str(path))
        Path(path).write_bytes(b"\x89PNG fake")

    def inner_text(self, selector, timeout=None):
        if self.closed:
            raise PWTimeout("page closed")
        return _norm_ws(self.root.visible_text())

    def evaluate(self, expr, arg=None):
        if "iframe" in expr:                      # the runner's CAPTCHA probe
            tokens = ("cf-turnstile-response", "h-captcha-response", "g-recaptcha-response")
            if any(n.attrs.get("name") in tokens and n.value for n in self.root.walk()):
                return False                      # a solved widget is not a challenge
            for f in self.root.find(lambda n: n.tag == "iframe"):
                if re.search(r"recaptcha.*bframe|hcaptcha|turnstile", f.attrs.get("src", "")) and not f.hidden \
                        and int(f.attrs.get("width", 0)) >= 150 and int(f.attrs.get("height", 0)) >= 50:
                    return True
            return False
        raise NotImplementedError(expr[:60])

    def locator(self, selector):
        return FakeLocator(self, lambda: query(self.root, selector))

    def get_by_role(self, role, name=None, exact=False):
        return FakeLocator(self, lambda: self._by_role(self.root, role, name, exact))

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, lambda: self._by_text(self.root, text, exact))

    def get_by_label(self, text, exact=False):
        return FakeLocator(self, lambda: self._by_label(self.root, text, exact))

    # queries
    def _by_role(self, scope: Node, role: str, name, exact) -> List[Node]:
        out = []
        for n in scope.walk():
            if n is scope or n.hidden:
                continue
            r = n.attrs.get("role")
            ok = (role == "button" and (n.tag == "button" or r == "button")) or (role == "option" and r == "option") or \
                 (role == "radio" and (n.attrs.get("type") == "radio" or r == "radio")) or \
                 (role == "checkbox" and (n.attrs.get("type") == "checkbox" or r == "checkbox")) or \
                 (role == "combobox" and r == "combobox") or (role == "group" and (n.tag == "fieldset" or r == "group"))
            if ok and _name_ok(self._accessible_name(n), name, exact):
                out.append(n)
        return out

    def _accessible_name(self, n: Node) -> str:
        if n.tag in ("button",) or n.attrs.get("role") in ("option", "button"):
            return n.visible_text()
        if n.tag == "fieldset":                   # name = its <legend>, without aria-hidden parts (the required "*")
            leg = [c for c in n.children if isinstance(c, Node) and c.tag == "legend"]
            return _text_no_aria_hidden(leg[0]) if leg else ""
        lab = self.root.find(lambda x: x.tag == "label" and x.attrs.get("for") == n.attrs.get("id", "\0"))
        return lab[0].text() if lab else ""

    def _by_text(self, scope: Node, text: str, exact: bool) -> List[Node]:
        def hit(n: Node) -> bool:
            t = _norm_ws(n.visible_text())
            return t == _norm_ws(text) if exact else _norm_ws(text).lower() in t.lower()
        cands = [n for n in scope.walk() if n is not scope and not n.hidden and n.tag not in ("html", "body", "script", "style") and hit(n)]
        return [n for n in cands if not any(c is not n and c in cands for c in n.walk())]   # deepest matches only

    def _by_label(self, scope: Node, text: str, exact: bool) -> List[Node]:
        out = []
        for lab in scope.find(lambda x: x.tag == "label"):
            if _name_ok(lab.text(), text, exact):
                tgt = self.by_id(lab.attrs.get("for", "\0"))
                if tgt is not None:
                    out.append(tgt)
        out += [n for n in scope.walk() if n.attrs.get("aria-label") and _name_ok(n.attrs["aria-label"], text, exact)]
        return out

    # behaviour (mirrors fixtures/html/_shared.js)
    def _shell(self, n: Node) -> Optional[Node]:
        for a in [n, *n.ancestors()]:
            if "select-shell" in a.classes:
                return a
        return None

    def _menu(self, shell: Node) -> Node:
        return shell.find(lambda x: "select__menu" in x.classes)[0]

    def _open_options(self) -> List[Node]:
        out = []
        for m in self.root.find(lambda x: "select__menu" in x.classes or x.attrs.get("role") == "listbox"):
            if not m.hidden:
                out += m.find(lambda x: x.attrs.get("role") == "option")
        return out

    def _filter(self, shell: Node, q: str) -> None:
        for o in self._menu(shell).find(lambda x: x.attrs.get("role") == "option"):
            if q.lower() in o.text().lower():
                o.attrs.pop("hidden", None)
            else:
                o.attrs["hidden"] = ""

    def _build_suggestions(self, inp: Node) -> None:
        lst = self.by_id(inp.attrs["data-list"])
        lst.children = []
        q = inp.value.lower()
        for s in json.loads(inp.attrs["data-suggestions"]):
            if q and q in s.lower():
                li = Node("li", {"role": "option"}, lst)
                li.children = [s]
                lst.children.append(li)
        if lst.children:
            lst.attrs.pop("hidden", None)
        else:
            lst.attrs["hidden"] = ""

    # Lever's location box (mirrors jobs.lever.co/js/retrieveLocations.js): keydown searches after a debounce, a
    # `.dropdown-location` must be chosen (sets #selected-location), leaving the box without choosing clears it.
    def _lever_results(self, inp: Node) -> Node:
        return self.by_id(inp.attrs["data-results"])

    def _build_lever_results(self, inp: Node) -> None:
        box = self._lever_results(inp)
        box.children = []
        q = inp.value.lower()
        for i, s in enumerate(json.loads(inp.attrs["data-lever-locations"])):
            if q and q in s.lower():
                d = Node("div", {"class": "break-word dropdown-location width-full py1 px2", "id": f"location-{i}"}, box)
                d.children = [s]
                box.children.append(d)

    def _set_focus(self, n: Optional[Node]) -> None:
        old = self.focus
        if old is not None and old is not n and "data-lever-locations" in old.attrs:
            sel = self.by_id("selected-location")
            if self._lever_results(old).children or (sel is not None and not sel.value):
                old.value = ""                    # blur without choosing a suggestion: Lever clears the box
                self._lever_results(old).children = []
        self.focus = n

    def _set_checked(self, n: Node) -> None:
        if n.attrs.get("type") == "radio":
            for o in self.root.find(lambda x: x.tag == "input" and x.attrs.get("type") == "radio" and
                                    x.attrs.get("name") == n.attrs.get("name")):
                o.checked = False
        n.checked = True

    def _on_input(self, n: Node) -> None:
        if "data-lever-locations" in n.attrs:
            self._lever_results(n).children = []
            if n.value:
                n.pending_suggest = 2
            sel = self.by_id("selected-location")
            if sel is not None:
                sel.value = ""
            return
        shell = self._shell(n)
        if shell is not None:
            self._menu(shell).attrs.pop("hidden", None)
            self._filter(shell, n.value)
        elif "data-suggestions" in n.attrs:
            if self.suggest_delay:
                n.pending_suggest = self.suggest_delay
                self.by_id(n.attrs["data-list"]).attrs["hidden"] = ""
            else:
                self._build_suggestions(n)

    def _choose(self, opt: Node) -> None:
        shell = self._shell(opt)
        if shell is not None:
            multi = shell.attrs.get("data-multi") == "true"
            vc = shell.find(lambda x: "select__value-container" in x.classes)[0]
            inp = vc.find(lambda x: x.tag == "input")[0]
            if not multi:
                vc.children = [c for c in vc.children if not (isinstance(c, Node) and "select__single-value" in c.classes)]
            d = Node("div", {"class": "select__multi-value" if multi else "select__single-value"}, vc)
            d.children = [opt.text()]
            vc.children.insert(vc.children.index(inp), d)
            inp.value = ""
            self._menu(shell).attrs["hidden"] = ""
            return
        lst = next(a for a in opt.ancestors() if a.attrs.get("role") == "listbox")
        inp = self.root.find(lambda x: x.attrs.get("data-list") == lst.attrs.get("id"))[0]
        inp.value = opt.text()
        lst.attrs["hidden"] = ""

    def _click(self, n: Node) -> None:
        self.clicks.append(n.attrs.get("id") or n.text()[:30])
        if "dropdown-location" in n.classes:      # Lever: mousedown on a suggestion fills the box and #selected-location
            inp = self.root.find(lambda x: x.attrs.get("data-results") == n.parent.attrs.get("id"))[0]
            inp.value = n.text()
            sel = self.by_id("selected-location")
            if sel is not None:
                sel.value = json.dumps({"name": n.text()})
            n.parent.children = []
            return
        if n.tag == "input" and n.attrs.get("type") in ("radio", "checkbox"):
            self._set_focus(n)
            if n.attrs.get("type") == "radio":
                return self._set_checked(n)
            n.checked = not n.checked
            return
        if n.tag in ("input", "textarea", "select", "button"):
            self._set_focus(n)
        if n.attrs.get("role") == "option":
            return self._choose(n)
        if n.tag == "input" and n.attrs.get("role") == "combobox":
            self.focus = n
            shell = self._shell(n)
            if shell is not None:
                self._menu(shell).attrs.pop("hidden", None)
                self._filter(shell, n.value)
            return
        if n.tag in ("input", "textarea"):
            return
        if n.tag == "button" and "yesno" in n.parent.classes:
            for b in n.parent.find(lambda x: x.tag == "button"):
                b.attrs["class"] = " ".join(c for c in b.classes if c != "_active")
            n.attrs["class"] = (n.attrs.get("class", "") + " _active").strip()
            return
        if n.tag == "button" and (n.attrs.get("type") == "submit" or "data-fixture-submit" in n.attrs):
            return self._submit()             # data-fixture-submit: Lever's type=button Submit that submits via JS

    def _submit(self) -> None:
        self.submits += 1
        self.emit("request", types.SimpleNamespace(method="POST", url=self.url, resource_type="document"))   # the form goes out
        form = self._form()
        o = form.attrs.get("data-outcome", "success")
        if o == "success":
            self.reveal("result")
        elif o == "redirect":
            self.url = self.url.rstrip("/") + "/confirmation"
        elif o == "code":
            self.reveal("code-step")
        elif o.startswith("reveal:"):              # show one element by id (greenhouse_code_form: the reCAPTCHA rejection)
            self.reveal(o.split(":", 1)[1])
        elif o == "captcha":
            self.reveal("captcha-frame")
        elif o == "errors":
            self.reveal("errors")
        elif o == "vanish":                       # the form goes away but no confirmation is shown
            form.attrs["hidden"] = ""
        elif o == "thanks":                       # Lever: the browser lands on /<site>/<id>/thanks
            form.attrs["hidden"] = ""
            self.url = re.sub(r"/apply/?$", "", self.url.rstrip("/")) + "/thanks"

    def _evaluate_on(self, n: Node, expr: str) -> Any:
        if "tagName" in expr:
            return {"tag": n.tag, "type": (n.attrs.get("type") or "").lower(), "role": n.attrs.get("role", ""),
                    "ac": n.attrs.get("aria-autocomplete", ""), "popup": n.attrs.get("aria-haspopup", "")}
        if "singleValue" in expr:                 # runner._COMBO_TEXT_JS: chosen value(s) of the nearest react-select
            for a in n.ancestors():
                if len(a.find(lambda x: x.attrs.get("role") == "combobox")) > 1:
                    break
                vals = a.find(lambda x: "select__single-value" in x.classes or "select__multi-value" in x.classes)
                if vals:
                    return "|".join(v.text() for v in vals)
            return n.value
        if "e.files" in expr:
            return n.files[0] if n.files else ""
        if "selectedOptions" in expr:
            return "|".join(getattr(n, "selected", []))
        raise NotImplementedError(expr[:60])


# ------------------------------------------------------------------------------------------------------- playwright stand-in
class FakeContext:
    def __init__(self, page: FakePage):
        self.pages = [page]
        self.closed = False

    def new_page(self):
        return self.pages[0]

    def close(self):
        self.closed = True
        self.pages[0].closed = True


class FakeChromium:
    def __init__(self, page: FakePage, fail_channels=()):
        self.page, self.fail_channels, self.launches, self.context = page, set(fail_channels), [], None

    def launch_persistent_context(self, user_data_dir, **kw):
        ch = kw.get("channel")
        self.launches.append((user_data_dir, ch, kw))
        if ch in self.fail_channels:
            raise RuntimeError(f"Chromium distribution '{ch}' is not found")
        self.context = FakeContext(self.page)
        return self.context


class FakePlaywright:
    """Callable like playwright.sync_api.sync_playwright; use as `with fake() as pw:`."""

    def __init__(self, page: FakePage, fail_channels=()):
        self.chromium = FakeChromium(page, fail_channels)

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False
