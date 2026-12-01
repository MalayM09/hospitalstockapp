"""
Import opening stock from a stock-record Excel sheet.

The sheet is a per-item summary (Item, Received, Issued, Balance) with no dates,
vendors or prices, e.g. the "Stock Record 2025-26" printout. Only each item's
balance is imported, as one OPENING entry dated the day the sheet was printed;
everything after that date is entered normally (purchases, issues).
"""
import re
from dataclasses import dataclass

from models.migrations import ITEM_NAME_FIXES
from services.db_service import get_db
from services.master_service import clean_name


class OpeningStockError(Exception):
    pass


@dataclass
class SheetRow:
    row: int            # Excel row number (for messages)
    name: str
    received: int = None
    issued: int = None
    balance: int = 0
    item_id: int = None  # matched app item, None = will be added
    app_name: str = ""


def normalize(name):
    """Compare names ignoring case, spaces and punctuation ('PM KIT(..' == 'pm kit (..')."""
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


_ALIASES = {normalize(old): normalize(new) for old, new in ITEM_NAME_FIXES.items()}


def _number(value, what, row, errors):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = value.replace(",", "").strip()
        try:
            value = float(value)
        except ValueError:
            errors.append(f"Row {row}: {what} '{value}' is not a number.")
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"Row {row}: {what} is not a number.")
        return None
    if value != int(value):
        errors.append(f"Row {row}: {what} {value} is not a whole number.")
        return None
    return int(value)


def read_stock_sheet(path):
    """
    Read the first sheet. Finds the header row (a cell containing 'item' plus
    'balance' and/or 'received'+'issued'), then one item per row. Returns
    (rows, errors); rows with errors are left out.
    """
    from openpyxl import load_workbook
    try:
        wb = load_workbook(path, data_only=True, read_only=True)
    except Exception as e:
        raise OpeningStockError(f"Could not open the Excel file: {e}")
    ws = wb.worksheets[0]
    grid = [list(r) for r in ws.iter_rows(values_only=True)]
    wb.close()

    cols = None
    for hi, r in enumerate(grid[:20]):
        found = {}
        for ci, v in enumerate(r):
            t = str(v or "").lower()
            if "item" in t and "name" not in found:
                found["name"] = ci
            elif "receiv" in t:
                found["received"] = ci
            elif "issu" in t:
                found["issued"] = ci
            elif "balance" in t or "closing" in t:
                found["balance"] = ci
        if "name" in found and ("balance" in found or {"received", "issued"} <= found.keys()):
            cols, header_index = found, hi
            break
    if not cols:
        raise OpeningStockError("Could not find the header row. The sheet needs an 'Items' column and a "
                                "'Balance' column (or 'Received' and 'Issued').")

    rows, errors, seen = [], [], {}
    get = lambda r, k: r[cols[k]] if k in cols and cols[k] < len(r) else None
    for i, r in enumerate(grid[header_index + 1:], start=header_index + 2):
        name = clean_name(str(get(r, "name") or ""))
        before = len(errors)
        rec = _number(get(r, "received"), "Received", i, errors)
        iss = _number(get(r, "issued"), "Issued", i, errors)
        bal = get(r, "balance")
        bal = _number(bal, "Balance", i, errors) if not (isinstance(bal, str) and bal.startswith("=")) else None
        if not name or name.isdigit():
            continue
        if rec is None and iss is None and bal is None and len(errors) == before:
            continue  # a note or heading under the table, not an item
        key = _ALIASES.get(normalize(name), normalize(name))
        if key in seen:
            errors.append(f"Row {i}: '{name}' is listed twice (also row {seen[key]}).")
        seen.setdefault(key, i)
        if len(errors) > before:
            continue
        if bal is None:
            if rec is None or iss is None:
                errors.append(f"Row {i}: '{name}' has no balance.")
                continue
            bal = rec - iss
        elif rec is not None and iss is not None and rec - iss != bal:
            errors.append(f"Row {i}: '{name}' balance {bal} is not received {rec} minus issued {iss}.")
            continue
        if bal < 0:
            errors.append(f"Row {i}: '{name}' has a negative balance ({bal}).")
            continue
        rows.append(SheetRow(i, name, rec, iss, bal))

    if not rows and not errors:
        errors.append("No items found under the header row.")
    return rows, errors


def match_items(rows, db=None):
    """Fill item_id/app_name: existing item with the same (normalized) name, else a new item."""
    db = db or get_db()
    existing = {}
    for it in db.fetch_all("SELECT id, name FROM items"):
        n = normalize(it["name"])
        existing.setdefault(_ALIASES.get(n, n), it)
    for r in rows:
        n = normalize(r.name)
        it = existing.get(_ALIASES.get(n, n))
        r.item_id, r.app_name = (it["id"], it["name"]) if it else (None, r.name)
    return rows


def import_blockers(as_of, db=None):
    """Reasons the import would double-count, or [] if it is safe."""
    db = db or get_db()
    problems = []
    if db.scalar("SELECT COUNT(*) FROM stock_register WHERE txn_type = 'OPENING'"):
        problems.append("Opening stock has already been entered. Importing again would count it twice.")
    n = db.scalar("SELECT COUNT(*) FROM stock_register WHERE date <= ?", (as_of,))
    if n:
        problems.append(f"There are already {n} stock entries dated on or before {as_of}. The sheet already "
                        "includes everything up to that date, so they would be counted twice.")
    return problems


def import_opening_stock(rows, as_of, note=""):
    """
    Add missing items and one OPENING entry per item with a balance, dated `as_of`.
    All or nothing. Returns {"items": n, "units": n, "new_items": [names]}.
    """
    db = get_db()
    problems = import_blockers(as_of, db)
    if problems:
        raise OpeningStockError(" ".join(problems))
    match_items(rows, db)
    remarks = "Opening stock" + (f" ({note})" if note else "")
    from datetime import datetime
    now = datetime.now().isoformat(timespec="seconds")
    new_items, units, count = [], 0, 0
    with db.transaction():
        for r in rows:
            if r.item_id is None:
                r.item_id = db.execute("INSERT INTO items (name) VALUES (?)", (r.name,))
                new_items.append(r.name)
            if r.balance > 0:
                db.execute("""
                    INSERT INTO stock_register (item_id, vendor_id, received_qty, issued_qty, balance_qty,
                                                date, txn_type, remarks, created_at)
                    VALUES (?, NULL, ?, 0, ?, ?, 'OPENING', ?, ?)
                """, (r.item_id, r.balance, r.balance, as_of, remarks, now))
                units += r.balance
                count += 1
    return {"items": count, "units": units, "new_items": new_items}
