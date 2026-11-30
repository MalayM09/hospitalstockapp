"""Financial-year (1 April - 31 March) features."""
from datetime import date, datetime, timedelta
from pathlib import Path

from services.bill_service import BillService
from services.stock_service import StockService
from utils.fiscal import describe_period, fy_label, fy_range, fy_year


def line(item_id, qty, rate, gst=0):
    return {"item_id": item_id, "quantity": qty, "rate": rate, "gst_rate": gst}


def test_fy_helpers():
    assert fy_year(date(2026, 3, 31)) == 2025 and fy_year("2026-04-01") == 2026
    assert fy_label(2025) == "2025-26" and fy_label(2099) == "2099-00"
    assert fy_range(2025) == (date(2025, 4, 1), date(2026, 3, 31))
    assert describe_period("2025-04-01", "2026-03-31").startswith("Financial year 2025-26 ·")
    assert describe_period("2026-04-01", "2026-11-22", today=date(2026, 11, 22)).startswith(
        "Financial year 2026-27 (to date)")
    assert describe_period("2026-05-01", "2026-05-31") == "01 May 2026 to 31 May 2026"


def test_fy_sql_matches_python(db):
    from utils.fiscal import fy_label_sql, fy_sql
    for d in ("2026-03-31", "2026-04-01", "2025-12-31", "2026-01-01"):
        y, lab = db.conn.execute(f"SELECT {fy_sql(':d')}, {fy_label_sql(':d')}", {"d": d}).fetchone()
        assert y == fy_year(d) and lab == fy_label(fy_year(d))


def test_invoice_numbers_restart_each_financial_year(db, ids):
    """Vendors reuse invoice numbers after 1 April: that is a new invoice, not a duplicate."""
    bs = BillService()
    bs.add_invoice(ids["vendor"], "001", "2026-03-20", [line(ids["crp"], 1, 0.40)])
    assert bs.invoice_exists(ids["vendor"], "001", "2026-01-05")       # same FY 2025-26
    assert not bs.invoice_exists(ids["vendor"], "001", "2026-04-02")   # FY 2026-27
    bs.add_invoice(ids["vendor"], "001", "2026-04-02", [line(ids["glucose"], 1, 0.40)])
    # round-off is per invoice: each 0.40 rounds to 0 on its own (merged they would make 1)
    assert db.scalar("SELECT SUM(net_amount) FROM bills WHERE invoice_number = '001'") == 0.0

    from services.report_service import ReportService
    r = ReportService().purchases_by_period("2025-04-01", "2027-03-31", "month")
    assert r.totals[1] == 2  # two invoices, not one
    v = ReportService().vendor_purchases("2025-04-01", "2027-03-31")
    assert v.rows[0][1] == 2
    from services.vendor_service import VendorService
    stats = {r["id"]: r for r in VendorService().get_all_with_stats()}
    assert stats[ids["vendor"]]["invoices"] == 2


def test_moving_line_across_years_rebalances_both(db, ids):
    bs = BillService()
    a, b = bs.add_invoice(ids["vendor"], "X", "2026-03-10", [line(ids["crp"], 1, 0.40), line(ids["glucose"], 1, 0.40)])
    assert db.scalar("SELECT SUM(net_amount) FROM bills") == 1.0
    bs.update_bill(b, ids["glucose"], ids["vendor"], "X", "2026-04-10", "", None, 1, 0.40, 0)
    assert db.scalar("SELECT net_amount FROM bills WHERE id = ?", (a,)) == 0.0
    assert db.scalar("SELECT net_amount FROM bills WHERE id = ?", (b,)) == 0.0


def test_financial_year_reports(db, ids):
    from services.report_service import ReportService
    bs, ss = BillService(), StockService()
    bs.add_invoice(ids["vendor"], "A", "2025-06-01", [line(ids["crp"], 100, 10)])
    bs.add_invoice(ids["vendor"], "B", "2026-03-31", [line(ids["crp"], 10, 10)])
    bs.add_invoice(ids["vendor"], "C", "2026-04-01", [line(ids["glucose"], 50, 2)])
    ss.issue_stock(ids["crp"], 30, issue_date="2026-03-15")
    ss.issue_stock(ids["crp"], 5, issue_date="2026-04-10")
    ss.issue_stock(ids["glucose"], 7, issue_date="2026-05-10")

    r = ReportService().purchases_by_period("2000-01-01", "2026-11-22", "fy")
    assert [(x[0], x[5]) for x in r.rows] == [("2025-26", 1100), ("2026-27", 100)]

    c = ReportService().consumption_by_fy("2000-01-01", "2026-11-22")
    assert [h for h, _ in c.columns] == ["Item", "FY 2025-26", "FY 2026-27", "Total"]
    assert ("CRP", 30, 5, 35) in c.rows and ("Glucose Kit", 0, 7, 7) in c.rows

    st = ReportService().stock_statement("2026-04-01", "2027-03-31")
    assert next(x for x in st.rows if x[0] == "CRP")[1] == 80  # opening on 1 April = 31 March closing
    assert st.period.startswith("Financial year 2026-27")


def test_year_end_statement_and_backup_kept_forever(db, ids, tmp_path):
    from services.backup_service import BackupInfo, select_backups_to_keep
    from services.export_service import closed_years_with_data, write_exports_to_destination
    BillService().add_invoice(ids["vendor"], "A", "2024-06-01", [line(ids["crp"], 5, 10)])
    assert closed_years_with_data(date(2026, 11, 22)) == [2024, 2025]
    write_exports_to_destination(tmp_path)
    files = sorted(p.name for p in (tmp_path / "Year-End Statements").iterdir())
    assert files == ["Year_End_FY_2024-25.xlsx", "Year_End_FY_2025-26.xlsx"]

    now = datetime(2026, 11, 22, 12)
    old = BackupInfo(Path("y.db"), now - timedelta(days=900), "yearend", 1, "x")
    newer = [BackupInfo(Path(f"a{i}.db"), now - timedelta(days=900, minutes=-i - 1), "auto", 1, "x")
             for i in range(30)]
    assert Path("y.db") in select_backups_to_keep([old] + newer, now=now)


def test_year_end_backup_runs_once(db, ids, qapp):
    from services.backup_scheduler import BackupScheduler
    from utils import settings
    sched = BackupScheduler(db)
    assert not sched._year_end_due()  # no data from an earlier year
    BillService().add_invoice(ids["vendor"], "A", "2024-06-01", [line(ids["crp"], 5, 10)])
    settings.set("yearend_backup_fy", None)
    assert sched._year_end_due()
    sched.run_year_end()
    assert not sched._year_end_due()
    assert any(b.reason == "yearend" for b in sched.service.list_backups())
    sched.timer.stop()


def test_date_range_offers_each_financial_year(db, ids, qapp):
    from ui.widgets import DateRangeBar
    BillService().add_invoice(ids["vendor"], "A", "2023-05-01", [line(ids["crp"], 5, 10)])
    bar = DateRangeBar("month")
    cur = fy_year(date.today())
    keys = [bar.quick.itemData(i) for i in range(bar.quick.count())]
    assert keys[3:5] == [f"fy:{cur}", f"fy:{cur - 1}"]
    assert "fy:2023" in keys and keys[-2:] == ["all", "custom"]
    assert bar.set_quick("fy:2023")
    assert bar.range() == ("2023-04-01", "2024-03-31")
    assert bar.period_text().startswith("Financial year 2023-24")
