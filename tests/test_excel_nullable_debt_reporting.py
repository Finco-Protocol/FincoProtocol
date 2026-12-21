"""Both existing workbook serializers preserve actual coverage and period dates."""
from io import BytesIO

import openpyxl
import pandas as pd
import pytest

from app.excel_export import _coverage_text, _write_sheet
from app.export.institutional_workbook import _write_dataframe_section
from app.output_tables import build_debt_table
from app.services.v2_export_service import _RuntimeResultAdapter


@pytest.mark.parametrize("layout", ["legacy", "institutional"])
def test_serialized_debt_has_dated_headers_and_explicit_na_distinct_from_zero(layout):
    periods = [
        {"date": "2032-03-31", "period": 1, "dscr": None},
        {"date": "2032-06-30", "period": 2, "dscr": 0.0},
        {"date": "2032-09-30", "period": 3, "dscr": -0.75},
    ]
    table = build_debt_table(_RuntimeResultAdapter({}, {"periods": periods}))
    out = BytesIO()
    if layout == "legacy":
        with pd.ExcelWriter(out, engine="openpyxl") as writer:
            _write_sheet(writer, "Debt", table, number_format={"DSCR": "0.00x"})
    else:
        wb = openpyxl.Workbook()
        _write_dataframe_section(wb.active, 1, "Debt", table, "runtime", "")
        wb.save(out)
    ws = openpyxl.load_workbook(out, data_only=True).active
    rows = list(ws.values)
    assert rows[0 if layout == "legacy" else 1][1:4] == tuple(p["date"] for p in periods)
    values = next(row for row in rows if row[0] == "DSCR")
    assert values[1:4] == ("n/a", 0, -.75)


@pytest.mark.parametrize(("ratio", "label"), [
    (None, "n/a"), (float("inf"), "n/a"), (float("nan"), "n/a"),
    (0.0, "0.000"), (-0.75, "-0.750"),
])
def test_excel_summary_reports_only_finite_coverage(ratio, label):
    assert _coverage_text(ratio) == label
