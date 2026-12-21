"""Numerical settlement dust must not become a reported coverage ratio."""
from dataclasses import replace

import pytest

from app.api.project_runner import _build_runtime_derivation_evidence, _serialize_debt_schedule
from app.project_factories import create_generic_wind_reference
from app.services.clean_presentation_adapter import build_clean_waterfall_view
from app.services.production_financial_authority import run_clean_production
from app.workbook.dscr_contract_terms import DEBT_SERVICE_DUE_KEUR


def test_reporting_preserves_negative_cfads_but_excludes_immaterial_service():
    base = run_clean_production(create_generic_wind_reference(), "Base", project_type="wind")
    g2c = base.g2c_result
    financing = g2c.financing_result
    model = financing.project_model_result
    senior = model.senior_debt
    tax = model.tax_and_cfads
    assert len(senior.period_indices) >= 5
    k = senior.period_indices[-5:]
    cash = -1312.2684966
    dust = 2.12657546e-13
    # Retain exact tiny service, preserve genuinely material negative coverage,
    # and keep missing evidence separate from zero/boundary on the same axis.
    tested_service = (dust, DEBT_SERVICE_DUE_KEUR, 0.0, None, 1000.0)
    tested_coverage = (cash / dust, cash / DEBT_SERVICE_DUE_KEUR, None, None, cash / 1000.0)
    adjusted_senior = replace(senior,
        senior_debt_service_keur=senior.senior_debt_service_keur[:-5] + tested_service,
        base_dscr=senior.base_dscr[:-5] + tested_coverage)
    adjusted_tax = replace(tax, cfads_keur=tuple(
        cash if i in k else v for i, v in zip(tax.period_indices, tax.cfads_keur)
    ))
    replay = replace(base, g2c_result=replace(g2c, financing_result=replace(
        financing, project_model_result=replace(model, senior_debt=adjusted_senior, tax_and_cfads=adjusted_tax)
    )))
    view = build_clean_waterfall_view(replay)
    debt = _serialize_debt_schedule(view, clean_run=replay)
    by_period = {p.period: p for p in view.periods}
    debt_rows = {p["period"]: p for p in debt["periods"]}

    for i, service in zip(k[:-1], tested_service[:-1]):
        p = by_period[i]
        assert p.dscr is None
        assert p.senior_ds_keur == service
        assert p.cf_after_tax_keur == cash
        assert debt_rows[i]["dscr"] is None
    assert by_period[k[-1]].dscr == cash / 1000.0
    derivation = _build_runtime_derivation_evidence(view)
    reported = [p for p in view.periods if p.is_operation and p.dscr is not None]
    paid = [p for p in view.periods if p.is_operation and (p.senior_ds_keur or 0) > 0]
    assert derivation["dscr"]["period_count"] == len(reported)
    assert derivation["dscr"]["total_cfads_keur"] == pytest.approx(sum(p.cf_after_tax_keur for p in reported))
    assert derivation["cfads"]["period_count"] == len(paid)
    assert derivation["cfads"]["display_value_keur"] == pytest.approx(sum(p.cf_after_tax_keur for p in paid))
    assert view.actual_min_dscr == cash / 1000.0
    assert debt["summary"]["actual_min_dscr"] == pytest.approx(round(cash / 1000.0, 2))
    assert adjusted_senior.base_dscr[-5:] == tested_coverage
    assert adjusted_senior.senior_debt_service_keur[-5:] == tested_service


def test_dust_only_has_no_ratio_receipt_and_keeps_period_cash():
    from types import SimpleNamespace
    period = SimpleNamespace(is_operation=True, senior_ds_keur=1e-13, cf_after_tax_keur=-20.0,
                             dscr=None, period=1)
    receipt = _build_runtime_derivation_evidence(SimpleNamespace(periods=[period], actual_avg_dscr=None))
    assert "dscr" not in receipt
    assert receipt["cfads"]["period_count"] == 1
    assert receipt["cfads"]["display_value_keur"] == -20.0
