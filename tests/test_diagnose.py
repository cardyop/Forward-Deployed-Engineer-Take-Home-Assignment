"""Part C: every ID, amount and time in the report and emails matches the database, even after hand edits."""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import diagnose
import ingest
import reconcile

SEED = ROOT / "data/seed"
REF = json.loads((SEED / "reference.json").read_text(encoding="utf-8"))


class DiagnoseTest(unittest.TestCase):
    def setUp(self):
        self.db = ingest.connect(":memory:")
        self.addCleanup(self.db.close)
        ingest.load_folder(self.db, SEED)
        reconcile.reconcile(self.db, REF)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "reports"

    def problems(self, text):
        return diagnose.find_mismatches(self.db, REF, text)


class Figures(DiagnoseTest):
    def test_all_three_documents_match_the_database(self):
        texts = diagnose.write_all(self.db, REF)
        self.assertEqual(len(texts), 3)
        for name, text in texts.items():
            self.assertEqual(self.problems(text), [], name)

    def test_committed_reports_match_the_seed_data(self):
        for name in diagnose.write_all(self.db, REF):
            self.assertEqual(self.problems((ROOT / "reports" / name).read_text(encoding="utf-8")), [], name)

    def test_right_figures_are_accepted(self):
        self.assertEqual(self.problems("SO-1007: INV-5007 billed $808.33, contracted $598.76, $209.57 too much."), [])
        self.assertEqual(self.problems("SO-1015 was promised on 10 December 2026, 04:00 UTC."), [])
        self.assertEqual(self.problems("In total $10,771.01 is at risk."), [])

    def test_wrong_amount_is_caught(self):
        self.assertIn("$808.34", self.problems("SO-1007 was billed $808.34.")[0])
        self.assertIn("$808", self.problems("SO-1007 was billed $808.")[0])

    def test_another_orders_amount_is_caught(self):
        self.assertTrue(self.problems("SO-1003 was billed $808.33."))

    def test_amount_with_no_order_beside_it_is_caught(self):
        self.assertTrue(self.problems("SO-1007 is wrong.\nWe were billed $808.33."))

    def test_heading_lends_its_order_to_times_but_not_to_amounts(self):
        self.assertEqual(self.problems("## SO-1015\n- Promised: 10 December 2026, 04:00 UTC"), [])
        self.assertTrue(self.problems("## SO-1015\n- Promised: 6 December 2026, 07:00 UTC"))
        self.assertTrue(self.problems("## SO-1015\n- Billed $808.33"))

    def test_unknown_ids_are_caught(self):
        self.assertIn("SO-7777", self.problems("See SO-7777.")[0])
        self.assertIn("INV-9999", self.problems("See INV-9999 for SO-1007.")[0])

    def test_invoice_paired_with_the_wrong_order_is_caught(self):
        self.assertTrue(self.problems("INV-5007 is the bill for SO-1003."))

    def test_wrong_time_and_wrong_euro_amount_are_caught(self):
        self.assertTrue(self.problems("SO-1015 was promised on 10 December 2026, 05:00 UTC."))
        self.assertTrue(self.problems("SO-1009 was billed EUR 458.54."))

    def test_hand_edited_file_is_kept_and_its_mistake_reported(self):
        self.assertEqual(diagnose.save_and_check(self.db, REF, self.out), {n: [] for n in diagnose.write_all(self.db, REF)})
        email = self.out / "email_carrier_dispute.md"
        edited = email.read_text(encoding="utf-8").replace("$504.38", "$540.38")
        email.write_text(edited, encoding="utf-8")
        self.assertIn("$540.38", diagnose.save_and_check(self.db, REF, self.out)[email.name][0])
        self.assertEqual(email.read_text(encoding="utf-8"), edited)

    def test_figures_come_from_the_database(self):
        self.db.execute("UPDATE invoices SET amount_cents = 50000 WHERE invoice_id = 'INV-5009'")
        reconcile.reconcile(self.db, REF)
        self.assertIn("EUR 500.00 ($550.00)", diagnose.write_all(self.db, REF)["email_carrier_dispute.md"])

    def test_a_claim_that_stops_being_true_is_refused(self):
        self.db.execute("INSERT INTO tracking_events VALUES ('E-NEW', 'SO-1009', 'FASTFR', 'PickedUp', '2026-12-05T00:00:00Z')")
        with self.assertRaisesRegex(SystemExit, "SO-1009"):
            diagnose.write_all(self.db, REF)


class FigureEdges(DiagnoseTest):
    def test_wrong_amount_is_caught_however_the_currency_is_written(self):
        for amount in ("€999.99", "₹999.99", "USD 999.99", "$ 999.99", "EUR999.99", "€ 999.99"):
            self.assertTrue(self.problems(f"SO-1009 was billed {amount}."), amount)

    def test_right_amount_is_accepted_however_the_currency_is_written(self):
        for amount in ("$504.38", "USD 504.38", "€458.53", "EUR 458.53"):
            self.assertEqual(self.problems(f"SO-1009 was billed {amount}."), [], amount)

    def test_right_number_in_the_wrong_currency_is_caught(self):
        self.assertTrue(self.problems("SO-1009 was billed $458.53."))
        self.assertTrue(self.problems("SO-1009 was billed €504.38."))

    def test_message_gives_the_line_number(self):
        self.assertTrue(self.problems("Hello,\n\nSO-1009 was billed $1.00.")[0].startswith("line 3:"))

    def test_every_mistake_on_a_line_is_reported(self):
        self.assertEqual(len(self.problems("SO-1009 was billed $1.00, then $2.00, see SO-7777.")), 3)

    def test_two_orders_on_one_line_may_use_both_their_amounts(self):
        self.assertEqual(self.problems("SO-1007 was billed $808.33 and SO-1009 $504.38."), [])

    def test_next_heading_ends_the_previous_orders_section(self):
        self.assertTrue(self.problems("## SO-1015\n## Next steps\n- 10 December 2026, 04:00 UTC"))

    def test_data_date_is_accepted_anywhere(self):
        self.assertEqual(self.problems("Based on data up to 28 December 2026, 12:00 UTC."), [])

    def test_order_known_only_from_an_invoice_is_accepted(self):
        self.assertEqual(self.problems("INV-5059 for SO-9101 is $245.50."), [])

    def test_empty_text_has_no_mistakes(self):
        self.assertEqual(self.problems(""), [])


class Warnings(unittest.TestCase):
    def test_check_counts_caught_missed_and_false_alarms(self):
        db = ingest.connect(":memory:")
        self.addCleanup(db.close)
        # order: (out for delivery, delivered), all promised on 10 December at midnight
        for order_id, out, delivered in (
                ("SO-1", "2026-12-09T10:00:00Z", "2026-12-09T20:00:00Z"),   # in good time
                ("SO-2", "2026-12-09T12:00:00Z", "2026-12-09T20:00:00Z"),   # exactly 12 hours before: no alarm
                ("SO-3", "2026-12-09T18:00:00Z", "2026-12-09T23:00:00Z"),   # false alarm
                ("SO-4", "2026-12-10T09:00:00Z", "2026-12-10T12:00:00Z"),   # late and caught
                ("SO-5", "2026-12-09T08:00:00Z", "2026-12-10T12:00:00Z")):  # late, but not caught
            db.execute("INSERT INTO orders VALUES (?, 'Standard', 'X', 'ACTIVE', '2026-12-01T00:00:00Z', "
                       "'2026-12-10T00:00:00Z', 100, 100)", (order_id,))
            db.execute("INSERT INTO tracking_events VALUES (?, ?, 'X', 'OutForDelivery', ?)", (order_id + "a", order_id, out))
            db.execute("INSERT INTO tracking_events VALUES (?, ?, 'X', 'Delivered', ?)", (order_id + "b", order_id, delivered))
        reconcile.reconcile(db, REF)
        self.assertEqual(diagnose.early_warning(db, REF["as_of"]), {"due": 5, "missed": 2, "caught": 1, "false": 1})


class Documents(DiagnoseTest):
    def test_no_blank_or_unfilled_values_reach_a_reader(self):
        for name, text in diagnose.write_all(self.db, REF).items():
            self.assertNotRegex(text, r"\bNone\b|\bnan\b|[{}]", name)

    def test_deleted_file_is_written_again_and_the_edited_one_kept(self):
        diagnose.save_and_check(self.db, REF, self.out)
        report, email = self.out / "diagnosis.md", self.out / "email_customer_update.md"
        original = report.read_text(encoding="utf-8")
        report.unlink()
        email.write_text("My own words.", encoding="utf-8")
        diagnose.save_and_check(self.db, REF, self.out)
        self.assertEqual(report.read_text(encoding="utf-8"), original)
        self.assertEqual(email.read_text(encoding="utf-8"), "My own words.")

    def test_nothing_is_written_when_a_statement_is_refused(self):
        self.db.execute("UPDATE orders SET order_status = 'ACTIVE' WHERE order_id = 'SO-1009'")
        with self.assertRaises(SystemExit):
            diagnose.save_and_check(self.db, REF, self.out)
        self.assertEqual(list(self.out.glob("*")), [])

    def test_customer_is_not_told_it_is_missing_once_it_arrives(self):
        self.db.execute("INSERT INTO tracking_events VALUES ('E-NEW', 'SO-1015', 'SKYHAU', 'Delivered', '2026-12-28T00:00:00Z')")
        reconcile.reconcile(self.db, REF)
        with self.assertRaisesRegex(SystemExit, "SO-1015"):
            diagnose.write_update(self.db, REF)

    def test_second_bill_for_a_disputed_order_is_refused(self):
        self.db.execute("INSERT INTO invoices VALUES ('INV-NEW', 'SO-1033', 'FASTFR', 'CARRIER_CHARGE', 100, 'USD', "
                        "'2026-12-20T00:00:00Z')")
        with self.assertRaisesRegex(SystemExit, "SO-1033 has exactly one carrier bill"):
            diagnose.write_dispute(self.db, REF)


class CommandLine(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        shutil.copytree(SEED, self.home / "data/seed")
        reports = self.home / "reports"
        for patch in (mock.patch.object(diagnose, "HERE", self.home),
                      mock.patch.object(diagnose.save_and_check, "__defaults__", (reports,))):
            patch.start()
            self.addCleanup(patch.stop)

    def quietly(self, step, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return step(*args), out.getvalue()

    def test_says_what_to_run_first(self):
        with self.assertRaisesRegex(SystemExit, "reconcile.py first"):
            diagnose.main()

    def test_whole_pipeline_from_files_to_emails_then_a_bad_edit(self):
        seed, database = self.home / "data/seed", self.home / "swiftship.db"
        self.quietly(ingest.main, seed, database)
        self.quietly(reconcile.main, seed, database)
        self.assertEqual(self.quietly(diagnose.main)[0], 0)
        email = self.home / "reports/email_carrier_dispute.md"
        email.write_text(email.read_text(encoding="utf-8").replace("$504.38", "$1.00"), encoding="utf-8")
        code, out = self.quietly(diagnose.main)
        self.assertEqual(code, 1)
        self.assertIn("email_carrier_dispute.md: MISMATCH", out)


class Wording(DiagnoseTest):
    """Durations and deadlines are not covered by the figure check. Expected values were worked out by hand."""
    def setUp(self):
        super().setUp()
        self.texts = diagnose.write_all(self.db, REF)

    def test_diagnosis_durations(self):
        for phrase in ("Still not delivered, 18 days later", "Delivered 7 hours late", "only 2 hours before the promised time",
                       "after 52 hours with no update", "12 hours before each promised time",
                       "still invoiced SO-1015 on 11 December 2026"):
            self.assertIn(phrase, self.texts["diagnosis.md"])

    def test_diagnosis_lists_exactly_three_fixes(self):
        self.assertEqual(self.texts["diagnosis.md"].split("| Fix |")[1].count("\n| "), 3)

    def test_customer_email_dates(self):
        for phrase in ("collected SO-1015 on 7 December 2026, 10:00 UTC", '"in transit" on 7 December 2026, 22:00 UTC',
                       "By 29 December 2026:", "By 31 December 2026:"):
            self.assertIn(phrase, self.texts["email_customer_update.md"])

    def test_dispute_deadline_is_a_week_after_the_data_date(self):
        self.assertIn("by 4 January 2027:", self.texts["email_carrier_dispute.md"])

    def test_mistake_names_the_order_it_was_checked_against(self):
        self.assertEqual(self.problems("SO-1009 was billed EUR 1.00."), ["line 1: EUR 1.00 does not match SO-1009"])
        self.assertEqual(self.problems("Total $1.00 on 1 May 2026, 10:00 UTC."), [
            "line 1: $1.00 does not match any total", "line 1: 1 May 2026, 10:00 UTC does not match the data date"])


if __name__ == "__main__":
    unittest.main()
