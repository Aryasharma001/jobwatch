"""POST /api/ext/plan for fields the page does not label: name / id words, shared words dropped, example placeholders
skipped, and the rationalise step."""
from __future__ import annotations

from tests.ext.test_plan import PlanBase, by_ref


def field(ref, kind="text", label="", options=(), required=True, **sig):
    s = {"label": "", "aria": "", "placeholder": "", "name": "", "id": "", "autocomplete": "", "legend": "", "section": "",
         "automation": ""}
    s.update(sig)
    return {"ref": ref, "label": label, "kind": kind, "required": required, "signals": s,
            "options": [{"value": o, "text": o} for o in options]}


class Unlabelled(PlanBase):
    def test_name_words_without_the_shared_prefix_answer_the_field(self):
        self.apply.answers["current_company"] = "Initech"
        fields = [field("a", name="applicant.firstName"), field("b", name="applicant.lastName"),
                  field("c", name="applicant.currentCompany", placeholder="e.g. Acme Corp"), field("d", name="applicant.email")]
        fills = by_ref(self.plan("greenhouse", fields=fields)["fills"])
        self.assertEqual({r: f["value"] for r, f in fills.items()},
                         {"a": "Test", "b": "User", "c": "Initech", "d": "test@example.com"})

    def test_an_unlabelled_select_after_the_city_is_answered_as_the_region(self):
        self.apply.answers.update(region="Karnataka", country="India", city="Bengaluru")
        fields = [field("city", label="City"), field("st", kind="select", options=["Karnataka", "Kerala"], name="x1")]
        fills = by_ref(self.plan("greenhouse", fields=fields)["fills"])
        self.assertEqual(fills["st"]["value"], "Karnataka")

    def test_two_name_boxes_are_split_by_their_placeholders(self):
        fields = [field("n1", label="Name", placeholder="First"), field("n2", label="Name", placeholder="Last")]
        fills = by_ref(self.plan("greenhouse", fields=fields)["fills"])
        self.assertEqual((fills["n1"]["value"], fills["n2"]["value"]), ("Test", "User"))

    def test_a_field_with_no_usable_words_keeps_its_raw_name_in_missing(self):
        b = self.plan("greenhouse", fields=[field("q", name="q_123")])
        self.assertEqual([m["label"] for m in b["missing"]], ["q_123"])
