# customer handover

## opening

- Problems found 35
- Total risk of losses from the Problems found - $10,771.01
- Of 50 orders 13 missed their promise (around 26 percent)
- Action to be taken - listing parcels as "yet to be out for delivery", 12 hours before each promised time
- Next Decision - The penalty rates (10% Enterprise, 5% Standard) are assumptions. SwiftShip must confirm them.

---

## 1:- Cash Flow

| | Problem | cases | money-at-risk |
|---|---|---:|---:|
| I | Late/missing deliveries | 13 | $6,910.11 |
| II | Wrong bills | 11 | $2,733.77 |
| III | Contradicting/Records with no order | 7 | $721.01 |
| IV | Silent shipments for over 48 hours (3 of the 4 shipments are already counted as Late) | 4 | $406.12 |
| | **Total** | **35** | **$10,771.01** |

| | Valuable Fixes | cases | price worth |
|---|---|---:|---:|
| I | Warning on Late shipments before the promised time | 8 | $3,897.77 |
| II | Chasing overdue and Silent shipments every day | 9 | $3,418.46 |
| III | Blocking bills for cancelled shipments | 3 | $1,577.83 |
| | **83% of the Total** | **20** | **$8,894.06** |

- **Cause:** Order, tracking and billing system are not connected
- **Example:** Order no. SO-1015, SKYHAU, 18 days overdue, $798.46 at risk
- **Ready to claim:** $987.74 from FASTFR, billed for 2 cancelled orders
- **Savings:** $8,894.06 is the most that could be saved in a month, based on 28 days of test data.

---

## 2:- The First 30 Days

- **What's working** - Loading the three exported Files, finds and prices the Problems, quarantines bad records with reason
- **Need of addition** - live connections, automated daily runs, alerts

### timeline

| week | Work | Needs from SwiftShip |
|---|---|---|
| Week 1 | working the Problems list daily | One owner in operations, one in billing |
| Week 2 | orders arrive automatically | IT department: read-only order access, with cancellation time (missing today) |
| Week 3 | live tracking and invoices | IT department: tracking feed. billing: invoice access |
| Week 4 | Early warnings for late orders | operations: someone to act on them |
| | Hold bills for cancelled orders | billing: permission to hold payments |

---

## 3:- Runbook

### I. A carrier's tracking stops

1. Notice: If a file is missing, or one carrier has no updates
2. Checking the feed before chasing parcels (after 48 hours they will all look silent)
3. Ask the carrier for the missed updates
4. Check enterprise orders due in the next 24 hours by hand
5. Load the missed updates (loading twice is safe)
6. Suggestion:- not fixed in 4 hours (Escalate)

### II. Held-back records

1. Read each reason (today 10 records)
2. Many with one reason: the sender changed its format (calling them up)
3. A few: have them corrected at source and sent again
4. No guessing an amount or date. Once it is corrected, use "Fix and replay" on the dashboard, and it leaves the list by itself
5. Threshold: if over 10, or older than 2 days (Escalate)

---

## 4:- Measures for the next 30 days

| | Measures | now | suggested target |
|---|---|---|---|
| I. | Orders missing their promise | 26% (13 of 50) | under 15% |
| II. | Bills paid for cancelled or duplicate shipments | not tracked; $2,218.67 found | $0 |
| III. | Money credited back by carriers | $0; $987.74 (under claim) | $987.74 |
| IV. | Held-back records older than 2 days | Not tracked | 0 |
