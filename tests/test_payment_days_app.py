"""Days until collection and payment in the real application: saved, run, shown, exported, refused by name; closed by default."""
from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.workbook import calculation_methods as methods
from tests.model_mutation_csrf import post_valid_mutation
from tests.run_clone_csrf import post_valid_csrf
from tests.test_model_decision_workspace_v2 import env  # noqa: F401  (fixture)
from tests.test_model_financing_f2 import _workbook_tokens, run, save
from tests.test_sc34_statements_drilldown import history

FIELD = "project_setup.calendar.payment_days"
SWITCH = "PAYMENT_DAYS_ACTIVATION_ENABLED"


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, SWITCH, True)


def _plan(env, record):  # noqa: F811
    return env.client.get("/v2/model-react/construction-timing", params={"project": record.project_code}).json()


def _run_text(env, record):  # noqa: F811
    return post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                           data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code))).text


def test_closed_the_days_are_neither_shown_nor_saved(env):  # noqa: F811
    record = env.create("solar")
    assert "payment_days" not in _plan(env, record)
    assert "not available now" in save(env, record, "45/30", field=FIELD).text
    assert "payment_days" not in _plan(env, record)


@pytest.mark.parametrize("kind", ["solar", "ev_charging"])
def test_saved_run_shown_exported_and_closed_again(env, opened, monkeypatch, kind):  # noqa: F811
    record = env.create(kind)
    before, _ = run(env, record)
    assert _plan(env, record)["payment_days"] == {"available": True, "collect": 0, "pay": 0, "max": 365, "field_id": FIELD, "saved": ""}
    for bad in ("45", "400/0", "-1/3", "1.5/2", "abc"):
        assert "whole number" in save(env, record, bad, field=FIELD).text
    assert save(env, record, "30/45", field=FIELD).status_code == 200
    assert len(history(record)) == 1                                                          # Save is not a Run
    ws, _ = run(env, record)
    assert ws.last_runtime_composite_hash != before.last_runtime_composite_hash
    assert _plan(env, record)["payment_days"]["collect"] == 30
    statements = ws.last_financial_statements
    assert statements["payment_days"]["method_id"] == "COLLECTION_PAYMENT_DAYS_V1" and "payment_days" not in before.last_financial_statements
    kept = history(record)[-1].integrity_evidence
    settled = kept["payment_days"]["settlement"]
    assert kept["sponsor"]["periods"][-1]["date"] == settled["date"]
    assert kept["sponsor"]["periods"][-1]["total_sponsor_net"] == pytest.approx(settled["amount"])
    from app.run_integrity import CheckStatus, run_integrity_checks
    failed = [(c.check_id, c.reason) for c in run_integrity_checks(kept).checks if c.status is CheckStatus.FAIL]
    assert failed == []

    from app.workbook.runtime_projection import balance_sheet_row_defs, project_rows
    rows = {r["key"]: r["values"] for r in project_rows(balance_sheet_row_defs(statements["balance_sheet"]["periods"]), statements["balance_sheet"]["periods"])}
    assert rows["receivables_keur"][-1] > 0 and rows["payables_keur"][-1] > 0
    for assets, claims in zip(rows["total_assets_keur"], rows["total_liabilities_equity_keur"]):
        assert (assets is None) == (claims is None) and (assets is None or abs(assets - claims) < .02)
    assert not any(k == "receivables_keur" for k, *_ in balance_sheet_row_defs(before.last_financial_statements["balance_sheet"]["periods"]))

    page = env.client.get("/v2/model-react/analysis/diagnostics", params={"project": record.project_code})
    assert page.status_code != 500
    file = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})
    assert file.status_code == 200
    text = {str(c) for sheet in load_workbook(BytesIO(file.content), read_only=True) for row in sheet.iter_rows(values_only=True) for c in row if isinstance(c, str)}
    assert {"Still to collect", "Still to pay"} & text or {"Still to Collect", "Still to Pay"} <= text

    monkeypatch.setattr(methods, SWITCH, False)
    assert _plan(env, record)["payment_days"]["available"] is False
    assert "not available now" in _run_text(env, record) and len(history(record)) == 2
    assert save(env, record, "0/0", field=FIELD).status_code == 200
    again, _ = run(env, record)
    assert again.last_sponsor_schedule["summary"] == before.last_sponsor_schedule["summary"]


def test_identities_between_statements_include_the_open_amounts(env, opened):  # noqa: F811
    from app.v2 import diagnostics_dx_checks as dx
    record = env.create("solar")
    save(env, record, "60/30", field=FIELD)
    ws, _ = run(env, record)
    facts = dx.Facts.from_workspace(ws, digest_ok=True)
    for name in ("DX-OPEX-001", "DX-REV-001", "DX-CASH-001"):
        periods, _ = dx.EVALUATORS[name](facts)
        assert {p["status"] for p in periods} <= {dx.PASS, dx.NOT_APPLICABLE}, name


def test_cash_that_does_not_reach_is_named_to_the_user(env, opened):  # noqa: F811
    record = env.create("solar")
    save(env, record, "330/0", field=FIELD)
    assert "does not reach the interest" in _run_text(env, record) and history(record) == []


def test_a_battery_keeps_its_own_payments(env, opened):  # noqa: F811
    from app.workbook import payment_days
    with pytest.raises(ValueError, match="PAYMENT_DAYS_TECHNOLOGY"):
        payment_days.apply(None, {"payment_days": "30/30"}, project_type="Storage")
