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

    def test_page_does_not_replace_the_browsers_own_open(self):
        # A global function called open replaces window.open, and then Gmail never opens.
        page = dashboard.page({})
        self.assertIn("window.open(", page)
        self.assertNotRegex(page, r"function open\b|(?:const|let|var) open\b")

    def test_email_tabs_show_only_the_list_of_drafts(self):
        page = dashboard.page({})
        for who in ("carrier", "customer"):
            self.assertIn(f'"{who.title()} email": () => draftList(["{who}"])', page)
        self.assertNotIn("email_", page)

    def test_dashboard_has_a_draft_for_every_problem(self):
        data = dashboard.collect()
        self.assertEqual(set(data["drafts"]), {p["order_id"] for p in data["problems"]})

    def test_clicking_a_draft_opens_only_that_email(self):
        page = dashboard.page({})
        self.assertIn("onclick: () => showProblem(r.p, [r.who])", page)
        self.assertIn("only.filter(who => DATA.drafts[p.order_id][who]).map(who => draftForm(p.order_id, who))", page)

    def test_checks_are_not_on_the_public_page(self):
        page = dashboard.page({"checks": [{"name": "Money adds up"}], "as_of": "x"})
        self.assertNotIn("Money adds up", page)
        self.assertNotIn("checks", page)
        self.assertNotIn('"Checks"', page)

    def test_private_page_shows_each_check_as_text(self):
        page = dashboard.checks_page([{"part": "B", "name": "Money adds up", "ok": False, "detail": "<b>off by 1"},
                                      {"part": "C", "name": "Emails match", "ok": True, "detail": "fine"}])
        self.assertIn("1 of 2 checks failed", page)
        self.assertIn("&lt;b&gt;off by 1", page)
        self.assertIn("Emails match", page)
        self.assertIn(dashboard.CHECKS.name, (ROOT / ".gitignore").read_text(encoding="utf-8").split())

    def test_page_carries_the_real_pipeline_but_never_the_answers(self):
        files = dashboard.collect()["files"]
        for name in ("ingest.py", "reconcile.py", "live.py", "data/seed/invoices.csv"):
            self.assertEqual(files[name], (ROOT / name).read_text(encoding="utf-8"))
        self.assertFalse([name for name in files if "answer" in name or name == "dashboard.py"])

    def test_page_offers_every_action_and_records_it(self):
        page = dashboard.page({})
        for label in ("Approve dispute", "Mark resolved", "Escalate", "Reopen", "Simulate dirty feed", "Fix and replay", "Activity log"):
            self.assertIn(f'"{label}"', page)

    def test_feed_result_and_buttons_stay_on_their_own_tab(self):
        page = dashboard.page({})
        self.assertIn('$("news").hidden = newsTab !== tab;', page)
        self.assertIn('$("tools").hidden = tab !== "Overview";', page)

    def test_own_data_button_is_offered_and_its_code_is_on_the_page(self):
        self.assertIn('"Add my data"', dashboard.page({}))
        self.assertIn("upload.py", dashboard.collect()["files"])

    def test_savings_are_shown_as_a_maximum(self):
        self.assertIn("The most each fix could save", dashboard.page({}))

    def test_failed_check_keeps_the_last_good_page(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "index.html"
            out.write_text("last good page", encoding="utf-8")
            checks = Path(folder) / "checks.html"
            bad = {"checks": [{"part": "B", "name": "Money adds up", "ok": False, "detail": "off by 1"}], "total_cents": 0}
            with mock.patch.object(dashboard, "OUT", out), mock.patch.object(dashboard, "collect", lambda: bad), \
                    mock.patch.object(dashboard, "CHECKS", checks), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dashboard.main(), 1)
            self.assertEqual(out.read_text(encoding="utf-8"), "last good page")
            self.assertIn("off by 1", checks.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
