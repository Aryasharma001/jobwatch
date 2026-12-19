"""runner._empty_required: the last look before Submit, against small recording fakes."""
from __future__ import annotations

import unittest
from unittest import mock

from jobwatch.apply import runner

CALLS = []


class El:
    def __init__(self, tag="input", value="", checked=False, text="", kids=(), **attrs):
        self.tag, self.v, self.checked, self.text, self.kids = tag, value, checked, text, list(kids)
        self.a = {k.replace("_", "-"): v for k, v in attrs.items()}
        self.visible, self.enabled = True, True

    def _log(self, name, kw):
        CALLS.append((name, kw.get("timeout")))

    def get_attribute(self, k, **kw):
        self._log("get_attribute", kw)
        return self.a.get(k)

    def is_visible(self, **kw):
        self._log("is_visible", kw)
        return self.visible

    def is_enabled(self, **kw):
        self._log("is_enabled", kw)
        return self.enabled

    def input_value(self, **kw):
        self._log("input_value", kw)
        return self.v

    def is_checked(self, **kw):
        self._log("is_checked", kw)
        return self.checked

    def inner_text(self, **kw):
        self._log("inner_text", kw)
        return self.text

    def evaluate(self, js, arg=None, **kw):
        self._log("evaluate", kw)
        if "tagName" in js:
            return {"tag": self.tag, "type": self.a.get("type", ""), "role": self.a.get("role", ""),
                    "ac": self.a.get("aria-autocomplete", ""), "popup": ""}
        if "singleValue" in js:
            return self.text or self.v
        if "e.files" in js:
            return ""
        raise NotImplementedError(js[:40])

    def locator(self, sel):
        if sel == '[aria-checked="true"]':
            return Loc([k for k in self.kids if k.a.get("aria-checked") == "true"])
        if sel == 'input[type="radio"]':
            return Loc([k for k in self.kids if k.tag == "input" and k.a.get("type") == "radio"])
        return Loc([])


class Loc:
    def __init__(self, els):
        self.els = els

    def count(self):
        return len(self.els)

    def nth(self, i):
        return self.els[i]

    @property
    def first(self):
        return self.els[0]


class Page:
    def __init__(self, native=(), aria=()):
        self.native, self.aria = list(native), list(aria)

    def locator(self, sel):
        if sel == runner._REQ_SEL:
            return Loc(self.native)
        if sel == runner._ARIA_REQ_SEL:
            return Loc(self.aria)
        if sel.startswith('input[type="') and '[name="' in sel:
            typ, name = sel.split('"')[1], sel.split('"')[3]
            return Loc([e for e in self.native + self.aria if e.a.get("type") == typ and e.a.get("name") == name])
        return Loc([])


def blank(page):
    return runner._empty_required(page, [], before_submit=True)


class NamelessRequiredFields(unittest.TestCase):
    def test_an_empty_nameless_field_after_a_filled_one_is_reported(self):
        page = Page([El(type="text", placeholder="Your answer", required="", value="filled"),
                     El(type="text", aria_label="Why us?", required="")])
        self.assertEqual(blank(page), ["Why us? (required, still empty before Submit)"])

    def test_several_nameless_fields_with_one_empty_in_the_middle_or_at_the_end(self):
        for empty_at in (1, 3):
            with self.subTest(empty_at=empty_at):
                els = [El(type="text", aria_label=f"Q{i}", required="", value="" if i == empty_at else "x") for i in range(4)]
                self.assertEqual(blank(Page(els)), [f"Q{empty_at} (required, still empty before Submit)"])

    def test_fields_sharing_an_id_less_name_key_are_each_checked(self):
        page = Page([El(tag="textarea", aria_label="Cover note", required="", value="hi"),
                     El(tag="select", aria_label="Notice", required="", value="")])
        self.assertEqual(blank(page), ["Notice (required, still empty before Submit)"])

    def test_a_radio_group_is_checked_once_by_its_name(self):
        r1 = El(type="radio", name="relocate", aria_label="Relocate?", required="")
        r2 = El(type="radio", name="relocate", aria_label="Relocate?", required="", checked=True)
        page = Page([r1, r2, El(type="text", aria_label="City", required="", value="Pune")])
        self.assertEqual(blank(page), [])
        r2.checked = False
        self.assertEqual(blank(page), ["Relocate? (required, still empty before Submit)"])


class AriaRequiredControls(unittest.TestCase):
    def test_visible_enabled_empty_aria_required_controls_are_blank(self):
        cases = [
            El(tag="div", role="radiogroup", aria_required="true", aria_label="Shift",
               kids=[El(tag="div", role="radio", aria_checked="false")]),
            El(tag="div", role="checkbox", aria_required="true", aria_label="Weekend work", aria_checked="false"),
            El(tag="div", role="combobox", aria_required="true", aria_label="Country", text="Select..."),
            El(tag="div", role="textbox", aria_required="true", aria_label="Summary", text=""),
            El(tag="input", role="combobox", aria_required="true", aria_label="School", aria_autocomplete="list"),
            El(tag="input", type="text", aria_required="true", aria_label="Nickname"),
        ]
        for el in cases:
            with self.subTest(label=el.a["aria-label"]):
                self.assertEqual(blank(Page(aria=[el])), [f"{el.a['aria-label']} (required, still empty before Submit)"])

    def test_answered_aria_required_controls_pass(self):
        cases = [
            El(tag="div", role="radiogroup", aria_required="true", aria_label="Shift",
               kids=[El(tag="div", role="radio", aria_checked="true")]),
            El(tag="div", role="radiogroup", aria_required="true", aria_label="Shift",
               kids=[El(tag="input", type="radio", checked=True)]),
            El(tag="div", role="checkbox", aria_required="true", aria_label="Weekend work", aria_checked="true"),
            El(tag="div", role="combobox", aria_required="true", aria_label="Country", text="India"),
            El(tag="div", role="textbox", aria_required="true", aria_label="Summary", text="Built things."),
            El(tag="input", role="combobox", aria_required="true", aria_label="School", aria_autocomplete="list",
               text="Example University"),
            El(tag="input", type="text", aria_required="true", aria_label="Nickname", value="TU"),
        ]
        for el in cases:
            with self.subTest(label=el.a["aria-label"]):
                self.assertEqual(blank(Page(aria=[el])), [])

    def test_hidden_disabled_and_aria_disabled_controls_never_block(self):
        hidden = El(tag="div", role="checkbox", aria_required="true", aria_label="A", aria_checked="false")
        hidden.visible = False
        off = El(tag="input", type="text", aria_required="true", aria_label="B")
        off.enabled = False
        aria_off = El(tag="div", role="textbox", aria_required="true", aria_disabled="true", aria_label="C")
        native_hidden = El(tag="select", required="", aria_label="D")
        native_hidden.visible = False
        self.assertEqual(blank(Page([native_hidden], [hidden, off, aria_off])), [])

    def test_a_control_with_both_marks_is_reported_once(self):
        el = El(type="text", required="", aria_required="true", aria_label="Why us?")
        self.assertEqual(blank(Page([el], [el])), ["Why us? (required, still empty before Submit)"])

    def test_aria_required_is_only_read_on_the_last_look(self):
        el = El(tag="div", role="checkbox", aria_required="true", aria_label="A", aria_checked="false")
        self.assertEqual(runner._empty_required(Page(aria=[el]), []), [])


class ReadsUseTheShortTimeout(unittest.TestCase):
    def test_every_read_passes_the_action_timeout(self):
        CALLS.clear()
        page = Page([El(type="text", aria_label="Q", required="", value=""),
                     El(type="radio", name="g", required="", aria_labelledby="lab"),
                     El(type="checkbox", name="c", required="", checked=True)],
                    [El(tag="div", role="radiogroup", aria_required="true", aria_label="Shift",
                        kids=[El(tag="input", type="radio")]),
                     El(tag="div", role="checkbox", aria_required="true", aria_label="W", aria_checked="false")])
        with mock.patch.object(runner, "ACTION_TIMEOUT_MS", 1234):
            got = blank(page)
        self.assertEqual(len(got), 4)
        names = {n for n, _ in CALLS}
        self.assertTrue({"get_attribute", "is_visible", "is_enabled", "input_value", "is_checked"} <= names, names)
        self.assertEqual([c for c in CALLS if c[1] != 1234], [])


if __name__ == "__main__":
    unittest.main()
