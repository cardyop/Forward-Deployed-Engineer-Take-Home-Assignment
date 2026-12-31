"""Reads someone's own Excel (.xlsx), CSV or JSON file and turns its rows into the records ingest.py expects.

This only finds columns and tidies formats that can't be misread. ingest.py still decides what is loaded or quarantined.
"""
import csv
import io
import json
import posixpath
import re
import zipfile
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from xml.etree import ElementTree

from ingest import FEEDS, MONEY

# The fields each table needs, in feed order: {table: [field]}
FIELDS = {table: [field for field, _ in columns.values()] for table, (_, columns) in FEEDS.items()}
OPTIONAL = {"carrier_code"}
TIMES = {"created_at", "promised_at", "event_time", "invoice_date"}
AMOUNTS = {"order_value_usd", "contracted_rate_usd", "amount"}
CHOICES = {
    ("orders", "customer_tier"): ["Enterprise", "Standard"],
    ("orders", "order_status"): ["ACTIVE", "CANCELLED"],
    ("tracking_events", "status"): ["PickedUp", "InTransit", "Delayed", "OutForDelivery", "Delivered"],
    ("invoices", "type"): ["CARRIER_CHARGE", "CUSTOMER_REFUND_CLAIM"],
    ("invoices", "currency"): list(MONEY),
}
# Other names people give these columns. Only a suggestion: the person confirms every match.
ALSO = {
    "order_id": "order orderno ordernumber orderref shipment shipmentid",
    "customer_tier": "tier customertype",
    "carrier_code": "carrier carriername courier",
    "order_status": "status state",
    "created_at": "created createddate orderdate datecreated",
    "promised_at": "promised promiseddate promiseddelivery duedate deliverby due",
    "order_value_usd": "ordervalue value ordertotal ordervalueusd",
    "contracted_rate_usd": "contractedrate contractrate agreedrate agreedrateusd rate",
    "event_id": "event eventno trackingid",
    "status": "trackingstatus eventstatus",
    "event_time": "time timestamp eventdate datetime date",
    "invoice_id": "invoice invoiceno invoicenumber billno billnumber",
    "type": "invoicetype chargetype",
    "amount": "invoiceamount total charge amt",
    "currency": "curr ccy",
    "invoice_date": "date billdate",
}


def plain(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def read_xlsx(path):
    """Returns [(sheet name, rows)]. Numbers stay numbers; dates are Excel day numbers, see tidy()."""
    def local(node):
        return node.tag.rpartition("}")[2]

    def words(node):  # every piece of text except the pronunciation guides some languages add
        return "".join(t.text or "" for part in node if local(part) != "rPh" for t in part.iter() if local(t) == "t")

    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            shared = [words(item) for item in ElementTree.fromstring(z.read("xl/sharedStrings.xml"))]
        targets = {r.get("Id"): r.get("Target") for r in ElementTree.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        book, sheets = ElementTree.fromstring(z.read("xl/workbook.xml")), []
        if any(local(n) == "workbookPr" and n.get("date1904") in ("1", "true") for n in book):
            raise ValueError("it counts dates from 1904, so they would be read 4 years wrong. Save it as CSV and try again")
        for sheet in (n for n in book.iter() if local(n) == "sheet"):
            target = targets[next(v for k, v in sheet.attrib.items() if k.endswith("}id"))]
            page = ElementTree.fromstring(z.read(posixpath.normpath(posixpath.join("/xl", target)).lstrip("/")))
            rows = []
            for row in (n for n in page.iter() if local(n) == "row"):
                cells = {}
                for i, c in enumerate(n for n in row if local(n) == "c"):
                    letters = re.match(r"[A-Z]*", c.get("r", ""))[0]
                    at = sum((ord(x) - 64) * 26 ** p for p, x in enumerate(reversed(letters))) - 1 if letters else i
                    raw = next((n.text or "" for n in c if local(n) == "v"), None)
                    kind = c.get("t", "n")
                    if kind == "inlineStr":
                        cells[at] = "".join(words(n) for n in c if local(n) == "is") or "".join(t.text or "" for t in c.iter() if local(t) == "t")
                    elif raw is not None:
                        number = float(raw) if kind == "n" else None
                        cells[at] = (shared[int(raw)] if kind == "s" else raw if number is None
                                     else int(number) if number.is_integer() else number)
                rows.append([cells.get(i) for i in range(max(cells, default=-1) + 1)])
            sheets.append((sheet.get("name"), rows))
        return sheets


def read_csv(path):
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="backslashreplace")  # how Excel on Windows saves a plain CSV
    first = text.lstrip().partition("\n")[0]
    return [("", list(csv.reader(io.StringIO(text, newline=""), delimiter=max(",;\t", key=first.count))))]


def read_json(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    named = isinstance(data, dict) and data and all(isinstance(v, list) for v in data.values())
    sheets = []
    for name, records in (data.items() if named else [("", data if isinstance(data, list) else [data])]):
        headers = list(dict.fromkeys(k for r in records if isinstance(r, dict) for k in r))
        # A record that is not a set of fields is passed on as it came, so ingest.py can quarantine it.
        sheets.append((name, [headers] + [[r.get(h) for h in headers] if isinstance(r, dict) else r for r in records]))
    return sheets


def blank(row):
    return isinstance(row, list) and all(v is None or isinstance(v, str) and not v.strip() for v in row)


def read_sheets(path):
    """Returns [(name, headers, rows)] with empty rows removed. Raises ValueError with a reason a person can act on."""
    path = Path(path)
    reader = {".xlsx": read_xlsx, ".xlsm": read_xlsx, ".csv": read_csv, ".json": read_json}.get(path.suffix.lower())
    if not reader:
        raise ValueError("it is not an Excel (.xlsx), CSV or JSON file. In Excel, use Save As and pick one of those")
    try:
        sheets = [(name, [r for r in rows if not blank(r)]) for name, rows in reader(path)]
    except (zipfile.BadZipFile, KeyError, IndexError, StopIteration, ElementTree.ParseError, csv.Error, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
        raise ValueError("it is damaged, locked with a password, or not really that kind of file") from e
    sheets = [(name, [str(h).strip() if h is not None else "" for h in rows[0]], rows[1:])
              for name, rows in sheets if len(rows) > 1 and isinstance(rows[0], list)]
    if not sheets:
        raise ValueError("it needs a row of column names with at least one row of data under it")
    return sheets


def guess(headers):
    """{table: {field: column number, or None}}"""
    names = [plain(h) for h in headers]

    def find(field):
        return next((names.index(n) for n in (plain(field), *ALSO[field].split()) if n in names), None)

    return {table: {field: find(field) for field in fields} for table, fields in FIELDS.items()}


def inspect(path):
    """What the matching screen needs to know about a file."""
    sheets = []
    for name, headers, rows in read_sheets(path):
        found = guess(headers)
        share = {t: sum(v is not None for v in f.values()) / len(f) for t, f in found.items()}
        best = max(share, key=share.get)
        dates = {at for fields in found.values() for field, at in fields.items() if field in TIMES}
        sheets.append({"name": name, "headers": headers, "rows": len(rows), "guess": found, "table": best if share[best] >= .4 else "",
                       "example": ["" if v is None else str(tidy_time(v, False))[:10] if i in dates else str(v)[:40]
                                   for i, v in enumerate(rows[0])] if isinstance(rows[0], list) else []})
    return {"sheets": sheets, "fields": {t: [{"field": f, "optional": f in OPTIONAL, "choices": CHOICES.get((t, f), [])} for f in fields]
                                         for t, fields in FIELDS.items()}}


def tidy_time(value, end_of_day):
    """Excel day numbers and dates without a time. Slash dates are day first. Anything else is left for ingest.py."""
    when, dated = None, False
    if type(value) in (int, float) and 20000 <= value < 80000:  # 1954 to 2119; larger numbers are epoch seconds
        when, dated = datetime(1899, 12, 30) + timedelta(seconds=round(value * 86400)), value == int(value)
    elif isinstance(value, str):
        for style in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y", "%d/%m/%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d-%m-%Y %H:%M:%S"):
            try:
                when, dated = datetime.strptime(value.strip(), style), "%H" not in style
                break
            except ValueError:
                pass
    if when is None:
        return value
    if dated and end_of_day:
        when += timedelta(hours=23, minutes=59)  # "due on the 5th" means by the end of the 5th
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def tidy_choice(value, allowed):
    same = plain(value).replace("canceled", "cancelled")
    return next((a for a in allowed if plain(a) == same), value)


def records(path, sheet, table, columns):
    """The sheet's rows as feed records. `columns` is {field: column number, "=VALUE" for every row, or None}."""
    _, headers, rows = read_sheets(path)[sheet]
    out = []
    for row in rows:
        if not isinstance(row, list):
            out.append(row)
            continue
        record = {}
        for field in FIELDS[table]:
            at = columns.get(field)
            value = at[1:] if isinstance(at, str) else row[at] if at is not None and at < len(row) else ""
            if field in TIMES:
                value = tidy_time(value, field == "promised_at")
            elif (table, field) in CHOICES and isinstance(value, str):
                value = tidy_choice(value, CHOICES[table, field])
            elif type(value) in (int, float) and field not in AMOUNTS:
                value = str(value)
            record[field] = "" if value is None else value
        for field in AMOUNTS & record.keys():
            if type(record[field]) in (int, float):  # a real number, so its decimal point is certain
                money = f"{Decimal(str(record[field])).quantize(Decimal('0.01'), ROUND_HALF_UP)}"
                record[field] = money.replace(".", ",") if record.get("currency") == "EUR" else money
        if not blank(row[len(headers):]):
            record[None] = row[len(headers):]  # more values than columns: ingest.py quarantines it
        out.append(record)
    return out
