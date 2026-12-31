# Live actions on the dashboard

The page is still one file with no server and no key. `live.py` holds the new steps, and the page runs it, with the same
`ingest.py` and `reconcile.py`, inside the visitor's browser (Python through Pyodide, about 12 MB, loaded on first use).

| On the page | What happens |
|---|---|
| Simulate dirty feed | `live.feed` writes 4 messy files and loads them: a repeated webhook, events out of order, a cut-off event, bad values, and an ERP file with a renamed column |
| Add my data | `upload.py` reads Excel, CSV or JSON files and suggests which column is which. A person confirms it, then `live.take` loads every row through the same loader |
| Fix and replay | `live.replay` sends the corrected record through the loader. Accepted: it leaves quarantine and everything is matched again. Refused: it is rolled back and the reason is shown |
| Approve dispute, Escalate, Mark resolved, Reopen | Adds who, when, what, the amount and a note to the activity log. Nothing in the log is edited or removed |
| Start again | Back to the original data. Statuses clear; the log stays |

## Decisions to know for the interview
- **One set of rules.** The browser runs the same Python files as the command line, so the two can't disagree.
- **A renamed column is not guessed.** Both orders go to quarantine. Their tracking and bills then match no order, so the
  total rises until someone replays them.
- **New problems get emails straight away.** `drafts.py` fills fixed wording with that order's own figures.
- **Your own files never leave the browser.** There is no server to send them to.
- **Lateness is counted up to today** when only your own data is shown, and up to 28 December 2026 for the test data.
- **A due date with no time** means the end of that day. Slash dates are day first. Exchange rates are the fixed test rates.
- **A status does not change the total at risk.** Approving a dispute is a decision, not money recovered.
- **Limit:** the log and the changed data stay in one browser. A real team needs a shared database and sign-in.
