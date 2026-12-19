"""runner._empty_required: each required checkbox must be ticked, nameless radios count as one group per fieldset or radiogroup,
and an ARIA combobox reads its value from its own input or chips (a placeholder is empty)."""
from __future__ import annotations

import unittest

from jobwatch.apply import runner
from tests.apply.test_required_scan import El, Page, blank


class Ctl(El):
    def __init__(self, box=None, **kw):
        super().__init__(**kw)
        self.box = box

    def evaluate(self, js, arg=None, **kw):
        if js == getattr(runner, "_RADIO_BOX_JS", None):
            return self.box
        if js == getattr(runner, "_ARIA_COMBO_VALUE_JS", None):
            chips = [k.text for k in self.kids if "chip" in k.a.get("class", "")]
            if chips:
                return "|".join(chips)
            values = [k.v for k in self.kids if k.tag == "input" and k.v]
            return "|".join(values) if values else self.text
        return super().evaluate(js, arg, **kw)


class RequiredCheckboxes(unittest.TestCase):
    def test_every_required_checkbox_of_one_name_must_be_ticked(self):
        a = Ctl(type="checkbox", name="terms", aria_label="I agree to the terms", required="", checked=True)
        b = Ctl(type="checkbox", name="terms", aria_label="I agree to the privacy notice", required="")
        self.assertEqual(blank(Page([a, b])), ["I agree to the privacy notice (required, still empty before Submit)"])
        b.checked = True
        self.assertEqual(blank(Page([a, b])), [])


class NamelessRadios(unittest.TestCase):
    def test_a_nameless_radio_counts_its_fieldset_or_radiogroup(self):
        yes = Ctl(type="radio", aria_label="Yes", required="", box={"key": 0, "checked": True})
        no = Ctl(type="radio", aria_label="No", required="", box={"key": 0, "checked": True})
        self.assertEqual(blank(Page([yes, no])), [])
        yes.box = no.box = {"key": 0, "checked": False}
        self.assertEqual(blank(Page([yes, no])), ["Yes (required, still empty before Submit)"])

    def test_a_nameless_radio_outside_any_group_is_checked_alone(self):
        lone = Ctl(type="radio", aria_label="I confirm", required="", box=None)
        self.assertEqual(blank(Page([lone])), ["I confirm (required, still empty before Submit)"])
        lone.checked = True
        self.assertEqual(blank(Page([lone])), [])


class AriaComboboxValues(unittest.TestCase):
    def combo(self, text="", kids=()):
        return Ctl(tag="div", role="combobox", aria_required="true", aria_label="City", text=text, kids=list(kids))

    def test_a_value_in_the_child_input_or_a_chip_counts(self):
        self.assertEqual(blank(Page(aria=[self.combo(kids=[El(tag="input", type="text", value="Pune")])])), [])
        self.assertEqual(blank(Page(aria=[self.combo(kids=[El(tag="span", text="Pune", **{"class": "chip"})])])), [])

    def test_a_placeholder_is_empty(self):
        for text in ("Search...", "Type to search", "Start typing", "Select..."):
            with self.subTest(text=text):
                self.assertEqual(blank(Page(aria=[self.combo(text=text)])), ["City (required, still empty before Submit)"])
        self.assertEqual(blank(Page(aria=[self.combo(text="Search Engine Partners")])), [])


if __name__ == "__main__":
    unittest.main()
