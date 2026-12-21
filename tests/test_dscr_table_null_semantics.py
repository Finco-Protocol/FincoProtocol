"""Preserve non-applicable DSCR across period and annual output."""
from datetime import date
from types import MappingProxyType, SimpleNamespace

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.router import router
from app.runtime.model_execution import reset_model_executor_for_tests

from app.output_tables import aggregate_period_table_annual, build_debt_table


def test_annual_dscr_preserves_signed_zero_and_missing_values():
    points = [
        (2030, 6, None), (2030, 12, 1.24),
        (2031, 6, float("inf")), (2031, 12, None),
        (2032, 6, 0), (2032, 12, 1.1),
        (2033, 6, -0.5), (2033, 12, None),
    ]
    periods = [SimpleNamespace(end_date=None, date=date(y, m, 1), dscr=r, senior_ds_keur=1)
               for y, m, r in points]
    periods += [SimpleNamespace(end_date=None, date=None, period=19, dscr=None)]
    df = build_debt_table(SimpleNamespace(periods=periods))
    assert pd.isna(df.loc["DSCR", "2030-06-01"])
    assert "19" in df.columns and "None" not in df.columns
    annual = aggregate_period_table_annual(df)
    assert annual.loc["DSCR", "2030"] == 1.24
    assert pd.isna(annual.loc["DSCR", "2031"])
    assert annual.loc["DSCR", "2032"] == 0
    assert annual.loc["DSCR", "2033"] == -0.5
    assert annual.loc["Senior Debt Service", "2030"] == 2


def test_typed_missing_ratios_do_not_turn_into_real_numbers():
    periods = [MappingProxyType({"dscr": value}) for value in ("n/a", "0", True, float("nan"))]
    assert build_debt_table(SimpleNamespace(periods=periods)).loc["DSCR"].isna().all()


def test_wind_run_http_returns_annual_min_of_available_dscr(monkeypatch):
    monkeypatch.setenv("FINCO_MODEL_EXECUTION_MODE", "thread")
    reset_model_executor_for_tests(None)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    try:
        with TestClient(app) as client:
            responses = [client.post("/api/run", json={"project_type": "Wind", "scenario": "Base", "period_view": view})
                         for view in ("Semiannual", "Annual")]
    finally:
        reset_model_executor_for_tests(None)
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    # The existing API encodes rows in order; DSCR is the fifth debt-table row.
    period, annual = (r.json()["tables"]["debt"][4] for r in responses)
    assert all(date.fromisoformat(header).isoformat() == header for header in period)
    assert None in period.values() and None in annual.values()
    assert any(value > 0 for value in period.values() if value is not None)
    for year, value in annual.items():
        applicable = [ratio for day, ratio in period.items() if day[:4] == year and ratio is not None]
        if applicable:
            assert value == pytest.approx(min(applicable))
        else:
            assert value is None
