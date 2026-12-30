# Root causes of the top 3 problems

Based on data up to 28 December 2026, 12:00 UTC. Every figure comes from the database.

These are the largest single exceptions behind the three fixes worth the most money. All three share one cause: the order, tracking and billing systems are not connected, so a problem visible in one never reaches the people using the others.

| Problem | Order | Carrier | At risk | Billed | Contracted |
|---|---|---|---|---|---|
| Overdue, carrier went silent | SO-1015 | SKYHAU | $798.46 | EUR 401.19 ($441.31) | $441.31 |
| Delivered late | SO-1005 | FASTFR | $731.67 | $484.74 | $484.74 |
| Billed after cancellation | SO-1046 | ROADRN | $590.09 | $590.09 | $590.09, but cancelled |

By amount alone, SO-1052 would also be in the top 3, at $787.06. It is another overdue shipment, so the daily chase covers it too.

## 1. SO-1015: the carrier went silent and nobody chased it

- PickedUp: 7 December 2026, 10:00 UTC
- InTransit: 7 December 2026, 22:00 UTC
- **Promised: 10 December 2026, 04:00 UTC. Still not delivered, 18 days later.**

**Root cause:** SKYHAU sent no update after "in transit", and nothing compares tracking with the promised time. A missing update raises no alarm, so the promise passed unnoticed.

**Billing:** SKYHAU still invoiced SO-1015 on 11 December 2026 (INV-5016): EUR 401.19 ($441.31) against $441.31 contracted. The rate is right, but the delivery is unproven. Hold payment until it is.

**Cost:** SO-1015 puts $798.46 at risk, which is 10% of its $7,984.61 order value. SwiftShip must confirm that rate.

**Not known:** where the parcel is, or whether it is lost.

## 2. SO-1005: the delay warning came too late to act on

- PickedUp: 3 December 2026, 06:00 UTC
- InTransit: 3 December 2026, 18:00 UTC
- Delayed: 5 December 2026, 22:00 UTC
- OutForDelivery: 6 December 2026, 01:00 UTC
- Delivered: 6 December 2026, 07:00 UTC
- **Promised: 6 December 2026, 00:00 UTC. Delivered 7 hours late.**

**Root cause:** FASTFR reported the delay only 2 hours before the promised time, after 52 hours with no update. Nobody was alerted that an Enterprise order due that night had not gone out for delivery.

**Billing:** no overcharge on SO-1005. INV-5005 is $484.74 against $484.74 contracted. The loss is the late penalty, not the bill.

**Cost:** SO-1005 puts $731.67 at risk, which is 10% of its $7,316.73 order value. SwiftShip must confirm that rate.

**Not known:** why the parcel was held up. The tracking feed gives no reason.

## 3. SO-1046: a cancelled order was shipped, delivered and billed

- PickedUp: 20 December 2026, 08:00 UTC
- InTransit: 20 December 2026, 20:00 UTC
- OutForDelivery: 24 December 2026, 10:00 UTC
- Delivered: 24 December 2026, 16:00 UTC
- **The order system says: cancelled.**

**Root cause:** the cancellation is recorded only in the order system. The carrier kept moving the parcel, and billing does not check order status before accepting an invoice.

**Billing:** INV-5048 for SO-1046, dated 24 December 2026, 02:00 UTC, is $590.09. The contracted rate was also $590.09, so a check on price alone would pass it.

**Not known:** when SO-1046 was cancelled, because the order export has no cancellation time. If it was after pickup, ROADRN may be owed the money. Find that out before disputing it.

## What to do first

| Fix | Exceptions | Worth up to |
|---|---|---|
| Warn on late shipments before the promised time | 8 | $3,897.77 |
| Chase overdue and silent shipments every day | 9 | $3,418.46 |
| Block bills for cancelled shipments | 3 | $1,577.83 |

**Start with one check:** 12 hours before each promised time, list every shipment not yet out for delivery. Of 50 orders already due, 13 missed their promise. This check would have listed 13 of them, with 0 false alarms. This is a small sample, so expect more false alarms on live data.
