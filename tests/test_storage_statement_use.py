"""Storage funding gaps remain diagnostic, with the original postings and financing authority."""
from copy import deepcopy
from itertools import accumulate

import pytest

from app.run_integrity import evidence_digest, run_integrity_checks
from app.run_integrity.contracts import TOL_KEUR
from app.run_integrity.storage_statement_use import STORAGE_STATEMENT_USE
from tests.bess_run_confirmation import run_storage
from tests.test_finco53_bess_creator_lifecycle import USER, _projection, _save
from tests.test_finco53c_bess_all_equity import _all_equity, _prepare
from tests.test_model_decision_workspace_v2 import env  # noqa: F401


def _check(report, cid):
    return next(row for row in report["checks"] if row["check_id"] == cid)


def _get(env, endpoint, project, **params):
    result = env.client.get("/v2/model-react/" + endpoint, params={"project": project, **params},
                            headers={"X-Finco-React-Request": "1"})
    assert result.status_code == 200, result.text[:900]
    return result.json()


def _assert_funding_unchanged(ws, *, senior):
    summary = ws.last_runtime_summary
    assert summary["bess_financing_structure"]["mode"] == ("SENIOR_DEBT" if senior else "ALL_EQUITY")
    assert (summary["senior_debt_keur"] > 0) is senior
    assert (summary["total_senior_ds_keur"] > 0) is senior
    assert (summary["min_dscr"] is not None) is senior
    assert summary["derived_shl_cash_keur"] == 0
    assert summary["senior_debt_keur"] + summary["sponsor_equity_sources_keur"] == pytest.approx(
        summary["total_project_uses_keur"], abs=TOL_KEUR)
    operating = [r for r in ws.last_integrity_evidence["sponsor"]["periods"] if not r["is_construction"]]
    assert operating and all(r[k] == 0 for r in operating for k in (
        "share_capital", "share_premium", "other_committed_equity", "additional_equity", "shl_contribution"))


def test_distressed_storage_preserves_unfunded_cash_and_balance_failure_through_real_run(env):
    """Wizard, typed Storage Save, cost confirmation, and actual Run; no release switches or engine stubs."""
    from app.persistence.run_history_repository import get_run_history
    from app.v2.react_run_statements import router as history_statements_router

    env.client.app.include_router(history_statements_router, prefix="/v2")
    record = _prepare(env, "Operating shortage battery", price_multiplier=0.25, horizon="3", tenor="2")
    _all_equity(env, record)
    before = len(get_run_history(USER, record.project_id))
    ws, _ = run_storage(env, record)
    assert before == 0
    [original] = get_run_history(USER, record.project_id)
    committed = original.integrity_evidence
    assert committed == ws.last_integrity_evidence
    assert original.runtime_snapshot_id == ws.last_runtime_snapshot_id
    _assert_funding_unchanged(ws, senior=False)
    balance_sheet = ws.last_financial_statements["balance_sheet"]
    assert ws.last_financial_statements["status"] == balance_sheet["status"] == "BALANCE_SHEET_DOES_NOT_BALANCE"
    project = record.project_code

    checks = _get(env, "diagnostics", project)["integrity"]
    assert checks["overall"] == "FAIL" and _check(checks, "EVIDENCE_DIGEST")["status"] == "PASS"
    assert _check(checks, "BALANCE_SHEET_BALANCES")["reason_code"] == "BALANCE_SHEET_IMBALANCE"
    assert _check(checks, "NO_UNFUNDED_CASH_DEFICIT")["reason_code"] == "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE"
    use = checks[STORAGE_STATEMENT_USE]
    assert use["status"] == "DIAGNOSTIC_ONLY" and "Do not use" in use["message"]
    assert use["tolerance_keur"] == TOL_KEUR
    rows = use["periods"]
    posted_operating = [r for r in balance_sheet["periods"] if not r["is_construction"]]
    assert len(rows) == len(posted_operating) == 6
    assert [r["period_end"] for r in rows] == [r["date"] for r in posted_operating]
    gaps = [r["deficit_after_reserves_keur"] for r in rows]
    assert min(gaps) > TOL_KEUR
    assert gaps == pytest.approx([-r["cash_before_reserves_keur"] for r in rows], abs=TOL_KEUR)
    assert gaps == pytest.approx([-r["signed_distribution_release_keur"] for r in rows], abs=TOL_KEUR)
    assert all(r[k] == 0 for r in rows for k in ("cash_entering_shareholder_waterfall_keur",
               "opening_unrestricted_cash_keur", "closing_unrestricted_cash_keur",
               "closing_distribution_account_keur", "closing_dsra_keur"))
    # Independent roll of the signed missing flows against the original statement residuals.
    # A missing expense payment is neither a zero balance nor a sponsor capital injection.
    assert [r["reported_balance_residual_keur"] for r in rows] == pytest.approx(list(accumulate(gaps)), abs=TOL_KEUR)
    assert [r["balance_check_keur"] for r in posted_operating] == [round(r["reported_balance_residual_keur"], 2) for r in rows]
    assert _check(checks, "BALANCE_SHEET_BALANCES")["max_abs_deviation"] == pytest.approx(sum(gaps), abs=TOL_KEUR)
    assert _check(checks, "NO_UNFUNDED_CASH_DEFICIT")["max_abs_deviation"] == pytest.approx(max(gaps), abs=TOL_KEUR)

    for endpoint in ("workspace", "statements"):
        status = _get(env, endpoint, project)["integrity"]
        assert status["status"] == "FAIL" and status[STORAGE_STATEMENT_USE]["status"] == "DIAGNOSTIC_ONLY"
    projection = _projection(env, record)
    changed = deepcopy(projection["contract"])
    changed["variable_om_eur_per_dc_mwh"] += 1
    assert _save(env, record, changed, projection).status_code == 303
    historical = _get(env, "analysis/run-statements", project, history_id=original.history_id)["statements"]
    assert historical["status_dimensions"]["input_freshness"] == "STALE"
    assert historical["integrity"][STORAGE_STATEMENT_USE]["status"] == "DIAGNOSTIC_ONLY"
    [readback] = get_run_history(USER, record.project_id)
    assert readback.integrity_evidence == committed and readback.financial_statements == original.financial_statements

    # A previously committed report without the new handoff cannot infer the signed release.
    older = deepcopy(committed)
    for row in older["cash"]:
        row.pop("storage_cash_handoff", None)
    older["digest"] = evidence_digest(older)
    older_report = run_integrity_checks(older).to_dict()
    assert older_report["overall"] == "FAIL"
    assert all(r["signed_distribution_release_keur"] is None for r in older_report[STORAGE_STATEMENT_USE]["periods"])
    older["cash"][0]["cash_after_senior_before_reserves"] = 79  # not the committed evidence anymore
    assert run_integrity_checks(older).to_dict()[STORAGE_STATEMENT_USE]["periods"] == []


@pytest.mark.parametrize("senior", [False, True])
def test_viable_storage_still_balances_and_retains_financing(env, senior):
    record = _prepare(env, "Viable financing battery", horizon="3", tenor="2")
    if not senior:
        _all_equity(env, record)
    ws, _ = run_storage(env, record)
    _assert_funding_unchanged(ws, senior=senior)
    integrity = _get(env, "diagnostics", record.project_code)["integrity"]
    assert integrity["overall"] == "PASS", integrity
    assert STORAGE_STATEMENT_USE not in integrity
    assert ws.last_financial_statements["status"] == "OK"
    posted = [r for r in ws.last_integrity_evidence["balance_sheet"] if r["reported_balance_check"] is not None]
    assert len(posted) >= 6 and all(abs(r["reported_balance_check"]) <= TOL_KEUR for r in posted)
    assert STORAGE_STATEMENT_USE not in _get(env, "statements", record.project_code)["integrity"]

    # In a no-debt run, the operating axis is still mandatory. A construction zero is not a substitute.
    if not senior:
        ev = deepcopy(ws.last_integrity_evidence)
        ev["balance_sheet"][-1]["reported_balance_check"] = None
        ev["digest"] = evidence_digest(ev)
        view = run_integrity_checks(ev).to_dict()
        assert view["overall"] == "INCOMPLETE"
        assert _check(view, "BALANCE_SHEET_BALANCES")["reason_code"] == "STORAGE_OPERATING_BALANCE_SHEET_COVERAGE_INCOMPLETE"
        assert view[STORAGE_STATEMENT_USE]["status"] == "EVIDENCE_UNAVAILABLE"
