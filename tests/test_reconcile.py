"""Part B: the right exceptions are raised, and every dollar is counted exactly once."""
import contextlib
import io
import json
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import ingest
import reconcile

SEED = ROOT / "data/seed"
REF = {"as_of": "2026-12-28T12:00:00Z", "usd_per_unit": {"USD": "1", "EUR": "1.10", "INR": "0.0115"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.db = ingest.connect(":memory:")
        self.addCleanup(self.db.close)
        self.n = 0

    def order(self, order_id="SO-1", tier="Standard", carrier="FASTFR", status="ACTIVE",
              promised="2026-12-10T00:00:00Z", value=100000, rate=10000):
        self.db.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?)",
                        (order_id, tier, carrier, status, "2026-12-01T00:00:00Z", promised, value, rate))

    def event(self, status, time, order_id="SO-1", carrier="FASTFR"):
        self.n += 1
        self.db.execute("INSERT INTO tracking_events VALUES (?,?,?,?,?)", (f"E{self.n}", order_id, carrier, status, time))

    def invoice(self, cents, order_id="SO-1", kind="CARRIER_CHARGE", currency="USD", date="2026-12-05T00:00:00Z"):
        self.n += 1
        self.db.execute("INSERT INTO invoices VALUES (?,?,?,?,?,?,?)",
                        (f"I{self.n}", order_id, "FASTFR", kind, cents, currency, date))

    def found(self):
        reconcile.reconcile(self.db, REF)
        return [tuple(r) for r in self.db.execute("SELECT type, reason, amount_cents FROM exceptions ORDER BY 1, 2, 3")]


class SlaBreach(Base):
    def test_late_enterprise_costs_ten_percent_and_standard_five(self):
        self.order("SO-1", "Enterprise")
        self.order("SO-2", "Standard")
        for o in ("SO-1", "SO-2"):
            self.event("Delivered", "2026-12-10T00:00:01Z", o)
        self.assertEqual(self.found(), [("SLA_BREACH", "LATE_DELIVERY", 5000), ("SLA_BREACH", "LATE_DELIVERY", 10000)])

    def test_delivered_exactly_on_time_is_fine(self):
        self.order()
        self.event("Delivered", "2026-12-10T00:00:00Z")
        self.assertEqual(self.found(), [])

    def test_customers_actual_claim_replaces_the_estimate(self):
        self.order()
        self.event("Delivered", "2026-12-11T00:00:00Z")
        self.invoice(7700, kind="CUSTOMER_REFUND_CLAIM")
        self.assertEqual(self.found(), [("SLA_BREACH", "LATE_DELIVERY", 7700)])

    def test_claim_on_an_order_that_was_not_late_is_a_conflict(self):
        self.order()
        self.event("Delivered", "2026-12-09T00:00:00Z")
        self.invoice(7700, kind="CUSTOMER_REFUND_CLAIM")
        self.assertEqual(self.found(), [("ORPHAN_OR_CONFLICT", "CLAIM_WITHOUT_BREACH", 7700)])

    def test_past_due_and_still_moving(self):
        self.order()
        self.event("InTransit", "2026-12-28T00:00:00Z")
        self.assertEqual(self.found(), [("SLA_BREACH", "OVERDUE", 5000)])

    def test_cancelled_order_is_never_an_sla_breach(self):
        self.order(status="CANCELLED")
        self.assertEqual(self.found(), [])


class Billing(Base):
    def setUp(self):
        super().setUp()
        self.order()
        self.event("Delivered", "2026-12-09T00:00:00Z")

    def test_tolerance_is_two_percent(self):
        self.invoice(10200)
        self.assertEqual(self.found(), [])

    def test_above_tolerance_charges_the_whole_excess(self):
        self.invoice(10201)
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "ABOVE_CONTRACT", 201)])

    def test_foreign_currency_is_converted_first(self):
        self.invoice(10000, currency="EUR")
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "ABOVE_CONTRACT", 1000)])

    def test_second_invoice_for_the_shipment_is_all_overcharge(self):
        self.invoice(12000, date="2026-12-07T00:00:00Z")
        self.invoice(10000, date="2026-12-05T00:00:00Z")
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "DUPLICATE_INVOICE", 12000)])

    def test_bill_for_cancelled_shipment_is_all_overcharge(self):
        self.order("SO-2", status="CANCELLED")
        self.invoice(10000, "SO-2")
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "CANCELLED_SHIPMENT", 10000)])


class StalledAndConflicts(Base):
    def test_stalled_only_after_more_than_48_hours(self):
        self.order("SO-1", promised="2026-12-30T00:00:00Z")
        self.order("SO-2", promised="2026-12-30T00:00:00Z")
        self.event("InTransit", "2026-12-26T12:00:00Z", "SO-1")
        self.event("InTransit", "2026-12-26T11:59:59Z", "SO-2")
        self.assertEqual(self.found(), [("STALLED_SHIPMENT", "NO_UPDATE_48H", 5000)])

    def test_stalled_and_overdue_is_flagged_twice_but_paid_for_once(self):
        self.order()
        self.event("InTransit", "2026-12-09T00:00:00Z")
        self.assertEqual(self.found(), [("SLA_BREACH", "OVERDUE", 5000), ("STALLED_SHIPMENT", "NO_UPDATE_48H", 0)])

    def test_orphan_invoice_and_tracking(self):
        self.invoice(4200, "SO-404")
        self.event("InTransit", "2026-12-09T00:00:00Z", "SO-405")
        self.event("Delayed", "2026-12-10T00:00:00Z", "SO-405")
        self.assertEqual(self.found(), [("ORPHAN_OR_CONFLICT", "NO_ORDER", 0), ("ORPHAN_OR_CONFLICT", "NO_ORDER", 4200)])

    def test_moving_after_delivery_puts_the_carrier_charge_in_doubt(self):
        self.order()
        self.event("InTransit", "2026-12-09T09:00:00Z")
        self.event("Delivered", "2026-12-09T00:00:00Z")
        self.invoice(12000)
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "ABOVE_CONTRACT", 2000),
                                        ("ORPHAN_OR_CONFLICT", "MOVED_AFTER_DELIVERY", 10000)])

    def test_cancelled_but_delivered_does_not_count_the_bill_again(self):
        self.order(status="CANCELLED")
        self.event("Delivered", "2026-12-09T00:00:00Z")
        self.invoice(10000)
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "CANCELLED_SHIPMENT", 10000),
                                        ("ORPHAN_OR_CONFLICT", "CANCELLED_BUT_DELIVERED", 0)])


class SeedData(Base):
    def setUp(self):
        super().setUp()
        ingest.load_folder(self.db, SEED)
        self.ref = json.loads((SEED / "reference.json").read_text(encoding="utf-8"))
        self.key = json.loads((SEED / "answer_key.json").read_text(encoding="utf-8"))
        reconcile.reconcile(self.db, self.ref)

    def flagged(self, *reasons):
        marks = ",".join("?" * len(reasons))
        return [r[0] for r in self.db.execute(
            f"SELECT DISTINCT order_id FROM exceptions WHERE reason IN ({marks}) ORDER BY 1", reasons)]

    def test_finds_every_planted_problem_and_nothing_else(self):
        k = self.key
        for reasons, expected in [
            (["LATE_DELIVERY"], k["late_delivered"]), (["OVERDUE"], k["overdue_undelivered"]),
            (["NO_UPDATE_48H"], k["stalled"]), (["ABOVE_CONTRACT"], k["overcharged"]),
            (["CANCELLED_SHIPMENT"], k["billed_cancelled"]), (["DUPLICATE_INVOICE"], k["duplicate_invoice"]),
            (["MOVED_AFTER_DELIVERY", "CANCELLED_BUT_DELIVERED"], k["contradictory_status"]),
            (["NO_ORDER"], k["orphan_event_orders"] + k["orphan_invoice_orders"]), (["CLAIM_WITHOUT_BREACH"], []),
        ]:
            self.assertEqual(self.flagged(*reasons), sorted(expected), reasons)

    def test_every_breakdown_adds_up_to_the_same_total(self):
        s = reconcile.summary(self.db)
        for part in ("by_type", "by_carrier", "by_fix"):
            self.assertEqual(sum(cents for _, _, cents in s[part]), s["total_cents"], part)
        self.assertEqual(s["by_fix"], sorted(s["by_fix"], key=lambda r: -r[2]))

    def test_every_exception_has_a_carrier_even_when_the_erp_left_it_blank(self):
        self.assertEqual(self.db.execute("SELECT count(*) FROM exceptions WHERE carrier_code IS NULL").fetchone()[0], 0)

    def test_running_again_gives_the_same_result(self):
        before = self.db.execute("SELECT * FROM exceptions ORDER BY 1").fetchall()
        reconcile.reconcile(self.db, self.ref)
        self.assertEqual(self.db.execute("SELECT * FROM exceptions ORDER BY 1").fetchall(), before)


class SlaEdges(Base):
    def test_due_exactly_now_is_not_overdue_but_a_second_ago_is(self):
        self.order("SO-1", promised="2026-12-28T12:00:00Z")
        self.order("SO-2", promised="2026-12-28T11:59:59Z")
        self.found()
        self.assertEqual(self.db.execute("SELECT order_id, reason FROM exceptions").fetchall(), [("SO-2", "OVERDUE")])

    def test_first_delivery_scan_decides_when_there_are_two(self):
        self.order()
        self.event("Delivered", "2026-12-12T00:00:00Z")
        self.event("Delivered", "2026-12-09T00:00:00Z")
        self.assertEqual(self.found(), [])

    def test_two_claims_on_one_late_order_are_added_together(self):
        self.order()
        self.event("Delivered", "2026-12-11T00:00:00Z")
        self.invoice(1000, kind="CUSTOMER_REFUND_CLAIM")
        self.invoice(2500, kind="CUSTOMER_REFUND_CLAIM")
        self.assertEqual(self.found(), [("SLA_BREACH", "LATE_DELIVERY", 3500)])

    def test_claim_in_rupees_is_converted(self):
        self.order()
        self.event("Delivered", "2026-12-11T00:00:00Z")
        self.invoice(1000000, kind="CUSTOMER_REFUND_CLAIM", currency="INR")
        self.assertEqual(self.found(), [("SLA_BREACH", "LATE_DELIVERY", 11500)])

    def test_claim_replaces_the_estimate_on_an_undelivered_order_too(self):
        self.order()
        self.event("InTransit", "2026-12-28T00:00:00Z")
        self.invoice(7700, kind="CUSTOMER_REFUND_CLAIM")
        self.assertEqual(self.found(), [("SLA_BREACH", "OVERDUE", 7700)])

    def test_claim_on_a_cancelled_order_is_a_conflict(self):
        self.order(status="CANCELLED")
        self.invoice(7700, kind="CUSTOMER_REFUND_CLAIM")
        self.assertEqual(self.found(), [("ORPHAN_OR_CONFLICT", "CLAIM_WITHOUT_BREACH", 7700)])

    def test_half_a_cent_always_rounds_up(self):
        for i, value in enumerate((10, 30, 50, 49)):  # 5% is 0.5, 1.5, 2.5 and 2.45 cents
            self.order(f"SO-{i}", value=value)
        self.found()
        self.assertEqual(self.db.execute("SELECT amount_cents FROM exceptions ORDER BY order_id").fetchall(),
                         [(1,), (2,), (3,), (2,)])


class BillingEdges(Base):
    def setUp(self):
        super().setUp()
        self.order()
        self.event("Delivered", "2026-12-09T00:00:00Z")

    def test_undercharge_is_not_a_problem(self):
        self.invoice(9000)
        self.assertEqual(self.found(), [])

    def test_order_with_no_bill_is_not_a_problem(self):
        self.assertEqual(self.found(), [])

    def test_any_charge_on_a_free_contract_is_all_overcharge(self):
        self.order("SO-2", rate=0, promised="2026-12-30T00:00:00Z")
        self.invoice(1, "SO-2")
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "ABOVE_CONTRACT", 1)])

    def test_third_bill_is_a_duplicate_as_well(self):
        for _ in range(3):
            self.invoice(10000)
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "DUPLICATE_INVOICE", 10000)] * 2)

    def test_original_bill_can_be_overcharged_and_also_duplicated(self):
        self.invoice(12000, date="2026-12-05T00:00:00Z")
        self.invoice(12000, date="2026-12-06T00:00:00Z")
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "ABOVE_CONTRACT", 2000),
                                        ("BILLING_OVERCHARGE", "DUPLICATE_INVOICE", 12000)])

    def test_customer_claim_does_not_count_as_a_second_bill(self):
        self.invoice(500, kind="CUSTOMER_REFUND_CLAIM", date="2026-12-01T00:00:00Z")
        self.invoice(10000)
        self.assertEqual(self.found(), [("ORPHAN_OR_CONFLICT", "CLAIM_WITHOUT_BREACH", 500)])

    def test_two_bills_for_a_cancelled_order_are_each_counted_once(self):
        self.order("SO-2", status="CANCELLED")
        self.invoice(10000, "SO-2")
        self.invoice(9000, "SO-2")
        self.assertEqual(self.found(), [("BILLING_OVERCHARGE", "CANCELLED_SHIPMENT", 9000),
                                        ("BILLING_OVERCHARGE", "CANCELLED_SHIPMENT", 10000)])

    def test_bills_dated_the_same_moment_always_pick_the_same_original(self):
        self.db.execute("INSERT INTO invoices VALUES ('B', 'SO-1', NULL, 'CARRIER_CHARGE', 10000, 'USD', '2026-12-05T00:00:00Z')")
        self.db.execute("INSERT INTO invoices VALUES ('A', 'SO-1', NULL, 'CARRIER_CHARGE', 10000, 'USD', '2026-12-05T00:00:00Z')")
        self.found()
        self.assertEqual(self.db.execute("SELECT invoice_id FROM exceptions").fetchall(), [("B",)])


class ConflictEdges(Base):
    def details(self):
        self.found()
        return [d for d, in self.db.execute("SELECT detail FROM exceptions ORDER BY amount_cents")]

    def test_order_with_no_tracking_yet_is_not_stalled(self):
        self.order(promised="2026-12-30T00:00:00Z")
        self.assertEqual(self.found(), [])

    def test_delivered_and_cancelled_orders_are_never_stalled(self):
        self.order("SO-1")
        self.event("Delivered", "2026-12-02T00:00:00Z", "SO-1")
        self.order("SO-2", status="CANCELLED")
        self.event("InTransit", "2026-12-02T00:00:00Z", "SO-2")
        self.assertEqual(self.found(), [])

    def test_repeated_delivery_scan_is_not_movement(self):
        self.order()
        self.event("Delivered", "2026-12-08T00:00:00Z")
        self.event("Delivered", "2026-12-09T00:00:00Z")
        self.invoice(10000)
        self.assertEqual(self.found(), [])

    def test_movement_after_delivery_without_a_bill_costs_nothing(self):
        self.order()
        self.event("Delivered", "2026-12-08T00:00:00Z")
        self.event("InTransit", "2026-12-09T00:00:00Z")
        self.assertEqual(self.found(), [("ORPHAN_OR_CONFLICT", "MOVED_AFTER_DELIVERY", 0)])

    def test_refund_claim_with_no_order(self):
        self.invoice(4200, "SO-404", kind="CUSTOMER_REFUND_CLAIM")
        self.assertIn("$42.00 refund claim", self.details()[0])

    def test_unknown_order_with_tracking_only_says_no_bill_was_seen(self):
        self.event("InTransit", "2026-12-09T00:00:00Z", "SO-404")
        self.assertIn("No bill seen", self.details()[0])

    def test_unknown_order_with_tracking_and_a_bill_does_not_say_there_is_none(self):
        self.event("InTransit", "2026-12-09T00:00:00Z", "SO-404")
        self.invoice(4200, "SO-404")
        tracking, bill = self.details()
        self.assertNotIn("No bill seen", tracking)
        self.assertIn("$42.00 carrier charge", bill)

    def test_blank_carrier_is_taken_from_tracking_then_invoice_else_unknown(self):
        for n in (1, 2, 3):
            self.order(f"SO-{n}", carrier=None)
        self.event("InTransit", "2026-12-28T00:00:00Z", "SO-1", "ROADRN")
        self.invoice(10000, "SO-1")
        self.invoice(10000, "SO-2")
        self.found()
        self.assertEqual(self.db.execute("SELECT order_id, carrier_code FROM exceptions ORDER BY 1").fetchall(),
                         [("SO-1", "ROADRN"), ("SO-2", "FASTFR"), ("SO-3", None)])
        self.assertIn(("UNKNOWN", 1, 5000), reconcile.summary(self.db)["by_carrier"])


class Rebuild(Base):
    def test_empty_database_has_nothing_at_risk(self):
        self.assertEqual(self.found(), [])
        self.assertEqual(reconcile.summary(self.db), {"total_cents": 0, "by_type": [], "by_carrier": [], "by_fix": []})

    def test_solved_problem_disappears_on_the_next_run(self):
        self.order()
        self.assertEqual(len(self.found()), 1)
        self.event("Delivered", "2026-12-09T00:00:00Z")
        self.assertEqual(self.found(), [])

    def test_failure_while_saving_keeps_the_previous_results(self):
        self.order()
        before = self.found()
        row = ("same", "SLA_BREACH", "OVERDUE", "SO-1", None, None, None, 1, "")
        with mock.patch.object(reconcile, "find_exceptions", return_value=[row, row]), \
                self.assertRaises(sqlite3.IntegrityError):
            reconcile.reconcile(self.db, REF)
        self.assertEqual(self.db.execute("SELECT type, reason, amount_cents FROM exceptions").fetchall(), before)

    def test_dollars_are_written_with_commas_and_two_decimals(self):
        self.assertEqual([reconcile.usd(c) for c in (0, 5, 100, 123456789)], ["$0.00", "$0.05", "$1.00", "$1,234,567.89"])

    def test_random_orders_never_count_more_than_was_billed_claimed_or_at_stake(self):
        rng = random.Random(11)
        stake = {}  # most that can be lost per order: all bills, plus the claims or the penalty
        for n in range(400):
            order_id, tier = f"SO-{n}", rng.choice(["Enterprise", "Standard"])
            value = rng.randrange(100000)
            self.order(order_id, tier, rng.choice([None, "FASTFR"]), rng.choice(["ACTIVE", "ACTIVE", "CANCELLED"]),
                       f"2026-12-{rng.randrange(5, 31):02}T00:00:00Z", value, rng.randrange(1, 20000))
            for _ in range(rng.randrange(5)):
                self.event(rng.choice(["PickedUp", "InTransit", "Delayed", "OutForDelivery", "Delivered"]),
                           f"2026-12-{rng.randrange(1, 29):02}T00:00:00Z", order_id)
            bills = [rng.randrange(20000) for _ in range(rng.randrange(4))]
            claims = [rng.randrange(20000) for _ in range(rng.randrange(3))]
            for cents in bills:
                self.invoice(cents, order_id)
            for cents in claims:
                self.invoice(cents, order_id, "CUSTOMER_REFUND_CLAIM")
            stake[order_id] = sum(bills) + sum(claims) + value * (10 if tier == "Enterprise" else 5) / 100 + 1
        self.found()
        for order_id, cents in self.db.execute("SELECT order_id, sum(amount_cents) FROM exceptions GROUP BY 1"):
            self.assertLessEqual(cents, stake[order_id], order_id)
        for order_id, cents, billed in self.db.execute(
                "SELECT order_id, sum(amount_cents), (SELECT sum(amount_cents) FROM invoices i WHERE i.order_id = e.order_id "
                "AND type = 'CARRIER_CHARGE') FROM exceptions e WHERE type = 'BILLING_OVERCHARGE' "
                "OR reason = 'MOVED_AFTER_DELIVERY' GROUP BY 1"):
            self.assertLessEqual(cents, billed or 0, order_id)
        s = reconcile.summary(self.db)
        for part in ("by_type", "by_carrier", "by_fix"):
            self.assertEqual(sum(r[2] for r in s[part]), s["total_cents"], part)


class CommandLine(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.db"

    def test_without_orders_it_stops_and_says_what_to_run(self):
        with self.assertRaisesRegex(SystemExit, "Run ingest.py first"):
            reconcile.main(SEED, self.path)

    def test_prints_the_documented_total_and_saves_35_exceptions(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ingest.main(SEED, self.path)
            reconcile.main(SEED, self.path)
        self.assertIn("Total at risk: $10,771.01", out.getvalue())
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM exceptions").fetchone(), (35,))


class Explanations(Base):
    """The sentence beside each figure is what a person acts on, so it has to be right too."""
    def detail(self, reason):
        self.found()
        return self.db.execute("SELECT detail FROM exceptions WHERE reason = ?", (reason,)).fetchone()[0]

    def test_late_delivery_explains_the_penalty(self):
        self.order()
        self.event("Delivered", "2026-12-11T00:00:00Z")
        self.assertEqual(self.detail("LATE_DELIVERY"), "Promised 2026-12-10T00:00:00Z, delivered 2026-12-11T00:00:00Z. "
                                                       "$50.00 = 5% of $1,000.00 order value.")

    def test_overdue_order_with_a_claim_says_the_figure_is_the_claim(self):
        self.order()
        self.invoice(7700, kind="CUSTOMER_REFUND_CLAIM")
        self.assertEqual(self.detail("OVERDUE"), "Promised 2026-12-10T00:00:00Z, still not delivered at "
                                                 "2026-12-28T12:00:00Z. $77.00 = customer's refund claim.")

    def test_stalled_order_names_its_last_update_and_what_is_at_stake(self):
        self.order(promised="2026-12-30T00:00:00Z")
        self.event("PickedUp", "2026-12-02T00:00:00Z")
        self.event("InTransit", "2026-12-03T00:00:00Z")
        self.assertEqual(self.detail("NO_UPDATE_48H"), "Last update: InTransit at 2026-12-03T00:00:00Z. "
                                                       "$50.00 penalty if it misses 2026-12-30T00:00:00Z.")

    def test_stalled_and_overdue_order_says_the_penalty_is_already_counted(self):
        self.order()
        self.event("InTransit", "2026-12-03T00:00:00Z")
        self.assertIn("Penalty already counted", self.detail("NO_UPDATE_48H"))

    def test_duplicate_bill_names_the_original(self):
        self.order(promised="2026-12-30T00:00:00Z")
        self.invoice(10000, date="2026-12-05T00:00:00Z")
        self.invoice(10000, date="2026-12-06T00:00:00Z")
        self.assertEqual(self.detail("DUPLICATE_INVOICE"), "Billed $100.00 again; I1 already covers this shipment.")

    def test_movement_after_delivery_names_both_moments(self):
        self.order()
        self.event("Delivered", "2026-12-08T00:00:00Z")
        self.event("InTransit", "2026-12-09T00:00:00Z")
        self.assertEqual(self.detail("MOVED_AFTER_DELIVERY"), "Delivered at 2026-12-08T00:00:00Z, then InTransit at "
                                                              "2026-12-09T00:00:00Z. $0.00 carrier charge is in doubt.")

    def test_unknown_order_names_its_last_update(self):
        self.event("PickedUp", "2026-12-08T00:00:00Z", "SO-404")
        self.event("InTransit", "2026-12-09T00:00:00Z", "SO-404")
        self.assertIn("2 tracking update(s), last InTransit at 2026-12-09T00:00:00Z", self.detail("NO_ORDER"))

    def test_fixes_are_counted_and_ranked_by_money(self):
        self.order("SO-1")
        self.order("SO-2")
        self.order("SO-3", status="CANCELLED")
        self.invoice(99900, "SO-3")
        self.found()
        self.assertEqual(reconcile.summary(self.db)["by_fix"], [("Block bills for cancelled shipments", 1, 99900),
                                                                ("Chase overdue and silent shipments every day", 2, 10000)])


if __name__ == "__main__":
    unittest.main()
