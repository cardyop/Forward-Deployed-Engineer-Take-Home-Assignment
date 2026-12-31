"""Someone's own Excel, CSV or JSON files: read, matched to our columns, and sent through the same pipeline."""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import live
import upload

NOW = "2026-12-31T06:00:00Z"
ORDERS = ("Order No;Tier;Carrier;Status;Order Date;Due Date;Order Value;Agreed Rate\n"
          "A-1;enterprise;FASTFR;Active;01/12/2026;05/12/2026;1.000,00;100\n").replace("1.000,00", "1000.00")


def cell(ref, value):
    if isinstance(value, str):
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'
    return f'<c r="{ref}"><v>{value}</v></c>'


def workbook(path, **sheets):
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>' + "".join(
            f'<sheet name="{n}" sheetId="{i}" r:id="r{i}"/>' for i, n in enumerate(sheets, 1)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="r{i}" Target="worksheets/sheet{i}.xml"/>' for i, _ in enumerate(sheets, 1)) + "</Relationships>")
        for i, rows in enumerate(sheets.values(), 1):
            body = "".join(f'<row r="{y}">' + "".join(cell(f"{chr(65 + x)}{y}", v) for x, v in enumerate(row) if v is not None) + "</row>"
                           for y, row in enumerate(rows, 1))
            z.writestr(f"xl/worksheets/sheet{i}.xml", f'<worksheet xmlns="{main}"><sheetData>{body}</sheetData></worksheet>')


class UploadTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.db = live.start(self.folder / "live.db")
        self.addCleanup(lambda: self.db.close())

    def file(self, name, content):
        path = self.folder / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return str(path)

    def take(self, *paths, replace=True):
        chosen = [{"path": p, "sheet": i, "table": s["table"], "columns": s["guess"][s["table"]]}
                  for p in paths for i, s in enumerate(upload.inspect(p)["sheets"])]
        return live.take(self.db, chosen, replace, NOW)

    def one(self, sql):
        return self.db.execute(sql).fetchone()

    def test_our_own_feeds_give_the_same_answer_as_the_seed(self):
        before = live.page_data(self.db)
        report = self.take(*(str(live.SEED / n) for n in ("erp_orders.csv", "carrier_events.json", "invoices.csv")), replace=False)
        self.assertEqual(sum(r["loaded"] for r in report), 0)
        self.assertEqual(live.page_data(self.db)["total_cents"], before["total_cents"])
        self.assertEqual(sum(r["received"] for r in report), 370)

    def test_everyday_column_names_and_values_are_understood(self):
        report = self.take(self.file("my orders.csv", ORDERS))
        self.assertEqual(report[0]["loaded"], 1, self.one("SELECT reason, raw FROM quarantine"))
        self.assertEqual(self.one("SELECT * FROM orders"), ("A-1", "Enterprise", "FASTFR", "ACTIVE", "2026-12-01T00:00:00Z",
                                                            "2026-12-05T23:59:00Z", 100000, 10000))

    def test_excel_workbook_with_a_sheet_per_table(self):
        path = self.folder / "book.xlsx"
        workbook(path, Orders=[["Order ID", "Customer tier", "Carrier", "Order status", "Created", "Promised", "Value", "Contracted rate"],
                               [1001, "Standard", None, "ACTIVE", 46357.5, 46361, 329.36999999999995, 100]],
                 Bills=[["Invoice No", "Order ID", "Carrier", "Type", "Amount", "Currency", "Invoice date"],
                        ["B1", 1001, "SKYHAU", "Carrier charge", 150.5, "EUR", 46362]])
        self.assertEqual(upload.inspect(path)["sheets"][0]["example"][4:6], ["2026-12-01", "2026-12-05"])
        self.assertEqual([r["loaded"] for r in self.take(str(path))], [1, 1], self.db.execute("SELECT reason FROM quarantine").fetchall())
        self.assertEqual(self.one("SELECT order_id, created_at, promised_at, order_value_cents FROM orders"),
                         ("1001", "2026-12-01T12:00:00Z", "2026-12-05T23:59:00Z", 32937))
        self.assertEqual(self.one("SELECT amount_cents, currency, order_id FROM invoices"), (15050, "EUR", "1001"))

    def test_only_my_data_sets_the_test_data_aside_and_uses_todays_date(self):
        self.take(self.file("o.csv", ORDERS))
        data = live.page_data(self.db)
        self.assertEqual((len(data["orders"]), len(data["quarantine"]), data["as_of"], data["own"]), (1, 0, NOW, True))
        self.assertEqual([p["reason"] for p in data["problems"]], ["OVERDUE"])
        self.db.close()
        self.db = live.start(self.folder / "live.db")
        self.assertEqual(live.page_data(self.db), data)

    def test_only_invoices_does_not_bring_the_test_data_back(self):
        self.take(self.file("i.csv", "invoice_id,order_id,carrier_code,type,amount,currency,invoice_date\nB1,A-1,X,CARRIER_CHARGE,5.00,USD,2026-12-01\n"))
        self.db.close()
        self.db = live.start(self.folder / "live.db")
        self.assertEqual(live.page_data(self.db)["orders"], [])

    def test_bad_rows_are_quarantined_and_can_be_replayed(self):
        report = self.take(self.file("o.csv", ORDERS + "A-2;Gold;X;Active;01/12/2026;05/12/2026;10;10\n\n;;;;;;;\n"))
        self.assertEqual((report[0]["received"], report[0]["loaded"], report[0]["quarantined"]), (2, 1, 1))
        number, raw = self.one("SELECT quarantine_id, raw FROM quarantine")
        self.assertEqual(live.replay(self.db, number, json.loads(raw) | {"customer_tier": "Standard"})["outcome"], "loaded")

    def test_one_value_can_be_used_for_every_row(self):
        path = self.file("i.csv", "Invoice,Order,Amount,Date\nB1,A-1,5.00,2026-12-01\n")
        columns = upload.inspect(path)["sheets"][0]["guess"]["invoices"] | {"type": "=CARRIER_CHARGE", "currency": "=USD"}
        report = live.take(self.db, [{"path": path, "sheet": 0, "table": "invoices", "columns": columns}], True, NOW)
        self.assertEqual(report[0]["loaded"], 1)

    def test_a_file_we_cannot_read_changes_nothing(self):
        before = list(self.db.iterdump())
        for name, content in (("old.xls", b"\xd0\xcf\x11\xe0"), ("fake.xlsx", b"not a zip"), ("empty.csv", ""), ("bad.json", "[{"), ("n.pdf", "x")):
            with self.assertRaises(ValueError, msg=name):
                upload.inspect(self.file(name, content))
        good = self.file("o.csv", ORDERS)
        with self.assertRaises(Exception):
            live.take(self.db, [{"path": good, "sheet": 0, "table": "orders", "columns": upload.inspect(good)["sheets"][0]["guess"]["orders"]},
                                {"path": good, "sheet": 7, "table": "orders", "columns": {}}], True, NOW)
        self.assertEqual(list(self.db.iterdump()), before)

    def test_windows_csv_and_cut_off_json_records_survive(self):
        self.assertIn("Zürich", upload.inspect(self.file("w.csv", "Order,Carrier\n1,Zürich\n".encode("cp1252")))["sheets"][0]["example"])
        self.take(self.file("e.json", json.dumps(['{"event_id": "E', {"event_id": "E1", "order_id": "A", "status": "Delivered", "event_time": 1796169600}])))
        self.assertEqual((self.one("SELECT count(*) FROM quarantine")[0], self.one("SELECT event_time FROM tracking_events")[0]), (1, "2026-12-02T00:00:00Z"))


if __name__ == "__main__":
    unittest.main()
