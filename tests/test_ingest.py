"""Part A promises: nothing crashes, nothing duplicates, nothing disappears."""
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import ingest

SEED = ROOT / "data/seed"
TABLES = ["orders", "tracking_events", "invoices", "quarantine"]
ORDER = {"order_id": "SO-1", "customer_tier": "Standard", "carrier_code": "FASTFR", "order_status": "ACTIVE",
         "created_at": "2026-12-01T08:00:00Z", "promised_at": "2026-12-06T08:00:00Z",
         "order_value_usd": "100.00", "contracted_rate_usd": "10.00"}
EVENT = {"event_id": "E1", "order_id": "SO-1", "carrier_code": "FASTFR", "status": "InTransit",
         "event_time": "2026-12-02T08:00:00Z"}
INVOICE = {"invoice_id": "I1", "order_id": "SO-1", "carrier_code": "FASTFR", "type": "CARRIER_CHARGE",
           "amount": "10.00", "currency": "USD", "invoice_date": "2026-12-05T08:00:00Z"}


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.db = ingest.connect(":memory:")
        self.addCleanup(self.db.close)

    def rows(self, sql, *args):
        return [tuple(r) for r in self.db.execute(sql, args)]

    def snapshot(self):
        return {t: self.rows(f"SELECT * FROM {t} ORDER BY 1") for t in TABLES}

    def load(self, source, *records):
        with self.db:
            return ingest.load_records(self.db, source, records)

    def reasons(self):
        return [r[0] for r in self.rows("SELECT reason FROM quarantine ORDER BY quarantine_id")]


class SeedLoad(IngestTest):
    def setUp(self):
        super().setUp()
        self.report = ingest.load_folder(self.db, SEED)
        self.key = json.loads((SEED / "answer_key.json").read_text(encoding="utf-8"))

    def test_readable_records_are_loaded_once(self):
        counts = [self.rows(f"SELECT count(*) FROM {t}")[0][0] for t in TABLES[:3]]
        self.assertEqual(counts, [60, 228, 60])

    def test_exactly_the_unreadable_records_are_quarantined(self):
        got = {"orders": [], "tracking_events": [], "invoices": []}
        cut_off = 0
        for source, raw in self.rows("SELECT source, raw FROM quarantine ORDER BY quarantine_id"):
            record = json.loads(raw)
            if isinstance(record, str):
                cut_off += 1
            else:
                got[source].append(next(iter(record.values())))
        self.assertEqual(got["orders"], self.key["unreadable_orders"])
        self.assertEqual(sorted(got["tracking_events"]), self.key["unreadable_events"])
        self.assertEqual(got["invoices"], self.key["unreadable_invoices"])
        self.assertEqual(cut_off, self.key["cut_off_webhooks"])

    def test_loading_the_same_batch_again_changes_nothing(self):
        before = self.snapshot()
        again = ingest.load_folder(self.db, SEED)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([r["loaded"] for r in again.values()], [0, 0, 0])

    def test_every_record_received_is_accounted_for(self):
        received = {"orders": 67, "tracking_events": 238, "invoices": 65}
        for source, r in self.report.items():
            self.assertEqual(r["loaded"] + r["repeats"] + r["quarantined"], received[source], source)

    def test_out_of_order_events_read_back_in_true_order(self):
        for order_id in self.key["out_of_order_orders"]:
            steps = [s for s, in self.rows(
                "SELECT status FROM tracking_events WHERE order_id = ? ORDER BY event_time", order_id)]
            self.assertEqual(steps, ["PickedUp", "InTransit", "OutForDelivery", "Delivered"], order_id)

    def test_orphans_are_kept_for_part_b_not_quarantined(self):
        orphans = [o for o, in self.rows("SELECT DISTINCT order_id FROM tracking_events "
                                         "WHERE order_id NOT IN (SELECT order_id FROM orders) ORDER BY 1")]
        self.assertEqual(orphans, self.key["orphan_event_orders"])

    def test_missing_carrier_is_loaded_as_unknown(self):
        missing = [o for o, in self.rows("SELECT order_id FROM orders WHERE carrier_code IS NULL ORDER BY 1")]
        self.assertEqual(missing, self.key["missing_carrier"])


class Rules(IngestTest):
    def test_all_date_styles_become_the_same_utc_time(self):
        for value in ("2026-12-03T08:00:00Z", "03/12/2026 08:00", "03-Dec-2026 08:00",
                      "2026-12-03T13:30:00+05:30", 1796284800):
            self.assertEqual(ingest.parse_time(value), "2026-12-03T08:00:00Z", value)

    def test_amounts_follow_their_currency_style(self):
        for text, currency, cents in [("$1,240.50", "USD", 124050), ("381,24", "EUR", 38124),
                                      ("€1.240,50", "EUR", 124050), ("₹43,063.48", "INR", 4306348),
                                      ("1,00,000.00", "INR", 10000000), ("300", "USD", 30000), ("7.5", "USD", 750)]:
            self.assertEqual(ingest.parse_amount(text, currency), cents, text)

    def test_amounts_that_could_be_misread_are_refused(self):
        for text, currency in [("381.24", "EUR"), ("381,24", "USD"), ("€10,00", "USD"), ("-5.00", "USD"),
                               ("1.999", "USD"), ("NaN", "USD"), ("9" * 30, "USD")]:
            with self.assertRaises(ingest.Unreadable, msg=text):
                ingest.parse_amount(text, currency)

    def test_reason_names_every_problem_and_the_value(self):
        self.load("orders", ORDER | {"promised_at": "31/02/2026 09:00", "order_value_usd": "N/A"})
        reason, = self.reasons()
        self.assertIn("promised_at '31/02/2026 09:00' is not a real date", reason)
        self.assertIn("order_value_usd 'N/A' is not a readable USD amount", reason)

    def test_renamed_column_is_named_in_the_reason(self):
        record = dict(ORDER)
        record["eta"] = record.pop("promised_at")
        self.load("orders", record)
        self.assertEqual(self.reasons(), ["promised_at is not in the record"])
        self.assertEqual(json.loads(self.rows("SELECT raw FROM quarantine")[0][0]), record)

    def test_same_id_with_different_details_is_quarantined_not_overwritten(self):
        for _ in range(2):
            self.load("invoices", INVOICE, INVOICE | {"amount": "99.00"})
        self.assertEqual(self.rows("SELECT amount_cents FROM invoices"), [(1000,)])
        self.assertEqual(self.reasons(), ["invoice_id I1 is already loaded with a different amount_cents: "
                                          "1000 loaded, 9900 received"])

    def test_junk_never_crashes_and_never_disappears(self):
        junk = [None, 7, [], {}, "", EVENT | {"event_id": 5}, EVENT | {"event_id": "\ud800"},
                EVENT | {"event_time": True}, EVENT | {"event_time": 10 ** 30}, EVENT | {"event_time": float("nan")},
                EVENT | {"event_time": 1796284800000}, EVENT | {"event_time": "0001-01-01T00:00:00+05:30"},
                EVENT | {"status": ["x"]}, EVENT | {"event_time": {}}]
        report = self.load("tracking_events", *junk)
        self.assertEqual(report["quarantined"], len(junk))
        self.assertEqual(len(self.reasons()), len(junk))
        self.assertTrue(all(self.reasons()))


class BrokenFiles(IngestTest):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in ("erp_orders.csv", "carrier_events.json", "invoices.csv"):
            shutil.copy(SEED / name, self.dir)

    def test_unreadable_file_is_quarantined_whole_and_others_still_load(self):
        (self.dir / "carrier_events.json").write_text('[{"event_id": "E1"', encoding="utf-8")
        report = ingest.load_folder(self.db, self.dir)
        self.assertEqual(report["tracking_events"]["quarantined"], 1)
        self.assertEqual((report["orders"]["loaded"], report["invoices"]["loaded"]), (60, 60))
        self.assertIn('[{\\"event_id\\"', self.rows(
            "SELECT raw FROM quarantine WHERE source = 'tracking_events'")[0][0])

    def test_missing_file_is_reported_and_others_still_load(self):
        (self.dir / "carrier_events.json").unlink()
        report = ingest.load_folder(self.db, self.dir)
        self.assertIn("carrier_events.json", report["tracking_events"]["error"])
        self.assertEqual(report["invoices"]["loaded"], 60)

    def test_rows_with_too_many_or_too_few_columns_are_quarantined(self):
        with open(self.dir / "invoices.csv", "a", encoding="utf-8") as f:
            f.write("INV-9,SO-1001,FASTFR,CARRIER_CHARGE,10.00,USD,2026-12-05T08:00:00Z,extra\nINV-10,SO-1001\n")
        report = ingest.load_folder(self.db, self.dir)
        self.assertEqual(report["invoices"]["quarantined"], 5)

    def test_failure_part_way_leaves_the_database_untouched(self):
        self.db.execute("DROP TABLE invoices")
        with self.assertRaises(sqlite3.OperationalError):
            ingest.load_folder(self.db, self.dir)
        self.assertEqual(self.rows("SELECT count(*) FROM orders"), [(0,)])

    def test_wrong_encoding_does_not_crash(self):
        path = self.dir / "erp_orders.csv"
        path.write_bytes(path.read_bytes() + "SO-1070,Standard,CAFÉ,ACTIVE,x,x,1,1\n".encode("latin-1"))
        self.assertEqual(ingest.load_folder(self.db, self.dir)["orders"]["quarantined"], 4)


if __name__ == "__main__":
    unittest.main()
