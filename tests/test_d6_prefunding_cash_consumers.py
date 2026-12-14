"""D-6 SHL prefunding cash: dated ownership proof and every consumer, on a run with POSITIVE prefunding.

ALL_AT_FC sponsor funding at 30 % gearing contributes the whole SHL cash at financial close, ahead of the uses it
funds. The difference between SHL cash contributed and SHL cash allocated to uses is cash held by the SPV for
construction uses (purpose, from the funding authority; no legal restriction is asserted). It is its own asset
line: never unrestricted cash, never CAPEX (GFA), never DSRA, never distributable. The SHL liability is the cash
contributed plus accrued PIK.

Schema: evidence written before this line existed has the key on no row (valid historical record); evidence written
since has it on every row (None where not applicable). A mix is incomplete and is never read as historical.
"""
from __future__ import annotations

import copy
from decimal import Decimal

import pytest

from app.services.production_financial_authority import run_clean_production
from test_d6_construction_balance_sheet_posting import CASES, TOL, _d

CASE = "solar_one_tax_year_all_at_fc_pik_g30"


@pytest.fixture(scope="module")
def run():
    return run_clean_production(CASES[CASE]())


def _construction(fs):
    IS = {p.period_index: p for p in fs.income_statement_periods}
    return [b for b in fs.balance_sheet_periods if IS[b.period_index].is_construction]


def test_dated_ownership_bridge_liability_and_asset(run):
    fs = run.financial_statements_result
    fin = run.g2c_result.financing_result
    funding = sorted(fin.construction_funding.periods, key=lambda p: p.period_end)
    cfin = fin.construction_financing
    construction = _construction(fs)
    assert len(construction) >= 2 and all(b.balance_check_keur is not None for b in construction)
    contributed = allocated = Decimal(0)
    held = []
    for b in construction:
        rows = [p for p in funding if p.period_end <= b.period_end]
        contributed = sum((_d(p.sponsor_shl_cash_contribution_keur) for p in rows), Decimal(0))
        allocated = _d(rows[-1].cumulative_shl_cash_draw_keur)
        pik = sum((_d(v) for e, v in zip(cfin.period_end_dates, cfin.shl_pik_accrual_keur) if e <= rows[-1].period_end),
                  Decimal(0))
        prefunding = contributed - allocated
        held.append(prefunding)
        assert abs(prefunding - _d(rows[-1].closing_unutilised_shl_cash_keur)) <= TOL
        assert abs(_d(b.construction_prefunding_cash_keur) - prefunding) <= TOL
        assert abs(_d(b.shl_balance_keur) - (contributed + pik)) <= TOL                       # liability
        # No double count: GFA is cumulative uses only; no unrestricted cash, DSRA or distribution account.
        assert abs(_d(b.gross_fixed_assets_keur) - _d(rows[-1].cumulative_project_cash_uses_keur)) <= TOL
        assert b.unrestricted_cash_keur == 0.0
        assert (b.dsra_balance_keur or 0.0) == 0.0 and (b.distribution_account_balance_keur or 0.0) == 0.0
        assert abs(_d(b.balance_check_keur)) <= TOL
    assert held[0] > 1000 and held[-1] == 0                                                   # consumed by COD
    # Sources = uses over construction; all SHL contributed is allocated to uses by COD.
    assert abs(contributed - allocated) <= TOL
    # COD transition: no prefunding line on operating columns.
    construction_idx = {b.period_index for b in construction}
    assert all(b.construction_prefunding_cash_keur is None for b in fs.balance_sheet_periods
               if b.period_index not in construction_idx)
    # Never distributable: no construction-period distribution.
    for w in run.g2c_result.waterfall_periods:
        if w.is_construction:
            assert (getattr(w, "distributable_keur", 0.0) or 0.0) == 0.0


def test_api_serializer_export_projection_drilldown_and_reporting_carry_the_line(run):
    from app.api.project_runner import _serialize_financial_statements
    from app.export.clean_statements_adapter import serialize_clean_statements, _bs_complete_totals
    from app.workbook.runtime_projection import FS_BS_ROW_DEFS, project_rows, aggregate_to_annual
    from app.export.institutional_reporting_v2 import _BS_SPECS

    fs = run.financial_statements_result
    first = _construction(fs)[0]
    payload = _serialize_financial_statements(fs, clean_run=run)
    bs = payload["balance_sheet"]["periods"] if isinstance(payload["balance_sheet"], dict) else payload["balance_sheet"]
    row = next(p for p in bs if p["period_index"] == first.period_index)
    assert abs(row["construction_prefunding_cash_keur"] - first.construction_prefunding_cash_keur) <= 0.005  # API: 2 dp
    assert all("construction_prefunding_cash_keur" in p for p in bs)                          # every row: schema
    # Export adapter: total assets include the line (persisted totals absent -> components).
    view = serialize_clean_statements(fs)
    vrow = next(p for p in view.balance_sheet.periods if p.period_index == first.period_index)
    assert abs(vrow.construction_prefunding_cash_keur - first.construction_prefunding_cash_keur) <= 1e-9
    # Runtime projection: the row exists, and fallback total assets include the line.
    row_keys = [r[0] for r in FS_BS_ROW_DEFS]
    assert "construction_prefunding_cash_keur" in row_keys
    stripped = dict(row)
    stripped.pop("total_assets_keur", None)
    stripped.pop("total_liabilities_equity_keur", None)
    rows = project_rows(FS_BS_ROW_DEFS, [stripped])
    ta = next(r for r in rows if r["key"] == "total_assets_keur") if isinstance(rows[0], dict) and "key" in rows[0] else None
    if ta is not None:
        expected = (row["net_fixed_assets_keur"] + row["cash_keur"] + row["dsra_balance_keur"]
                    + row["distribution_account_keur"] + row["construction_prefunding_cash_keur"]
                    + max(0.0, -row["net_cit_payable_keur"]))
        assert abs(ta["values"][0] - expected) <= 1e-6
    assert any(spec[-1] == "construction_prefunding_cash_keur" for spec in _BS_SPECS)


def test_integrity_check_passes_and_schema_is_not_mistaken_for_historical(run):
    from app.run_integrity import build_run_integrity_evidence, run_integrity_checks
    from app.run_integrity.checks import check_balance_sheet

    evidence = build_run_integrity_evidence(run)
    rows = evidence["balance_sheet"]
    assert all("construction_prefunding_cash" in r for r in rows)
    assert any((r["construction_prefunding_cash"] or 0.0) > 1000 for r in rows)
    assert check_balance_sheet(evidence).status.value in ("PASS", "OK")

    historical = copy.deepcopy(evidence)
    for r in historical["balance_sheet"]:
        r.pop("construction_prefunding_cash")
    # A historical record (no key anywhere) is evaluated on its own terms; this run's posted prefunding columns
    # then cannot balance without the line, so they FAIL rather than pass silently.
    assert check_balance_sheet(historical).status.value == "FAIL"

    incomplete = copy.deepcopy(evidence)
    incomplete["balance_sheet"][0].pop("construction_prefunding_cash")
    result = check_balance_sheet(incomplete)
    assert result.status.value == "UNAVAILABLE"
    assert "BALANCE_SHEET_PREFUNDING_SCHEMA_INCOMPLETE" in str(result.to_dict())

    dropped = copy.deepcopy(evidence)
    r0 = next(r for r in dropped["balance_sheet"] if (r["construction_prefunding_cash"] or 0.0) > 1000)
    r0["construction_prefunding_cash"] = None
    assert check_balance_sheet(dropped).status.value == "FAIL"                                 # never read as zero

    nonfinite = copy.deepcopy(evidence)
    next(r for r in nonfinite["balance_sheet"] if (r["construction_prefunding_cash"] or 0.0) > 1000)[
        "construction_prefunding_cash"] = float("nan")
    assert check_balance_sheet(nonfinite).status.value in ("UNAVAILABLE", "FAIL")

    # A NaN on an otherwise complete operating row is never skipped as a construction column.
    nan_op = copy.deepcopy(evidence)
    op = [r for r in nan_op["balance_sheet"] if r["construction_prefunding_cash"] is None
          and isinstance(r.get("senior_debt"), float)][-1]
    op["retained_earnings"] = float("nan")
    res = check_balance_sheet(nan_op)
    assert res.status.value == "UNAVAILABLE" and "BALANCE_SHEET_NON_FINITE_COMPONENT" in str(res.to_dict())

    # additional_equity present but None on an evaluated row is missing, not zero.
    ae_none = copy.deepcopy(evidence)
    op = [r for r in ae_none["balance_sheet"] if r["construction_prefunding_cash"] is None
          and isinstance(r.get("senior_debt"), float)][-1]
    assert "additional_equity" in op
    op["additional_equity"] = None
    assert check_balance_sheet(ae_none).status.value == "UNAVAILABLE"


def _numeric_leaves(node, path=()):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _numeric_leaves(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _numeric_leaves(v, path + (i,))
    elif isinstance(node, float):
        yield path


def test_integrity_payloads_are_strict_json_for_every_non_finite_evidence_value(run):
    """A FAIL/UNAVAILABLE payload must stay valid JSON (no NaN/Infinity tokens) whatever value is non-finite; a
    non-finite deviation is reported as None with a named reason, never as a number and never as PASS."""
    import json

    from app.run_integrity import build_run_integrity_evidence, run_integrity_checks
    from app.run_integrity.checks import _verdict
    from app.run_integrity.evidence import evidence_digest

    direct = _verdict("X", "x", [0.0, float("nan")], 1e-6, "X_FAIL", evaluated=2)
    assert direct.status.value == "FAIL" and direct.max_abs_deviation is None
    assert "NON_FINITE" in direct.detail
    json.dumps(direct.to_dict(), allow_nan=False)

    evidence = build_run_integrity_evidence(run)
    baseline = run_integrity_checks(evidence).to_dict()
    json.dumps(baseline, allow_nan=False)
    assert baseline["overall"] == "PASS"
    leaves = list(_numeric_leaves(evidence))
    assert len(leaves) > 50
    for bad in (float("nan"), float("inf"), float("-inf")):
        for path in leaves:
            mutated = copy.deepcopy(evidence)
            node = mutated
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = bad
            report = run_integrity_checks(mutated).to_dict()
            json.dumps(report, allow_nan=False)                     # raises ValueError on NaN/Infinity
            # Re-seal the digest so the digest check cannot mask the others: whenever a non-finite value changes
            # any check's result, the run as a whole is never PASS (an unread field leaves every check unchanged).
            mutated["digest"] = evidence_digest(dict(mutated))
            resealed = run_integrity_checks(mutated).to_dict()
            json.dumps(resealed, allow_nan=False)
            if resealed["checks"] != baseline["checks"]:
                assert resealed["overall"] != "PASS", (path, bad)
                changed = [c for c, b in zip(resealed["checks"], baseline["checks"]) if c != b]
                assert all(c["status"] != "PASS" for c in changed), (path, bad, changed)


def test_non_finite_debt_service_and_cash_balance_are_never_skipped(run):
    """Non-finite values never drop out of a check as 'not due' / 'funded' (they used to compare False and vanish)."""
    from app.run_integrity import build_run_integrity_evidence
    from app.run_integrity.checks import check_dscr_identity as check_dscr, check_no_unfunded_deficit

    evidence = build_run_integrity_evidence(run)
    assert check_dscr(evidence).status.value == "PASS"
    assert check_no_unfunded_deficit(evidence).status.value == "PASS"
    for bad in (float("nan"), float("inf"), float("-inf")):
        m = copy.deepcopy(evidence)
        m["senior_debt"]["periods"][0]["debt_service"] = bad
        r = check_dscr(m)
        assert r.status.value == "UNAVAILABLE" and r.reason_code == "DEBT_SERVICE_NON_FINITE", (bad, r)
        m = copy.deepcopy(evidence)
        m["balance_sheet"][-1]["unrestricted_cash"] = bad
        r = check_no_unfunded_deficit(m)
        assert r.status.value == "UNAVAILABLE" and r.reason_code == "CASH_BALANCE_NON_FINITE", (bad, r)


def test_non_finite_published_xirr_is_never_a_pass(run):
    """A return published with status OK but a non-finite value cannot reproduce from the flows: FAIL, JSON-safe."""
    import json

    from app.run_integrity import build_run_integrity_evidence
    from app.run_integrity.checks import check_sponsor_return_inputs

    evidence = build_run_integrity_evidence(run)
    assert check_sponsor_return_inputs(evidence).status.value == "PASS"
    for key in ("pure_equity_xirr", "total_sponsor_xirr"):
        for bad in (float("nan"), float("inf"), float("-inf")):
            mutated = copy.deepcopy(evidence)
            mutated["sponsor"]["reported"][key] = bad
            result = check_sponsor_return_inputs(mutated)
            assert result.status.value == "FAIL", (key, bad, result)
            assert result.reason_code == "XIRR_RECOMPUTATION_MISMATCH" and result.max_abs_deviation is None
            json.dumps(result.to_dict(), allow_nan=False)
