"""Writes a short explanation and the emails for every order with a problem. The dashboard shows them.

The wording is fixed for each kind of problem; code fills in the IDs, amounts and times from that order's own records.
Nothing is sent: a person reads each email in the dashboard and sends it.
"""
import hashlib
import json
from datetime import datetime

from diagnose import billed, clock, load_order
from reconcile import usd

SIGNED = "SwiftShip Logistics, Operations"
STATUS = {"PickedUp": "picked up", "InTransit": "in transit", "OutForDelivery": "out for delivery",
          "Delayed": "delayed", "Delivered": "delivered"}

# reason: (what is wrong, what we ask the carrier). None: the carrier gets no email about it.
CARRIER = {
    "OVERDUE": ("It is past its promised time and not delivered.", "tell us where the parcel is and when it will be delivered"),
    "NO_UPDATE_48H": ("We have had no tracking update for more than 48 hours.", "send us the missing tracking updates"),
    "ABOVE_CONTRACT": ("The invoice is above the contracted rate.", "issue a credit note for the difference"),
    "CANCELLED_SHIPMENT": ("We were billed for an order that is cancelled.", "send proof of pickup with its time, or a credit note if there was none"),
    "DUPLICATE_INVOICE": ("We were billed more than once for the same shipment.", "cancel the second invoice"),
    "MOVED_AFTER_DELIVERY": ("Tracking shows movement after the parcel was marked delivered.", "send proof of delivery and explain the later update"),
    "CANCELLED_BUT_DELIVERED": ("The order is cancelled, but tracking says it was delivered.", "send proof of delivery"),
    "NO_ORDER": ("This order number is not in our system.", "send us the correct order number or the shipping label"),
    "LATE_DELIVERY": None,
    "CLAIM_WITHOUT_BREACH": None,
}
CUSTOMER = {
    "LATE_DELIVERY": ("arrived late", "Your order arrived later than we promised. We are sorry."),
    "OVERDUE": ("is late", "Your order has not arrived and is past its promised time. We are sorry."),
    "NO_UPDATE_48H": ("has had no recent update", "The carrier has sent no update on your order for more than 48 hours."),
}
WHY = {
    "LATE_DELIVERY": "It was delivered after the promised time. Nobody is alerted when an order due soon is not yet out for delivery.",
    "OVERDUE": "It passed its promised time without being delivered, and nothing compares tracking with that time.",
    "NO_UPDATE_48H": "The carrier stopped sending updates, and a missing update raises no alarm.",
    "ABOVE_CONTRACT": "The invoice is above the contracted rate, and invoices are not checked against it.",
    "CANCELLED_SHIPMENT": "Billing does not check whether an order is cancelled before accepting an invoice.",
    "DUPLICATE_INVOICE": "Nothing checks whether a shipment has already been billed.",
    "MOVED_AFTER_DELIVERY": "Tracking shows movement after delivery, so the delivery is in doubt. Nothing checks for updates that contradict each other.",
    "CANCELLED_BUT_DELIVERED": "The cancellation is recorded only in the order system, and the carrier delivered it.",
    "NO_ORDER": "A carrier record names an order that is not in the order system. Carrier records are not checked against the order list when they arrive.",
    "CLAIM_WITHOUT_BREACH": "A refund was claimed, but the order did not miss its promised time.",
}


def length(start, end):
    hours = int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() // 3600)
    return f"{hours} hours" if hours < 48 else f"{hours // 24} days"


def find_cases(db, ref):
    """{order: its reasons, carrier, and the only facts each text may use}. The customer's leave out all our costs."""
    cases = {}
    for (order_id,) in db.execute("SELECT DISTINCT order_id FROM exceptions ORDER BY 1").fetchall():
        rows = db.execute("SELECT reason, amount_cents, carrier_code FROM exceptions WHERE order_id = ? "
                          "ORDER BY amount_cents DESC, exception_id", (order_id,)).fetchall()
        order, reasons = load_order(db, ref, order_id), list(dict.fromkeys(r[0] for r in rows))
        carrier = next((r[2] for r in rows if r[2]), None) or "the carrier"
        delivered = next((t for s, t in order["events"] if s == "Delivered"), None)

        shared = [f"Order: {order_id}", f"Carrier: {carrier}"]
        if order["promised"]:
            shared.append(f"Promised by: {clock(order['promised'])}")
        shared += [f"Tracking: {STATUS[s]} on {clock(t)}" for s, t in order["events"]] or ["Tracking: none received"]
        if "LATE_DELIVERY" in reasons or "OVERDUE" in reasons:
            shared.append(f"{'Delivered late by' if delivered else 'Not delivered. Late so far by'}: "
                          f"{length(order['promised'], delivered or ref['as_of'])}, as of {clock(ref['as_of'])}")

        bills = [f"Invoice: {i['id']} dated {clock(i['date'])}, {billed(i)}"
                 for i in order["invoices"] if i["kind"] == "CARRIER_CHARGE"]
        if order["contracted"] is not None and bills:
            bills.append(f"Contracted rate: {usd(order['contracted'])}")
        bills += [f"Billed above contract by: {usd(cents)}" for reason, cents, _ in rows if reason == "ABOVE_CONTRACT"]
        if order["status"] == "CANCELLED":
            bills.append("Order status: cancelled. The time of cancellation is not known")

        facts = {}
        if any(CARRIER[r] for r in reasons):
            facts["carrier"] = shared + bills + [f"Problem: {CARRIER[r][0]} Ask them to: {CARRIER[r][1]}"
                                                 for r in reasons if CARRIER[r]]
        if any(r in CUSTOMER for r in reasons):
            facts["customer"] = shared + [f"Problem: {CUSTOMER[r][1]}" for r in reasons if r in CUSTOMER]
        cases[order_id] = {"order": order_id, "carrier": carrier, "reasons": reasons, "delivered": bool(delivered), "facts": facts}
    return cases


def template(case):
    order_id, facts = case["order"], case["facts"]
    draft = {"diagnosis": " ".join(WHY[r] for r in case["reasons"])}

    def lines(who):
        return "\n".join(f"- {f}" for f in facts[who] if not f.startswith(("Order: ", "Problem: ")))

    if "carrier" in facts:
        known = [CARRIER[r] for r in case["reasons"] if CARRIER[r]]
        draft["carrier"] = {"subject": f"Order {order_id}: please check and reply", "body":
                            f"Hello,\n\nWe need your help with order {order_id}. {' '.join(k[0] for k in known)}\n\n"
                            f"Our records show:\n{lines('carrier')}\n\nPlease {'; and '.join(k[1] for k in known)}.\n\n"
                            f"Thank you,\n{SIGNED}"}
    if "customer" in facts:
        known = [CUSTOMER[r] for r in case["reasons"] if r in CUSTOMER]
        after = ("If anything is wrong with the delivery, please reply to this email." if case["delivered"] else
                 f"We are asking {case['carrier']} where it is, and will write to you when we have an answer.")
        draft["customer"] = {"subject": f"Your order {order_id} {known[0][0]}", "body":
                             f"Hello,\n\n{' '.join(k[1] for k in known)}\n\nWhat we know about order {order_id}:\n"
                             f"{lines('customer')}\n\n{after}\n\nThank you,\n{SIGNED}"}
    return draft


def write_all(cases):
    """The page uses facts_id to tell whether an email someone has edited still fits the records."""
    return {order_id: {**template(case), "facts_id": hashlib.sha256(json.dumps(case["facts"]).encode()).hexdigest()[:16]}
            for order_id, case in cases.items()}
