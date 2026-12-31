# Emails for every problem

`drafts.py` writes a short explanation, an email to the carrier and, if a delivery is affected, an email to the customer.
The dashboard runs it; there is nothing to run by hand.

- **No LLM is used.** The wording is fixed for each kind of problem. Code fills in the IDs, amounts and times.
- **The customer's email leaves out** invoices, contracted rates and money at risk, so those figures can't leak.
- **Nothing is sent automatically.** A person reads it in the dashboard, changes it if needed, and sends it from Gmail.
