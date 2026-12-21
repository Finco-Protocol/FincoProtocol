"""Read full-precision Run revenue evidence, never the rounded P&L or a current draft."""
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from math import fsum, isfinite
from numbers import Real

import pandas as pd

PERIOD_TABLE = "Revenue period table"
REVENUE_LINE = "Revenue kEUR"
REVENUE_CHECK = "Revenue period sum vs runtime total revenue (kEUR)"


def finite_revenue_amount(value):
    """A missing, boolean, formatted text or non-finite Run value is not money."""
    if isinstance(value, bool) or not isinstance(value, (Real, Decimal)):
        return None
    try:
        amount = float(value)
    except (OverflowError, ValueError):
        return None
    return amount if isfinite(amount) else None


def _date(value):
    if isinstance(value, date):
        value = value.isoformat()
    try:
        # Restrict to the canonical period-end date, not weeks or timestamps.
        parsed = date.fromisoformat(value)
        return value if value == parsed.isoformat() else None
    except (ValueError, TypeError):
        return None


def _unavailable(reason):
    table = pd.DataFrame()
    table.attrs["unavailable_reason"] = reason
    return table


def _period_key(period, end_date: date, prefix: str, months: int):
    year, slot = period.get("year_index"), period.get("period_in_year")
    if type(year) is int and type(slot) is int:
        # The Run's real period-end date is the authority, including mid-period
        # and terminal stubs. The stored year/slot are corroboration, not a basis
        # for silently moving revenue to a different calendar period.
        calendar_slot = (end_date.month - 1) // months + 1
        if year == end_date.year and slot == calendar_slot:
            return f"Y{year}-{prefix}{slot}"
        return None
    number = period.get("period")
    if year is None and slot is None and type(number) is int and number >= 0:
        return f"P{number}"
    return None


def _calendar_conventions(financing_evidence):
    """Use a committed frequency when recorded; otherwise require consistent old evidence."""
    defaults = (("H", 6), ("Q", 3))
    if not isinstance(financing_evidence, Mapping):
        return defaults
    by_months = {6: "6/6", 3: "3/3"}
    has_months = "period_months" in financing_evidence
    has_name = "operating_frequency" in financing_evidence
    if not has_months and not has_name:
        return defaults
    raw_months = financing_evidence.get("period_months")
    raw_frequency = financing_evidence.get("operating_frequency")
    if has_months and (type(raw_months) is not int or raw_months not in by_months):
        return ()
    return tuple((prefix, months) for prefix, months in defaults
                 if (not has_months or raw_months == months)
                 and (not has_name or raw_frequency == by_months[months]))


def persisted_revenue_period_table(result):
    """Join independently persisted operating-period keys and dates onto raw revenue."""
    derivation = result.revenue_derivation
    rows = derivation.get("revenue_periods") if isinstance(derivation, Mapping) else None
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)) or not rows:
        return _unavailable("Run has no raw operating-period revenue series.")
    count = derivation.get("period_count")
    saved_axis = result.saved_operating_axis
    if not saved_axis or not all(isinstance(p, Mapping) and type(p.get("is_operation")) is bool for p in saved_axis):
        return _unavailable("Run has no complete typed operating calendar.")
    periods = [p for p in saved_axis if p["is_operation"]]
    if type(count) is not int or count != len(rows) or len(periods) != count:
        return _unavailable("Run revenue series and operating calendar have different or missing period counts.")
    amounts = {}
    for row in rows:
        if not isinstance(row, Mapping):
            return _unavailable("Unrecognised revenue period evidence.")
        key, amount = row.get("period_label"), finite_revenue_amount(row.get("revenue_keur_raw"))
        if not isinstance(key, str) or not key or key in amounts or amount is None:
            return _unavailable("Missing/duplicate period identifier or missing/non-numeric raw revenue.")
        amounts[key] = amount
    dates = [_date(p.get('date')) for p in periods]
    if None in dates or len(set(dates)) != count or dates != sorted(dates):
        return _unavailable("Operating period-end dates are missing, duplicated, invalid or not in time order.")
    actual_end_dates = [date.fromisoformat(value) for value in dates]
    conventions = _calendar_conventions(result.financing_evidence)
    if not conventions:
        return _unavailable("Saved calendar frequency evidence is invalid or contradictory.")
    for prefix, months in conventions:
        keys = [_period_key(p, end_date, prefix, months) for p, end_date in zip(periods, actual_end_dates)]
        if len(set(keys)) == count and set(keys) == amounts.keys():
            table = pd.DataFrame([[amounts[key] for key in keys]], index=[REVENUE_LINE], columns=dates)
            table.index.name = "Line Item"
            return table
    return _unavailable("Run revenue period identifiers or saved slots do not match the dated operating calendar.")


def read_revenue_period_total(worksheet, expected_dates):
    """Read the actual exported detail row. Never a source KPI, text, or a subtotal."""
    if worksheet is None:
        return None, "Revenue sheet is missing."
    title_rows = [cell.row for cell in worksheet["A"] if cell.value == PERIOD_TABLE]
    if len(title_rows) != 1:
        return None, "Expected exactly one revenue period table."
    start = title_rows[0] + 1
    headers = [cell.value for cell in worksheet[start]]
    while headers and headers[-1] is None:
        headers.pop()
    if not headers or headers[0] != "Line Item" or headers[-2:] != ["Source", "Notes"]:
        return None, "Revenue period table headers are incomplete."
    dates = headers[1:-2]
    if (not dates or any(_date(d) is None for d in dates) or len(set(dates)) != len(dates)
            or dates != sorted(dates) or tuple(dates) != tuple(str(d) for d in expected_dates)):
        return None, "Revenue period dates are missing, duplicated or do not match the Run calendar."
    target_rows = []
    for row in worksheet.iter_rows(min_row=start + 1):
        if row[0].value is None:
            break
        if row[0].value == REVENUE_LINE:
            target_rows.append(row)
    if len(target_rows) != 1:
        return None, "Expected exactly one dated Revenue kEUR row."
    values = [finite_revenue_amount(cell.value) for cell in target_rows[0][1:1 + len(dates)]]
    if None in values:
        return None, "A dated revenue amount is missing or not finite."
    try:
        return fsum(values), ""
    except OverflowError:
        return None, "Dated revenue total is outside the supported numeric range."
