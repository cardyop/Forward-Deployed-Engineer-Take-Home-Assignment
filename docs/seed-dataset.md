# Seed dataset (Part A, step 1)

`python3 generate_seed.py` rebuilds everything in `data/seed/`, identical every time. No packages needed.
Check it with `python3 -m unittest discover tests`.

| File | What it is |
|---|---|
| `erp_orders.csv` | ERP order export |
| `carrier_events.json` | Carrier webhooks, in the order they arrived |
| `invoices.csv` | Carrier charges and customer refund claims |
| `reference.json` | The dataset's "now" and the exchange rates |
| `answer_key.json` | Every planted fault, by ID. For tests only; the pipeline must never read it |

## Faults planted
- **The four from the brief:** repeated webhooks with the same event ID, events out of order, mixed date and currency formats, orphan records.
- **Also:** repeated order and invoice rows, missing carrier codes, and unreadable records that must go to quarantine.
- **Business problems for Part B:** late and overdue orders, stalled shipments, overcharges, bills for cancelled orders, double billing, contradictory statuses.

## Assumptions to know for the interview
- Slash dates are DD/MM/YYYY. Dates with no timezone are UTC. ROADRN sends epoch seconds.
- EUR amounts use a decimal comma (`381,24`); USD and INR use a comma for thousands.
- "Now" is fixed at 2026-12-28 12:00 UTC so results never drift.
- Exchange rates are made up and fixed: 1 EUR = 1.10 USD, 1 INR = 0.0115 USD.
- The contracted rate sits on the ERP order. SO-1011 and SO-1029 are 1 to 1.5% over on purpose: a 2% tolerance must not flag them.

## Approaches considered
- **Scripted generator with a planned fault list (chosen):** repeatable, and every fault is known.
- Hand-written files: slow to change and easy to get wrong.
- Fully random faults: no reliable answer to check the pipeline against.
