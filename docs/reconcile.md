# Reconciliation and dollar impact (Part B)

Run `python3 ingest.py`, then `python3 reconcile.py`. Results go to the `exceptions` table and are rebuilt on every run.

## Rules

| Exception | Raised when | Dollar figure |
|---|---|---|
| SLA breach | Delivered after the promised time, or past it and not delivered. Tier is stored | The customer's refund claim if there is one, otherwise the penalty rate × order value |
| Billing overcharge | More than 2% above the contracted rate | The whole amount above the contracted rate |
| | Bill for a cancelled order, or a second bill for the same order | The whole bill |
| Stalled shipment | Still in transit, last update more than 48 hours ago | The penalty it would trigger. $0 if already late, because the SLA breach has it |
| Orphan or conflict | Tracking or bill with no order | The bill. $0 for tracking alone |
| | Moved after "Delivered", or delivered though cancelled | The carrier charge not already counted elsewhere |
| | Refund claimed for an order that was not late | The claim |

Every dollar is counted once, so the totals by type, by carrier and by fix all match.
If the ERP left the carrier blank, it is taken from tracking or the invoice.

## Assumptions to confirm with SwiftShip
- Penalty rates: 10% of order value for Enterprise, 5% for Standard.
- Overcharge tolerance: 2%. Stalled is measured from the dataset's fixed "now", 2026-12-28 12:00 UTC.
- The earliest invoice for a shipment is the real one; later ones are duplicates.

## Result on the seed data (1 to 28 December)
Total at risk: **$10,771.01** across 35 exceptions. This is lower than the $18,000 a month in the brief, which also
includes manual spreadsheet work and was an estimate; this data can't price staff time.

| Rank | Fix | Worth up to |
|---|---|---|
| 1 | Warn on late shipments before the promised time | $3,897.77 |
| 2 | Chase overdue and silent shipments every day | $3,418.46 |
| 3 | Block bills for cancelled shipments | $1,577.83 |
