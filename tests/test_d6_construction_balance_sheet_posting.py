"""D-6 (owner-approved posting correction, F-04, final closure): construction-period balance sheet columns.

Rule: a staged construction column posts retained earnings = pre-construction RE + cumulative construction net income
actually recognised in the income statement, legal reserve = the waterfall's opening legal reserve (no construction-period
transfer exists in the authority; zero by policy when the policy is off), CIT payable from the existing CIT roll, the SHL
balance = SHL cash contributed (allocated to uses + held as prefunding) + construction PIK accrued by the construction
financing authority, and the SHL prefunding cash held by the SPV for construction uses as its own asset line.

Construction SHL PIK is recognised in the income statement in the construction period in which the construction
financing authority accrues it (its dated vector bucketed onto the model periods). Since owner decisions OD-1 B / OD-1b A
the shareholder waterfall consumes the same dated construction overrides as the funded model, so the model SHL schedule
(and the tax deduction the existing tax engine derives from it) equals the dated authority period by period. If the
dated total or its tax-year split ever disagrees with the model schedule, every construction column is named
unavailable with the difference quantified (negative controls below). No plug, no tolerance widening.

The independent oracle below recomputes each column from the authority vectors (construction funding, construction
financing PIK and dates, income statement, tax vectors) - never from the engine's own balance_check.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal, getcontext

import pytest

from app.project_factories import create_generic_solar_reference, create_generic_wind_reference
from app.services.production_financial_authority import run_clean_production
from app.workbook.equity_shl_config import apply_config as apply_eq
from dataclasses import replace as _rep

getcontext().prec = 50
TOL = Decimal("0.000001")  # 1e-6 kEUR


def _d(v):
    return Decimal(repr(float(v)))


def _eq_doc(pik=True, coupon=6.0, timing="PRO_RATA_CONSTRUCTION", method="SIMPLE"):
    return json.dumps({
        "schema_version": "EQUITY_SHL_CONFIG_V1", "amount_unit": "kEUR", "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": "SHARE_CAPITAL_THEN_SHL", "share_capital_keur": 1000.0, "share_premium_keur": 500.0,
        "other_equity_before_shl_keur": 250.0, "sponsor_funding_timing_policy": timing,
        "shl": {"annual_coupon_pct": coupon, "day_count_convention": "PERIOD_AXIS_ACTUAL_YEAR",
                "construction_pik_enabled": pik, "construction_interest_method": method,
                "repayment_method": "CASH_SWEEP", "priority": "SUBORDINATED_AFTER_SENIOR",
                "timing_basis": "COD_RELATIVE", "principal_eligibility_start_period": None,
                "maturity_period_index": None}})


def _midyear(pi):
    from dateutil.relativedelta import relativedelta
    cod = date(pi.info.cod_date.year, 7, 1)
    months = int(pi.info.construction_months)
    names = {f.name for f in dataclasses.fields(pi.info)}
    fc = next(n for n in ("financial_close", "financial_close_date", "fc_date") if n in names)
    return replace(pi, info=replace(pi.info, cod_date=cod, **{fc: cod - relativedelta(months=months)}))


def _gearing(pi, g):
    return _rep(pi, financing=_rep(pi.financing, gearing_ratio=g))


FACTORIES = {"solar": create_generic_solar_reference, "wind": create_generic_wind_reference}
CASES = {
    "solar_reference": lambda: FACTORIES["solar"](),
    "wind_reference": lambda: FACTORIES["wind"](),
    "solar_midyear": lambda: _midyear(FACTORIES["solar"]()),
    "wind_midyear": lambda: _midyear(FACTORIES["wind"]()),
    "solar_shl_pik": lambda: apply_eq(FACTORIES["solar"](), _eq_doc()),
    "wind_shl_pik": lambda: apply_eq(FACTORIES["wind"](), _eq_doc()),
    "solar_midyear_shl_pik": lambda: apply_eq(_midyear(FACTORIES["solar"]()), _eq_doc()),
    "wind_midyear_shl_pik": lambda: apply_eq(_midyear(FACTORIES["wind"]()), _eq_doc()),
    "solar_shl_cash_coupon": lambda: apply_eq(FACTORIES["solar"](), _eq_doc(pik=False)),
    "wind_shl_zero_coupon": lambda: apply_eq(FACTORIES["wind"](), _eq_doc(coupon=0.0)),
    "solar_compound_pik": lambda: apply_eq(FACTORIES["solar"](), _eq_doc(method="COMPOUND_PERIODIC")),
    # ALL_AT_FC at 30 % gearing: SHL cash contributed at FC exceeds period-0 uses -> prefunding cash held.
    "solar_all_at_fc_pik_g30": lambda: _gearing(apply_eq(FACTORIES["solar"](), _eq_doc(timing="ALL_AT_FC")), 0.30),
    "wind_all_at_fc_pik_g30": lambda: _gearing(apply_eq(FACTORIES["wind"](), _eq_doc(timing="ALL_AT_FC")), 0.30),
    "solar_all_at_fc_cash_g30": lambda: _gearing(apply_eq(FACTORIES["solar"](), _eq_doc(pik=False, timing="ALL_AT_FC")),
                                                 0.30),
    "solar_midyear_all_at_fc_pik_g30": lambda: _gearing(apply_eq(_midyear(FACTORIES["solar"]()),
                                                                 _eq_doc(timing="ALL_AT_FC")), 0.30),
    # PRO_RATA at 30 % gearing: SHL drawn over two periods -> model and financing PIK totals diverge (named).
    "solar_pro_rata_pik_g30": lambda: _gearing(apply_eq(FACTORIES["solar"](), _eq_doc()), 0.30),
}


# OD-1 B / OD-1b A (owner decision, D-6): the shareholder waterfall consumes the funded model's dated construction
# overrides, so the model SHL schedule IS the dated construction financing authority (book and tax, through the
# existing tax engine). Before that decision these cases were refused: the PRO_RATA case diverged (model 1587.408 vs
# authority 1457.543) and the rest would have moved book SHL interest across a tax year. They must now post fully.
FORMERLY_DIVERGENT_CASES = {"solar_pro_rata_pik_g30"}
FORMERLY_TAX_YEAR_SHIFT_CASES = {"solar_shl_pik", "wind_shl_pik", "solar_midyear_shl_pik", "wind_midyear_shl_pik",
                                 "solar_compound_pik", "solar_all_at_fc_pik_g30", "wind_all_at_fc_pik_g30",
                                 "solar_midyear_all_at_fc_pik_g30"}
# Prefunding cash held in a POSTED column (held at FC, consumed by COD).
PREFUNDED_CASES = {"solar_all_at_fc_cash_g30", "solar_one_tax_year_all_at_fc_pik_g30",
                   # posted since OD-1 B (formerly refused): ALL_AT_FC SHL cash held for later construction uses
                   "solar_all_at_fc_pik_g30", "solar_midyear_all_at_fc_pik_g30"}


def _one_tax_year(pi):
    """Financial close 1 January Y, COD 1 January Y+1 (12 months, half-open): construction inside tax year Y."""
    names = {f.name for f in dataclasses.fields(pi.info)}
    fc = next(n for n in ("financial_close", "financial_close_date", "fc_date") if n in names)
    year = pi.info.cod_date.year
    return replace(pi, info=replace(pi.info, construction_months=12, cod_date=date(year + 1, 1, 1),
                                    **{fc: date(year, 1, 1)}))


CASES.update({
    "solar_one_tax_year_shl_pik": lambda: apply_eq(_one_tax_year(FACTORIES["solar"]()), _eq_doc()),
    "solar_one_tax_year_compound_pik": lambda: apply_eq(_one_tax_year(FACTORIES["solar"]()), _eq_doc(method="COMPOUND_PERIODIC")),
    "solar_one_tax_year_all_at_fc_pik_g30": lambda: _gearing(apply_eq(_one_tax_year(FACTORIES["solar"]()),
                                                                 _eq_doc(timing="ALL_AT_FC")), 0.30),
})


def _tax_year_shift(construction, IS, bucket, gross_by_idx):
    """Book minus model construction SHL interest per calendar tax year, by half-open day share (independent)."""
    from datetime import date as _date
    shift: dict[int, Decimal] = {}
    for b in construction:
        i = IS[b.period_index]
        start, end = i.period_start, i.period_end
        total = Decimal((end - start).days)
        delta = bucket[b.period_index] - gross_by_idx.get(b.period_index, Decimal(0))
        for y in range(start.year, end.year + 1):
            days = (min(end, _date(y + 1, 1, 1)) - max(start, _date(y, 1, 1))).days
            if days > 0:
                shift[y] = shift.get(y, Decimal(0)) + delta * Decimal(days) / total
    return {y: v for y, v in shift.items() if v.copy_abs() > TOL}


def _oracle(run):
    """Independent per-column expectation from authority vectors. Returns ({idx: expected dict or reason}, cum NI)."""
    fs = run.financial_statements_result
    fin = run.g2c_result.financing_result
    cfr = fin.construction_funding
    cfin = fin.construction_financing
    IS = {p.period_index: p for p in fs.income_statement_periods}
    construction = [p for p in fs.balance_sheet_periods if IS[p.period_index].is_construction]
    pik_ends = list(cfin.period_end_dates) if cfin is not None else []
    pik = [_d(v) for v in cfin.shl_pik_accrual_keur] if cfin is not None else []
    # Dated recognition: each financing accrual belongs to the first construction column ending on/after it.
    bucket = {b.period_index: Decimal(0) for b in construction}
    for e, v in zip(pik_ends, pik):
        tgt = next((b for b in construction if e <= b.period_end), None)
        assert tgt is not None, ("financing PIK accrual after the last construction column", e)
        bucket[tgt.period_index] += v
    # Model total from the model's own SHL schedule (an input to, not an output of, the statements assembly).
    shl = fin.project_model_result.shareholder_loan
    gross_by_idx = ({int(i): _d(v) for i, v in zip(shl.period_indices, shl.shl_gross_interest_keur)}
                    if shl is not None else {})
    model_total = sum((gross_by_idx.get(b.period_index, Decimal(0)) for b in construction), Decimal(0))
    divergence = abs(model_total - sum(pik, Decimal(0))) > TOL
    shift = {} if divergence else _tax_year_shift(construction, IS, bucket, gross_by_idx)
    if divergence or shift:
        # Not re-timed: the income statement keeps the model's own per-period values (no substitution).
        for b in construction:
            assert abs(_d(IS[b.period_index].shl_interest_expense_keur or 0.0)
                       - gross_by_idx.get(b.period_index, Decimal(0))) <= TOL, (b.period_index,)
    out = {}
    cum_ni = Decimal(0)
    pre_re = Decimal(0)  # generic references: resolved pre-construction RE authority = 0 (asserted via cod RE below)
    for b in construction:
        i = IS[b.period_index]
        cum_ni += _d(i.net_income_keur)
        if not divergence and not shift:
            # Construction SHL interest in the income statement is exactly the dated accrual of that column.
            assert abs(_d(i.shl_interest_expense_keur or 0.0) - bucket[b.period_index]) <= TOL, (b.period_index,)
        match = [p for p in cfr.periods if p.period_end is not None and b.period_end is not None
                 and p.period_end <= b.period_end]
        if not match:
            out[b.period_index] = "NO_STAGED_EVIDENCE"
            continue
        if divergence:
            out[b.period_index] = "PIK_DIVERGENCE"
            continue
        m = match[-1]
        cum_pik = sum((v for e, v in zip(pik_ends, pik) if e <= m.period_end), Decimal(0))
        if shift:
            cum_model = sum((gross_by_idx.get(c.period_index, Decimal(0)) for c in construction
                             if c.period_end <= b.period_end), Decimal(0))
            if (cum_pik - cum_model).copy_abs() > TOL:
                out[b.period_index] = "PIK_TAX_YEAR_SHIFT"
                continue
        contributed = sum((_d(p.sponsor_shl_cash_contribution_keur) for p in match), Decimal(0))
        prefunding = contributed - _d(m.cumulative_shl_cash_draw_keur)
        assert abs(prefunding - _d(m.closing_unutilised_shl_cash_keur)) <= TOL and prefunding >= -TOL
        assets = _d(m.cumulative_project_cash_uses_keur) + prefunding
        cit = _d(b.net_cit_payable_keur)
        equity = (_d(m.cumulative_share_capital_draw_keur) + _d(m.cumulative_share_premium_draw_keur)
                  + _d(m.cumulative_additional_equity_draw_keur) + _d(m.cumulative_other_committed_equity_draw_keur))
        shl = contributed + cum_pik
        re = pre_re + cum_ni
        out[b.period_index] = {"gfa": _d(m.cumulative_project_cash_uses_keur), "prefunding": prefunding,
                               "senior": _d(m.cumulative_senior_draw_keur), "shl": shl, "re": re,
                               "lr": Decimal(0), "cit": cit,
                               "imbalance": assets - (_d(m.cumulative_senior_draw_keur) + shl + equity + re + cit)}
    return out, cum_ni


@pytest.mark.parametrize("case", sorted(CASES))
def test_construction_columns_post_and_balance_against_independent_oracle(case):
    run = run_clean_production(CASES[case]())
    fs = run.financial_statements_result
    BS = {p.period_index: p for p in fs.balance_sheet_periods}
    expected, cum_ni = _oracle(run)
    assert expected, "case must have construction columns"
    # COD continuity: opening RE at COD == last construction column RE == cumulative construction NI (pre-RE 0).
    assert abs(_d(fs.cod_opening_retained_earnings_keur) - cum_ni) <= TOL
    last = max(expected)
    if expected[last] != "PIK_DIVERGENCE":
        assert isinstance(expected[last], dict), f"{case}: final construction column must be fully posted"
        assert abs(_d(BS[last].retained_earnings_keur) - _d(fs.cod_opening_retained_earnings_keur)) <= TOL
    posted = 0
    for idx, exp in expected.items():
        b = BS[idx]
        if isinstance(exp, str):
            # Named, honest unavailability: never a zero, never a plugged RE; exact code and this period listed.
            assert b.balance_check_keur is None and b.retained_earnings_keur is None, (case, idx, exp)
            code = {"PIK_DIVERGENCE": "CONSTRUCTION_SHL_PIK_MODEL_FINANCING_DIVERGENCE",
                    "PIK_TAX_YEAR_SHIFT": "CONSTRUCTION_SHL_PIK_BOOK_TAX_YEAR_SHIFT_UNAPPROVED",
                    "NO_STAGED_EVIDENCE": "CONSTRUCTION_STAGED_EVIDENCE_UNAVAILABLE"}[exp]
            unposted = sorted(i for i, e in expected.items() if e == exp)
            assert f"{code}: periods {unposted}" in fs.unavailable_reasons["construction_balance_sheet"], (case, idx)
            continue
        posted += 1
        assert exp["imbalance"].copy_abs() <= TOL, (case, idx, exp["imbalance"])
        assert abs(_d(b.gross_fixed_assets_keur) - exp["gfa"]) <= TOL
        assert abs(_d(b.senior_debt_balance_keur) - exp["senior"]) <= TOL
        assert abs(_d(b.shl_balance_keur or 0.0) - exp["shl"]) <= TOL
        assert abs(_d(b.retained_earnings_keur) - exp["re"]) <= TOL
        assert abs(_d(b.construction_prefunding_cash_keur) - exp["prefunding"]) <= TOL
        assert b.unrestricted_cash_keur == 0.0          # prefunding is never labelled as free cash
        assert b.legal_reserve_keur == 0.0
        assert b.balance_check_keur is not None and abs(_d(b.balance_check_keur)) <= TOL, (case, idx)
    # Pinned outcomes per case: every construction column posts against the dated authority; no PIK refusal remains
    # (the refusal paths stay as fail-closed guards, exercised by the negative controls below).
    assert posted == len(expected) and all(isinstance(e, dict) for e in expected.values()), (case, expected)
    assert "construction_shl_pik" not in fs.unavailable_reasons, (case, fs.unavailable_reasons.get("construction_shl_pik"))
    assert "construction_balance_sheet" not in fs.unavailable_reasons, case
    held = [exp["prefunding"] for exp in expected.values() if isinstance(exp, dict)]
    if case in PREFUNDED_CASES:
        assert held[0] > 1000 and held[-1] == 0, (case, held)    # held at FC, consumed by COD
    else:
        assert all(h.copy_abs() <= TOL for h in held), (case, held)   # float residue of contributed - allocated


def test_hand_worked_posting_case_from_owner_package():
    """Owner hand case: assets 10,000; senior 6,000; SHL 1,000; CIT payable 12; share capital 3,000; RE -12."""
    assets = Decimal(10000)
    le = Decimal(6000) + Decimal(1000) + Decimal(12) + Decimal(3000) + Decimal(-12)
    assert assets - le == 0
    # Without RE posting (today's construction column) the same column is short by exactly the CIT accrual.
    assert assets - (le + Decimal(12)) == Decimal(-12)


def test_operating_columns_still_balance_and_re_schedule_stays_operating_only():
    """D-6 posts construction columns only: every operating column still balances and the RE schedule is operating-only.

    (The before/after comparison of operating rows and returns against the base commit is recorded as PR evidence.)"""
    run = run_clean_production(CASES["wind_shl_pik"]())
    fs = run.financial_statements_result
    IS = {p.period_index: p for p in fs.income_statement_periods}
    for b in fs.balance_sheet_periods:
        if not IS[b.period_index].is_construction:
            assert b.balance_check_keur is not None and abs(b.balance_check_keur) <= 1e-6
    assert len(fs.retained_earnings_periods) == sum(1 for p in fs.income_statement_periods if not p.is_construction)


@pytest.mark.parametrize("case", sorted(CASES))
def test_every_unposted_construction_column_is_named_and_status_reflects_posted_checks(case):
    fs = run_clean_production(CASES[case]()).financial_statements_result
    IS = {p.period_index: p for p in fs.income_statement_periods}
    import re
    reason = fs.unavailable_reasons.get("construction_balance_sheet", "")
    named = {int(x) for lst in re.findall(r"periods \[([0-9, ]*)\]", reason) for x in lst.split(",") if x.strip()}
    unposted = {b.period_index for b in fs.balance_sheet_periods
                if IS[b.period_index].is_construction and b.balance_check_keur is None}
    assert named == unposted, (case, named, unposted)
    assert fs.balance_sheet_status.value == "OK"


class _Proxy:
    """Read-only view of a result object with selected attributes replaced (test-only evidence mutation)."""

    def __init__(self, base, **override):
        self._base, self._override = base, override

    def __getattr__(self, name):
        return self._override[name] if name in self._override else getattr(self._base, name)


def test_pik_accrual_dated_after_construction_is_named_not_silently_kept(monkeypatch):
    """Malformed evidence: a financing PIK accrual dated after the last construction column cannot be placed.

    Totals still agree, so this is not a divergence; every construction column must name
    CONSTRUCTION_SHL_PIK_ACCRUAL_OUTSIDE_CONSTRUCTION and none may be posted (fail closed, no lump kept silently).
    """
    import financial_engine.financial_statements as fs_pkg
    import app.services.production_financial_authority as authority
    from datetime import timedelta

    captured = {}
    real = fs_pkg.assemble_decision_complete_financial_statements

    def capture(g2c, inputs=None):
        captured["args"] = (g2c, inputs)
        return real(g2c, inputs)

    monkeypatch.setattr(fs_pkg, "assemble_decision_complete_financial_statements", capture)
    authority._POLICY_RUN_CACHE.clear()
    try:
        run_clean_production(CASES["solar_shl_pik"]())
    finally:
        authority._POLICY_RUN_CACHE.clear()
    g2c, inputs = captured["args"]
    cfin = g2c.financing_result.construction_financing
    ends = list(cfin.period_end_dates)
    ends[-1] = ends[-1] + timedelta(days=400)
    bad = _Proxy(g2c, financing_result=_Proxy(g2c.financing_result,
                                              construction_financing=_rep(cfin, period_end_dates=tuple(ends))))
    fs = real(bad, inputs)
    construction = sorted(p.period_index for p in fs.income_statement_periods if p.is_construction)
    BS = {p.period_index: p for p in fs.balance_sheet_periods}
    assert all(BS[i].balance_check_keur is None and BS[i].retained_earnings_keur is None for i in construction)
    assert (f"CONSTRUCTION_SHL_PIK_ACCRUAL_OUTSIDE_CONSTRUCTION: periods {construction}"
            in fs.unavailable_reasons["construction_balance_sheet"])
    assert "construction_shl_pik" not in fs.unavailable_reasons          # not a divergence: totals agree


@pytest.mark.parametrize("fault", ["short_vector", "non_finite", "unordered_dates"])
def test_malformed_dated_pik_evidence_is_named_before_any_bucketing(monkeypatch, fault):
    """Lengths, finiteness and date order of the dated PIK evidence are checked before bucketing (fail closed)."""
    import financial_engine.financial_statements as fs_pkg
    import app.services.production_financial_authority as authority

    captured = {}
    real = fs_pkg.assemble_decision_complete_financial_statements

    def capture(g2c, inputs=None):
        captured["args"] = (g2c, inputs)
        return real(g2c, inputs)

    monkeypatch.setattr(fs_pkg, "assemble_decision_complete_financial_statements", capture)
    authority._POLICY_RUN_CACHE.clear()
    try:
        run_clean_production(CASES["solar_one_tax_year_shl_pik"]())
    finally:
        authority._POLICY_RUN_CACHE.clear()
    g2c, inputs = captured["args"]
    cfin = g2c.financing_result.construction_financing
    if fault == "short_vector":
        bad_cfin = _rep(cfin, shl_pik_accrual_keur=tuple(cfin.shl_pik_accrual_keur)[:-1])
    elif fault == "non_finite":
        bad_cfin = _rep(cfin, shl_pik_accrual_keur=(float("nan"),) + tuple(cfin.shl_pik_accrual_keur)[1:])
    else:
        bad_cfin = _rep(cfin, period_start_dates=tuple(reversed(cfin.period_start_dates)),
                        period_end_dates=tuple(reversed(cfin.period_end_dates)))
    bad = _Proxy(g2c, financing_result=_Proxy(g2c.financing_result, construction_financing=bad_cfin))
    fs = real(bad, inputs)
    construction = sorted(p.period_index for p in fs.income_statement_periods if p.is_construction)
    BS = {p.period_index: p for p in fs.balance_sheet_periods}
    assert all(BS[i].balance_check_keur is None for i in construction)
    assert (f"CONSTRUCTION_SHL_PIK_EVIDENCE_MALFORMED: periods {construction}"
            in fs.unavailable_reasons["construction_balance_sheet"])
    assert fs.unavailable_reasons["construction_shl_pik"].startswith("CONSTRUCTION_SHL_PIK_EVIDENCE_MALFORMED: ")


def _captured_g2c(monkeypatch, case):
    import financial_engine.financial_statements as fs_pkg
    import app.services.production_financial_authority as authority

    captured = {}
    real = fs_pkg.assemble_decision_complete_financial_statements

    def capture(g2c, inputs=None):
        captured["args"] = (g2c, inputs)
        return real(g2c, inputs)

    monkeypatch.setattr(fs_pkg, "assemble_decision_complete_financial_statements", capture)
    authority._POLICY_RUN_CACHE.clear()
    try:
        run_clean_production(CASES[case]())
    finally:
        authority._POLICY_RUN_CACHE.clear()
    return real, captured["args"]


def test_dated_authority_divergence_still_fails_closed(monkeypatch):
    """Negative control: if the dated financing PIK ever disagrees in TOTAL with the model SHL schedule, nothing is
    posted and the divergence is named with both totals (never a copied scalar, never a plug)."""
    real, (g2c, inputs) = _captured_g2c(monkeypatch, "solar_pro_rata_pik_g30")
    cfin = g2c.financing_result.construction_financing
    pik = list(cfin.shl_pik_accrual_keur)
    pik[0] = pik[0] + 1.0                                          # totals no longer agree
    bad = _Proxy(g2c, financing_result=_Proxy(g2c.financing_result,
                                              construction_financing=_rep(cfin, shl_pik_accrual_keur=tuple(pik))))
    fs = real(bad, inputs)
    construction = sorted(p.period_index for p in fs.income_statement_periods if p.is_construction)
    BS = {p.period_index: p for p in fs.balance_sheet_periods}
    assert all(BS[i].balance_check_keur is None and BS[i].retained_earnings_keur is None for i in construction)
    msg = fs.unavailable_reasons["construction_shl_pik"]
    assert msg.startswith("CONSTRUCTION_SHL_PIK_MODEL_FINANCING_DIVERGENCE: model SHL schedule recognises ")


def test_dated_authority_tax_year_shift_still_fails_closed(monkeypatch):
    """Negative control: equal totals but a different dated split across tax years than the model schedule (the
    schedule the tax engine deducts) is refused and quantified, never re-timed in the books only."""
    real, (g2c, inputs) = _captured_g2c(monkeypatch, "solar_shl_pik")
    cfin = g2c.financing_result.construction_financing
    pik = list(cfin.shl_pik_accrual_keur)
    assert len(pik) >= 2 and pik[0] > 1.0
    pik[-1], pik[0] = pik[-1] + pik[0], 0.0                       # same total, all recognised in the last period
    bad = _Proxy(g2c, financing_result=_Proxy(g2c.financing_result,
                                              construction_financing=_rep(cfin, shl_pik_accrual_keur=tuple(pik))))
    fs = real(bad, inputs)
    assert fs.unavailable_reasons["construction_shl_pik"].startswith(
        "CONSTRUCTION_SHL_PIK_BOOK_TAX_YEAR_SHIFT_UNAPPROVED: ")
    assert "CONSTRUCTION_SHL_PIK_BOOK_TAX_YEAR_SHIFT_UNAPPROVED: periods" in fs.unavailable_reasons[
        "construction_balance_sheet"]


def test_pro_rata_model_schedule_equals_independent_dated_decimal_oracle():
    """OD-1 B: SIMPLE PIK accrues on the cash principal actually contributed, from its contribution date (period
    start), ACT/365 per inclusive period; the model SHL schedule reproduces it period by period. The pre-decision path
    accrued the whole principal from FC (1587.407707 total); the dated total is 1457.542632 and the difference is
    exactly the second draw x rate x 181/365."""
    run = run_clean_production(CASES["solar_pro_rata_pik_g30"]())
    fin = run.g2c_result.financing_result
    rate = _d(run.project_inputs.financing.shl_rate)
    funding = sorted(fin.construction_funding.periods, key=lambda p: p.period_end)
    principal, oracle = Decimal(0), []
    for p in funding:
        principal += _d(p.sponsor_shl_cash_contribution_keur)
        days = Decimal((p.period_end - p.period_start).days + 1)          # inclusive construction period ends
        oracle.append(principal * rate * days / Decimal(365))
    shl = fin.project_model_result.shareholder_loan
    model = dict(zip(shl.period_indices, shl.shl_gross_interest_keur))
    construction = [p.period_index for p in fin.project_model_result.periods if p.is_construction]
    assert len(construction) == len(oracle) == 3
    for idx, exp in zip(construction, oracle):
        assert abs(_d(model[idx]) - exp) <= TOL, (idx, model[idx], exp)
    total = sum(oracle, Decimal(0))
    assert abs(total - Decimal("1457.542632410223")) <= TOL
    second = _d(funding[1].sponsor_shl_cash_contribution_keur)
    assert abs(Decimal("1587.407707044468") - total - second * rate * Decimal(181) / Decimal(365)) <= TOL
    assert abs(_d(fin.shl_construction_pik_keur) - total) <= TOL


def test_waterfall_shl_schedule_uses_the_authority_final_draws_not_the_solver_iterate():
    """OD-1 B single contract: the waterfall SHL schedule's construction draws are the financing authority's FINAL
    per-period SHL cash contributions (its construction funding), not the draws of its last solver iterate, so the SHL
    balance meets the construction columns, S&U and COD retained earnings with no residual at COD."""
    import json
    from app.workbook.equity_shl_config import apply_config as _apply
    from test_finco58_equity_shl_engine_oracles import _eq_shl_doc
    doc = _eq_shl_doc(mode="SHARE_CAPITAL_THEN_SHL", share_capital=1000.0, share_premium=0.0, other_equity=0.0,
                      coupon_pct=8.0, pik_enabled=True, pik_method="COMPOUND_PERIODIC", repay="CASH_SWEEP",
                      timing_basis="COD_RELATIVE", timing_policy="ALL_AT_FC")
    run = run_clean_production(_apply(create_generic_solar_reference(), json.dumps(doc)))
    fin = run.g2c_result.financing_result
    shl = fin.project_model_result.shareholder_loan
    pos = {int(i): k for k, i in enumerate(shl.period_indices)}
    cons = [p.period_index for p in fin.project_model_result.periods if p.is_construction]
    draws = [shl.shl_drawdown_keur[pos[i]] for i in cons]
    assert draws == [r.sponsor_shl_cash_contribution_keur for r in fin.construction_funding.periods]   # bit-exact
    assert sum(draws) == fin.derived_shl_cash_principal_keur
    bs = {b.period_index: b for b in run.financial_statements_result.balance_sheet_periods}
    first_op = next(p.period_index for p in fin.project_model_result.periods if not p.is_construction)
    assert bs[cons[-1]].shl_balance_keur == bs[first_op].shl_balance_keur                              # no jump at COD


def test_unbindable_final_draws_fail_closed(monkeypatch):
    """A construction funding that cannot carry the authority's final draws (non-zero iterate draw beyond the funded
    rows) is refused with a named reason instead of silently keeping the solver-iterate draws."""
    import financial_engine.shareholder_waterfall.model as wf
    import app.services.production_financial_authority as authority
    real = wf.run_project_financing_model

    def shorter(*a, **kw):
        fin = real(*a, **kw)
        rows = fin.construction_funding.periods
        return _rep(fin, construction_funding=_rep(fin.construction_funding, periods=tuple(rows[:0])))   # nonzero draw unfunded

    monkeypatch.setattr(wf, "run_project_financing_model", shorter)
    authority._POLICY_RUN_CACHE.clear()
    try:
        with pytest.raises(Exception, match="WATERFALL_SHL_FINAL_DRAWS_UNBINDABLE"):
            run_clean_production(CASES["solar_all_at_fc_pik_g30"]())
    finally:
        authority._POLICY_RUN_CACHE.clear()
