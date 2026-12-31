"""Emails for every problem: the right people get one, and every figure in it is that order's own."""
import json
import re
import sys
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

    def test_every_order_with_a_problem_is_covered(self):
        self.assertEqual(set(self.cases), {r[0] for r in self.db.execute("SELECT order_id FROM exceptions")})

    def test_right_people_get_an_email(self):
        who = {o: set(c["facts"]) for o, c in self.cases.items()}
        self.assertEqual(who["SO-1005"], {"customer"})             # late, already delivered
        self.assertEqual(who["SO-1015"], {"carrier", "customer"})  # overdue and silent
        self.assertEqual(who["SO-1007"], {"carrier"})              # overbilled: not the customer's problem
        self.assertEqual(who["SO-9101"], {"carrier"})              # no such order, so no customer

    def test_customer_never_sees_our_costs(self):
        text = "\n".join(self.cases["SO-1015"]["facts"]["customer"])
        for private in ("$", "contract", "INV-", "Enterprise", "risk"):
            self.assertNotIn(private, text)

    def test_every_figure_in_an_email_comes_from_that_orders_records(self):
        figure = re.compile(r"\b(?:SO|INV)-\d+|\d[\d,.:]*\d|\d")
        for order_id, case in self.cases.items():
            for who, facts in case["facts"].items():
                email = drafts.template(case)[who]
                fixed = figure.findall(" ".join(filter(None, (t for r in case["reasons"] for table in (drafts.CARRIER, drafts.CUSTOMER) for t in table.get(r) or ()))))
                self.assertLessEqual(set(figure.findall(email["subject"] + email["body"])), {*figure.findall(" ".join(facts)), *fixed}, order_id)
                self.assertIn(order_id, email["body"])

    def test_no_llm_is_involved(self):
        source = (ROOT / "drafts.py").read_text(encoding="utf-8").lower()
        for word in ("claude", "llm", "subprocess"):
            self.assertNotIn(word, source)

    def test_changed_facts_give_a_new_version(self):
        before = drafts.write_all(self.cases)
        self.db.execute("UPDATE tracking_events SET event_time = '2026-12-07T23:00:00Z' "
                        "WHERE order_id = 'SO-1015' AND status = 'InTransit'")
        after = drafts.write_all(drafts.find_cases(self.db, REF))
        self.assertEqual([o for o in before if before[o]["facts_id"] != after[o]["facts_id"]], ["SO-1015"])


if __name__ == "__main__":
    unittest.main()
