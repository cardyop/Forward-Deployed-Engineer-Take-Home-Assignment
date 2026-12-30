"""Checks the raw seed files really contain the volume and faults the brief asks for."""
import csv
import json
import sys
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from generate_seed import generate

FILES = ["erp_orders.csv", "carrier_events.json", "invoices.csv", "reference.json", "answer_key.json"]


def read_csv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def when(value):
    """Event times are ISO text or epoch seconds."""
    if isinstance(value, int):
        return value
    return datetime.fromisoformat(value).timestamp()


class SeedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.dir = Path(cls.tmp.name)
        generate(cls.dir)
        cls.orders = read_csv(cls.dir / "erp_orders.csv")
        cls.invoices = read_csv(cls.dir / "invoices.csv")
        cls.events = json.loads((cls.dir / "carrier_events.json").read_text(encoding="utf-8"))
        cls.ref = json.loads((cls.dir / "reference.json").read_text(encoding="utf-8"))
        cls.key = json.loads((cls.dir / "answer_key.json").read_text(encoding="utf-8"))
        cls.good_events = [e for e in cls.events if isinstance(e, dict)
                           and e.get("event_id") not in cls.key["unreadable_events"]]
        cls.order_ids = {o["order_id"].strip().upper() for o in cls.orders} - {""}

    def test_volume_counts_unique_records(self):
        self.assertGreaterEqual(len(self.order_ids), 50)
        self.assertGreaterEqual(len({e["event_id"] for e in self.good_events}), 150)
        charges = {i["invoice_id"] for i in self.invoices if i["type"] == "CARRIER_CHARGE"}
        self.assertGreaterEqual(len(charges), 50)

    def test_duplicate_webhooks_share_event_id(self):
        counts = Counter(e["event_id"] for e in self.good_events)
        self.assertEqual(sorted(k for k, n in counts.items() if n > 1), self.key["duplicate_events"])

    def test_events_arrive_out_of_order(self):
        last, late = {}, set()
        for e in self.good_events:
            t = when(e["event_time"])
            if t < last.get(e["order_id"], 0) and e["event_id"] not in self.key["duplicate_events"]:
                late.add(e["order_id"])
            last[e["order_id"]] = max(t, last.get(e["order_id"], 0))
        self.assertEqual(sorted(late), self.key["out_of_order_orders"])

    def test_orphans_have_no_order(self):
        ev = {e["order_id"] for e in self.good_events} - self.order_ids
        inv = {i["order_id"] for i in self.invoices if i["order_id"]} - self.order_ids
        self.assertEqual(sorted(ev), self.key["orphan_event_orders"])
        self.assertEqual(sorted(inv), self.key["orphan_invoice_orders"])

    def test_mixed_date_and_currency_formats(self):
        shapes = {"".join("9" if c.isdigit() else "a" if c.isalpha() else c for c in o["promised_at"])
                  for o in self.orders}
        self.assertGreaterEqual(len(shapes), 4)
        self.assertLessEqual({"USD", "EUR", "INR"}, {i["currency"] for i in self.invoices})

    def test_erp_duplicates_and_missing_carriers(self):
        counts = Counter(o["order_id"].strip().upper() for o in self.orders)
        self.assertEqual(sorted(k for k, n in counts.items() if k and n > 1), self.key["duplicate_order_rows"])
        missing = {o["order_id"].strip().upper() for o in self.orders if not o["carrier_code"]}
        self.assertEqual(sorted(missing), self.key["missing_carrier"])

    def test_every_planned_exception_is_planted(self):
        for name in ("late_delivered", "overdue_undelivered", "stalled", "overcharged",
                     "billed_cancelled", "duplicate_invoice", "contradictory_status"):
            self.assertTrue(self.key[name], name)
            self.assertLessEqual(set(self.key[name]), self.order_ids, name)

    def test_stalled_orders_are_silent_over_48h_and_undelivered(self):
        as_of = when(self.ref["as_of"])
        latest = {}
        for e in self.good_events:
            t = when(e["event_time"])
            self.assertLessEqual(t, as_of)
            if t >= latest.get(e["order_id"], (0,))[0]:
                latest[e["order_id"]] = (t, e["status"])
        stalled = [o for o, (t, s) in latest.items()
                   if as_of - t > 48 * 3600 and s in ("PickedUp", "InTransit", "Delayed", "OutForDelivery")
                   and o in self.order_ids and o not in self.key["contradictory_status"]]
        self.assertEqual(sorted(stalled), self.key["stalled"])

    def test_late_overdue_and_billing_faults_recomputed_from_raw_files(self):
        def promised(text):
            for fmt in ("%d/%m/%Y %H:%M", "%d-%b-%Y %H:%M"):
                try:
                    return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp()
                except ValueError:
                    pass
            return when(text)

        orders = {o["order_id"]: o for o in self.orders if o["order_id"] not in self.key["unreadable_orders"]}
        orders = {k: o for k, o in orders.items() if k == k.strip()}
        delivered = {e["order_id"]: when(e["event_time"]) for e in self.good_events if e["status"] == "Delivered"}
        as_of = when(self.ref["as_of"])
        due = {k: promised(o["promised_at"]) for k, o in orders.items() if o["order_status"] == "ACTIVE"}
        self.assertEqual([k for k in due if delivered.get(k, 0) > due[k]], self.key["late_delivered"])
        self.assertEqual(sorted(k for k in due if k not in delivered and due[k] < as_of),
                         self.key["overdue_undelivered"])
        billed = {i["invoice_id"]: i["order_id"] for i in self.invoices if i["type"] == "CARRIER_CHARGE"}
        self.assertEqual([k for k, o in orders.items() if o["order_status"] == "CANCELLED" and k in billed.values()],
                         self.key["billed_cancelled"])
        self.assertEqual([k for k, n in Counter(billed.values()).items() if n > 1], self.key["duplicate_invoice"])

    def test_overcharges_match_the_amounts_in_the_file(self):
        rate = {o["order_id"].strip().upper(): o["contracted_rate_usd"] for o in self.orders}
        over = set()
        for i in self.invoices:
            if i["type"] != "CARRIER_CHARGE" or i["order_id"] not in rate \
                    or i["invoice_id"] in self.key["unreadable_invoices"]:
                continue
            text = i["amount"].strip("$€₹ ")
            text = text.replace(",", ".") if i["currency"] == "EUR" else text.replace(",", "")
            usd = Decimal(text) * Decimal(self.ref["usd_per_unit"][i["currency"]])
            if usd > Decimal(rate[i["order_id"]]) * Decimal("1.02"):
                over.add(i["order_id"])
        self.assertEqual(sorted(over), self.key["overcharged"])

    def test_checked_in_files_match_the_generator(self):
        for name in FILES:
            self.assertEqual((ROOT / "data/seed" / name).read_bytes(), (self.dir / name).read_bytes(), name)


if __name__ == "__main__":
    unittest.main()
