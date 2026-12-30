"""Writes the root causes and the two emails from the database, then checks every figure in them.

    python3 diagnose.py        run ingest.py and reconcile.py first

No LLM is used. A file already in reports/ is never overwritten, so it is safe to edit by hand: it is only
checked. Delete it to have it written again.
"""
import json
import re
import sys
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ingest import HERE, connect
from reconcile import CATCH_LATE, CHASE, REASONS, round_cents, summary, usd

REPORTS = HERE / "reports"
OUT_FOR_DELIVERY_BY = timedelta(hours=12)  # before the promised time
DISPUTED = ("SO-1009", "SO-1033")


def day(when):
    return f"{when.day} {when:%B %Y}"


def clock(text):
    when = datetime.fromisoformat(text)
    return f"{day(when)}, {when:%H:%M} UTC"


def need(true, claim):
    """The wording below is about specific orders. If the data stops supporting it, refuse to write it."""
    if not true:
        sys.exit(f"The data no longer supports this statement, so nothing was written: {claim}")


def load_order(db, ref, order_id):
    """One order with its tracking, carrier bills in US cents, and exceptions."""
    row = db.execute("SELECT customer_tier, carrier_code, order_status, promised_at, order_value_cents, "
                     "contracted_rate_cents, created_at FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    order = dict(zip(("tier", "carrier", "status", "promised", "value", "contracted", "created"), row or [None] * 7))
    order["events"] = db.execute("SELECT status, event_time FROM tracking_events WHERE order_id = ? "
                                 "ORDER BY event_time, event_id", (order_id,)).fetchall()
    order["invoices"] = [
        {"id": i, "kind": kind, "cents": cents, "currency": currency, "date": date,
         "usd": round_cents(cents * Decimal(ref["usd_per_unit"][currency]))}
        for i, kind, cents, currency, date in db.execute(
            "SELECT invoice_id, type, amount_cents, currency, invoice_date FROM invoices WHERE order_id = ? "
            "ORDER BY invoice_date, invoice_id", (order_id,))]
    order["exceptions"] = dict(db.execute(
        "SELECT reason, amount_cents FROM exceptions WHERE order_id = ? ORDER BY amount_cents", (order_id,)))
    return order


def only_bill(order, order_id):
    bills = [i for i in order["invoices"] if i["kind"] == "CARRIER_CHARGE"]
    need(len(bills) == 1, f"{order_id} has exactly one carrier bill")
    return bills[0]


def billed(invoice):
    """The amount as the carrier wrote it, plus US dollars if that was another currency."""
    if invoice["currency"] == "USD":
        return usd(invoice["usd"])
    return f"{invoice['currency']} {invoice['cents'] / Decimal(100):,.2f} ({usd(invoice['usd'])})"


def early_warning(db, as_of):
    """Of the orders already past their promised time: how many missed it, how many a check would have flagged."""
    missed = {r[0] for r in db.execute("SELECT order_id FROM exceptions WHERE type = 'SLA_BREACH'")}
    due, flagged = set(), set()
    for order_id, promised, out in db.execute(
            "SELECT order_id, promised_at, (SELECT min(event_time) FROM tracking_events e WHERE e.order_id = o.order_id "
            "AND status IN ('OutForDelivery', 'Delivered')) FROM orders o WHERE order_status = 'ACTIVE' "
            "AND promised_at < ?", (as_of,)):
        due.add(order_id)
        if not out or datetime.fromisoformat(out) > datetime.fromisoformat(promised) - OUT_FOR_DELIVERY_BY:
            flagged.add(order_id)
    return {"due": len(due), "missed": len(missed), "caught": len(missed & flagged), "false": len(flagged - missed)}


def disputed_cents(db, ref):
    return sum(only_bill(load_order(db, ref, o), o)["usd"] for o in DISPUTED)


def timeline(order):
    return "\n".join(f"- {status}: {clock(time)}" for status, time in order["events"])


def write_diagnosis(db, ref):
    as_of = ref["as_of"]
    silent, late, cancelled = (load_order(db, ref, o) for o in ("SO-1015", "SO-1005", "SO-1046"))
    fixes = {fix: (count, cents) for fix, count, cents in summary(db)["by_fix"]}
    blocked = REASONS["CANCELLED_SHIPMENT"][1]
    need(set(list(fixes)[:3]) == {CATCH_LATE, CHASE, blocked}, "these are the three most valuable fixes")
    for order_id, reason in (("SO-1015", "OVERDUE"), ("SO-1005", "LATE_DELIVERY"), ("SO-1046", "CANCELLED_SHIPMENT")):
        top = db.execute("SELECT order_id FROM exceptions WHERE reason = ? ORDER BY amount_cents DESC", (reason,)).fetchone()
        need(top == (order_id,), f"{order_id} is the largest {reason}")
    bills = [only_bill(o, i) for o, i in ((silent, "SO-1015"), (late, "SO-1005"), (cancelled, "SO-1046"))]
    for order, bill in zip((silent, late, cancelled), bills):
        need(bill["usd"] == order["contracted"], f"{bill['id']} matches the contracted rate")
    need([s for s, _ in silent["events"]] == ["PickedUp", "InTransit"], "SO-1015 went silent after InTransit")
    need([s for s, _ in late["events"]][2:] == ["Delayed", "OutForDelivery", "Delivered"], "SO-1005 was delayed, then delivered")
    need(cancelled["status"] == "CANCELLED" and cancelled["events"][-1][0] == "Delivered", "SO-1046 was cancelled but delivered")

    second, second_cents, reason = db.execute("SELECT order_id, amount_cents, reason FROM exceptions "
                                              "ORDER BY amount_cents DESC LIMIT 1 OFFSET 1").fetchone()
    need(reason == "OVERDUE", "the second largest exception is an overdue shipment")
    promised = datetime.fromisoformat(late["promised"])
    warned = datetime.fromisoformat(late["events"][2][1])
    quiet = warned - datetime.fromisoformat(late["events"][1][1])
    overdue_days = (datetime.fromisoformat(as_of) - datetime.fromisoformat(silent["promised"])).days
    late_hours = (datetime.fromisoformat(late["events"][-1][1]) - promised) // timedelta(hours=1)
    check = early_warning(db, as_of)

    return f"""# Root causes of the top 3 problems

Based on data up to {clock(as_of)}. Every figure comes from the database.

These are the largest single exceptions behind the three fixes worth the most money. All three share one cause: the order, tracking and billing systems are not connected, so a problem visible in one never reaches the people using the others.

| Problem | Order | Carrier | At risk | Billed | Contracted |
|---|---|---|---|---|---|
| Overdue, carrier went silent | SO-1015 | {silent["carrier"]} | {usd(silent["exceptions"]["OVERDUE"])} | {billed(bills[0])} | {usd(silent["contracted"])} |
| Delivered late | SO-1005 | {late["carrier"]} | {usd(late["exceptions"]["LATE_DELIVERY"])} | {billed(bills[1])} | {usd(late["contracted"])} |
| Billed after cancellation | SO-1046 | {cancelled["carrier"]} | {usd(cancelled["exceptions"]["CANCELLED_SHIPMENT"])} | {billed(bills[2])} | {usd(cancelled["contracted"])}, but cancelled |

By amount alone, {second} would also be in the top 3, at {usd(second_cents)}. It is another overdue shipment, so the daily chase covers it too.

## 1. SO-1015: the carrier went silent and nobody chased it

{timeline(silent)}
- **Promised: {clock(silent["promised"])}. Still not delivered, {overdue_days} days later.**

**Root cause:** {silent["carrier"]} sent no update after "in transit", and nothing compares tracking with the promised time. A missing update raises no alarm, so the promise passed unnoticed.

**Billing:** {silent["carrier"]} still invoiced SO-1015 on {day(datetime.fromisoformat(bills[0]["date"]))} ({bills[0]["id"]}): {billed(bills[0])} against {usd(silent["contracted"])} contracted. The rate is right, but the delivery is unproven. Hold payment until it is.

**Cost:** SO-1015 puts {usd(silent["exceptions"]["OVERDUE"])} at risk, which is 10% of its {usd(silent["value"])} order value. SwiftShip must confirm that rate.

**Not known:** where the parcel is, or whether it is lost.

## 2. SO-1005: the delay warning came too late to act on

{timeline(late)}
- **Promised: {clock(late["promised"])}. Delivered {late_hours} hours late.**

**Root cause:** {late["carrier"]} reported the delay only {(promised - warned) // timedelta(hours=1)} hours before the promised time, after {quiet // timedelta(hours=1)} hours with no update. Nobody was alerted that an Enterprise order due that night had not gone out for delivery.

**Billing:** no overcharge on SO-1005. {bills[1]["id"]} is {billed(bills[1])} against {usd(late["contracted"])} contracted. The loss is the late penalty, not the bill.

**Cost:** SO-1005 puts {usd(late["exceptions"]["LATE_DELIVERY"])} at risk, which is 10% of its {usd(late["value"])} order value. SwiftShip must confirm that rate.

**Not known:** why the parcel was held up. The tracking feed gives no reason.

## 3. SO-1046: a cancelled order was shipped, delivered and billed

{timeline(cancelled)}
- **The order system says: cancelled.**

**Root cause:** the cancellation is recorded only in the order system. The carrier kept moving the parcel, and billing does not check order status before accepting an invoice.

**Billing:** {bills[2]["id"]} for SO-1046, dated {clock(bills[2]["date"])}, is {billed(bills[2])}. The contracted rate was also {usd(cancelled["contracted"])}, so a check on price alone would pass it.

**Not known:** when SO-1046 was cancelled, because the order export has no cancellation time. If it was after pickup, {cancelled["carrier"]} may be owed the money. Find that out before disputing it.

## What to do first

| Fix | Exceptions | Worth up to |
|---|---|---|
""" + "\n".join(f"| {fix} | {count} | {usd(cents)} |" for fix, (count, cents) in list(fixes.items())[:3]) + f"""

**Start with one check:** {OUT_FOR_DELIVERY_BY // timedelta(hours=1)} hours before each promised time, list every shipment not yet out for delivery. Of {check["due"]} orders already due, {check["missed"]} missed their promise. This check would have listed {check["caught"]} of them, with {check["false"]} false alarms. This is a small sample, so expect more false alarms on live data.
"""


def write_dispute(db, ref):
    orders = {o: load_order(db, ref, o) for o in DISPUTED}
    for order_id, order in orders.items():
        need(order["carrier"] == "FASTFR" and order["status"] == "CANCELLED" and not order["events"],
             f"{order_id} is a cancelled FASTFR order with no tracking")
    lines = "\n".join(
        f"| {bill['id']} | {o} | {day(datetime.fromisoformat(bill['date']))} | {billed(bill)} | "
        f"{usd(order['contracted'])} | {usd(bill['usd'])} |"
        for o, order in orders.items() for bill in [only_bill(order, o)])
    unknown = only_bill(load_order(db, ref, "SO-9101"), "SO-9101")
    need(not load_order(db, ref, "SO-9101")["status"], "SO-9101 is not in the order system")
    as_of = datetime.fromisoformat(ref["as_of"])
    return f"""**To:** FASTFR Billing
**From:** SwiftShip Logistics, Operations
**Subject:** Two invoices for cancelled orders in dispute, credit of {usd(disputed_cents(db, ref))} requested

Hello,

We are disputing two invoices for orders that were cancelled. We have no pickup, transit or delivery scan from you for either one.

| Invoice | Order | Invoice date | Billed | Contracted rate | Credit requested |
|---|---|---|---|---|---|
{lines}

**Total credit requested: {usd(disputed_cents(db, ref))}**

The amounts match our contracted rates. Our dispute is that no shipment took place, so no charge is due.

**Please do one of the following by {day(as_of + timedelta(days=7))}:**

1. Issue a credit note for both invoices, or
2. Send proof of pickup for each order, with the scan time and location.

We are holding payment on these two invoices until this is settled.

**One more invoice to identify:** {unknown["id"]} for {usd(unknown["usd"])} refers to order SO-9101, which is not in our system. Please send the correct order number or the shipping label. It is not part of the credit above.

Dollar amounts use {ref["usd_per_unit"]["EUR"]} US dollars per euro. If you credit in euros, please credit the original invoice amounts.

Thank you,
SwiftShip Logistics, Operations
"""


def write_update(db, ref):
    order = load_order(db, ref, "SO-1015")
    need(order["status"] == "ACTIVE" and "OVERDUE" in order["exceptions"] and order["events"][-1][0] == "InTransit",
         "SO-1015 is overdue and was last seen in transit")
    as_of = datetime.fromisoformat(ref["as_of"])
    return f"""**To:** Customer for order SO-1015
**From:** SwiftShip Logistics, Operations
**Subject:** Your order SO-1015 is late: what we know and what happens next

Hello,

Your order SO-1015 has not arrived, and we should have told you sooner. We are sorry.

**What we know**

- We promised SO-1015 by {clock(order["promised"])}.
- The carrier, {order["carrier"]}, collected SO-1015 on {clock(order["events"][0][1])}.
- Its last update on SO-1015 was "in transit" on {clock(order["events"][-1][1])}. We have heard nothing since.
- We do not know where the parcel is, and we will not guess.

**What happens next**

- **By {day(as_of + timedelta(days=1))}:** we get a confirmed location from {order["carrier"]} and email it to you, even if the answer is that they cannot find it.
- **By {day(as_of + timedelta(days=3))}:** if it is still not found, we treat it as lost and agree with you on a replacement or a refund for SO-1015, which has an order value of {usd(order["value"])}.
- **Late delivery credit:** if your agreement includes one, we will apply it. You do not need to file a claim.

**What we need from you:** if you need the goods by a certain date, reply with that date and we will plan around it.

Thank you for your patience,
SwiftShip Logistics, Operations
"""


def write_all(db, ref):
    return {"diagnosis.md": write_diagnosis(db, ref), "email_carrier_dispute.md": write_dispute(db, ref),
            "email_customer_update.md": write_update(db, ref)}


ID = re.compile(r"\b(?:SO|INV)-\d+\b")
MONEY = re.compile(r"(\$|€|₹|USD|EUR|INR)\s?(\d[\d,]*(?:\.\d+)?)")
CURRENCY = {"USD": "$", "€": "EUR", "₹": "INR"}  # other ways to write the same currency
TIME = re.compile(r"\d{1,2} [A-Z][a-z]+ \d{4}, \d{2}:\d{2} UTC")


def find_mismatches(db, ref, text):
    """Checks line by line: an amount or time must belong to an order or invoice named on the same line.

    A line that names none may only use the totals, and times of the order in the heading above it. This can't judge wording, such as billed and contracted swapped.
    """
    s = summary(db)
    totals = {("$", c) for c in (s["total_cents"], disputed_cents(db, ref),
                                 *(row[2] for name in ("by_type", "by_carrier", "by_fix") for row in s[name]))}
    problems, section = [], set()
    for number, line in enumerate(text.splitlines(), 1):
        def report(message):
            problems.append(f"line {number}: {message}")

        named, owners = set(), set()
        for found in sorted(set(ID.findall(line))):
            if found.startswith("INV"):
                owner = db.execute("SELECT order_id FROM invoices WHERE invoice_id = ?", (found,)).fetchone()
                owners |= {(found, owner[0])} if owner else set()
            else:
                owner = db.execute("SELECT 1 FROM orders WHERE order_id = :o UNION SELECT 1 FROM tracking_events "
                                   "WHERE order_id = :o UNION SELECT 1 FROM invoices WHERE order_id = :o",
                                   {"o": found}).fetchone()
                named.add(found)
            if not owner:
                report(f"{found} is not in the database")
        for invoice, owner in owners:
            if named and owner not in named:
                report(f"{invoice} belongs to {owner}")

        money, times = set(), {clock(ref["as_of"])}
        orders = named | {owner for _, owner in owners}
        if line.startswith("#"):
            section = named
        for order_id in orders or section:
            order = load_order(db, ref, order_id)
            if orders:
                money |= {("$", c) for c in (order["value"], order["contracted"])}
                money |= {pair for i in order["invoices"] for pair in (("$", i["usd"]), (i["currency"], i["cents"]))}
                money |= {("$", c) for c, in db.execute("SELECT amount_cents FROM exceptions WHERE order_id = ?", (order_id,))}
            times |= {clock(t) for t in (order["promised"], order["created"], *(t for _, t in order["events"]),
                                         *(i["date"] for i in order["invoices"])) if t}
        if not orders:
            money |= totals
        for symbol, amount in MONEY.findall(line):
            if (CURRENCY.get(symbol, symbol), Decimal(amount.replace(",", "")) * 100) not in money:
                report(f"{symbol}{' ' if symbol.isalpha() else ''}{amount} does not match {', '.join(sorted(orders)) or 'any total'}")
        for time in TIME.findall(line):
            if time not in times:
                report(f"{time} does not match {', '.join(sorted(orders)) or 'the data date'}")
    return problems


def save_and_check(db, ref, folder=REPORTS):
    """Writes the files that don't exist yet, then checks all of them as they are on disk."""
    folder.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, text in write_all(db, ref).items():
        path = folder / name
        if not path.exists():
            path.write_text(text, encoding="utf-8")
        results[name] = find_mismatches(db, ref, path.read_text(encoding="utf-8"))
    return results


def main():
    ref = json.loads((HERE / "data/seed/reference.json").read_text(encoding="utf-8"))
    with closing(connect(HERE / "swiftship.db")) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'exceptions'").fetchone():
            sys.exit("No exceptions found. Run ingest.py, then reconcile.py first.")
        results = save_and_check(db, ref)
    for name, problems in results.items():
        print(f"reports/{name}: " + ("every ID, amount and time matches" if not problems else "MISMATCH"))
        for problem in problems:
            print(f"  {problem}")
    return 1 if any(results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
