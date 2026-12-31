"""LLM drafts: nothing reaches a reader unless every figure is in that order's facts; a template covers any failure."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import drafts
import ingest
import reconcile

SEED = ROOT / "data/seed"
REF = json.loads((SEED / "reference.json").read_text(encoding="utf-8"))


class DraftsTest(unittest.TestCase):
    def setUp(self):
        self.db = ingest.connect(":memory:")
        self.addCleanup(self.db.close)
        ingest.load_folder(self.db, SEED)
        reconcile.reconcile(self.db, REF)
        self.cases = drafts.find_cases(self.db, REF)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "drafts.json"

    def good(self, cases, note=""):
        """What a well-behaved LLM returns: the template's facts in slightly different words."""
        out = {o: drafts.template(c) for o, c in cases.items()}
        for draft in out.values():
            draft["diagnosis"] += " The systems are not connected."
        return out

    def test_every_order_with_a_problem_is_covered(self):
        self.assertEqual(set(self.cases), {r[0] for r in self.db.execute("SELECT order_id FROM exceptions")})

    def test_right_people_get_an_email(self):
        who = {o: set(c["facts"]) - {"diagnosis"} for o, c in self.cases.items()}
        self.assertEqual(who["SO-1005"], {"customer"})             # late, already delivered
        self.assertEqual(who["SO-1015"], {"carrier", "customer"})  # overdue and silent
        self.assertEqual(who["SO-1007"], {"carrier"})              # overbilled: not the customer's problem
        self.assertEqual(who["SO-9101"], {"carrier"})              # no such order, so no customer

    def test_customer_never_sees_our_costs(self):
        text = "\n".join(self.cases["SO-1015"]["facts"]["customer"])
        for private in ("$", "contract", "INV-", "Enterprise", "risk"):
            self.assertNotIn(private, text)

    def test_every_template_passes_the_check(self):
        for order_id, case in self.cases.items():
            self.assertEqual(drafts.find_faults(case, drafts.template(case)), [], order_id)

    def test_invented_or_borrowed_figures_are_caught(self):
        case = self.cases["SO-1015"]
        for extra in ("It costs $798.47.", "Ask about SO-1005.", "Promised 12 December 2026.", "It left at 04:01.",
                      "We reply within 24 hours.", "It is three days late.", "Promised 7 December 2026, 04:00 UTC."):
            draft = drafts.template(case)
            draft["carrier"]["body"] += " " + extra
            self.assertTrue(drafts.find_faults(case, draft), extra)

    def test_customer_is_not_promised_money_or_a_day(self):
        case = self.cases["SO-1015"]
        for extra in ("You will get a refund.", "We will compensate you.", "It arrives tomorrow.", "$798.46 is at risk."):
            draft = drafts.template(case)
            draft["customer"]["body"] += " " + extra
            self.assertTrue(drafts.find_faults(case, draft), extra)

    def test_talk_about_the_instructions_is_caught(self):
        case = self.cases["SO-1005"]
        draft = drafts.template(case)
        draft["diagnosis"] += " The facts do not say why."
        self.assertTrue(drafts.find_faults(case, draft))

    def test_wrong_shape_is_caught(self):
        case = self.cases["SO-1015"]
        whole = drafts.template(case)
        for broken in (None, "text", {}, {**whole, "customer": None}, {**whole, "diagnosis": ""},
                       {**whole, "carrier": {"subject": "a\nBcc: b", "body": whole["carrier"]["body"]}},
                       {**whole, "carrier": {"subject": "Late", "body": "Dear [name], where is it?"}}):
            self.assertTrue(drafts.find_faults(case, broken), broken)

    def test_good_drafts_are_kept_and_not_asked_for_again(self):
        saved = drafts.write(self.cases, self.path, self.good)
        self.assertEqual({d["source"] for d in saved.values()}, {"llm"})
        def never(cases, note=""):
            self.fail("asked again")
        self.assertEqual(drafts.write(self.cases, self.path, never), saved)

    def test_new_facts_get_a_new_draft(self):
        drafts.write(self.cases, self.path, self.good)
        self.db.execute("UPDATE tracking_events SET event_time = '2026-12-07T23:00:00Z' "
                        "WHERE order_id = 'SO-1015' AND status = 'InTransit'")
        asked = []
        def ask(cases, note=""):
            asked.extend(cases)
            return self.good(cases)
        drafts.write(drafts.find_cases(self.db, REF), self.path, ask)
        self.assertEqual(asked, ["SO-1015"])

    def test_bad_draft_gets_one_retry_with_the_reason(self):
        notes = []
        def ask(cases, note=""):
            notes.append(note)
            out = self.good(cases)
            if not note and "SO-1015" in out:
                out["SO-1015"]["diagnosis"] += " It cost $1.23."
            return out
        saved = drafts.write(self.cases, self.path, ask)
        self.assertEqual(saved["SO-1015"]["source"], "llm")
        self.assertIn("$1.23", notes[-1])

    def test_still_wrong_or_failing_falls_back_to_the_template(self):
        def wrong(cases, note=""):
            out = self.good(cases)
            for draft in out.values():
                draft["diagnosis"] += " It cost $1.23."
            return out
        def down(cases, note=""):
            raise OSError("no connection")
        for ask in (wrong, down, lambda cases, note="": {}, lambda cases, note="": []):
            self.path.unlink(missing_ok=True)
            with contextlib.redirect_stderr(io.StringIO()):
                saved = drafts.write(self.cases, self.path, ask)
            self.assertEqual({o: d["source"] for o, d in saved.items()}, dict.fromkeys(self.cases, "template"))

    def test_bad_hand_edit_or_broken_file_is_never_shown(self):
        saved = drafts.write(self.cases, self.path, self.good)
        saved["SO-1015"]["customer"]["body"] += " It costs $5."
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        self.assertEqual(drafts.load(self.cases, self.path)["SO-1015"]["source"], "template")
        self.path.write_text("{broken", encoding="utf-8")
        self.assertEqual(set(drafts.load(self.cases, self.path)), set(self.cases))


if __name__ == "__main__":
    unittest.main()
