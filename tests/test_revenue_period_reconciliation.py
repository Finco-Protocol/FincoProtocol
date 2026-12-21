"""Existing workbook revenue check must reflect the selected Run's dated raw amounts."""
from copy import deepcopy
from dataclasses import replace
from types import MappingProxyType

import pytest
from openpyxl import Workbook

from app.export.institutional_workbook import (
    _build_export_bundle, _write_dataframe_section, _write_reconciliation_sheet,
)
from app.export.revenue_reconciliation import (
    PERIOD_TABLE, REVENUE_CHECK, REVENUE_LINE, persisted_revenue_period_table, read_revenue_period_total,
)
from app.services.v2_export_service import _RuntimeResultAdapter


def _evidence():
    # Deliberately unordered raw rows, construction, two years, a stub, a true
    # zero and negative amount. Rounded/text representations are NOT authority.
    schedule = {"periods": [
        {"is_operation": False, "date": "2032-10-04", "period": 1},
        {"is_operation": True, "date": "2032-12-31", "year_index": 2032, "period_in_year": 2, "period": 2},
        {"is_operation": True, "date": "2033-06-30", "year_index": 2033, "period_in_year": 1, "period": 3},
        {"is_operation": True, "date": "2033-07-14", "year_index": 2033, "period_in_year": 2, "period": 4},
    ]}
    rows = [
        {"period_label": "Y2033-H1", "revenue_keur_raw": 0.0, "revenue_keur": "90 kEUR"},
        {"period_label": "Y2033-H2", "revenue_keur_raw": -3.13527, "revenue_keur": "-3 kEUR"},
        {"period_label": "Y2032-H2", "revenue_keur_raw": 10.24519, "revenue_keur": "10 kEUR"},
    ]
    return {"period_count": 3, "revenue_periods": rows}, schedule


def _table(derivation, schedule):
    # Same immutable mapping/tuples contract as persisted RuntimeResult.
    raw = dict(derivation, revenue_periods=tuple(MappingProxyType(row) for row in derivation["revenue_periods"]))
    return persisted_revenue_period_table(_RuntimeResultAdapter({"revenue_derivation": MappingProxyType(raw)}, schedule))


def test_raw_receipt_joins_dates_not_position_or_rounded_pnl_and_does_not_mutate():
    derivation, schedule = _evidence()
    original = deepcopy((derivation, schedule))
    df = _table(derivation, schedule)
    assert list(df.columns) == ["2032-12-31", "2033-06-30", "2033-07-14"]
    assert df.loc[REVENUE_LINE].tolist() == [10.24519, 0.0, -3.13527]
    assert (derivation, schedule) == original


@pytest.mark.parametrize("case", ["missing_id", "duplicate_id", "missing_raw", "text_raw", "nan", "bool",
                                   "truncated_rows", "truncated_calendar", "duplicate_date", "missing_date", "no_detail",
                                   "wrong_period", "repeated_axis_key", "garbled_date", "missing_operation_flag"])
def test_unusable_or_partial_receipts_fail_unavailable_instead_of_zero(case):
    d, s = _evidence()
    rows, periods = d["revenue_periods"], s["periods"]
    if case == "missing_id": del rows[0]["period_label"]
    elif case == "duplicate_id": rows[0]["period_label"] = rows[1]["period_label"]
    elif case == "missing_raw": del rows[0]["revenue_keur_raw"]
    elif case == "text_raw": rows[0]["revenue_keur_raw"] = "0.0"
    elif case == "nan": rows[0]["revenue_keur_raw"] = float("nan")
    elif case == "bool": rows[0]["revenue_keur_raw"] = False
    elif case == "truncated_rows": rows.pop()
    elif case == "truncated_calendar": periods.pop()
    elif case == "duplicate_date": periods[-1]["date"] = periods[-2]["date"]
    elif case == "missing_date": del periods[-1]["date"]
    elif case == "garbled_date": periods[-1]["date"] += "what"
    elif case == "missing_operation_flag": del periods[0]["is_operation"]
    elif case == "no_detail": rows.clear()
    elif case == "wrong_period": rows[0]["period_label"] = "Y2033-Q1"
    elif case == "repeated_axis_key": periods[-1]["period_in_year"] = periods[-2]["period_in_year"]
    t = _table(d, s)
    assert t.empty and t.attrs["unavailable_reason"]


def test_quarterly_keys_and_genuinely_zero_are_supported():
    d, s = _evidence()
    for r in d["revenue_periods"]:
        r["period_label"] = r["period_label"].replace("H", "Q")
        r["revenue_keur_raw"] = 0.0
    df = _table(d, s)
    ws = Workbook().active
    _write_dataframe_section(ws, 1, PERIOD_TABLE, df, "runtime", "")
    assert read_revenue_period_total(ws, df.columns) == (0.0, "")


@pytest.mark.parametrize("value", [None, "0.0", "1,002 kEUR", True, float("nan"), float("inf")])
def test_invalid_or_missing_lifetime_evidence_is_not_a_reported_value(value):
    assert _RuntimeResultAdapter({"total_revenue_keur": value}, {}).total_revenue_keur is None
    assert _RuntimeResultAdapter({"total_revenue_keur": 0.0}, {}).total_revenue_keur == 0.0


@pytest.fixture(scope="module")
def reference_bundle():
    return _build_export_bundle("generic_solar_reference")


@pytest.mark.parametrize(("damage", "expected"), [
    ("none", "PASS"), ("changed_cell", "FAIL"), ("duplicate_metric", "NOT_AVAILABLE"),
    ("absent_metric", "NOT_AVAILABLE"), ("duplicate_date", "NOT_AVAILABLE"),
    ("missing_date", "NOT_AVAILABLE"), ("missing_amount", "NOT_AVAILABLE"), ("formula", "NOT_AVAILABLE"),
    ("absent_runtime", "NOT_AVAILABLE"), ("nonfinite_runtime", "NOT_AVAILABLE"),
])
def test_serialized_revenue_or_missing_evidence_controls_reconciliation(reference_bundle, damage, expected):
    bundle = reference_bundle
    wb = Workbook()
    ws = wb.active
    ws.title = "Revenue"
    detail = bundle.revenue_table.copy()
    # Competing revenue-like labels must NEVER displace the canonical row, even first.
    detail.loc["CO2 revenue kEUR"] = 0
    detail = detail.loc[["CO2 revenue kEUR"] + list(bundle.revenue_table.index)]
    _write_dataframe_section(ws, 1, PERIOD_TABLE, detail, "runtime", "Untouched cosmetic note")
    idx = next(row[0].row for row in ws.iter_rows() if row[0].value == REVENUE_LINE)
    if damage == "changed_cell": ws.cell(idx, 2).value += 17
    elif damage == "duplicate_metric": ws.cell(3, 1).value = REVENUE_LINE
    elif damage == "absent_metric": ws.cell(idx, 1).value = "Total revenue by tariff"
    elif damage == "duplicate_date": ws.cell(2, 2).value = ws.cell(2, 3).value
    elif damage == "missing_date": ws.cell(2, 2).value = None
    elif damage == "missing_amount": ws.cell(idx, 2).value = None
    elif damage == "formula": ws.cell(idx, 2).value = "=1+2"
    elif damage in ("absent_runtime", "nonfinite_runtime"):
        invalid_total = None if damage == "absent_runtime" else float("inf")
        class MissingTotal:
            def __getattr__(self, field):
                return invalid_total if field == "total_revenue_keur" else getattr(reference_bundle.runtime_result, field)
        bundle = replace(bundle, runtime_result=MissingTotal())
    recon = wb.create_sheet("Reconciliation")
    _write_reconciliation_sheet(recon, bundle)
    row = next(r for r in recon.iter_rows() if r[0].value == REVENUE_CHECK)
    assert row[6].value == expected
    assert row[4].value == 1e-3
    if expected == "NOT_AVAILABLE":
        assert row[6].comment and row[3].value is None
