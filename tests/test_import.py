"""Importing opening stock from a stock-record Excel sheet."""
from pathlib import Path

import pytest
from openpyxl import Workbook

from services.import_service import OpeningStockError, import_opening_stock, match_items, read_stock_sheet
from services.stock_service import StockService

REAL_SHEET = Path(__file__).resolve().parents[1] / "Lab_Stock_Record_2025-26 (1).xlsx"


def make_sheet(path, items, note=True):
    """Same layout as the hospital's sheet: title, header on row 3, Balance as a formula."""
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "STOCK RECORD 2025-26"
    ws.merge_cells("A1:E1")
    ws.append([])
    ws.append(["Sr. No.", "Lab Items", "Received Qty.", "Issued Qty.", "Balance Qty."])
    for i, (name, rec, iss) in enumerate(items, 1):
        r = ws.max_row + 1
        ws.append([i, name, rec, iss, f"=C{r}-D{r}"])
    if note:
        ws.append([])
        ws.append(["Blue = values transcribed from the photographed sheet; Balance is calculated."])
    wb.save(path)
    return path


def test_reads_layout_and_matches_names(db, tmp_path):
    p = make_sheet(tmp_path / "s.xlsx", [("Glucose Kit", 10, 4), ("Total bilirubin", 3, 1),
                                         ("pm kit(erba em destiny 180)", 2, 0), ("New Reagent X", 5, 5)])
    rows, errors = read_stock_sheet(p)
    assert errors == [] and [(r.name, r.balance) for r in rows] == [
        ("Glucose Kit", 6), ("Total bilirubin", 2), ("pm kit(erba em destiny 180)", 2), ("New Reagent X", 0)]
    match_items(rows, db)
    assert [r.app_name for r in rows][:3] == ["Glucose Kit", "Total bilirubin", "PM KIT (ERBA EM DESTINY 180)"]
    assert rows[3].item_id is None


def test_old_misspelt_name_still_matches(db, tmp_path):
    db.execute("UPDATE items SET name = 'atotal bilirubin' WHERE name = 'Total bilirubin'")
    rows, _ = read_stock_sheet(make_sheet(tmp_path / "s.xlsx", [("Total bilirubin", 3, 1)]))
    assert match_items(rows, db)[0].app_name == "atotal bilirubin"


def test_import_creates_opening_entries(db, ids, tmp_path):
    rows, _ = read_stock_sheet(make_sheet(tmp_path / "s.xlsx", [("CRP", 30, 12), ("New Reagent X", 5, 0),
                                                                 ("HBA1C", 1, 1)]))
    s = import_opening_stock(rows, "2026-04-30", note="stock record printed 30 Apr 2026")
    assert s == {"items": 2, "units": 23, "new_items": ["New Reagent X"]}
    ss = StockService()
    assert ss.get_stock_balance(ids["crp"]) == 18
    assert ss.get_stock_balance(ids["crp"], as_of="2026-04-29") == 0
    assert ss.get_stock_balance(ids["hba1c"]) == 0
    row = db.fetch_one("SELECT * FROM stock_register WHERE item_id = ?", (ids["crp"],))
    assert row["txn_type"] == "OPENING" and row["vendor_id"] is None and "30 Apr 2026" in row["remarks"]
    # later issues build on it; a second import is refused (would double count)
    ss.issue_stock(ids["crp"], 5, issue_date="2026-05-02")
    assert ss.get_stock_balance(ids["crp"]) == 13
    with pytest.raises(OpeningStockError):
        import_opening_stock(rows, "2026-04-30")


def test_refuses_when_entries_exist_before_the_date(db, ids, tmp_path):
    from services.bill_service import BillService
    BillService().add_bill(ids["crp"], ids["vendor"], "A", "2026-04-10", "", None, 5, 10, 0)
    rows, _ = read_stock_sheet(make_sheet(tmp_path / "s.xlsx", [("CRP", 30, 12)]))
    with pytest.raises(OpeningStockError, match="counted twice"):
        import_opening_stock(rows, "2026-04-30")
    import_opening_stock(rows, "2026-04-05")  # entries after the date are fine


def test_bad_rows_reported(db, tmp_path):
    p = make_sheet(tmp_path / "s.xlsx", [("CRP", 3, 5), ("RA", "two", 1), ("CRP Kit", 1.5, 0), ("crp", 1, 0)])
    rows, errors = read_stock_sheet(p)
    text = " ".join(errors)
    assert "negative" in text and "not a number" in text and "whole number" in text and "listed twice" in text


def test_sheet_without_header_is_rejected(db, tmp_path):
    wb = Workbook()
    wb.active.append(["just", "some", "text"])
    wb.save(tmp_path / "x.xlsx")
    with pytest.raises(OpeningStockError, match="header"):
        read_stock_sheet(tmp_path / "x.xlsx")


def test_dialog_imports(db, ids, tmp_path, qapp, monkeypatch):
    from ui.dialogs import ImportOpeningStockDialog
    from ui.widgets import qdate
    p = make_sheet(tmp_path / "s.xlsx", [("CRP", 30, 12), ("New Reagent X", 5, 0)])
    dlg = ImportOpeningStockDialog(p)
    assert dlg.primary.isEnabled() and dlg.table.model.rowCount() == 2
    dlg.date.setDate(qdate("2026-04-30"))
    dlg.do_import()
    assert dlg.result_summary["units"] == 23
    assert StockService().get_stock_balance(ids["crp"]) == 18


@pytest.mark.skipif(not REAL_SHEET.exists(), reason="hospital sheet not present")
def test_real_hospital_sheet(db):
    rows, errors = read_stock_sheet(REAL_SHEET)
    assert errors == [] and len(rows) == 50
    match_items(rows, db)
    assert all(r.item_id for r in rows), [r.name for r in rows if not r.item_id]
    assert sum(r.balance for r in rows) == 1733
