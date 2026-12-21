"""Existing workbook revenue check must reflect the selected Run's dated raw amounts."""
from copy import deepcopy
from dataclasses import replace
from io import BytesIO
from types import MappingProxyType

import pytest
from openpyxl import Workbook, load_workbook

from app.export.institutional_workbook import (
    _build_export_bundle, _write_dataframe_section, _write_reconciliation_sheet, export_institutional_workbook_from_bundle,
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


def _table(derivation, schedule, *, frequency=None):
    # Same immutable mapping/tuples contract as persisted RuntimeResult.
    raw = dict(derivation, revenue_periods=tuple(MappingProxyType(row) for row in derivation["revenue_periods"]))
    summary = {"revenue_derivation": MappingProxyType(raw)}
    if frequency is not None:
        summary["financing_evidence"] = MappingProxyType(frequency)
    return persisted_revenue_period_table(_RuntimeResultAdapter(summary, schedule))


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


def _quarterly(d, s):
    # The partial last period ends in July; it remains Q3, not Q2.
    for raw, slot, saved in zip(d["revenue_periods"], (2, 3, 4), (s["periods"][2], s["periods"][3], s["periods"][1])):
        raw["period_label"] = f'Y{saved["year_index"]}-Q{slot}'
        saved["period_in_year"] = slot


@pytest.mark.parametrize("tag", [None, {"period_months": 3, "operating_frequency": "3/3"}])
def test_quarterly_keys_and_genuinely_zero_are_supported(tag):
    d, s = _evidence()
    _quarterly(d, s)
    for r in d["revenue_periods"]:
        r["revenue_keur_raw"] = 0.0
    df = _table(d, s, frequency=tag)
    ws = Workbook().active
    _write_dataframe_section(ws, 1, PERIOD_TABLE, df, "runtime", "")
    assert read_revenue_period_total(ws, df.columns) == (0.0, "")


@pytest.mark.parametrize("damage", ["shifted_calendar_year", "swapped_halves", "swapped_quarters",
                                     "contradicts_saved_frequency", "conflicting_frequency_tags"])
def test_agreeing_period_labels_and_slots_do_not_override_the_actual_dates(damage):
    d, s = _evidence()
    freq = None
    if damage == "shifted_calendar_year":
        for p in s["periods"][1:]:
            p["year_index"] += 1
        for row in d["revenue_periods"]:
            old, slot = row["period_label"].split("-")
            row["period_label"] = f"Y{int(old[1:]) + 1}-{slot}"
    elif damage == "swapped_halves":
        for p in s["periods"][1:]:
            p["period_in_year"] = 3 - p["period_in_year"]
        for row in d["revenue_periods"]:
            row["period_label"] = row["period_label"][:-1] + str(3 - int(row["period_label"][-1]))
    elif damage == "swapped_quarters":
        _quarterly(d, s)
        s["periods"][2]["period_in_year"], s["periods"][3]["period_in_year"] = 3, 2
        d["revenue_periods"][0]["period_label"], d["revenue_periods"][1]["period_label"] = "Y2033-Q3", "Y2033-Q2"
    elif damage == "contradicts_saved_frequency":
        _quarterly(d, s)
        freq = {"period_months": 6, "operating_frequency": "6/6"}
    elif damage == "conflicting_frequency_tags":
        freq = {"period_months": 6, "operating_frequency": "3/3"}
    original = deepcopy((d, s, freq))
    table = _table(d, s, frequency=freq)
    assert table.empty and "calendar" in table.attrs["unavailable_reason"]
    assert (d, s, freq) == original


def test_bad_calendar_cannot_pass_even_when_lifetime_revenue_matches_in_serialized_xlsx(reference_bundle):
    d, s = _evidence()
    s["periods"][-1]["year_index"] += 1
    d["revenue_periods"][1]["period_label"] = "Y2034-H2"
    table = _table(d, s)
    run_total = sum(p["revenue_keur_raw"] for p in d["revenue_periods"])
    bundle = replace(reference_bundle, revenue_table=table, runtime_result=replace(
        reference_bundle.runtime_result, total_revenue_keur=run_total))
    wb = load_workbook(BytesIO(export_institutional_workbook_from_bundle(bundle)), data_only=True)
    row = next(r for r in wb["Reconciliation"].iter_rows() if r[0].value == REVENUE_CHECK)
    assert row[6].value == "NOT_AVAILABLE"
    assert row[1].value is None and row[2].value == pytest.approx(run_total)
    assert row[6].comment and "calendar" in row[6].comment.text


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
