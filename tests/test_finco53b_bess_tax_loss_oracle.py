"""FINCO53B - Storage tax evidence: explicit CIT rate (incl. 0 %), loss-making and loss-carryforward Runs.

Closes the FINCO53A oracle gap "(iv) only a profitable case is exercised, so the loss carry-forward is not tested" and
corrects the earlier statement that the tax depreciation / loss roll is not persisted for a Storage Run: it IS persisted, read
only, in ``financing_evidence.financial_core_v1.tax_provenance_v1`` (FIN-V2-3, ``CALCULATED_FROM_EXISTING_SCHEDULES``).

Nothing here changes tax math or policy. The rate comes from the existing reviewed CIT input (``tax_corporate_rate_pct`` ->
``tax.corporate_rate``); the template is the generic one (``tax_policy_classification == GENERIC_MVP_POLICY``), never a
statutory regime. Each comparison row is labelled with its basis:

* ``RULE_CHECK``   - an accounting rule re-applied to persisted engine values (loss ledger replay, rate x base). These are
  consistency checks against engine outputs, not an independent recomputation from inputs;
* ``OBSERVATION``  - a measured difference recorded in the CSV and deliberately NOT asserted (cash-tax timing, period share).

The 5-year loss expiry is implemented in the replay but NOT exercised: every loss in these cases is used within 3 years.

A comparison table (CSV) is written to ``$FINCO53B_TAX_ORACLE_CSV`` when that variable is set.
"""
import csv
import os
from datetime import date
from decimal import Decimal

import pytest

from tests.test_finco53_bess_creator_lifecycle import released, _projection, _save, USER  # noqa: F401
from tests.test_finco53a_bess_export import _project
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.bess_run_confirmation import run_storage as run  # FINCO53C: explicit cost/tax confirmation before a Storage Run

D = lambda v: Decimal(str(v))  # noqa: E731
ROWS = []
EXACT = Decimal("1e-9")
LOSS_CARRYFORWARD_YEARS = 5           # generic template value (finco_core.inputs._models.TaxParams); not a national rule


def _check(case, period, metric, oracle, engine, tol, basis):
    diff = abs(D(oracle) - D(engine))
    ROWS.append({"case": case, "period": period, "metric": metric, "basis": basis, "oracle": str(oracle), "engine": str(engine),
                 "abs_diff": str(diff), "tolerance": str(tol), "status": "PASS" if diff <= D(tol) else "FAIL"})
    assert diff <= D(tol), (case, period, metric, oracle, engine, tol)


def _run_case(env, name, *, rate_pct, price_multiplier, horizon_years):
    record = _project(env, name)
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    snap = dict(ws.draft_snapshot)
    snap.update(cod_date="2028-01-01", construction_months="12", horizon_years=str(horizon_years), tariff_eur_mwh="0",
                ppa_term_years="0", p50_hours="0", total_capex_keur="2500", opex_y1_keur="20", gearing_pct="60",
                interest_rate_pct="5.5", tenor_years="5", target_dscr="1.3")
    if rate_pct is not None:
        snap["tax_corporate_rate_pct"] = str(rate_pct)       # existing reviewed CIT input; None = template default
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    p = _projection(env, record)
    for row in p["contract"]["configuration"]["dispatch"]:
        row["sell_price_eur_mwh"] = float(row["sell_price_eur_mwh"]) * price_multiplier
    p["contract"]["variable_om_eur_per_dc_mwh"] = 0.25
    assert _save(env, record, p["contract"], p).status_code == 303
    ws, _ = run(env, record)
    core = ws.last_runtime_summary["financing_evidence"]["financial_core_v1"]
    provenance = core["tax_provenance_v1"]
    assert core["tax_policy_classification"] == "GENERIC_MVP_POLICY"           # generic template, never statutory
    assert provenance["status"] == "CALCULATED_FROM_EXISTING_SCHEDULES" and provenance["not_available_fields"] == []
    assert provenance["reconciliation"]["loss_schedule_closing_equals_next_opening"] is True
    date_of = {r["period"]: date.fromisoformat(str(r["date"])) for r in ws.last_tax_schedule["periods"]}
    years = {}
    for r in provenance["periods"]:
        end = date_of[r["period_index"]]
        years.setdefault(end.year, []).append(r)
    return ws, provenance, years


def _annual(rows, field):
    return sum(D(r[field]) for r in rows)


def _rate_rules(case, years, rate):
    """Annual CIT accrual = rate x taxable profit after losses. Cash tax follows the engine's clean cash-tax timing, so it is
    reconciled to the accrual over the life of the Run (not year by year); the annual timing difference is recorded only."""
    for year, rows in sorted(years.items()):
        after = _annual(rows, "taxable_profit_after_losses_audit_keur")
        _check(case, year, "annual_cit_accrual_keur(rate x taxable after losses)", rate * after,
               _annual(rows, "cit_accrual_audit_keur"), EXACT, "RULE_CHECK")
        accrual, cash = _annual(rows, "cit_accrual_audit_keur"), _annual(rows, "cash_tax_current_period_audit_keur")
        ROWS.append({"case": case, "period": year, "metric": "OBSERVED annual cash tax vs annual accrual (timing, not asserted)",
                     "basis": "OBSERVATION", "oracle": str(accrual), "engine": str(cash), "abs_diff": str(abs(accrual - cash)),
                     "tolerance": "n/a", "status": "OBSERVED"})
        assert after >= 0, (case, year, after)
    every = [r for rows in years.values() for r in rows]
    _check(case, "lifetime", "total_cash_tax_keur(= total accrual)", _annual(every, "cit_accrual_audit_keur"),
           _annual(every, "cash_tax_current_period_audit_keur"), Decimal("1e-6"), "RULE_CHECK")


def _ledger_replay(case, years):
    """Replay a FIFO loss ledger with a 5-year expiry and a 100 % cap on the persisted annual loss movement."""
    vintages, previous_closing, used_total, loss_total = [], Decimal(0), Decimal(0), Decimal(0)
    for year, rows in sorted(years.items()):
        last = rows[-1]                                        # the year's last period carries the annual roll
        opening, used, closing = D(last["tax_loss_opening_audit_keur"]), D(last["tax_loss_used_audit_keur"]), D(last["tax_loss_closing_audit_keur"])
        _check(case, year, "loss_opening(prior closing)", previous_closing, opening, EXACT, "RULE_CHECK")
        vintages = [(y, a) for y, a in vintages if year - y <= LOSS_CARRYFORWARD_YEARS]
        _check(case, year, "loss_opening(unexpired vintages)", sum(a for _, a in vintages), opening, EXACT, "RULE_CHECK")
        new_loss = closing - opening + used
        after = _annual(rows, "taxable_profit_after_losses_audit_keur")
        if new_loss > EXACT:                                   # a loss year: nothing used, nothing taxable
            _check(case, year, "loss_year_used", 0, used, EXACT, "RULE_CHECK")
            _check(case, year, "loss_year_taxable_after_losses", 0, after, EXACT, "RULE_CHECK")
            vintages.append((year, new_loss))
            loss_total += new_loss
        else:
            _check(case, year, "profit_year_new_loss", 0, new_loss, EXACT, "RULE_CHECK")
            income = after + used                              # positive taxable income before losses (annual basis)
            expected_used = min(sum(a for _, a in vintages), income)   # 100 % cap
            _check(case, year, "loss_used(min(available, income))", expected_used, used, EXACT, "RULE_CHECK")
            remaining, fifo = expected_used, []
            for y, a in vintages:
                take = min(a, remaining)
                remaining -= take
                if a - take > 0:
                    fifo.append((y, a - take))
            vintages = fifo
            used_total += used
        previous_closing = closing
    return loss_total, used_total


def _observe_period_share_gap(case, years):
    """Record (do not assert) the gap between the per-period 'before losses' share and the annual basis used by the ledger."""
    for year, rows in sorted(years.items()):
        last = rows[-1]
        annual_basis = (_annual(rows, "taxable_profit_after_losses_audit_keur") + D(last["tax_loss_used_audit_keur"])
                        - (D(last["tax_loss_closing_audit_keur"]) - D(last["tax_loss_opening_audit_keur"]) + D(last["tax_loss_used_audit_keur"])))
        share = _annual(rows, "taxable_income_before_losses_audit_keur")
        ROWS.append({"case": case, "period": year, "metric": "OBSERVED period-share vs annual taxable basis (not asserted)",
                     "basis": "OBSERVATION", "oracle": str(annual_basis), "engine": str(share),
                     "abs_diff": str(abs(annual_basis - share)), "tolerance": "n/a", "status": "OBSERVED"})


def _write_csv():
    target = os.environ.get("FINCO53B_TAX_ORACLE_CSV")
    if target:
        exists = os.path.exists(target) and os.path.getsize(target) > 0   # appends across the tests of one session
        with open(target, "a", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["case", "period", "metric", "basis", "oracle", "engine", "abs_diff", "tolerance", "status"])
            if not exists:
                writer.writeheader()
            writer.writerows(ROWS)


@pytest.mark.parametrize("rate_pct", [0, 10])
def test_explicit_cit_rate_binds_for_storage_including_zero(released, rate_pct):
    """D2 evidence: the existing reviewed CIT input is honoured for Storage; 0 % is a valid explicit rate (no hidden default)."""
    ROWS.clear()
    ws, provenance, years = _run_case(released, f"Tax {rate_pct}", rate_pct=rate_pct, price_multiplier=3, horizon_years=6)
    rate = D(rate_pct) / 100
    _rate_rules(f"rate_{rate_pct}", years, rate)
    total_cash = sum(D(r["corporate_tax_cash_keur"] or 0) for r in ws.last_tax_schedule["periods"])
    assert sum(D(r["taxable_profit_after_losses_audit_keur"]) for r in provenance["periods"]) > 0   # non-vacuous tax base
    if rate_pct == 0:
        assert total_cash == 0 and all(D(r["cit_accrual_audit_keur"]) == 0 for r in provenance["periods"])
    else:
        assert total_cash > 0
    _write_csv()


def test_loss_making_storage_run_carries_losses_and_never_pays_tax(released):
    """Every operating year is a tax loss: losses accumulate year by year, no loss is used, no CIT is accrued or paid."""
    ROWS.clear()
    ws, provenance, years = _run_case(released, "Loss battery", rate_pct=25, price_multiplier=1.6, horizon_years=6)
    _rate_rules("loss_only", years, Decimal("0.25"))
    loss_total, used_total = _ledger_replay("loss_only", years)
    operating = [y for y, rows in years.items() if any(D(r["tax_depreciation_audit_keur"]) for r in rows)]
    assert loss_total > 0 and used_total == 0 and len(operating) == 6
    assert all(D(r["corporate_tax_cash_keur"] or 0) == 0 for r in ws.last_tax_schedule["periods"])
    _observe_period_share_gap("loss_only", years)
    _write_csv()


def test_loss_carryforward_is_used_before_tax_becomes_payable(released):
    """Early tax losses are used against later profits (FIFO, 100 % cap) before any CIT is accrued; tax then follows the rate."""
    ROWS.clear()
    ws, provenance, years = _run_case(released, "Carry battery", rate_pct=25, price_multiplier=1.75, horizon_years=10)
    _rate_rules("carryforward", years, Decimal("0.25"))
    loss_total, used_total = _ledger_replay("carryforward", years)
    assert loss_total > 0 and used_total > 0
    _check("carryforward", "lifetime", "losses_fully_used(no expiry inside 5y)", loss_total, used_total, EXACT, "RULE_CHECK")
    first_tax_year = min(y for y, rows in years.items() if _annual(rows, "cit_accrual_audit_keur") > 0)
    last_loss_use_year = max(y for y, rows in years.items() if D(rows[-1]["tax_loss_used_audit_keur"]) > 0)
    assert first_tax_year >= last_loss_use_year, (first_tax_year, last_loss_use_year)
    # Straight-line tax depreciation of a constant annual amount, allocated by calendar days within each year.
    annual_dep = {y: _annual(rows, "tax_depreciation_audit_keur") for y, rows in years.items() if _annual(rows, "tax_depreciation_audit_keur")}
    reference = annual_dep[min(annual_dep)]
    for year, amount in sorted(annual_dep.items()):
        _check("carryforward", year, "annual_tax_depreciation(straight-line constant)", reference, amount, Decimal("1e-9"), "RULE_CHECK")
    _observe_period_share_gap("carryforward", years)
    _write_csv()
    assert all(r["status"] in ("PASS", "OBSERVED") for r in ROWS)
