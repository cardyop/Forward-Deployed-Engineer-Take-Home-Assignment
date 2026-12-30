# Root causes and emails (Part C)

Run `python3 ingest.py`, `python3 reconcile.py`, then `python3 diagnose.py`. It writes three files to `reports/`:

| File | What it is |
|---|---|
| `diagnosis.md` | Root cause of the top 3 exceptions |
| `email_carrier_dispute.md` | Dispute notice to FASTFR for two invoices |
| `email_customer_update.md` | Update to the customer waiting for SO-1015 |

## How the figures are kept right
- No LLM is used. Amounts, times and IDs are filled in from the database.
- Every line is then checked: an amount or time must belong to an order or invoice named on that line.
- **You can edit the files.** The script never overwrites them, only checks them. Delete one to have it written again.
- If the data stops supporting a statement, such as "no tracking for SO-1009", the script stops and says which.
- **Limit:** it checks figures, not wording. It would not notice "billed" and "contracted" swapped, a wrong date with no time,
  or an amount with the currency written after it (`500 USD`).

## Decisions to know for the interview
- **Top 3** means the largest exception behind each of the three most valuable fixes. By amount alone, two would be the same kind of problem.
- **The dispute leaves out SO-1046**, the largest bill for a cancelled order. The carrier did deliver it, so the claim is weaker. SO-1009 and SO-1033 have no tracking at all.
- **"Customer" in the update** is the business waiting for the parcel, not SwiftShip's VP. Part D is written for the VP.
- **The update doesn't mention the 10% penalty**, because that rate is our assumption.
- **Dates promised in the emails** (1, 3 and 7 days) are proposals. SwiftShip should agree to them before sending.
