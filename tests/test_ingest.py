"""Part A promises: nothing crashes, nothing duplicates, nothing disappears."""
import contextlib
import io
import json
import random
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


class FilesTest(IngestTest):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in ("erp_orders.csv", "carrier_events.json", "invoices.csv"):
            shutil.copy(SEED / name, self.dir)


class BrokenFiles(FilesTest):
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


class DateRules(unittest.TestCase):
    def refused(self, *values):
        for value in values:
            with self.subTest(value=value), self.assertRaises(ingest.Unreadable):
                ingest.parse_time(value)

    def test_slash_dates_are_day_first(self):
        self.assertEqual(ingest.parse_time("03/04/2026 08:00"), "2026-04-03T08:00:00Z")

    def test_month_first_date_is_refused_not_swapped(self):
        self.refused("12/31/2026 09:00")

    def test_leap_day_exists_only_in_leap_years(self):
        self.assertEqual(ingest.parse_time("29/02/2028 09:00"), "2028-02-29T09:00:00Z")
        self.refused("29/02/2026 09:00", "2026-02-29T09:00:00Z")

    def test_time_zone_can_move_the_date_into_the_next_year(self):
        self.assertEqual(ingest.parse_time("2026-12-31T20:00:00-05:00"), "2027-01-01T01:00:00Z")

    def test_years_outside_2000_to_2099_are_refused(self):
        self.assertEqual(ingest.parse_time("2000-01-01T00:00:00Z"), "2000-01-01T00:00:00Z")
        self.assertEqual(ingest.parse_time("2099-12-31T23:59:59Z"), "2099-12-31T23:59:59Z")
        self.refused("1999-12-31T23:59:59Z", "2100-01-01T00:00:00Z", 0, -5)

    def test_epoch_written_as_text_or_with_decimals_is_refused(self):
        self.refused("1796284800", 1796284800.5)

    def test_fractions_of_a_second_are_dropped_not_rounded_up(self):
        self.assertEqual(ingest.parse_time("2026-12-03T08:00:00.999Z"), "2026-12-03T08:00:00Z")


class AmountRules(unittest.TestCase):
    def refused(self, currency, *texts):
        for text in texts:
            with self.subTest(text=text, currency=currency), self.assertRaises(ingest.Unreadable):
                ingest.parse_amount(text, currency)

    def test_cents_are_exact_where_floating_point_would_lose_one(self):
        for text, cents in [("0.29", 29), ("1.15", 115), ("4.35", 435), ("8.20", 820), ("1,001.10", 100110)]:
            self.assertEqual(ingest.parse_amount(text, "USD"), cents, text)

    def test_zero_and_one_cent_are_valid(self):
        self.assertEqual([ingest.parse_amount(t, "USD") for t in ("0", "0.00", "0.01")], [0, 0, 1])

    def test_misplaced_thousands_separators_are_refused(self):
        self.refused("USD", "1,2345", "12,34.00", ",100", "1,,000", "1,000,00")
        self.refused("EUR", "1.2345", "1..000", "12.34,00")
        self.refused("INR", "1,0", "10,00,00")

    def test_symbol_of_another_currency_is_refused(self):
        self.refused("INR", "$300")
        self.refused("USD", "€300", "₹300", "$$300")
        self.refused("EUR", "$300")

    def test_signs_exponents_and_non_latin_digits_are_refused(self):
        self.refused("USD", "+5", "-5", "(5.00)", "1e5", "٣", "Infinity", "5.", ".5", "$")

    def test_largest_believable_amount_is_the_limit(self):
        self.assertEqual(ingest.parse_amount("10,000,000,000.00", "USD"), 10 ** 12)
        self.refused("USD", "10,000,000,000.01")


class Records(IngestTest):
    def test_carrier_of_only_spaces_is_loaded_as_unknown(self):
        self.load("orders", ORDER | {"carrier_code": "   "})
        self.assertEqual(self.rows("SELECT carrier_code FROM orders"), [(None,)])
        self.assertEqual(self.reasons(), [])

    def test_ids_ignore_case_and_surrounding_spaces(self):
        report = self.load("orders", ORDER, ORDER | {"order_id": "  so-1 "})
        self.assertEqual((report["loaded"], report["repeats"]), (1, 1))

    def test_invisible_characters_in_an_id_are_refused(self):
        self.load("tracking_events", EVENT | {"event_id": "E\x001"}, EVENT | {"event_id": "E1\u200b"})
        self.assertEqual(self.rows("SELECT * FROM tracking_events"), [])
        self.assertEqual(len(self.reasons()), 2)

    def test_unknown_tier_status_and_type_are_refused_by_name(self):
        self.load("orders", ORDER | {"customer_tier": "Gold", "order_status": "active"})
        self.load("invoices", INVOICE | {"type": "TIP"})
        order, invoice = self.reasons()
        self.assertIn("customer_tier 'Gold'", order)
        self.assertIn("order_status 'active'", order)
        self.assertIn("type 'TIP'", invoice)

    def test_unknown_currency_is_reported_once_without_blaming_the_amount(self):
        self.load("invoices", INVOICE | {"currency": "XYZ"})
        self.assertEqual(self.reasons(), ["currency 'XYZ' is not one of USD, EUR, INR"])

    def test_unexpected_extra_field_does_not_lose_the_event(self):
        self.assertEqual(self.load("tracking_events", EVENT | {"driver": "Asha"})["loaded"], 1)

    def test_conflict_lists_every_changed_field_and_keeps_the_first(self):
        self.load("orders", ORDER, ORDER | {"order_status": "CANCELLED", "order_value_usd": "200.00"})
        reason, = self.reasons()
        self.assertIn("order_status: ACTIVE loaded, CANCELLED received", reason)
        self.assertIn("order_value_cents: 10000 loaded, 20000 received", reason)
        self.assertEqual(self.rows("SELECT order_status, order_value_cents FROM orders"), [("ACTIVE", 10000)])

    def test_same_moment_in_another_date_style_is_a_repeat_not_a_conflict(self):
        report = self.load("tracking_events", EVENT, EVENT | {"event_time": "2026-12-02T13:30:00+05:30"})
        self.assertEqual((report["repeats"], report["quarantined"]), (1, 0))

    def test_the_same_broken_record_is_kept_once_however_often_it_arrives(self):
        for _ in range(3):
            self.load("orders", ORDER | {"order_value_usd": "N/A"})
        self.assertEqual(len(self.reasons()), 1)

    def test_original_record_survives_quarantine_exactly(self):
        record = ORDER | {"order_id": "", "carrier_code": "Çafé 🚚 \"quoted\""}
        self.load("orders", record)
        self.assertEqual(json.loads(self.rows("SELECT raw FROM quarantine")[0][0]), record)

    def test_sql_inside_a_field_is_only_text(self):
        nasty = "X'); DROP TABLE ORDERS;--"
        self.load("orders", ORDER | {"order_id": nasty})
        self.assertEqual(self.rows("SELECT order_id FROM orders"), [(nasty,)])

    def test_database_itself_refuses_impossible_rows(self):
        good = ("SO-1", "Standard", None, "ACTIVE", "t", "t", 1, 1)
        for column, value in ((0, None), (1, "Gold"), (3, "LOST"), (6, -1), (7, -1), (6, "ten")):
            row = [value if i == column else v for i, v in enumerate(good)]
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?)", row)

    def test_thousands_of_randomly_damaged_records_never_crash_or_vanish(self):
        rng = random.Random(7)
        junk = [None, "", " ", 0, -1, 1.5, True, [], {}, "N/A", "\x00", "\ud800", "9" * 5000, 10 ** 400, "31/02/2026 09:00",
                "$1,00", "🚚", float("inf"), "0000-00-00", "2026-12-03T08:00:00+99:00"]
        for table, base in (("orders", ORDER), ("tracking_events", EVENT), ("invoices", INVOICE)):
            records = []
            for i in range(1500):
                record = base | {next(iter(base)): f"ID-{i % 400}"}
                for field in rng.sample(list(record), rng.randrange(4)):
                    if rng.random() < .2:
                        del record[field]
                    else:
                        record[field] = rng.choice(junk)
                records.append(record)
            report = self.load(table, *records)
            self.assertEqual(sum(report.values()), len(records), table)
            self.assertEqual(self.rows(f"SELECT count(*) FROM {table}"), [(report["loaded"],)])
            self.assertTrue(all(report.values()), report)  # the mix really exercised all three outcomes


class Files(FilesTest):
    def test_empty_files_do_not_stop_the_others(self):
        (self.dir / "erp_orders.csv").write_text("")
        (self.dir / "carrier_events.json").write_text("")
        report = ingest.load_folder(self.db, self.dir)
        self.assertEqual(report["orders"], {"loaded": 0, "repeats": 0, "quarantined": 0})
        self.assertEqual(report["tracking_events"]["quarantined"], 1)
        self.assertEqual(report["invoices"]["loaded"], 60)

    def test_one_webhook_not_in_a_list_is_still_read(self):
        (self.dir / "carrier_events.json").write_text(json.dumps(EVENT))
        self.assertEqual(ingest.load_folder(self.db, self.dir)["tracking_events"]["loaded"], 1)

    def test_files_saved_by_excel_load_the_same(self):
        path = self.dir / "erp_orders.csv"
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(ingest.load_folder(self.db, self.dir)["orders"]["loaded"], 60)

    def test_quoted_commas_stay_inside_their_field(self):
        (self.dir / "invoices.csv").write_text(
            "invoice_id,order_id,carrier_code,type,amount,currency,invoice_date\n"
            'I1,SO-1,"A, B",CARRIER_CHARGE,"1,240.50",USD,2026-12-05T08:00:00Z\n')
        ingest.load_folder(self.db, self.dir)
        self.assertEqual(self.rows("SELECT carrier_code, amount_cents FROM invoices"), [("A, B", 124050)])

    def test_absurdly_nested_json_is_quarantined(self):
        (self.dir / "carrier_events.json").write_text("[" * 200000)
        self.assertEqual(ingest.load_folder(self.db, self.dir)["tracking_events"]["quarantined"], 1)

    def test_missing_folder_reports_all_three_files(self):
        report = ingest.load_folder(self.db, self.dir / "nowhere")
        self.assertEqual([("error" in r) for r in report.values()], [True] * 3)
        self.assertEqual([(r["loaded"], r["repeats"], r["quarantined"]) for r in report.values()], [(0, 0, 0)] * 3)

    def test_broken_file_counts_as_one_quarantined_and_none_loaded(self):
        (self.dir / "invoices.csv").write_text("x" * 200000)  # one field beyond the CSV size limit
        self.assertEqual(ingest.load_folder(self.db, self.dir)["invoices"], {"loaded": 0, "repeats": 0, "quarantined": 1})

    def test_repaired_file_loads_after_the_broken_one_was_quarantined(self):
        path = self.dir / "carrier_events.json"
        good = path.read_text(encoding="utf-8")
        path.write_text(good[:-20], encoding="utf-8")
        self.assertEqual(ingest.load_folder(self.db, self.dir)["tracking_events"]["loaded"], 0)
        path.write_text(good, encoding="utf-8")
        self.assertEqual(ingest.load_folder(self.db, self.dir)["tracking_events"]["loaded"], 228)

    def test_arrival_order_does_not_change_what_is_stored(self):
        path = self.dir / "carrier_events.json"
        ingest.load_folder(self.db, self.dir)
        events = json.loads(path.read_text(encoding="utf-8"))
        random.Random(3).shuffle(events)
        path.write_text(json.dumps(events), encoding="utf-8")
        other = ingest.connect(":memory:")
        self.addCleanup(other.close)
        ingest.load_folder(other, self.dir)
        query = "SELECT * FROM tracking_events ORDER BY event_id"
        self.assertEqual(other.execute(query).fetchall(), self.db.execute(query).fetchall())


class CommandLine(FilesTest):
    def run_main(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = ingest.main(self.dir, self.dir / "test.db")
        return code, out.getvalue()

    def test_database_file_keeps_its_contents_between_runs(self):
        self.assertEqual(self.run_main()[0], 0)
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertRegex(out, r"orders +0 loaded")
        with contextlib.closing(sqlite3.connect(self.dir / "test.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone(), (60,))

    def test_missing_feed_gives_a_failing_exit_code_and_names_the_file(self):
        (self.dir / "invoices.csv").unlink()
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("invoices.csv could not be opened", out)


if __name__ == "__main__":
    unittest.main()
