"""Part B: the right exceptions are raised, and every dollar is counted exactly once."""
import json
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
