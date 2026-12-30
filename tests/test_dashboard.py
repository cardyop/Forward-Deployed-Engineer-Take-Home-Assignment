"""The public dashboard: its data matches the database, and the published page is up to date."""
import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import dashboard


class DashboardTest(unittest.TestCase):
    def test_figures(self):
        data = dashboard.collect()
        self.assertEqual(data["total_cents"], 1077101)
        self.assertEqual(sum(p["cents"] for p in data["problems"]), data["total_cents"])
        self.assertEqual((len(data["problems"]), len(data["quarantine"])), (35, 10))
        self.assertEqual([c["name"] for c in data["checks"] if not c["ok"]], [])

    def test_record_text_cannot_break_out_of_the_script(self):
        page = dashboard.page({"raw": "</script><b>"})
        embedded = re.search(r"const DATA = (.*);\n", page).group(1)
        self.assertNotIn("<", embedded)
        self.assertEqual(json.loads(embedded), {"raw": "</script><b>"})

    def test_published_page_is_up_to_date(self):
        self.assertEqual(dashboard.OUT.read_text(encoding="utf-8"), dashboard.page(dashboard.collect()),
                         "run python3 dashboard.py")

    def test_only_shows_controls_that_work_in_a_browser(self):
        page = dashboard.page({})
        for leftover in ("messageHandlers", "Save changes", "press Refresh"):
            self.assertNotIn(leftover, page)

    def test_savings_are_shown_as_a_maximum(self):
        self.assertIn("The most each fix could save", dashboard.page({}))

    def test_failed_check_keeps_the_last_good_page(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "index.html"
            out.write_text("last good page", encoding="utf-8")
            bad = {"checks": [{"name": "Money adds up", "ok": False, "detail": "off by 1"}], "total_cents": 0}
            with mock.patch.object(dashboard, "OUT", out), mock.patch.object(dashboard, "collect", lambda: bad), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dashboard.main(), 1)
            self.assertEqual(out.read_text(encoding="utf-8"), "last good page")


if __name__ == "__main__":
    unittest.main()
