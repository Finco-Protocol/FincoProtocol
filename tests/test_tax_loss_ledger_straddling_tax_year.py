"""TAX-LEDGER-STRADDLE: one annual tax-loss ledger placement shared by every reporting surface.

The loss ledger is annual (FIFO per tax year, tax engine authority). Every surface - statements tax bridge,
persisted tax schedule (read by the financing trace and the institutional XLSX), and the persisted financial-core
tax provenance - shows each tax year exactly once, on the period in which that tax year ends (the tax engine's
TAX_YEAR_LAST_PERIOD rule), and carries the loss stock through the other periods (opening == closing, 0 used).

Before: the statements placed a year on its first free period and showed 0 stocks elsewhere; the provenance placed
by period-end calendar year and omitted a tax year whose periods all end in another year (a mid-year-COD Solar run
with SHL PIK generated a 197 kEUR loss in 2031 that the provenance never showed); the tax schedule had no ledger.

The oracle below is independent: it derives each year's period from the dates alone and checks the values against
the engine's annual results; it never calls the placement code.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.test_d6_construction_balance_sheet_posting import CASES
from app.services.production_financial_authority import run_clean_production

TOL = 1e-6
LEDGER_CASES = ["solar_midyear_shl_pik", "wind_midyear_shl_pik", "solar_shl_pik", "solar_reference"]


def _oracle(run):
    model = run.g2c_result.financing_result.project_model_result
    ends = {p.period_index: p.period_end for p in model.periods}
    annual = sorted(model.tax_and_cfads.annual_results, key=lambda a: a.tax_year)
    event = {}
    starts = {p.period_index: p.period_start for p in model.periods}
    for a in annual:
        own = [i for i in a.period_indices if (ends[i] - timedelta(days=1)).year == a.tax_year]
        if own:
            event[max(own)] = a
            continue
        # Partial tax year with no period ending inside it: the period carrying its largest day share.
        def share(i):
            lo = max(starts[i], starts[i].replace(year=a.tax_year, month=1, day=1))
            hi = min(ends[i], ends[i].replace(year=a.tax_year + 1, month=1, day=1))
            return ((hi - lo).days / (ends[i] - starts[i]).days, i)
        event[max(a.period_indices, key=share)] = a
    assert len(event) == len(annual)
    expected = {}
    for i in sorted({i for a in annual for i in a.period_indices}):
        nxt = min((e for e in event if e >= i), default=None)
        if nxt is None:
            last = event[max(event)]
            expected[i] = (last.loss_closing_keur, 0.0, last.loss_closing_keur)
        elif nxt == i:
            a = event[i]
            expected[i] = (a.loss_opening_keur, a.loss_used_keur, a.loss_closing_keur)
        else:
            a = event[nxt]
            expected[i] = (a.loss_opening_keur, 0.0, a.loss_opening_keur)
    return annual, event, expected


@pytest.fixture(scope="module", params=LEDGER_CASES)
def case_run(request):
    return request.param, run_clean_production(CASES[request.param]())


def test_statements_bridge_places_every_tax_year_once_on_its_year_end_period(case_run):
    case, run = case_run
    annual, event, expected = _oracle(run)
    fs = run.financial_statements_result
    assert "tax_loss_ledger" not in fs.unavailable_reasons
    txb = {p.period_index: p for p in fs.tax_bridge_periods}
    for i, exp in expected.items():
        p = txb[i]
        got = (p.tax_loss_opening_keur, p.tax_loss_used_keur, p.tax_loss_closing_keur)
        assert got == pytest.approx(exp, abs=TOL), (case, i, got, exp)
    ordered = [txb[i] for i in sorted(expected)]
    for prev, nxt in zip(ordered, ordered[1:]):          # stocks roll (no expiry in these fixtures)
        assert abs(prev.tax_loss_closing_keur - nxt.tax_loss_opening_keur) <= TOL
    assert abs(sum(p.tax_loss_used_keur for p in ordered) - sum(a.loss_used_keur for a in annual)) <= TOL


def test_financial_core_provenance_and_clean_tax_view_use_the_same_placement(case_run):
    from app.services.clean_presentation_adapter import build_clean_waterfall_view
    from app.services.financial_core_evidence import build_financial_core_evidence
    case, run = case_run
    annual, event, expected = _oracle(run)
    view = build_clean_waterfall_view(run)
    for p in view.periods:
        if p.period in expected:
            got = (p.tax_loss_opening_audit_keur, p.tax_loss_used_audit_keur, p.tax_loss_closing_audit_keur)
            assert got == pytest.approx(expected[p.period], abs=TOL), (case, p.period)
    ledger = view.tax_loss_ledger
    assert ledger["status"] == "AVAILABLE" and ledger["rule"] == "TAX_YEAR_END_PERIOD_V1"
    assert [(y["tax_year"], y["period_index"]) for y in ledger["years"]] == \
        sorted((a.tax_year, i) for i, a in event.items())
    prov = build_financial_core_evidence(run)["tax_provenance_v1"]
    rows = {r["period_index"]: r for r in prov["periods"]}
    for i, exp in expected.items():
        r = rows[i]
        got = (r["tax_loss_opening_audit_keur"], r["tax_loss_used_audit_keur"], r["tax_loss_closing_audit_keur"])
        assert got == pytest.approx(exp, abs=TOL), (case, i)
    assert prov["reconciliation"]["loss_schedule_closing_equals_next_opening"] is True
    assert prov["loss_ledger"]["years"] == ledger["years"]


def test_straddling_tax_year_loss_is_shown_on_its_year_end_period():
    # Under the dated SHL construction authority (OD-1 B) the mid-year Wind PIK run generates its 2030 loss from a
    # construction period that starts in 2029: the straddle shape (the Solar mid-year loss now falls in 2030 alone).
    run = run_clean_production(CASES["wind_midyear_shl_pik"]())
    annual, event, _ = _oracle(run)
    model = run.g2c_result.financing_result.project_model_result
    starts = {p.period_index: p.period_start for p in model.periods}
    generated = [a for a in annual if a.loss_generated_keur > TOL]
    assert generated, "fixture must generate a tax loss"
    # The loss year draws from a period that starts in the previous year: the straddle the old vectors missed.
    assert any(starts[i].year < a.tax_year for a in generated for i in a.period_indices)
    txb = {p.period_index: p for p in run.financial_statements_result.tax_bridge_periods}
    ends = {p.period_index: p.period_end for p in model.periods}
    for a in generated:
        i = next(k for k, v in event.items() if v is a)
        assert i in a.period_indices
        if any((ends[k] - timedelta(days=1)).year == a.tax_year for k in a.period_indices):
            assert (ends[i] - timedelta(days=1)).year == a.tax_year       # the period in which the tax year ends
        # else: a partial first tax year with no period ending inside it (FC mid-year) - the oracle's largest-share rule
        assert abs(txb[i].tax_loss_closing_keur - a.loss_closing_keur) <= TOL


def test_persisted_tax_schedule_matches_statements_and_carries_the_annual_ledger():
    from app.api.project_runner import _serialize_tax_schedule
    from app.services.clean_presentation_adapter import build_clean_waterfall_view
    run = run_clean_production(CASES["solar_midyear_shl_pik"]())
    payload = _serialize_tax_schedule(build_clean_waterfall_view(run))
    txb = {p.period_index: p for p in run.financial_statements_result.tax_bridge_periods}
    for row in payload["periods"]:
        b = txb[row["period"]]
        for key, attr in (("tax_loss_opening_audit_keur", "tax_loss_opening_keur"),
                          ("tax_loss_used_audit_keur", "tax_loss_used_keur"),
                          ("tax_loss_closing_audit_keur", "tax_loss_closing_keur")):
            assert row[key] == round(getattr(b, attr), 2), (row["period"], key)
    years = payload["annual_loss_ledger"]["years"]
    assert any(y["generated_keur"] > 1.0 for y in years)
    assert len({y["period_index"] for y in years}) == len(years)
