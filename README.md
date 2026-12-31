# Forward-Deployed-Engineer-Take-Home-Assignment
Connect three broken systems, show a logistics company where its money is going, and hand over a plan its VP can act on.

**Live dashboard:** https://cardyop.github.io/Forward-Deployed-Engineer-Take-Home-Assignment/

## Run it

Needs Python 3.11 or newer, with nothing to install.

```
python3 ingest.py        # load the three feeds, hold back unreadable records
python3 reconcile.py     # match them, raise and price the problems
python3 diagnose.py      # write the root causes and two emails, check every figure
python3 drafts.py        # optional: an LLM drafts emails for every problem (needs Claude Code)
python3 dashboard.py     # build the dashboard page, docs/index.html
python3 -m unittest discover tests
```

All data is made up by `generate_seed.py`. How each step works is in `docs/`.
