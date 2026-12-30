"""Matches orders, tracking and invoices, raises exceptions and prices them. Run ingest.py first.

    python3 reconcile.py [data folder] [database file]

Every amount is worked out here in whole US cents. Each dollar is counted under one exception only:
when two exceptions concern the same money, the second is raised at $0 and says where it is counted.
"""
import json
import sys
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from ingest import HERE, connect

# Assumptions to confirm with SwiftShip: the brief gives no penalty rates or tolerance.
PENALTY_PERCENT = {"Enterprise": 10, "Standard": 5}  # of order value, used when there is no refund claim yet
TOLERANCE_PERCENT = 2
STALLED_AFTER = timedelta(hours=48)

CATCH_LATE = "Warn on late shipments before the promised time"
CHASE = "Chase overdue and silent shipments every day"
# reason: (exception type, the fix that would stop it)
REASONS = {
    "LATE_DELIVERY": ("SLA_BREACH", CATCH_LATE),
    "OVERDUE": ("SLA_BREACH", CHASE),
    "NO_UPDATE_48H": ("STALLED_SHIPMENT", CHASE),
    "ABOVE_CONTRACT": ("BILLING_OVERCHARGE", "Check every invoice against the contracted rate"),
    "CANCELLED_SHIPMENT": ("BILLING_OVERCHARGE", "Block bills for cancelled shipments"),
    "DUPLICATE_INVOICE": ("BILLING_OVERCHARGE", "Block a second bill for the same shipment"),
    "NO_ORDER": ("ORPHAN_OR_CONFLICT", "Hold records that match no order"),
    "MOVED_AFTER_DELIVERY": ("ORPHAN_OR_CONFLICT", "Ask for proof of delivery when statuses disagree"),
    "CANCELLED_BUT_DELIVERED": ("ORPHAN_OR_CONFLICT", "Ask for proof of delivery when statuses disagree"),
    "CLAIM_WITHOUT_BREACH": ("ORPHAN_OR_CONFLICT", "Check refund claims against the delivery time"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS exceptions (
    exception_id  TEXT PRIMARY KEY,  -- same every run, so later notes can point at it
    type          TEXT NOT NULL CHECK (type IN
                  ('SLA_BREACH', 'BILLING_OVERCHARGE', 'STALLED_SHIPMENT', 'ORPHAN_OR_CONFLICT')),
    reason        TEXT NOT NULL,
    order_id      TEXT NOT NULL,
    invoice_id    TEXT,  -- NULL: not about one invoice
    carrier_code  TEXT,  -- NULL: no feed names the carrier
    customer_tier TEXT,  -- NULL: no such order
    amount_cents  INTEGER NOT NULL CHECK (amount_cents >= 0),
    detail        TEXT NOT NULL
) STRICT;
"""


def round_cents(value):
    return int(value.to_integral_value(ROUND_HALF_UP))


def usd(cents):
    return f"${cents / Decimal(100):,.2f}"


def find_exceptions(db, ref):
    as_of = ref["as_of"]
    stale = (datetime.fromisoformat(as_of) - STALLED_AFTER).strftime("%Y-%m-%dT%H:%M:%SZ")
    rates = {currency: Decimal(rate) for currency, rate in ref["usd_per_unit"].items()}
    found = []

    def add(reason, order_id, carrier, tier, cents, detail, invoice_id=None):
        found.append((f"{reason}:{invoice_id or order_id}", REASONS[reason][0], reason, order_id, invoice_id,
                      carrier, tier, cents, detail))

    events, charges, claims = defaultdict(list), defaultdict(list), defaultdict(list)
    for order_id, status, time, carrier in db.execute(
            "SELECT order_id, status, event_time, carrier_code FROM tracking_events ORDER BY event_time, event_id"):
        events[order_id].append((status, time, carrier))
    for order_id, invoice_id, kind, cents, currency, carrier in db.execute(
            "SELECT order_id, invoice_id, type, amount_cents, currency, carrier_code FROM invoices "
            "ORDER BY invoice_date, invoice_id"):
        rows = charges if kind == "CARRIER_CHARGE" else claims
        rows[order_id].append((invoice_id, round_cents(cents * rates[currency]), carrier))

    orders = db.execute("SELECT order_id, customer_tier, carrier_code, order_status, promised_at, order_value_cents, "
                        "contracted_rate_cents FROM orders ORDER BY order_id").fetchall()
    for order_id, tier, carrier, status, promised, value, contracted in orders:
        steps, bills, asks = events.get(order_id, []), charges.get(order_id, []), claims.get(order_id, [])
        # The ERP sometimes leaves the carrier blank; tracking and invoices still name it.
        carrier = carrier or next((c for *_, c in steps + bills if c), None)
        active = status == "ACTIVE"
        delivered = next((time for step, time, _ in steps if step == "Delivered"), None)
        claimed = sum(cents for _, cents, _ in asks)
        penalty = round_cents(Decimal(value * PENALTY_PERCENT[tier]) / 100)

        late = active and (delivered or as_of) > promised
        if late:
            cost = claimed if asks else penalty
            basis = "customer's refund claim" if asks else f"{PENALTY_PERCENT[tier]}% of {usd(value)} order value"
            what = f"delivered {delivered}" if delivered else f"still not delivered at {as_of}"
            add("LATE_DELIVERY" if delivered else "OVERDUE", order_id, carrier, tier, cost,
                f"Promised {promised}, {what}. {usd(cost)} = {basis}.")
        else:
            for invoice_id, cents, _ in asks:
                add("CLAIM_WITHOUT_BREACH", order_id, carrier, tier, cents,
                    f"Refund of {usd(cents)} claimed, but the order did not miss its promise.", invoice_id)

        if active and not delivered and steps and steps[-1][1] < stale:
            note = "Penalty already counted under the SLA breach." if late else f"{usd(penalty)} penalty if it misses {promised}."
            add("NO_UPDATE_48H", order_id, carrier, tier, 0 if late else penalty,
                f"Last update: {steps[-1][0]} at {steps[-1][1]}. {note}")

        overcharged = 0
        for i, (invoice_id, cents, _) in enumerate(bills):
            if not active:
                extra, reason = cents, "CANCELLED_SHIPMENT"
                detail = f"Billed {usd(cents)} for a cancelled order."
            elif i:
                extra, reason = cents, "DUPLICATE_INVOICE"
                detail = f"Billed {usd(cents)} again; {bills[0][0]} already covers this shipment."
            elif cents * 100 > contracted * (100 + TOLERANCE_PERCENT):
                extra, reason = cents - contracted, "ABOVE_CONTRACT"
                detail = f"Billed {usd(cents)}, contracted {usd(contracted)}: {usd(extra)} too much."
            else:
                continue
            overcharged += extra
            add(reason, order_id, carrier, tier, extra, detail, invoice_id)

        unproven = sum(cents for _, cents, _ in bills) - overcharged
        moved = next((s for s in steps if delivered and s[0] != "Delivered" and s[1] > delivered), None)
        if moved:
            add("MOVED_AFTER_DELIVERY", order_id, carrier, tier, unproven,
                f"Delivered at {delivered}, then {moved[0]} at {moved[1]}. {usd(unproven)} carrier charge is in doubt.")
        if not active and delivered:
            add("CANCELLED_BUT_DELIVERED", order_id, carrier, tier, unproven,
                f"Cancelled in the ERP, but the carrier says delivered at {delivered}. "
                "Any bill is already counted as a bill for a cancelled shipment.")

    known = {row[0] for row in orders}
    for order_id in sorted(set(events) - known):
        steps = events[order_id]
        bill = "Its bill is listed separately." if order_id in charges or order_id in claims else "No bill seen."
        add("NO_ORDER", order_id, next((c for *_, c in steps if c), None), None, 0,
            f"{len(steps)} tracking update(s), last {steps[-1][0]} at {steps[-1][1]}, but no such order. {bill}")
    for rows, what in ((charges, "carrier charge"), (claims, "refund claim")):
        for order_id in sorted(set(rows) - known):
            for invoice_id, cents, carrier in rows[order_id]:
                add("NO_ORDER", order_id, carrier, None, cents, f"{usd(cents)} {what}, but no such order.", invoice_id)
    return found


def reconcile(db, ref):
    """Rebuilds the exceptions table from scratch in one transaction."""
    db.execute(SCHEMA)
    found = find_exceptions(db, ref)
    with db:
        db.execute("DELETE FROM exceptions")
        db.executemany("INSERT INTO exceptions VALUES (?,?,?,?,?,?,?,?,?)", found)


def summary(db):
    """Each breakdown is a list of (name, exceptions, cents), largest first."""
    def by(column):
        return db.execute(f"SELECT {column}, count(*), sum(amount_cents) FROM exceptions "
                          "GROUP BY 1 ORDER BY 3 DESC, 1").fetchall()

    fixes = defaultdict(lambda: [0, 0])
    for reason, count, cents in by("reason"):
        fixes[REASONS[reason][1]][0] += count
        fixes[REASONS[reason][1]][1] += cents
    return {"total_cents": db.execute("SELECT coalesce(sum(amount_cents), 0) FROM exceptions").fetchone()[0],
            "by_type": by("type"), "by_carrier": by("coalesce(carrier_code, 'UNKNOWN')"),
            "by_fix": sorted(((fix, n, cents) for fix, (n, cents) in fixes.items()), key=lambda r: (-r[2], r[0]))}


def main(folder=HERE / "data/seed", database=HERE / "swiftship.db"):
    ref = json.loads((Path(folder) / "reference.json").read_text(encoding="utf-8"))
    with closing(connect(database)) as db:
        if not db.execute("SELECT count(*) FROM orders").fetchone()[0]:
            sys.exit("No orders loaded, so there is nothing to check. Run ingest.py first.")
        reconcile(db, ref)
        s = summary(db)
    print(f"Total at risk: {usd(s['total_cents'])}")
    for title, rows in (("By type", s["by_type"]), ("By carrier", s["by_carrier"]),
                        ("Top 3 fixes", s["by_fix"][:3])):
        print(f"\n{title}")
        for name, count, cents in rows:
            print(f"  {name:50} {count:3} {usd(cents):>12}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
