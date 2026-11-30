"""
Indian financial year: 1 April to 31 March. FY 2025-26 = 1 Apr 2025 to 31 Mar 2026,
identified here by its starting calendar year (2025).
"""
from datetime import date


def fy_year(d):
    """Starting year of the financial year that contains date d (date or 'YYYY-MM-DD')."""
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return d.year if d.month >= 4 else d.year - 1


def fy_start(d):
    return date(fy_year(d), 4, 1)


def fy_end(d):
    return date(fy_year(d) + 1, 3, 31)


def fy_range(year):
    """(start, end) dates of the financial year starting in `year`."""
    return date(year, 4, 1), date(year + 1, 3, 31)


def fy_label(year):
    """2025 -> '2025-26'."""
    return f"{year}-{(year + 1) % 100:02d}"


def fy_sql(expr):
    """SQL giving the financial-year start year of a 'YYYY-MM-DD' column/expression."""
    return (f"(CAST(strftime('%Y', {expr}) AS INTEGER) - "
            f"(CAST(strftime('%m', {expr}) AS INTEGER) < 4))")


def fy_label_sql(expr):
    """SQL giving the '2025-26' label of a 'YYYY-MM-DD' column/expression."""
    y = fy_sql(expr)
    return f"printf('%d-%02d', {y}, ({y} + 1) % 100)"


def describe_period(start, end, today=None):
    """
    Human period text. A whole financial year (or one running to today) is
    named as such, e.g. 'Financial year 2025-26 · 01 Apr 2025 to 31 Mar 2026'.
    """
    if isinstance(start, str):
        start = date.fromisoformat(start)
    if isinstance(end, str):
        end = date.fromisoformat(end)
    today = today or date.today()
    dates = f"{start:%d %b %Y} to {end:%d %b %Y}"
    if start == fy_start(start):
        y = fy_year(start)
        if end == fy_end(start):
            return f"Financial year {fy_label(y)} · {dates}"
        if end == today and fy_year(today) == y:
            return f"Financial year {fy_label(y)} (to date) · {dates}"
    return dates
