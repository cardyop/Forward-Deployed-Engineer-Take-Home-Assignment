"""Builds the public dashboard: one web page with the data inside, so it needs no server or API key.

    python3 dashboard.py        writes docs/index.html, which GitHub Pages serves,
                                and checks.html, our own test results, which are never published
"""
import hashlib
import html
import json
import sys

import diagnose
import ingest
import live
import reconcile
from ingest import HERE

OUT = HERE / "docs/index.html"
CHECKS = HERE / "checks.html"  # private: listed in .gitignore

# check name: (answer key lists, reasons reconcile.py gives)
PLANTED = {
    "Late deliveries": (["late_delivered"], ["LATE_DELIVERY"]),
    "Overdue, not delivered": (["overdue_undelivered"], ["OVERDUE"]),
    "Stalled shipments": (["stalled"], ["NO_UPDATE_48H"]),
    "Overcharged invoices": (["overcharged"], ["ABOVE_CONTRACT"]),
    "Bills for cancelled orders": (["billed_cancelled"], ["CANCELLED_SHIPMENT"]),
    "Duplicate bills": (["duplicate_invoice"], ["DUPLICATE_INVOICE"]),
    "Contradictory statuses": (["contradictory_status"], ["MOVED_AFTER_DELIVERY", "CANCELLED_BUT_DELIVERED"]),
    "Records with no order": (["orphan_event_orders", "orphan_invoice_orders"], ["NO_ORDER"]),
}


def collect():
    """Runs the pipeline on a database in memory, so swiftship.db is not touched."""
    seed = HERE / "data/seed"
    key = json.loads((seed / "answer_key.json").read_text(encoding="utf-8"))
    ref = json.loads((seed / "reference.json").read_text(encoding="utf-8"))
    results = []

    def check(part, name, ok, detail):
        results.append({"part": part, "name": name, "ok": bool(ok), "detail": detail})

    db = ingest.connect(":memory:")

    def rows(sql):
        return db.execute(sql).fetchall()

    def counts():
        return {t: rows(f"SELECT count(*) FROM {t}")[0][0] for t in (*ingest.FEEDS, "quarantine")}

    received = {t: len(ingest.read_file(seed / name)) for t, (name, _) in ingest.FEEDS.items()}
    report = ingest.load_folder(db, seed)
    first = counts()

    check("A", "Enough data", all(first[t] >= n for t, n in
          (("orders", 50), ("tracking_events", 150), ("invoices", 50))),
          f"{first['orders']} orders, {first['tracking_events']} tracking events, {first['invoices']} invoices loaded")
    lost = {t: received[t] - first[t] - report[t]["repeats"]
            - rows(f"SELECT count(*) FROM quarantine WHERE source = '{t}'")[0][0] for t in received}
    check("A", "Nothing disappears", not any(lost.values()),
          f"All {sum(received.values())} records received are loaded, repeats or in quarantine" if not any(lost.values())
          else f"Records unaccounted for: {lost}")
    ingest.load_folder(db, seed)
    second = counts()
    check("A", "Safe to run twice", first == second,
          "Loading the same files again added nothing" if first == second else f"Before {first}, after {second}")
    loaded = {r[0] for r in rows("SELECT event_id FROM tracking_events")}
    missing = sorted(set(key["duplicate_events"]) - loaded)
    repeats = report["tracking_events"]["repeats"]
    check("A", "Repeated webhooks ignored", not missing and repeats == len(key["duplicate_events"]),
          f"{repeats} repeats ignored, {len(key['duplicate_events'])} planted" + (f"; not loaded: {missing}" if missing else ""))
    planted = {"orders": len(key["unreadable_orders"]), "invoices": len(key["unreadable_invoices"]),
               "tracking_events": len(key["unreadable_events"]) + key["cut_off_webhooks"]}
    held = dict(rows("SELECT source, count(*) FROM quarantine WHERE reason <> '' GROUP BY 1"))
    check("A", "Unreadable records are quarantined", held == planted,
          f"{sum(held.values())} in quarantine with a reason, {sum(planted.values())} planted")

    reconcile.reconcile(db, ref)
    exceptions = rows("SELECT * FROM exceptions ORDER BY exception_id")
    for name, (lists, reasons) in PLANTED.items():
        expected = {order for group in lists for order in key[group]}
        found = {r[0] for r in rows("SELECT order_id FROM exceptions WHERE reason IN (%s)"
                                    % ",".join(f"'{r}'" for r in reasons))}
        detail = f"{len(found & expected)} of {len(expected)} planted orders found"
        if expected - found:
            detail += f"; missed {', '.join(sorted(expected - found))}"
        if found - expected:
            detail += f"; raised wrongly {', '.join(sorted(found - expected))}"
        check("B", name, found == expected, detail)
    s = reconcile.summary(db)
    sums = {name: sum(r[2] for r in s[name]) for name in ("by_type", "by_carrier", "by_fix")}
    check("B", "Money adds up", all(v == s["total_cents"] for v in sums.values()),
          "Totals by type, carrier and fix all equal the total at risk" if len({*sums.values(), s["total_cents"]}) == 1
          else f"Total {s['total_cents']} cents, but {sums}")
    reconcile.reconcile(db, ref)
    check("B", "Same answer every time", exceptions == rows("SELECT * FROM exceptions ORDER BY exception_id"),
          "Ran the matching twice and compared every problem")

    reports, mismatches = {}, {}
    for name in diagnose.write_all(db, ref):
        path = diagnose.REPORTS / name
        if path.is_file():
            reports[name] = path.read_text(encoding="utf-8")
            mismatches[name] = diagnose.find_mismatches(db, ref, reports[name])
        else:
            mismatches[name] = ["the file is missing, run diagnose.py"]
    wrong = [f"{name} {m}" for name, found in mismatches.items() for m in found]
    check("C", "Report and emails match the database", not wrong,
          "; ".join(wrong) or f"Every order number, amount and time in {len(reports)} documents is right")

    # What the page needs to run the pipeline itself. The answer key stays out.
    files = {name: (HERE / name).read_text(encoding="utf-8") for name in
             ("ingest.py", "reconcile.py", "diagnose.py", "drafts.py", "live.py", "upload.py",
              "data/seed/reference.json", *(f"data/seed/{name}" for name, _ in ingest.FEEDS.values()))}
    return {**live.page_data(live.start(":memory:")), "checks": results, "reports": reports, "files": files,
            "build": hashlib.sha256(json.dumps(files).encode()).hexdigest()[:12],
            "penalty": reconcile.PENALTY_PERCENT, "tolerance": reconcile.TOLERANCE_PERCENT}


def page(data):
    embedded = json.dumps({k: v for k, v in data.items() if k != "checks"}).replace("<", "\\u003c")
    return (HERE / "dashboard.html").read_text(encoding="utf-8").replace("/*DATA*/null", embedded)


def checks_page(checks):
    failed = sum(not c["ok"] for c in checks)
    title = f"{failed} of {len(checks)} checks failed" if failed else f"All {len(checks)} checks passed"
    body = "".join(f"<tr><td>{'✓ Pass' if c['ok'] else '✗ Fail'}<td>{html.escape(c['part'])}<td>{html.escape(c['name'])}"
                   f"<td>{html.escape(c['detail'])}\n" for c in checks)
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><title>SwiftShip: private checks</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ font: 15px/1.5 system-ui, sans-serif; max-width: 1100px; margin: 32px auto; padding: 0 24px; }}
table {{ border-collapse: collapse; }}
th, td {{ text-align: left; vertical-align: top; padding: 8px 16px 8px 0; border-bottom: 1px solid #8885; }}
td:first-child {{ white-space: nowrap; }}
</style>
<h1>{title}</h1>
<p>Only for us, not the customer. These compare the results with the faults we planted in the test data.</p>
<table><thead><tr><th>Result<th>Part<th>Check<th>Detail</thead><tbody>
{body}</tbody></table>
</html>
"""


def main():
    data = collect()
    CHECKS.write_text(checks_page(data["checks"]), encoding="utf-8")
    failed = [c for c in data["checks"] if not c["ok"]]
    for c in failed:
        print(f"FAILED {c['name']}: {c['detail']}")
    if failed:
        return 1  # keep the last good page
    OUT.write_text(page(data), encoding="utf-8")
    print(f"{OUT.relative_to(HERE)}: {len(data['checks'])} checks passed, {reconcile.usd(data['total_cents'])} at risk")
    return 0


if __name__ == "__main__":
    sys.exit(main())
