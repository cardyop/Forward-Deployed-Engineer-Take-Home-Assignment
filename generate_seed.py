"""Builds SwiftShip's messy seed data. Same output every run: python3 generate_seed.py"""
import csv
import json
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

START = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
AS_OF = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)  # "now" for the dataset, so results never drift
IST = timezone(timedelta(hours=5, minutes=30))
CARRIERS = ["FASTFR", "ROADRN", "SKYHAU", "METROX"]
USD_PER_UNIT = {"USD": "1", "EUR": "1.10", "INR": "0.0115"}  # assumed fixed rates
SYMBOL = {"USD": "$", "EUR": "€", "INR": "₹"}

# Which order gets which problem (1005 means SO-1005).
LATE = {1005: 7, 1012: 30, 1018: 12, 1024: 26, 1031: 40, 1037: 18, 1043: 9, 1049: 34}  # hours late
STALLED_OVERDUE = [1015, 1028, 1040]
STALLED = [*STALLED_OVERDUE, 1058]
OVERDUE_MOVING = {1052: "Delayed", 1055: "InTransit"}
ON_THE_WAY = [1053, 1054, 1056, 1057, 1059, 1060]
CANCELLED = [1009, 1033, 1046]
CANCELLED_BUT_DELIVERED = 1046
MOVED_AFTER_DELIVERY = 1021
OVERCHARGE = {1003: "1.18", 1007: "1.35", 1019: "1.10", 1026: "1.25", 1034: "1.42", 1048: "1.08"}
WITHIN_TOLERANCE = {1011: "1.01", 1029: "1.015"}  # must NOT be flagged at a 2% tolerance
BILLED_TWICE = [1014, 1036]  # second invoice number, same shipment
REPEATED_INVOICE_ROW = [1022, 1041]  # same invoice number, exact repeat
REPEATED_ORDER_ROW = [1004, 1017, 1030, 1044]
NO_CARRIER = [1008, 1023, 1039, 1051]
OUT_OF_ORDER = [1002, 1010, 1020, 1032, 1045]
REPEATED_WEBHOOK = [1001, 1006, 1013, 1025, 1035, 1047]
REFUND_CLAIMS = [1012, 1024, 1031, 1037, 1049]


def oid(n):
    return f"SO-{n}"


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def messy_date(t, n):
    """Slash dates are DD/MM/YYYY. Dates with no timezone are UTC."""
    return [iso(t), t.strftime("%d/%m/%Y %H:%M"), t.strftime("%d-%b-%Y %H:%M"),
            t.astimezone(IST).isoformat()][n % 4]


def messy_amount(usd, currency, n):
    amount = (usd / Decimal(USD_PER_UNIT[currency])).quantize(Decimal("0.01"))
    text = f"{amount:.2f}".replace(".", ",") if currency == "EUR" else f"{amount:,.2f}"
    return SYMBOL[currency] + text if n % 3 == 0 else text


def build_orders(rng):
    orders = {}
    for i in range(60):
        n = 1001 + i
        tier = "Enterprise" if n % 5 in (0, 2) else "Standard"
        days = 3 if tier == "Enterprise" or n in OVERDUE_MOVING else 5
        if n in ON_THE_WAY or n == 1058:
            days = 7
        created = START + timedelta(hours=10 * i)
        orders[n] = {"created": created, "promised": created + timedelta(days=days), "tier": tier,
                     "carrier": CARRIERS[i % 4], "value": Decimal(rng.randrange(80000, 900000)) / 100,
                     "rate": Decimal(rng.randrange(12000, 60000)) / 100}
    return orders


def order_rows(orders):
    rows = []
    for n, o in orders.items():
        row = {"order_id": oid(n), "customer_tier": o["tier"],
               "carrier_code": "" if n in NO_CARRIER else o["carrier"],
               "order_status": "CANCELLED" if n in CANCELLED else "ACTIVE",
               "created_at": messy_date(o["created"], n), "promised_at": messy_date(o["promised"], n),
               "order_value_usd": f"{o['value']:.2f}", "contracted_rate_usd": f"{o['rate']:.2f}"}
        rows.append(row)
        if n in REPEATED_ORDER_ROW:
            rows.append(row | {"order_id": " so-1017 "} if n == 1017 else row)
    base = rows[0]
    rows.insert(20, base | {"order_id": "SO-1061", "promised_at": "31/02/2026 09:00"})
    rows.insert(41, base | {"order_id": "SO-1062", "order_value_usd": "N/A"})
    rows.append(base | {"order_id": ""})
    return rows


def journey(n, o):
    """The (status, time) steps this order really went through."""
    if n in CANCELLED and n != CANCELLED_BUT_DELIVERED:
        return []
    steps = [("PickedUp", o["created"] + timedelta(hours=6)), ("InTransit", o["created"] + timedelta(hours=18))]
    if n in STALLED:
        return steps
    if n in OVERDUE_MOVING:
        return steps + [(OVERDUE_MOVING[n], AS_OF - timedelta(hours=9))]
    if n in ON_THE_WAY:
        return steps + [("InTransit", AS_OF - timedelta(hours=10))]
    if n in LATE:
        steps.append(("Delayed", o["promised"] - timedelta(hours=2)))
        delivered = o["promised"] + timedelta(hours=LATE[n])
    else:
        delivered = o["promised"] - timedelta(hours=10)
    steps += [("OutForDelivery", delivered - timedelta(hours=6)), ("Delivered", delivered)]
    if n == MOVED_AFTER_DELIVERY:
        steps.append(("InTransit", delivered + timedelta(hours=20)))
    return steps


def build_events(orders):
    arrivals, repeated = [], []  # arrivals: (time received, event)

    def add(order_id, carrier, status, at, delay=timedelta(minutes=2)):
        event = {"event_id": f"EVT-{len(arrivals) + 1:04d}", "order_id": order_id, "carrier_code": carrier,
                 "status": status, "event_time": int(at.timestamp()) if carrier == "ROADRN" else iso(at)}
        arrivals.append((at + delay, event))
        return event

    for n, o in orders.items():
        for status, at in journey(n, o):
            # An out-of-order journey: "out for delivery" reaches us after "delivered".
            late = n in OUT_OF_ORDER and status == "OutForDelivery"
            event = add(oid(n), o["carrier"], status, at, timedelta(hours=8 if late else 0, minutes=2))
            if n in REPEATED_WEBHOOK and status == "InTransit":
                repeated.append((at + timedelta(hours=3), event))
    for i, order_id in enumerate(["SO-9001", "SO-9002", "SO-9003"]):
        add(order_id, CARRIERS[i], "InTransit", START + timedelta(days=4 + 6 * i))
    bad = [add("SO-1016", "SKYHAU", "InTransit", START + timedelta(days=8)) | {"event_time": "yesterday-ish"},
           add("SO-1027", "SKYHAU", "Teleported", START + timedelta(days=13)),
           add(None, "METROX", "PickedUp", START + timedelta(days=18))]
    by_id = {e["event_id"]: e for e in bad}
    arrivals = [(t, by_id.get(e["event_id"], e)) for t, e in arrivals] + repeated
    arrivals.sort(key=lambda a: a[0])
    events = [e for _, e in arrivals]
    events.insert(100, '{"event_id": "EVT-CUT", "order_id": "SO-10')  # webhook body cut off mid-send
    return events, sorted(e["event_id"] for _, e in repeated), sorted(by_id)


def build_invoices(orders):
    rows = []

    def add(order_id, carrier, usd, at, currency="USD", kind="CARRIER_CHARGE", override=None):
        k = len(rows) + 1
        rows.append({"invoice_id": f"INV-{5000 + k}", "order_id": order_id, "carrier_code": carrier, "type": kind,
                     "amount": messy_amount(usd, currency, k), "currency": currency,
                     "invoice_date": messy_date(at, k)} | (override or {}))
        return rows[-1]

    repeats = []
    for n, o in orders.items():
        if n in ON_THE_WAY or n in OVERDUE_MOVING or n == 1058:
            continue  # not billed yet
        currency = {1: "EUR", 4: "INR"}.get(n % 6, "USD")
        usd = o["rate"] * Decimal(OVERCHARGE.get(n) or WITHIN_TOLERANCE.get(n) or 1)
        billed = o["created"] + timedelta(days=4)
        row = add(oid(n), o["carrier"], usd, billed, currency)
        if n in BILLED_TWICE:
            add(oid(n), o["carrier"], usd, billed + timedelta(days=2), currency)
        if n in REPEATED_INVOICE_ROW:
            repeats.append(row)
    for n in REFUND_CLAIMS:
        o = orders[n]
        add(oid(n), o["carrier"], o["value"] / 10, o["promised"] + timedelta(days=1), kind="CUSTOMER_REFUND_CLAIM")
    for i, order_id in enumerate(["SO-9101", "SO-9102"]):
        add(order_id, CARRIERS[i], Decimal("245.50") + 60 * i, START + timedelta(days=9 + 5 * i))
    at = AS_OF - timedelta(days=1)
    bad = [add("SO-1053", "FASTFR", Decimal(300), at, override={"amount": "TBD"}),
           add("SO-1054", "ROADRN", Decimal(300), at, override={"currency": "XYZ"}),
           add("", "SKYHAU", Decimal(300), at)]
    return rows + repeats, [b["invoice_id"] for b in bad]


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, data):
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def generate(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    orders = build_orders(random.Random(2026))
    events, repeated_events, bad_events = build_events(orders)
    invoices, bad_invoices = build_invoices(orders)
    write_csv(out / "erp_orders.csv", order_rows(orders))
    write_json(out / "carrier_events.json", events)
    write_csv(out / "invoices.csv", invoices)
    write_json(out / "reference.json", {"as_of": iso(AS_OF), "usd_per_unit": USD_PER_UNIT})
    # For tests and checking only. The pipeline must never read this file.
    write_json(out / "answer_key.json", {
        "duplicate_events": repeated_events,
        "out_of_order_orders": [oid(n) for n in OUT_OF_ORDER],
        "orphan_event_orders": ["SO-9001", "SO-9002", "SO-9003"],
        "orphan_invoice_orders": ["SO-9101", "SO-9102"],
        "duplicate_order_rows": [oid(n) for n in REPEATED_ORDER_ROW],
        "missing_carrier": [oid(n) for n in NO_CARRIER],
        "repeated_invoice_rows": [oid(n) for n in REPEATED_INVOICE_ROW],
        "unreadable_orders": ["SO-1061", "SO-1062", ""],
        "unreadable_events": bad_events,
        "cut_off_webhooks": 1,
        "unreadable_invoices": bad_invoices,
        "late_delivered": [oid(n) for n in LATE],
        "overdue_undelivered": [oid(n) for n in [*STALLED_OVERDUE, *OVERDUE_MOVING]],
        "stalled": [oid(n) for n in STALLED],
        "overcharged": [oid(n) for n in OVERCHARGE],
        "within_tolerance": [oid(n) for n in WITHIN_TOLERANCE],
        "billed_cancelled": [oid(n) for n in CANCELLED],
        "duplicate_invoice": [oid(n) for n in BILLED_TWICE],
        "contradictory_status": [oid(MOVED_AFTER_DELIVERY), oid(CANCELLED_BUT_DELIVERED)],
    })


if __name__ == "__main__":
    generate(Path(__file__).parent / "data/seed")
