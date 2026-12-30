"""Loads the three SwiftShip feeds into one SQLite database.

    python3 ingest.py [data folder] [database file]

Safe to run twice: each record's own ID is the primary key. A record that can't be read goes to the
quarantine table with the exact reason and its original content.
"""
import csv
import io
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).parent

# No foreign key from events and invoices to orders: orphans are loaded so Part B can report them.
SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id              TEXT PRIMARY KEY,
    customer_tier         TEXT NOT NULL CHECK (customer_tier IN ('Enterprise', 'Standard')),
    carrier_code          TEXT,  -- NULL: the ERP export left it blank
    order_status          TEXT NOT NULL CHECK (order_status IN ('ACTIVE', 'CANCELLED')),
    created_at            TEXT NOT NULL,  -- all times are UTC, YYYY-MM-DDTHH:MM:SSZ
    promised_at           TEXT NOT NULL,
    order_value_cents     INTEGER NOT NULL CHECK (order_value_cents >= 0),
    contracted_rate_cents INTEGER NOT NULL CHECK (contracted_rate_cents >= 0)
) STRICT;
CREATE TABLE IF NOT EXISTS tracking_events (
    event_id     TEXT PRIMARY KEY,
    order_id     TEXT NOT NULL,
    carrier_code TEXT,
    status       TEXT NOT NULL
                 CHECK (status IN ('PickedUp', 'InTransit', 'Delayed', 'OutForDelivery', 'Delivered')),
    event_time   TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS events_by_order ON tracking_events (order_id, event_time);
CREATE TABLE IF NOT EXISTS invoices (
    invoice_id   TEXT PRIMARY KEY,
    order_id     TEXT NOT NULL,
    carrier_code TEXT,
    type         TEXT NOT NULL CHECK (type IN ('CARRIER_CHARGE', 'CUSTOMER_REFUND_CLAIM')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),  -- hundredths of `currency`, not yet USD
    currency     TEXT NOT NULL CHECK (currency IN ('USD', 'EUR', 'INR')),
    invoice_date TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS invoices_by_order ON invoices (order_id);
CREATE TABLE IF NOT EXISTS quarantine (
    quarantine_id  INTEGER PRIMARY KEY,
    source         TEXT NOT NULL CHECK (source IN ('orders', 'tracking_events', 'invoices')),
    reason         TEXT NOT NULL,
    raw            TEXT NOT NULL,  -- the original record, as JSON
    quarantined_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (source, raw)
) STRICT;
"""


class Unreadable(ValueError):
    """The message completes the sentence "<field> ..."."""


def parse_text(value):
    if value is None or value == "":
        raise Unreadable("is missing")
    if not isinstance(value, str) or not value.isprintable():
        raise Unreadable(f"{value!r} is not readable text")
    if not value.strip():
        raise Unreadable("is missing")
    return value.strip()


def parse_optional(value):
    return None if value is None or isinstance(value, str) and not value.strip() else parse_text(value)


def parse_id(value):
    return parse_text(value).upper()


def one_of(*allowed):
    def parse(value):
        text = parse_text(value)
        if text not in allowed:
            raise Unreadable(f"{text!r} is not one of {', '.join(allowed)}")
        return text
    return parse


def read_time(value):
    if type(value) is int:
        return datetime.fromtimestamp(value, timezone.utc)
    text = parse_text(value)
    for style in ("%d/%m/%Y %H:%M", "%d-%b-%Y %H:%M"):
        try:
            return datetime.strptime(text, style).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    when = datetime.fromisoformat(text)
    return when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)


def parse_time(value):
    """Accepts epoch seconds, ISO, DD/MM/YYYY HH:MM and DD-Mon-YYYY HH:MM. No timezone means UTC."""
    try:
        when = read_time(value)
        if 2000 <= when.year < 2100:
            return when.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Unreadable:
        raise
    except (ValueError, OverflowError, OSError):
        pass
    raise Unreadable(f"{value!r} is not a real date in a known format")


# symbol, thousands separator, decimal separator, whole-number pattern
MONEY = {
    "USD": ("$", ",", ".", r"[0-9]{1,3}(,[0-9]{3})+|[0-9]+"),
    "EUR": ("€", ".", ",", r"[0-9]{1,3}(\.[0-9]{3})+|[0-9]+"),
    "INR": ("₹", ",", ".", r"[0-9]{1,3}(,[0-9]{2,3})*,[0-9]{3}|[0-9]+"),
}


def parse_amount(value, currency):
    """Returns hundredths. Refuses anything that could be misread, such as 381.24 in EUR."""
    symbol, thousands, point, whole = MONEY[currency]
    text = parse_text(value)
    number = text.removeprefix(symbol).strip()
    if not re.fullmatch(rf"({whole})({re.escape(point)}[0-9]{{1,2}})?", number):
        raise Unreadable(f"{text!r} is not a readable {currency} amount")
    cents = int(Decimal(number.replace(thousands, "").replace(point, ".")) * 100)
    if cents > 10**12:
        raise Unreadable(f"{text!r} is too large to be a real amount")
    return cents


def parse_usd(value):
    return parse_amount(value, "USD")


# table: (file, {column: (field in the feed, how to read it)}). The first column is the ID.
FEEDS = {
    "orders": ("erp_orders.csv", {
        "order_id": ("order_id", parse_id),
        "customer_tier": ("customer_tier", one_of("Enterprise", "Standard")),
        "carrier_code": ("carrier_code", parse_optional),
        "order_status": ("order_status", one_of("ACTIVE", "CANCELLED")),
        "created_at": ("created_at", parse_time),
        "promised_at": ("promised_at", parse_time),
        "order_value_cents": ("order_value_usd", parse_usd),
        "contracted_rate_cents": ("contracted_rate_usd", parse_usd),
    }),
    "tracking_events": ("carrier_events.json", {
        "event_id": ("event_id", parse_id),
        "order_id": ("order_id", parse_id),
        "carrier_code": ("carrier_code", parse_optional),
        "status": ("status", one_of("PickedUp", "InTransit", "Delayed", "OutForDelivery", "Delivered")),
        "event_time": ("event_time", parse_time),
    }),
    "invoices": ("invoices.csv", {
        "invoice_id": ("invoice_id", parse_id),
        "order_id": ("order_id", parse_id),
        "carrier_code": ("carrier_code", parse_optional),
        "type": ("type", one_of("CARRIER_CHARGE", "CUSTOMER_REFUND_CLAIM")),
        "currency": ("currency", one_of(*MONEY)),
        "amount_cents": ("amount", None),  # needs the currency, see read_record
        "invoice_date": ("invoice_date", parse_time),
    }),
}


def read_record(columns, record):
    """Returns the clean row, or raises Unreadable listing every problem."""
    if not isinstance(record, dict):
        raise Unreadable("the record is cut off or is not a set of named fields")
    row, problems = {}, []
    if None in record:
        problems.append("the row has more values than the file has columns")
    for column, (field, parse) in columns.items():
        if field not in record:
            problems.append(f"{field} is not in the record")
            continue
        try:
            if parse:
                row[column] = parse(record[field])
            elif "currency" in row:  # a bad currency is already reported
                row[column] = parse_amount(record[field], row["currency"])
        except Unreadable as e:
            problems.append(f"{field} {e}")
    if problems:
        raise Unreadable("; ".join(problems))
    return row


def quarantine(db, source, reason, record):
    db.execute("INSERT INTO quarantine (source, reason, raw) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
               (source, reason, json.dumps(record)))


def load_records(db, table, records):
    """Every record ends up as exactly one of: loaded, repeat of a loaded one, or quarantined."""
    columns = FEEDS[table][1]
    key, names = next(iter(columns)), ", ".join(columns)
    insert = f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(columns))}) ON CONFLICT DO NOTHING"
    report = {"loaded": 0, "repeats": 0, "quarantined": 0}
    for record in records:
        try:
            row = read_record(columns, record)
            if db.execute(insert, [row[c] for c in columns]).rowcount:
                report["loaded"] += 1
                continue
            old = dict(zip(columns, db.execute(f"SELECT {names} FROM {table} WHERE {key} = ?", (row[key],)).fetchone()))
            # shortcut: a genuine correction is quarantined too, not applied; add an update rule when
            # SwiftShip confirms which system may change a record.
            changed = [f"different {c}: {old[c]} loaded, {row[c]} received" for c in columns if old[c] != row[c]]
            if changed:
                raise Unreadable(f"{key} {row[key]} is already loaded with a {'; '.join(changed)}")
            report["repeats"] += 1
        except Unreadable as e:
            quarantine(db, table, str(e), record)
            report["quarantined"] += 1
    return report


def read_file(path):
    """Returns the file's records. Raises Unreadable, carrying the text, if the file itself is broken."""
    text = path.read_text(encoding="utf-8-sig", errors="backslashreplace")
    try:
        if path.suffix == ".csv":
            return list(csv.DictReader(io.StringIO(text, newline="")))
        records = json.loads(text)
        return records if isinstance(records, list) else [records]
    except (csv.Error, ValueError, RecursionError) as e:
        raise Unreadable(f"{path.name} could not be read: {e}", text) from e


def load_folder(db, folder):
    """Loads all three feeds in one transaction. A broken or missing feed does not stop the others."""
    report = {}
    with db:
        for table, (name, _) in FEEDS.items():
            try:
                report[table] = load_records(db, table, read_file(Path(folder) / name))
            except Unreadable as e:
                quarantine(db, table, e.args[0], e.args[1])
                report[table] = {"loaded": 0, "repeats": 0, "quarantined": 1}
            except OSError as e:
                report[table] = {"loaded": 0, "repeats": 0, "quarantined": 0,
                                 "error": f"{name} could not be opened: {e.strerror}"}
    return report


def connect(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def main(folder=HERE / "data/seed", database=HERE / "swiftship.db"):
    db = connect(database)
    report = load_folder(db, folder)
    for table, r in report.items():
        print(f"{table:16} {r['loaded']:4} loaded {r['repeats']:4} repeats {r['quarantined']:4} quarantined  "
              f"{r.get('error', '')}")
    print("\nIn quarantine:")
    for number, source, reason in db.execute("SELECT quarantine_id, source, reason FROM quarantine ORDER BY 1"):
        print(f"  {number}. {source}: {reason}")
    db.close()
    return 1 if any("error" in r for r in report.values()) else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
