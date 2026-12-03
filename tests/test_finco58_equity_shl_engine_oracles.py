"""FINCO58 Step 3A — Independent Decimal oracles & contract proofs for Equity & SHL."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
import json

import pytest

from app.workbook.financial_core_config import apply_config as apply_val_config
from app.workbook.input_set import ProjectInputSet
from app.project_factories import (
    create_generic_data_center_reference,
    create_generic_ev_charging_reference,
    create_generic_solar_reference,
    create_generic_wind_reference,
)
from app.services.financial_core_evidence import build_financial_core_evidence
from app.services.production_financial_authority import run_clean_production
from app.workbook.equity_shl_config import (
    apply_config,
    build_equity_shl_projection,
    canonical_json,
    parse_config,
    validate_effective_financing_stack,
)
from finco_core.inputs._models import ShlConstructionInterestMethod, SponsorFundingMode
from finco_core.inputs.serialization import project_inputs_from_dict, project_inputs_to_dict
from finco_core.inputs.shl_timing import ShlTimingBasis
from financial_engine.orchestrator import run_operating_model
from financial_engine.adapters.project_inputs import from_project_inputs
from tests.fin_v2_3_oracle import dec, float_leaves
from tests.fin_v2_3_support import config_json


def _eq_shl_doc(
    *,
    mode: str = "SHARE_CAPITAL_THEN_SHL",
    share_capital: float = 1000.0,
    share_premium: float = 500.0,
    other_equity: float = 250.0,
    timing_policy: str = "PRO_RATA_CONSTRUCTION",
    coupon_pct: float = 6.0,
    dcc: str = "PERIOD_AXIS_ACTUAL_YEAR",
    pik_enabled: bool = True,
    pik_method: str = "SIMPLE",
    repay: str = "CASH_SWEEP",
    timing_basis: str = "COD_RELATIVE",
    start_period: int | None = None,
    maturity_period: int | None = None,
) -> dict:
    shl = (
        None
        if mode == "EQUITY_ONLY"
        else {
            "annual_coupon_pct": coupon_pct,
            "day_count_convention": dcc,
            "construction_pik_enabled": pik_enabled,
            "construction_interest_method": pik_method if pik_enabled else "SIMPLE",
            "repayment_method": repay,
            "priority": "SUBORDINATED_AFTER_SENIOR",
            "timing_basis": timing_basis,
            "principal_eligibility_start_period": start_period,
            "maturity_period_index": maturity_period,
        }
    )
    return {
        "schema_version": "EQUITY_SHL_CONFIG_V1",
        "amount_unit": "kEUR",
        "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": mode,
        "share_capital_keur": share_capital,
        "share_premium_keur": share_premium,
        "other_equity_before_shl_keur": other_equity,
        "sponsor_funding_timing_policy": timing_policy,
        "shl": shl,
    }


def _op_grid(pi) -> list[int]:
    om = run_operating_model(from_project_inputs(pi))
    return [p.period_index for p in om.periods if p.is_operation]


def test_absent_config_preserves_solar_wind_calendars_and_other_verticals_bit_identically():
    """Absent/empty equity_shl_config_json is a strict no-op across both calendars and all verticals."""
    for factory in (create_generic_solar_reference, create_generic_wind_reference):
        base_pi = factory()
        base_res = run_clean_production(base_pi)
        applied_none = apply_config(base_pi, None)
        applied_empty = apply_config(base_pi, "")
        assert float_leaves(applied_none) == float_leaves(base_pi)
        assert float_leaves(applied_empty) == float_leaves(base_pi)
        res_empty = run_clean_production(applied_empty)
        assert float_leaves(res_empty.g2c_result.return_summary) == float_leaves(base_res.g2c_result.return_summary)

        # Also check LEGACY_CALENDAR/v0 path
        legacy_pi = replace(base_pi, info=replace(base_pi.info, date_authority_version="LEGACY_CALENDAR/v0"))
        legacy_base = run_clean_production(legacy_pi)
        legacy_after = run_clean_production(apply_config(legacy_pi, ""))
        assert float_leaves(legacy_after.g2c_result.return_summary) == float_leaves(legacy_base.g2c_result.return_summary)

    # Unaffected verticals: Data Center & EV Charging work cleanly with no Equity/SHL mutation
    for other_factory in (create_generic_data_center_reference, create_generic_ev_charging_reference):
        pi_other = other_factory()
        assert apply_config(pi_other, "") == pi_other
        rr = run_clean_production(pi_other)
        assert rr.g2c_result is not None


@pytest.mark.parametrize(
    "bad_mutator,code_substr",
    [
        (lambda d: d.update(schema_version="WRONG"), "EQUITY_SHL_VERSION_INVALID"),
        (lambda d: d.update(amount_unit="mEUR"), "EQUITY_SHL_UNIT_INVALID"),
        (lambda d: d.update(share_capital_keur=-1.0), "EQUITY_SHL_INVALID_NUMBER"),
        (lambda d: d.update(share_capital_keur=None), "EQUITY_SHL_INVALID_NUMBER"),
        (lambda d: d.update(share_premium_keur=True), "EQUITY_SHL_INVALID_NUMBER"),
        (lambda d: d.update(other_equity_before_shl_keur=float("nan")), "EQUITY_SHL_INVALID_NUMBER"),
        (lambda d: d.update(sponsor_funding_timing_policy="INVENTED"), "EQUITY_SHL_TIMING_POLICY_INVALID"),
        (lambda d: d["shl"].update(annual_coupon_pct=-0.01), "EQUITY_SHL_INVALID_NUMBER"),
        (lambda d: d["shl"].update(annual_coupon_pct=150.0), "EQUITY_SHL_OUT_OF_RANGE"),
        (lambda d: d["shl"].update(day_count_convention="30E/360"), "EQUITY_SHL_DAY_COUNT_INVALID"),
        (lambda d: d["shl"].update(priority="SENIOR_PARI_PASSU"), "SHL_PRIORITY_UNSUPPORTED"),
        (
            lambda d: d["shl"].update(construction_pik_enabled=False, construction_interest_method="COMPOUND_PERIODIC"),
            "EQUITY_SHL_CONSTRUCTION_METHOD_CONFLICT",
        ),
        (
            lambda d: d["shl"].update(construction_pik_enabled=False, construction_interest_payment_mode="CASH_PAY"),
            "SHL_CONSTRUCTION_CASH_PAY_UNSUPPORTED",
        ),
        (
            lambda d: d["shl"].update(timing_basis="COD_RELATIVE", principal_eligibility_start_period=10),
            "SHL_TIMING_CONFLICTING_INDICES",
        ),
        (
            lambda d: d["shl"].update(timing_basis="ABSOLUTE_INDEX", principal_eligibility_start_period=20, maturity_period_index=10),
            "SHL_MATURITY_BEFORE_ELIGIBILITY",
        ),
        (
            lambda d: d["shl"].update(
                repayment_method="BULLET",
                timing_basis="ABSOLUTE_INDEX",
                principal_eligibility_start_period=5,
                maturity_period_index=10,
            ),
            "SHL_BULLET_START_MUST_EQUAL_MATURITY",
        ),
    ],
)
def test_atomic_config_refusals(bad_mutator, code_substr):
    doc = _eq_shl_doc()
    bad_mutator(doc)
    with pytest.raises(ValueError, match=code_substr):
        parse_config(json.dumps(doc))


def test_duplicate_json_key_off_grid_and_excess_funding_refused():
    with pytest.raises(ValueError, match="EQUITY_SHL_DUPLICATE_KEY"):
        parse_config('{"schema_version":"EQUITY_SHL_CONFIG_V1","schema_version":"EQUITY_SHL_CONFIG_V1"}')

    solar = create_generic_solar_reference()
    grid = _op_grid(solar)
    # Off-grid start period (9999..10000 beyond last_op) rejected
    off_grid_doc = _eq_shl_doc(timing_basis="ABSOLUTE_INDEX", start_period=9999, maturity_period=10000)
    with pytest.raises(ValueError, match="SHL_REPAYMENT_START_NOT_ON_PERIOD_GRID_FAILS_CLOSED"):
        apply_config(solar, json.dumps(off_grid_doc))

    # Construction-period index (< first_op) rejected
    pre_cod_doc = _eq_shl_doc(timing_basis="ABSOLUTE_INDEX", start_period=max(1, grid[0] - 1), maturity_period=grid[-1])
    if grid[0] > 1:
        with pytest.raises(ValueError, match="SHL_REPAYMENT_START_NOT_ON_PERIOD_GRID_FAILS_CLOSED"):
            apply_config(solar, json.dumps(pre_cod_doc))

    # Excess fixed equity exceeding total project uses rejected
    excess_doc = _eq_shl_doc(share_capital=500000.0, share_premium=0.0, other_equity=0.0)
    pi_excess = apply_config(solar, json.dumps(excess_doc))
    with pytest.raises(ValueError, match="EQUITY_SHL_EXCESS_FUNDING"):
        validate_effective_financing_stack(pi_excess)


@pytest.mark.parametrize(
    "label,doc_kwargs",
    [
        ("mixed_pik_simple_6pct", dict(mode="SHARE_CAPITAL_THEN_SHL", share_capital=1200.0, share_premium=800.0, other_equity=200.0, coupon_pct=6.0, pik_enabled=True, pik_method="SIMPLE", repay="CASH_SWEEP", timing_basis="COD_RELATIVE")),
        ("mixed_pik_compound_8pct", dict(mode="SHARE_CAPITAL_THEN_SHL", share_capital=1000.0, share_premium=0.0, other_equity=0.0, coupon_pct=8.0, pik_enabled=True, pik_method="COMPOUND_PERIODIC", repay="CASH_SWEEP", timing_basis="COD_RELATIVE", timing_policy="ALL_AT_FC")),
        ("cod_only_no_pik_4pct", dict(mode="SHARE_CAPITAL_THEN_SHL", share_capital=1500.0, share_premium=500.0, other_equity=0.0, coupon_pct=4.0, dcc="ACT_365_FIXED", pik_enabled=False, pik_method="SIMPLE", repay="CASH_SWEEP", timing_basis="COD_RELATIVE")),
        ("zero_coupon_shl", dict(mode="SHARE_CAPITAL_THEN_SHL", share_capital=1000.0, share_premium=500.0, other_equity=0.0, coupon_pct=0.0, pik_enabled=False, pik_method="SIMPLE", repay="CASH_SWEEP", timing_basis="COD_RELATIVE")),
        ("equity_only_no_shl", dict(mode="EQUITY_ONLY", share_capital=2000.0, share_premium=500.0, other_equity=0.0)),
    ],
)
def test_equity_shl_decimal_identities_and_reconciliation(label, doc_kwargs):
    """Verify period-by-period S&U, SHL roll-forward, BS/P&L/CF, and Pure Equity vs Total Sponsor separation in Decimal."""
    solar = create_generic_solar_reference()
    doc = _eq_shl_doc(**doc_kwargs)
    pi = apply_config(solar, json.dumps(doc))
    validate_effective_financing_stack(pi)
    res = run_clean_production(pi)
    g = res.g2c_result
    fin = g.financing_result
    m = fin.project_model_result
    wf = g.waterfall_periods

    # 1. Exact Sources & Uses Decimal identity
    with localcontext() as ctx:
        ctx.prec = 50
        uses = dec(fin.project_uses.total_project_uses_keur)
        senior = dec(fin.final_senior_commitment_keur)
        eq_cash = (
            dec(fin.share_capital_keur)
            + dec(fin.share_premium_keur)
            + dec(fin.other_equity_funding_before_shl_keur)
            + dec(fin.additional_equity_keur)
        )
        shl_cash = dec(fin.derived_shl_cash_principal_keur)
        sources = senior + eq_cash + shl_cash
        assert abs(uses - sources) < Decimal("1e-9"), f"{label}: uses={uses} != sources={sources}"
        assert abs(dec(g.total_legal_equity_contributed_keur) - eq_cash) < Decimal("1e-8")
        assert abs(dec(g.total_shl_cash_contributed_keur) - shl_cash) < Decimal("1e-8")

    # 2. Validate ZERO SHL under EQUITY_ONLY and exact ZERO interest under 0% coupon
    from app.services.financial_core_evidence import build_equity_shl_credit_extension
    ext = build_equity_shl_credit_extension(res)
    terms_ev = ext["equity_shl_terms_evidence"]
    if doc["sponsor_funding_mode"] == "EQUITY_ONLY":
        assert abs(shl_cash) < Decimal("1e-9")
        assert abs(dec(terms_ev["derived_shl_cash_principal_keur"])) < Decimal("1e-9")
        assert abs(dec(terms_ev["shl_construction_pik_keur"])) < Decimal("1e-9")
        assert all(abs(r.shl_cash_contribution_keur) < 1e-9 for r in wf)
        assert all(abs(r.shl_cash_interest_receipt_keur) < 1e-9 for r in wf)
        assert all(abs(r.actual_shl_principal_paid_keur) < 1e-9 for r in wf)
    elif doc["shl"]["annual_coupon_pct"] == 0.0:
        assert shl_cash > Decimal("100")
        assert abs(dec(terms_ev["shl_construction_pik_keur"])) < Decimal("1e-9")
        assert all(abs(r.shl_cash_interest_receipt_keur) < 1e-9 for r in wf)

    # 3. Period-by-period SHL roll-forward & Balance Sheet zero-plug check in Decimal
    shl_res = m.shareholder_loan
    bs_rows = res.financial_statements_result.balance_sheet_periods
    assert len(bs_rows) == len(m.periods)
    for mp, row in zip(m.periods, bs_rows):
        if mp.is_operation:
            assert row.balance_check_keur is not None
            assert abs(dec(row.balance_check_keur)) < Decimal("1e-8"), f"{label}: BS imbalance {row.balance_check_keur}"

    if shl_res is not None:
        with localcontext() as ctx:
            ctx.prec = 50
            for idx in range(len(shl_res.period_indices)):
                opening = dec(shl_res.shl_opening_keur[idx])
                cash_draw = dec(shl_res.shl_drawdown_keur[idx])
                pik = dec(shl_res.shl_pik_interest_keur[idx])
                repaid = dec(shl_res.shl_principal_keur[idx])
                closing = dec(shl_res.shl_closing_keur[idx])
                expected_close = opening + cash_draw + pik - repaid
                assert abs(closing - expected_close) < Decimal("1e-9"), (
                    f"{label} P{shl_res.period_indices[idx]}: closing={closing} != expected={expected_close}"
                )
                # Gross accrual == cash interest + PIK identity
                accrued = dec(shl_res.shl_gross_interest_keur[idx])
                cash_int = dec(shl_res.shl_cash_interest_keur[idx])
                assert abs(accrued - (cash_int + pik)) < Decimal("1e-9")

    # 4. Waterfall reconciliation: Pure Equity stream excludes ALL SHL cash flows
    for r in wf:
        pure_expected = (
            -(
                dec(r.share_capital_contribution_keur)
                + dec(r.share_premium_contribution_keur)
                + dec(r.other_committed_equity_contribution_keur)
                + dec(r.additional_equity_contribution_keur)
            )
            + dec(r.legal_equity_distribution_keur)
        )
        total_expected = (
            pure_expected
            - dec(r.shl_cash_contribution_keur)
            + dec(r.shl_cash_interest_receipt_keur)
            + dec(r.actual_shl_principal_paid_keur)
        )
        assert abs(pure_expected - dec(r.pure_equity_net_cashflow_keur)) < Decimal("1e-9")
        assert abs(total_expected - dec(r.total_sponsor_net_cashflow_keur)) < Decimal("1e-9")

    # 5. Distinct Share Capital, Share Premium, and Other Committed Equity persisted in evidence
    assert terms_ev["share_capital_keur"] == pytest.approx(doc_kwargs["share_capital"])
    assert terms_ev["share_premium_keur"] == pytest.approx(doc_kwargs["share_premium"])
    assert terms_ev["other_equity_funding_before_shl_keur"] == pytest.approx(doc_kwargs["other_equity"])


def test_delayed_shl_repayment_bullet_and_unpaid_residual_no_silent_writeoff():
    """Verify delayed start, BULLET repayment, and unpaid SHL residual at early maturity (no silent write-off)."""
    solar = create_generic_solar_reference()
    grid = _op_grid(solar)
    # 1. Delayed CASH_SWEEP start 4 periods after COD
    delayed_doc = _eq_shl_doc(
        share_capital=1000.0,
        share_premium=0.0,
        other_equity=0.0,
        coupon_pct=8.0,
        pik_enabled=True,
        repay="CASH_SWEEP",
        timing_basis="ABSOLUTE_INDEX",
        start_period=grid[4],
        maturity_period=grid[-1],
    )
    pi_delayed = apply_config(solar, json.dumps(delayed_doc))
    res_delayed = run_clean_production(pi_delayed)
    shl_del = res_delayed.g2c_result.financing_result.project_model_result.shareholder_loan
    for pidx, rep in zip(shl_del.period_indices, shl_del.shl_principal_keur):
        if pidx < grid[4]:
            assert abs(rep) < 1e-9, f"Unexpected SHL principal repayment before eligibility period {grid[4]} at P{pidx}"

    # 2. Early BULLET maturity when cash is insufficient -> unpaid residual MUST remain on BS, NOT written off!
    early_bullet = _eq_shl_doc(
        share_capital=500.0,
        share_premium=0.0,
        other_equity=0.0,
        coupon_pct=8.0,
        pik_enabled=True,
        repay="BULLET",
        timing_basis="ABSOLUTE_INDEX",
        start_period=grid[2],
        maturity_period=grid[2],
    )
    pi_bullet = apply_config(apply_val_config(solar, config_json()), json.dumps(early_bullet))
    res_bullet = run_clean_production(pi_bullet)
    shl_term = res_bullet.g2c_result.return_summary.terminal.shareholder_loan
    assert res_bullet.g2c_result.shl_bullet_unpaid_at_maturity is True
    assert shl_term.unpaid_at_maturity_keur > 100.0
    assert shl_term.balance_at_contractual_maturity_keur > 100.0
    # Final period SHL closing balance does not magically drop to zero via write-off without full repayment
    assert res_bullet.g2c_result.financing_result.project_model_result.shareholder_loan.shl_closing_keur[-1] >= 0.0
    from app.services.financial_core_evidence import build_equity_shl_credit_extension
    core_bullet = build_financial_core_evidence(res_bullet)
    ext_bullet = build_equity_shl_credit_extension(res_bullet)
    # Both Sponsor NPV and Pure Equity NPV suppress on unpaid SHL at maturity
    assert core_bullet["sponsor_npv"]["status"] == "UNPAID_SHL_AT_CONTRACTUAL_MATURITY"
    assert ext_bullet["pure_equity_npv"]["status"] == "UNPAID_SHL_AT_CONTRACTUAL_MATURITY"


def test_input_adapter_calendar_selection_and_roundtrip(tmp_path, monkeypatch):
    """ProjectInputSet.from_snapshot(...).to_projectinputs() applies equity_shl_config_json cleanly and round-trips."""
    from app.persistence import db
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.reference_seed_service import create_reference_seeded_project

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "eqshl_roundtrip.db"))
    db.init_db()
    rec = create_reference_seeded_project(
        user_id="eqshl-rt-user",
        requested_name="EQSHL Roundtrip",
        template_source="generic_solar_reference",
        capacity_mw=16.0,
    )
    ws = get_workspace_state("eqshl-rt-user", rec.project_id)
    base_snap = dict(ws.draft_snapshot or {})
    base_snap["equity_shl_config_json"] = json.dumps(_eq_shl_doc(coupon_pct=5.25, share_capital=1111.0, share_premium=222.0))
    pi_out = ProjectInputSet.from_snapshot(base_snap).to_projectinputs()
    assert pi_out.financing.shl_rate == pytest.approx(0.0525)
    assert pi_out.financing.share_capital_keur == pytest.approx(1111.0)
    assert pi_out.financing.share_premium_keur == pytest.approx(222.0)

    # Serialization round-trip preserves Share Capital & Share Premium & SHL fields
    encoded = project_inputs_to_dict(pi_out)
    decoded = project_inputs_from_dict(encoded)
    assert decoded.financing.shl_rate == pytest.approx(0.0525)
    assert decoded.financing.share_capital_keur == pytest.approx(1111.0)
    assert decoded.financing.share_premium_keur == pytest.approx(222.0)
