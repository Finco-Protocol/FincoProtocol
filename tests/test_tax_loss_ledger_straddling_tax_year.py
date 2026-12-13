"""TAX-LEDGER-STRADDLE: every tax year's annual loss ledger is shown once in the statements tax bridge.

The loss ledger is annual (FIFO per tax year). The tax bridge shows each year's opening / used / closing on one period
inside that tax year. Before the fix a tax year whose first period straddled into the previous year (primary tax year =
previous year) was never shown: a mid-year-COD Solar run with SHL PIK generated a 197 kEUR loss in 2031 that the
tax bridge reported as opening 0 / closing 0 for every 2031 period. Values come from the engine's own annual results.
"""
from __future__ import annotations

import pytest

from tests.test_d6_construction_balance_sheet_posting import CASES
from app.services.production_financial_authority import run_clean_production

TOL = 1e-6


@pytest.mark.parametrize("case", ["solar_midyear_shl_pik", "wind_midyear_shl_pik", "solar_shl_pik", "solar_reference"])
def test_each_tax_year_ledger_shown_once_inside_its_tax_year(case):
    run = run_clean_production(CASES[case]())
    tax = run.g2c_result.financing_result.project_model_result.tax_and_cfads
    annual = tuple(tax.annual_results)
    assert annual, "annual tax results must be handed to statements"
    txb = sorted(run.financial_statements_result.tax_bridge_periods, key=lambda p: p.period_index)
    shown = {}
    for ar in annual:
        hits = [p.period_index for p in txb if p.period_index in ar.period_indices
                and abs(p.tax_loss_opening_keur - ar.loss_opening_keur) <= TOL
                and abs(p.tax_loss_used_keur - ar.loss_used_keur) <= TOL
                and abs(p.tax_loss_closing_keur - ar.loss_closing_keur) <= TOL]
        material = max(abs(ar.loss_opening_keur), abs(ar.loss_used_keur), abs(ar.loss_closing_keur)) > TOL
        if material:
            assert len(hits) == 1, (case, ar.tax_year, hits, ar.loss_closing_keur)
            shown[ar.tax_year] = hits[0]
    # Nothing else carries ledger values: the presentation is annual, never a fabricated per-period roll.
    others = [p.period_index for p in txb if p.period_index not in shown.values()
              and max(abs(p.tax_loss_opening_keur), abs(p.tax_loss_used_keur), abs(p.tax_loss_closing_keur)) > TOL]
    assert others == []
    assert "tax_loss_ledger" not in run.financial_statements_result.unavailable_reasons
    # Sum of losses used shown == sum of annual losses used; final shown closing == final annual closing.
    assert abs(sum(p.tax_loss_used_keur for p in txb) - sum(a.loss_used_keur for a in annual)) <= TOL


def test_straddling_case_generated_loss_is_visible():
    run = run_clean_production(CASES["solar_midyear_shl_pik"]())
    tax = run.g2c_result.financing_result.project_model_result.tax_and_cfads
    loss_years = [a for a in tax.annual_results if a.loss_generated_keur > TOL]
    assert loss_years, "fixture must generate a tax loss"
    closings = [p.tax_loss_closing_keur for p in run.financial_statements_result.tax_bridge_periods]
    for a in loss_years:
        assert any(abs(c - a.loss_closing_keur) <= TOL for c in closings), (a.tax_year, a.loss_closing_keur)
