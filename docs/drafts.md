# LLM drafts: a diagnosis and emails for every problem

Run `python3 drafts.py` after `reconcile.py`, then `python3 dashboard.py`. It writes `reports/drafts.json`.

1. Code works out the facts for each order: IDs, amounts, times and how late it is.
2. The LLM (Claude, through the Claude Code login on this computer) turns them into a short diagnosis, an email to the
   carrier and, if a delivery is affected, an email to the customer. It has no tools and sees no files.
3. Code checks every draft. A draft that fails is asked for once more, with the reason.
4. If it fails again, or the LLM can't be reached, a fixed template is used. There is always an email.
5. A person reads it in the dashboard, changes it if needed, and sends it from Gmail. Nothing is sent automatically.

## What the check refuses
- Any ID, amount, date, time, duration or number that is not in that text's own facts.
- A customer email that mentions a refund, credit or compensation, or says "today" or "tomorrow".
- A missing subject or body, or a blank left to fill in.

The customer's facts leave out invoices, contracted rates and money at risk, so those figures can't leak.

## Decisions to know for the interview
- **The LLM never works out a figure.** It only chooses words.
- **A second run costs nothing.** An order is drafted again only if its facts changed.
- **The public page needs no key**, because the drafts are written beforehand. New problems get emails on the next run, not live.
- **Limit:** the check judges figures, not meaning. It would not notice promised and delivered times swapped. That is why
  a person reads every email.
