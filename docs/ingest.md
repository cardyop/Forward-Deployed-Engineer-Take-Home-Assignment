# Loader and quarantine (Part A, steps 3 and 4)

Run `python3 ingest.py`. It reads the three files in `data/seed/` into `swiftship.db` (SQLite). No packages needed.

Every record ends up in exactly one place:

| Outcome | When |
|---|---|
| Loaded | Readable and new. Dates become UTC, amounts become whole cents in their own currency |
| Repeat | Same ID, same details as one already loaded. Ignored |
| Quarantined | Can't be read. Saved in `quarantine` with every reason and the original record |

## Why it is safe to run twice
The record's own ID (order, event or invoice) is the primary key, so the database itself refuses a second copy.
Quarantine refuses a second copy of the same original record. All three files load in one transaction: a crash leaves nothing half-loaded.

## Decisions to know for the interview
- **Orphans are loaded, not quarantined.** They are readable; Part B reports them as exceptions.
- **Missing carrier codes are loaded as blank (NULL)**, not quarantined.
- **Same ID, different details goes to quarantine.** The first version stays, so a price can't change silently. This also means a genuine correction waits for a person.
- **Amounts that could be misread are refused**, for example `381.24` marked as EUR, where we expect a decimal comma.
- **A broken file** is quarantined whole; **a missing file** is reported. The other feeds still load.
- Event order doesn't matter on arrival. Sort by `event_time` when reading.
- Currency conversion happens in Part B.
