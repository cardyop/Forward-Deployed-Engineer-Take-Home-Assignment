# Forward-Deployed-Engineer-Take-Home-Assignment
Connect three broken systems, show a logistics company where its money is going, and hand over a plan its VP can act on.

**Live dashboard:** https://cardyop.github.io/Forward-Deployed-Engineer-Take-Home-Assignment/

## What to read

- [Customer handover for the VP of Operations](CUSTOMER_HANDOVER.md)
- [Root causes of the top 3 problems](reports/diagnosis.md)
- [Carrier dispute email](reports/email_carrier_dispute.md) and [customer update email](reports/email_customer_update.md)
- On the dashboard: add your own Excel or CSV files, simulate a dirty feed, fix and replay a quarantined record, and approve,
  escalate or resolve a problem with an activity log. [How it works](docs/live.md)

## Run it

Needs Python 3.11 or newer, with nothing to install.

```
python3 ingest.py        # load the three feeds, hold back unreadable records
python3 reconcile.py     # match them, raise and price the problems
python3 diagnose.py      # write the root causes and two emails, check every figure
python3 dashboard.py     # build the dashboard page, docs/index.html
python3 -m unittest discover tests
```

All data is made up by `generate_seed.py`. How each step works is in `docs/`.
