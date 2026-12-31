"""The working copy behind the dashboard: new feeds and replays go through the same pipeline."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import live


class LiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "live.db"
        self.db = live.start(self.path)
        self.addCleanup(lambda: self.db.close())

    def count(self, table):
        return self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def held(self, text):
        return self.db.execute("SELECT quarantine_id, raw FROM quarantine WHERE reason LIKE ? ORDER BY 1",
                               (f"%{text}%",)).fetchall()

    def fix(self, text, **changes):
        number, raw = self.held(text)[0]
        return number, json.loads(raw) | changes

    def test_starts_with_the_seed_data(self):
        data = live.page_data(self.db)
        self.assertEqual((data["total_cents"], len(data["problems"]), len(data["quarantine"])), (1077101, 35, 10))

    def test_every_record_in_a_dirty_feed_is_accounted_for(self):
        tables = ("orders", "tracking_events", "invoices", "quarantine")
        before = sum(map(self.count, tables))
        report = live.feed(self.db)
        repeats = sum(r["repeats"] for r in report)
        self.assertEqual(sum(r["received"] for r in report), sum(map(self.count, tables)) - before + repeats)
        self.assertGreater(repeats, 0)
        self.assertGreater(sum(r["quarantined"] for r in report), 0)

    def test_renamed_column_is_quarantined_with_the_reason(self):
        live.feed(self.db)
        self.assertEqual([json.loads(raw)["agreed_rate_usd"] != "" for _, raw in
                          self.held("contracted_rate_usd is not in the record")], [True, True])

    def test_each_feed_is_new_and_raises_the_total(self):
        totals = [live.page_data(self.db)["total_cents"]]
        for _ in range(2):
            report = live.feed(self.db)
            self.assertGreater(sum(r["loaded"] for r in report), 0)
            totals.append(live.page_data(self.db)["total_cents"])
        self.assertEqual(totals, sorted(set(totals)))

    def test_replaying_a_renamed_order_clears_its_problems(self):
        live.feed(self.db)
        number, record = self.fix("contracted_rate_usd is not in the record")
        problems = lambda: [p for p in live.page_data(self.db)["problems"] if p["order_id"] == record["order_id"]]
        self.assertTrue(problems())
        record["contracted_rate_usd"] = record.pop("agreed_rate_usd")
        self.assertEqual(live.replay(self.db, number, record), {"outcome": "loaded", "reason": ""})
        self.assertEqual(problems(), [])
        self.assertNotIn(number, [n for n, _ in self.held("")])

    def test_a_bad_fix_changes_nothing_and_says_why(self):
        number, record = self.fix("order_value_usd", order_value_usd="about 200")
        before = list(self.db.iterdump())
        result = live.replay(self.db, number, record)
        self.assertEqual(result["outcome"], "quarantined")
        self.assertIn("'about 200' is not a readable USD amount", result["reason"])
        self.assertEqual(list(self.db.iterdump()), before)

    def test_replaying_a_record_that_has_gone_is_refused(self):
        self.assertEqual(live.replay(self.db, 999, {})["outcome"], "gone")

    def test_a_repeat_leaves_quarantine_without_a_second_copy(self):
        number, record = self.fix("order_value_usd")
        good = {"order_id": "SO-1004", "customer_tier": "Standard", "carrier_code": "METROX", "order_status": "ACTIVE",
                "created_at": "2026-12-02T14:00:00Z", "promised_at": "2026-12-07T14:00:00Z",
                "order_value_usd": "3141.30", "contracted_rate_usd": "513.89"}
        orders = self.count("orders")
        self.assertEqual(live.replay(self.db, number, good)["outcome"], "repeat")
        self.assertEqual((self.count("orders"), self.count("quarantine")), (orders, 9))

    def test_work_survives_closing_the_database(self):
        live.feed(self.db)
        before = live.page_data(self.db)
        self.db.close()
        self.db = live.start(self.path)
        self.assertEqual(live.page_data(self.db), before)

    def test_new_problems_get_emails(self):
        live.feed(self.db)
        data = live.page_data(self.db)
        self.assertEqual(set(data["drafts"]), {p["order_id"] for p in data["problems"]})
        self.assertIn("SO-2012", data["drafts"]["SO-2012"]["carrier"]["body"])


if __name__ == "__main__":
    unittest.main()
