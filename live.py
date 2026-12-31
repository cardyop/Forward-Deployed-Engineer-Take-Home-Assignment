"""The working copy of the database behind the dashboard: takes a new feed, or a corrected record, through the pipeline.

The dashboard runs this same file inside the browser (Python through Pyodide), so there is one set of rules.
Each visitor has their own copy. Nothing here changes swiftship.db or the seed files.
"""
import csv
import json
import tempfile
from decimal import Decimal
from pathlib import Path

import drafts
import ingest
import reconcile
import upload
from ingest import HERE

SEED = HERE / "data/seed"
REF = json.loads((SEED / "reference.json").read_text(encoding="utf-8"))


def start(path):
    """Opens the saved copy, or makes one from the seed data."""
    new = not Path(path).exists()
    db = ingest.connect(path)
    if new:
        ingest.load_folder(db, SEED)
        with db:
            db.execute("CREATE TABLE settings (as_of TEXT NOT NULL, own INTEGER NOT NULL)")  # one row; own: test data set aside
            db.execute("INSERT INTO settings VALUES (?, 0)", (REF["as_of"],))
    reconcile.reconcile(db, ref_of(db))
    return db


def ref_of(db):
    return REF | {"as_of": db.execute("SELECT as_of FROM settings").fetchone()[0]}


def page_data(db):
    """Everything the page shows that depends on the database."""
    def table(columns, source):
        names = columns.split()
        return [dict(zip(names, r)) for r in db.execute(f"SELECT {', '.join(names)} FROM {source}")]

    problems = table("exception_id type reason order_id invoice_id carrier_code customer_tier amount_cents detail",
                     "exceptions ORDER BY amount_cents DESC, exception_id")
    for p in problems:
        p["cents"], p["fix"] = p.pop("amount_cents"), reconcile.REASONS[p["reason"]][1]
    invoices = table("invoice_id order_id carrier_code type amount_cents currency invoice_date",
                     "invoices ORDER BY invoice_date, invoice_id")
    for i in invoices:
        i["usd_cents"] = reconcile.round_cents(i["amount_cents"] * Decimal(REF["usd_per_unit"][i["currency"]]))
    as_of, own = db.execute("SELECT as_of, own FROM settings").fetchone()
    return {"as_of": as_of, "own": bool(own), "problems": problems, "invoices": invoices,
            "orders": table("order_id customer_tier carrier_code order_status created_at promised_at "
                            "order_value_cents contracted_rate_cents", "orders ORDER BY order_id"),
            "events": table("order_id status event_time", "tracking_events ORDER BY event_time, event_id"),
            "quarantine": table("quarantine_id source reason raw", "quarantine ORDER BY quarantine_id"),
            "drafts": drafts.write_all(drafts.find_cases(db, ref_of(db))), "total_cents": reconcile.summary(db)["total_cents"]}


def replay(db, quarantine_id, record):
    """Sends a corrected record through the loader. It leaves quarantine only if the loader accepts it."""
    held = db.execute("SELECT source FROM quarantine WHERE quarantine_id = ?", (quarantine_id,)).fetchone()
    if not held:
        return {"outcome": "gone", "reason": "This record is no longer in quarantine."}
    try:
        with db:
            db.execute("DELETE FROM quarantine WHERE quarantine_id = ?", (quarantine_id,))
            newest = db.execute("SELECT coalesce(max(quarantine_id), 0) FROM quarantine").fetchone()[0]
            report = ingest.load_records(db, held[0], [record])
            if report["quarantined"]:
                # The same bad record may already be held under another number, so look it up by content.
                reason = db.execute("SELECT reason FROM quarantine WHERE source = ? AND (quarantine_id > ? OR raw = ?)",
                                    (held[0], newest, json.dumps(record))).fetchone()[0]
                raise ingest.Unreadable(reason)
    except ingest.Unreadable as e:  # rolled back: the original record stays as it was
        return {"outcome": "quarantined", "reason": str(e)}
    reconcile.reconcile(db, ref_of(db))
    return {"outcome": "loaded" if report["loaded"] else "repeat", "reason": ""}


def dirty_files(n):
    """Feed number n as (name, table, content). Made-up records with the faults a real feed has."""
    def order(k, tier, carrier, created, promised, value, rate, status="ACTIVE"):
        return {"order_id": f"SO-{2000 + 10 * n + k}", "customer_tier": tier, "carrier_code": carrier, "order_status": status,
                "created_at": created, "promised_at": promised, "order_value_usd": value, "contracted_rate_usd": rate}

    def event(k, order_k, carrier, status, time):
        return {"event_id": f"EVT-{20000 + 100 * n + k}", "order_id": f"SO-{2000 + 10 * n + order_k}",
                "carrier_code": carrier, "status": status, "event_time": time}

    def invoice(k, order_k, carrier, amount, currency, date):
        return {"invoice_id": f"INV-{20000 + 100 * n + k}", "order_id": f"SO-{2000 + 10 * n + order_k}", "carrier_code": carrier,
                "type": "CARRIER_CHARGE", "amount": amount, "currency": currency, "invoice_date": date}

    late = order(1, "Enterprise", "FASTFR", "18/12/2026 09:00", "21/12/2026 09:00", f"{4200 + 10 * n}.00", "310.00")
    orders = [late, order(2, "Standard", "SKYHAU", "2026-12-18T10:00:00Z", "2026-12-23T10:00:00Z", "2650.00", "220.00"),
              order(3, "Standard", "METROX", "18-Dec-2026 11:00", "23-Dec-2026 11:00", "1900.00", "180.00", "CANCELLED"),
              late,  # sent twice
              order(4, "Standard", "ROADRN", "2026-12-18T12:00:00Z", "31/02/2026 12:00", "2100.00", "205.00")]
    renamed = [order(5, "Enterprise", "ROADRN", "19/12/2026 08:00", "22/12/2026 08:00", "5300.00", "410.00"),
               order(6, "Standard", "FASTFR", "19/12/2026 09:00", "24/12/2026 09:00", "1450.00", "150.00")]
    for row in renamed:
        row["agreed_rate_usd"] = row.pop("contracted_rate_usd")
    picked = event(1, 1, "FASTFR", "PickedUp", "2026-12-18T15:00:00Z")
    events = [event(2, 1, "FASTFR", "Delivered", "2026-12-22T03:00:00Z"), picked, picked,  # out of order, then repeated
              event(3, 2, "SKYHAU", "PickedUp", "2026-12-18T16:00:00Z"), event(4, 2, "SKYHAU", "Delivered", "2026-12-22T12:00:00Z"),
              event(5, 5, "ROADRN", "PickedUp", 1797681600), event(6, 5, "ROADRN", "Delivered", 1797840000),
              event(7, 6, "FASTFR", "PickedUp", "2026-12-19T15:00:00Z"), event(8, 6, "FASTFR", "Delivered", "2026-12-23T15:00:00Z"),
              event(9, 2, "SKYHAU", "Lost?", "2026-12-20T12:00:00Z"),
              f'{{"event_id": "EVT-{20010 + 100 * n}", "order_id": "SO-']  # cut off mid-send
    invoices = [invoice(1, 1, "FASTFR", "TBD", "USD", "22/12/2026 08:00"), invoice(2, 2, "SKYHAU", "€250,00", "EUR", "22/12/2026 09:00"),
                invoice(3, 3, "METROX", "$180.00", "USD", "2026-12-22T10:00:00Z"), invoice(4, 5, "ROADRN", "410.00", "USD", "23/12/2026 10:00"),
                invoice(5, 6, "FASTFR", "150.00", "USD", "23/12/2026 11:00")]
    return [("Orders", "orders", orders), ("Orders, one column renamed", "orders", renamed),
            ("Tracking", "tracking_events", events), ("Invoices", "invoices", invoices)]


def feed(db):
    """Writes the next dirty feed to real files and loads them the way ingest.py loads any feed."""
    n = 1 + db.execute("SELECT count(*) FROM orders WHERE order_id LIKE 'SO-2__1'").fetchone()[0]
    # shortcut: 99 feeds per copy, after that they only repeat; use longer order numbers if that is ever too few.
    report = []
    with tempfile.TemporaryDirectory() as folder, db:
        for name, table, records in dirty_files(min(n, 99)):
            path = Path(folder) / ("feed.json" if table == "tracking_events" else "feed.csv")
            if path.suffix == ".json":
                path.write_text(json.dumps(records), encoding="utf-8")
            else:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, list(records[0]))
                    writer.writeheader()
                    writer.writerows(records)
            received = ingest.read_file(path)
            report.append({"name": name, "received": len(received), **ingest.load_records(db, table, received)})
    reconcile.reconcile(db, ref_of(db))
    return report


def inspect(db, path):
    return upload.inspect(path)


def take(db, chosen, replace, now):
    """Loads someone's own files in one transaction. `replace` sets all current data aside and counts lateness up to `now`."""
    batches = [(c, upload.records(c["path"], c["sheet"], c["table"], c["columns"])) for c in chosen]
    report = []
    with db:
        if replace:
            for table in (*ingest.FEEDS, "quarantine"):
                db.execute(f"DELETE FROM {table}")
            db.execute("UPDATE settings SET as_of = ?, own = 1", (now,))
        for c, records in batches:
            report.append({"name": c.get("name") or c["table"], "received": len(records), **ingest.load_records(db, c["table"], records)})
    reconcile.reconcile(db, ref_of(db))
    return report
