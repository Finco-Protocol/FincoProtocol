"""Canonical FINCO58 Equity & Shareholder Loan (SHL) configuration contract.

Single authority for validating, projecting, and applying Solar/Wind editable
Equity & SHL assumptions (`debt.equity_shl.configuration` / `equity_shl_config_json`).

Invariants:
- Absent or empty config preserves legacy/factory behavior bit-identically.
- Explicit zero is valid for Share Capital, Share Premium, Other Committed
  Equity, and SHL annual coupon (`0.0%`). Missing/blank/boolean/nonfinite values
  are never coerced to zero.
- Construction cash-pay SHL interest and unsupported repayment priorities are
  rejected atomically.
- Timing indices under `ABSOLUTE_INDEX` are validated against the project's
  exact canonical PeriodEngine operating grid (`OD-TIME-01/v1` or `LEGACY_CALENDAR/v0`).
- Save != Run: saving never runs the model, never mutates Run history, and marks
  the workspace dirty under composite-hash + document base_token CAS.
"""
from __future__ import annotations

from dataclasses import replace as dc_replace
from datetime import timedelta
import hashlib
import hmac
import json
import math
from typing import Any, Mapping

from finco_core.inputs import SHLRepaymentMethod
from finco_core.inputs._models import (
    ShlConstructionDayCountConvention,
    ShlConstructionInterestMethod,
    SponsorFundingMode,
    SponsorFundingTimingPolicy,
)
from finco_core.inputs.shl_timing import ShlTimingBasis

FIELD_ID = "debt.equity_shl.configuration"
SNAPSHOT_KEY = "equity_shl_config_json"
VERSION = "EQUITY_SHL_CONFIG_V1"
MAX_BYTES = 16_384
ADMITTED_TECHNOLOGIES = frozenset({"solar", "wind"})

_TOP_KEYS = frozenset({
    "schema_version",
    "amount_unit",
    "rate_unit",
    "sponsor_funding_mode",
    "share_capital_keur",
    "share_premium_keur",
    "other_equity_before_shl_keur",
    "sponsor_funding_timing_policy",
    "shl",
})

# Only beside EQUITY_ONLY, and absent from every document that does not use them (stored bytes and hashes stay as they were):
#   kept_shl         terms of a removed shareholder loan, kept for later; checked like live terms, never applied to a Run
#   remainder_payer  "NOBODY": the named sources must cover the project; a gap is shown and the Run is refused
#   senior_facility  "NONE": no senior loan (solar and wind); owner_limit_keur is then the most the owners pay beyond the fixed
#                    capital, as more capital or as the shareholder loan. A Run that needs more is refused.
_NO_LOAN_KEYS = frozenset({"senior_facility", "owner_limit_keur"})
_OPTIONAL_KEYS = frozenset({"kept_shl", "remainder_payer"}) | _NO_LOAN_KEYS
GAP_CODE = "FUNDING_GAP_NOBODY_PAYS"
GAP_UNCHECKED_CODE = "FUNDING_CHECK_NOT_FINISHED"

_SHL_REQUIRED_KEYS = frozenset({
    "annual_coupon_pct",
    "day_count_convention",
    "construction_pik_enabled",
    "construction_interest_method",
    "repayment_method",
    "priority",
    "timing_basis",
    "principal_eligibility_start_period",
    "maturity_period_index",
})
_SHL_ALLOWED_KEYS = _SHL_REQUIRED_KEYS | {"construction_interest_payment_mode"}

_VALID_FUNDING_MODES = frozenset({"SHARE_CAPITAL_THEN_SHL", "EQUITY_ONLY"})
_VALID_TIMING_POLICIES = frozenset({"PRO_RATA_CONSTRUCTION", "ALL_AT_FC"})
_VALID_DAY_COUNTS = frozenset({"PERIOD_AXIS_ACTUAL_YEAR", "ACT_365_FIXED", "ACT_360"})
_VALID_CONSTRUCTION_METHODS = frozenset({"SIMPLE", "COMPOUND_PERIODIC"})
_VALID_REPAYMENT_METHODS = frozenset({"CASH_SWEEP", "BULLET"})
_VALID_TIMING_BASES = frozenset({"COD_RELATIVE", "ABSOLUTE_INDEX"})
_VALID_PRIORITIES = frozenset({"SUBORDINATED_AFTER_SENIOR"})


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"EQUITY_SHL_DUPLICATE_KEY: duplicate JSON key {k!r}")
        out[k] = v
    return out


def _strict_non_neg_float(value: Any, *, name: str, max_value: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"EQUITY_SHL_INVALID_NUMBER: {name} must be a finite number, got {value!r}")
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"EQUITY_SHL_INVALID_NUMBER: {name} must be finite and >= 0, got {value!r}")
    if max_value is not None and num > max_value:
        raise ValueError(f"EQUITY_SHL_OUT_OF_RANGE: {name}={num} exceeds maximum {max_value}")
    return num


def _strict_bool(value: Any, *, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"EQUITY_SHL_INVALID_BOOL: {name} must be a boolean, got {value!r}")
    return value


def _strict_int(value: Any, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"EQUITY_SHL_INVALID_INT: {name} must be an integer, got {value!r}")
    return value


def _parse_shl_terms(shl_raw: Any) -> dict[str, Any]:
    if not isinstance(shl_raw, dict):
        raise ValueError("EQUITY_SHL_TERMS_REQUIRED: shl terms object is required for SHARE_CAPITAL_THEN_SHL")
    if not _SHL_REQUIRED_KEYS <= set(shl_raw) or set(shl_raw) - _SHL_ALLOWED_KEYS:
        raise ValueError("EQUITY_SHL_SECTION_KEYS_INVALID: missing or unexpected shl keys")

    coupon_pct = _strict_non_neg_float(shl_raw["annual_coupon_pct"], name="shl.annual_coupon_pct", max_value=100.0)
    dcc = shl_raw["day_count_convention"]
    if not isinstance(dcc, str) or dcc not in _VALID_DAY_COUNTS:
        raise ValueError(f"EQUITY_SHL_DAY_COUNT_INVALID: {dcc!r}")

    pik_enabled = _strict_bool(shl_raw["construction_pik_enabled"], name="shl.construction_pik_enabled")
    if "construction_interest_payment_mode" in shl_raw:
        pm = shl_raw["construction_interest_payment_mode"]
        if pm is not None:
            if not isinstance(pm, str):
                raise ValueError("SHL_CONSTRUCTION_CASH_PAY_UNSUPPORTED: invalid construction interest payment mode")
            if pik_enabled and pm != "PIK":
                raise ValueError("SHL_CONSTRUCTION_CASH_PAY_UNSUPPORTED: only PIK or COD-start accrual is supported during construction")
            if not pik_enabled and pm != "NONE":
                raise ValueError("SHL_CONSTRUCTION_CASH_PAY_UNSUPPORTED: construction cash-pay interest is not supported; disable PIK for COD-start accrual")

    con_method = shl_raw["construction_interest_method"]
    if not isinstance(con_method, str) or con_method not in _VALID_CONSTRUCTION_METHODS:
        raise ValueError(f"EQUITY_SHL_CONSTRUCTION_METHOD_INVALID: {con_method!r}")
    if not pik_enabled and con_method != "SIMPLE":
        raise ValueError("EQUITY_SHL_CONSTRUCTION_METHOD_CONFLICT: construction_interest_method must be SIMPLE when construction_pik_enabled is false")

    repay = shl_raw["repayment_method"]
    if not isinstance(repay, str) or repay not in _VALID_REPAYMENT_METHODS:
        raise ValueError(f"EQUITY_SHL_REPAYMENT_METHOD_INVALID: {repay!r}")

    priority = shl_raw["priority"]
    if not isinstance(priority, str) or priority not in _VALID_PRIORITIES:
        raise ValueError(f"SHL_PRIORITY_UNSUPPORTED: only SUBORDINATED_AFTER_SENIOR priority is supported, got {priority!r}")

    timing_basis = shl_raw["timing_basis"]
    if not isinstance(timing_basis, str) or timing_basis not in _VALID_TIMING_BASES:
        raise ValueError(f"EQUITY_SHL_TIMING_BASIS_INVALID: {timing_basis!r}")

    elig_raw = shl_raw["principal_eligibility_start_period"]
    mat_raw = shl_raw["maturity_period_index"]
    if timing_basis == "COD_RELATIVE":
        if elig_raw is not None or mat_raw is not None:
            raise ValueError(
                "SHL_TIMING_CONFLICTING_INDICES: explicit period indices must be null under COD_RELATIVE timing"
            )
        elig_idx = None
        mat_idx = None
    else:
        elig_idx = _strict_int(elig_raw, name="shl.principal_eligibility_start_period")
        mat_idx = _strict_int(mat_raw, name="shl.maturity_period_index")
        if elig_idx < 1 or mat_idx < elig_idx:
            raise ValueError(
                f"SHL_MATURITY_BEFORE_ELIGIBILITY: maturity ({mat_idx}) must be >= repayment start ({elig_idx})"
            )
        if repay == "BULLET" and elig_idx != mat_idx:
            raise ValueError(
                "SHL_BULLET_START_MUST_EQUAL_MATURITY: for BULLET repayment under ABSOLUTE_INDEX, repayment start must equal maturity"
            )

    shl_norm = {
        "annual_coupon_pct": coupon_pct,
        "day_count_convention": dcc,
        "construction_pik_enabled": pik_enabled,
        "construction_interest_method": con_method,
        "repayment_method": repay,
        "priority": priority,
        "timing_basis": timing_basis,
        "principal_eligibility_start_period": elig_idx,
        "maturity_period_index": mat_idx,
    }
    return shl_norm


def parse_config(raw: Any) -> dict[str, Any] | None:
    """Validate and normalize ``equity_shl_config_json`` without inventing defaults."""
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None
    if not isinstance(raw, str):
        raise ValueError("EQUITY_SHL_JSON_REQUIRED: configuration must be a JSON string")
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"EQUITY_SHL_PAYLOAD_TOO_LARGE: exceeds {MAX_BYTES} bytes")
    try:
        doc = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"EQUITY_SHL_INVALID_JSON: {exc}") from exc

    if not isinstance(doc, dict) or not _TOP_KEYS <= set(doc) or set(doc) - _TOP_KEYS - _OPTIONAL_KEYS:
        raise ValueError("EQUITY_SHL_KEYS_INVALID: missing or unexpected top-level keys")
    if doc["schema_version"] != VERSION:
        raise ValueError(f"EQUITY_SHL_VERSION_INVALID: expected {VERSION}")
    if doc["amount_unit"] != "kEUR" or doc["rate_unit"] != "human_percent_v1":
        raise ValueError("EQUITY_SHL_UNIT_INVALID: expected amount_unit='kEUR' and rate_unit='human_percent_v1'")

    mode = doc["sponsor_funding_mode"]
    if not isinstance(mode, str) or mode not in _VALID_FUNDING_MODES:
        raise ValueError(f"EQUITY_SHL_FUNDING_MODE_INVALID: {mode!r}")

    share_capital = _strict_non_neg_float(doc["share_capital_keur"], name="share_capital_keur")
    share_premium = _strict_non_neg_float(doc["share_premium_keur"], name="share_premium_keur")
    other_equity = _strict_non_neg_float(doc["other_equity_before_shl_keur"], name="other_equity_before_shl_keur")

    timing_pol = doc["sponsor_funding_timing_policy"]
    if not isinstance(timing_pol, str) or timing_pol not in _VALID_TIMING_POLICIES:
        raise ValueError(f"EQUITY_SHL_TIMING_POLICY_INVALID: {timing_pol!r}")

    shl_raw = doc["shl"]
    extra: dict[str, Any] = {}
    if mode == "EQUITY_ONLY":
        if shl_raw is not None:
            raise ValueError(
                "EQUITY_SHL_CONFLICTING_SHL_TERMS: shl terms must be null when sponsor_funding_mode is EQUITY_ONLY"
            )
        shl_norm: dict[str, Any] | None = None
        if "kept_shl" in doc:
            extra["kept_shl"] = _parse_shl_terms(doc["kept_shl"])
        if "remainder_payer" in doc:
            if doc["remainder_payer"] != "NOBODY":
                raise ValueError("EQUITY_SHL_REMAINDER_PAYER_INVALID: only 'NOBODY' can be stored")
            extra["remainder_payer"] = "NOBODY"
    else:
        if (_OPTIONAL_KEYS - _NO_LOAN_KEYS) & set(doc):
            raise ValueError("EQUITY_SHL_KEYS_INVALID: kept terms and 'nobody pays' apply only without a shareholder loan")
        shl_norm = _parse_shl_terms(shl_raw)
    if _NO_LOAN_KEYS & set(doc):
        if not _NO_LOAN_KEYS <= set(doc) or doc["senior_facility"] != "NONE":
            raise ValueError("EQUITY_SHL_SENIOR_FACILITY_INVALID: without a senior loan the most the owners pay must be entered")
        if "remainder_payer" in doc:
            raise ValueError("EQUITY_SHL_SENIOR_FACILITY_INVALID: without a senior loan the owners' limit says who pays the rest")
        extra["senior_facility"] = "NONE"
        extra["owner_limit_keur"] = _strict_non_neg_float(doc["owner_limit_keur"], name="owner_limit_keur")

    return {
        "schema_version": VERSION,
        "amount_unit": "kEUR",
        "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": mode,
        "share_capital_keur": share_capital,
        "share_premium_keur": share_premium,
        "other_equity_before_shl_keur": other_equity,
        "sponsor_funding_timing_policy": timing_pol,
        "shl": shl_norm,
        **extra,
    }


def canonical_json(raw: Any) -> str:
    parsed = parse_config(raw)
    if parsed is not None and "senior_facility" in parsed:
        from app.workbook.no_senior import require_released
        require_released()
    return "" if parsed is None else json.dumps(parsed, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _compute_construction_shl_dcf(pi: Any, day_count_str: str) -> float:
    """Derive exact construction SHL DCF matching project.py + derive_construction_financing."""
    from financial_engine.adapters.project_inputs import _coerce_shl_day_count
    from financial_engine.financing.generic_product_policy import derive_construction_financing
    from financial_engine.shl.day_count import compute_shl_dcf

    convention = _coerce_shl_day_count(day_count_str)
    cf = getattr(pi.financing, "construction_financing", None)
    if cf is not None and getattr(cf, "enabled", False):
        typed_periods = tuple(cf.periods) + tuple(getattr(cf, "shl_accrual_tail_periods", ()))
    else:
        derived_cf = derive_construction_financing(pi)
        typed_periods = tuple(derived_cf.periods)

    if not typed_periods:
        return 0.0
    if getattr(pi.financing, "shl_construction_day_count_convention", None) is ShlConstructionDayCountConvention.ELAPSED_ACT_365_FIXED:
        prior_end = typed_periods[0].start_date
        total = 0.0
        for period in typed_periods:
            total += (period.end_date - prior_end).days / 365.0
            prior_end = period.end_date
        return total
    return sum(compute_shl_dcf(period.start_date, period.end_date, convention) for period in typed_periods)


def apply_config(inputs: Any, raw: Any) -> Any:
    """Apply canonical Equity & SHL configuration onto ``ProjectInputs``.

    Strict no-op when ``raw`` is None or empty.
    """
    parsed = parse_config(raw)
    if parsed is None:
        return inputs

    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model
    from app.workbook import no_senior

    without_loan = no_senior.chosen(parsed)
    if without_loan:
        inputs = no_senior.apply(inputs)
    mode = SponsorFundingMode[parsed["sponsor_funding_mode"]]
    timing_policy = SponsorFundingTimingPolicy[parsed["sponsor_funding_timing_policy"]]
    fin = inputs.financing

    if mode is SponsorFundingMode.EQUITY_ONLY:
        new_fin = dc_replace(
            fin,
            sponsor_funding_mode=mode,
            share_capital_keur=parsed["share_capital_keur"],
            share_premium_keur=parsed["share_premium_keur"],
            other_equity_funding_before_shl_keur=parsed["other_equity_before_shl_keur"],
            sponsor_funding_timing_policy=timing_policy,
            clean_shl_principal_keur=None,
            shl_amount_keur=0.0,
            shl_rate=0.0,
            shl_construction_day_count_fraction=0.0,
        )
        return dc_replace(inputs, financing=new_fin)

    shl = parsed["shl"]
    assert shl is not None

    # Validate operating grid against canonical PeriodEngine before mutating indices.
    op_model = run_operating_model(from_project_inputs(inputs))
    operating_periods = tuple(p for p in op_model.periods if p.is_operation)
    if not operating_periods:
        raise ValueError("EQUITY_SHL_NO_OPERATING_PERIODS: project has no operating periods")
    op_indices = {p.period_index for p in operating_periods}
    first_op = operating_periods[0].period_index
    last_op = operating_periods[-1].period_index

    timing_basis = ShlTimingBasis(shl["timing_basis"])
    if timing_basis is ShlTimingBasis.ABSOLUTE_INDEX:
        elig_idx = shl["principal_eligibility_start_period"]
        mat_idx = shl["maturity_period_index"]
        if elig_idx not in op_indices or elig_idx < first_op or elig_idx > last_op:
            raise ValueError(
                f"SHL_REPAYMENT_START_NOT_ON_PERIOD_GRID_FAILS_CLOSED: repayment start period {elig_idx} is outside operating grid ({first_op}..{last_op})"
            )
        if mat_idx not in op_indices or mat_idx < first_op or mat_idx > last_op:
            raise ValueError(
                f"SHL_MATURITY_NOT_ON_PERIOD_GRID_FAILS_CLOSED: maturity period {mat_idx} is outside operating grid ({first_op}..{last_op})"
            )
    elif without_loan:
        # Nothing is repaid ahead of the owners, so "follow the start of operation" is the first to the last half-year of operation.
        timing_basis, elig_idx, mat_idx = ShlTimingBasis.ABSOLUTE_INDEX, first_op, last_op
    else:
        elig_idx = None
        mat_idx = None

    construction_dcf = (
        _compute_construction_shl_dcf(inputs, shl["day_count_convention"])
        if shl["construction_pik_enabled"]
        else 0.0
    )
    placeholder_principal = (
        fin.clean_shl_principal_keur
        if (fin.clean_shl_principal_keur is not None and fin.clean_shl_principal_keur > 0.0)
        else (fin.shl_amount_keur if (fin.shl_amount_keur or 0.0) > 0.0 else 1.0)
    )

    new_fin = dc_replace(
        fin,
        sponsor_funding_mode=mode,
        share_capital_keur=parsed["share_capital_keur"],
        share_premium_keur=parsed["share_premium_keur"],
        other_equity_funding_before_shl_keur=parsed["other_equity_before_shl_keur"],
        sponsor_funding_timing_policy=timing_policy,
        shl_rate=shl["annual_coupon_pct"] / 100.0,
        shl_day_count_convention=shl["day_count_convention"],
        shl_construction_day_count_fraction=construction_dcf,
        shl_construction_interest_method=ShlConstructionInterestMethod[shl["construction_interest_method"]],
        clean_shl_repayment_method=SHLRepaymentMethod[shl["repayment_method"]],
        shl_timing_basis=timing_basis,
        shl_principal_eligibility_start_period=elig_idx,
        shl_maturity_period_index=mat_idx,
        clean_shl_principal_keur=placeholder_principal,
    )
    return dc_replace(inputs, financing=new_fin)


def validate_effective_financing_stack(pi: Any) -> None:
    """Reject excess fixed equity / funding stack errors atomically using G2A financing authority."""
    from financial_engine.financing.generic_product_policy import (
        DEFAULT_GENERIC_FINANCING_POLICY,
        apply_generic_financing_policy,
    )
    from financial_engine.financing.project import run_project_financing_model
    from financial_engine.run_scope import engine_run_scope

    applied, _, _ = apply_generic_financing_policy(pi, DEFAULT_GENERIC_FINANCING_POLICY)
    try:
        # As in a Run: equal steps are calculated once. A save holds the database while this check runs.
        with engine_run_scope():
            run_project_financing_model(applied)
    except ValueError as exc:
        msg = str(exc)
        if "G2A_FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES" in msg:
            raise ValueError(
                f"EQUITY_SHL_EXCESS_FUNDING: fixed equity and prior sources exceed Total Project Uses ({msg})."
            ) from exc
        raise


def nobody_pays(raw: Any) -> bool:
    """The owner chose that nobody pays the rest. An unreadable document is refused by the Run with its own reason."""
    try:
        doc = parse_config(raw)
    except ValueError:
        return False
    return bool(doc) and (doc.get("remainder_payer") == "NOBODY" or doc.get("senior_facility") == "NONE")


def gap_refusal(gap: float | None) -> dict[str, Any] | None:
    if gap is None or gap <= 1e-6:
        return None
    message = (                        # kept in the ledger only as the amount: the same amount always gives the same sentence
        f"The sources do not cover the building costs and nobody pays the rest. {gap:,.1f} k€ is missing. "
        "Add money on Funding or choose who pays the rest. Nothing was saved."
    )
    return {"code": GAP_CODE, "gap_keur": gap, "message": message}


def funding_gap(raw: Any, result: Any) -> dict[str, Any] | None:
    """The money nobody pays, when the owner chose that nobody pays the rest; None when the choice is not set or nothing is missing.

    Reads the residual from the finished calculation of this very Run, before the Run is stored. A result without that figure is
    refused: it is not known that nothing is missing.
    """
    if not nobody_pays(raw):
        return None
    evidence = (result.get("financing_evidence") or {}).get("equity_shl_credit_v1") or {}
    terms = evidence.get("equity_shl_terms_evidence") or {}
    from app.workbook import no_senior
    document = parse_config(raw)
    gap = no_senior.missing_keur(document, terms) if no_senior.chosen(document) else terms.get("additional_equity_keur")
    if isinstance(gap, bool) or not isinstance(gap, (int, float)) or not math.isfinite(gap):
        return refusal_of(GAP_UNCHECKED_CODE, None)
    return gap_refusal(float(gap))


def refusal_of(code: str | None, gap_keur: float | None) -> dict[str, Any] | None:
    """The refusal a Run recorded, from what the ledger keeps of it; None for every other kind of failure."""
    if code == GAP_CODE and gap_keur is not None:
        return gap_refusal(gap_keur)
    if code == GAP_UNCHECKED_CODE:
        return {"code": GAP_UNCHECKED_CODE, "gap_keur": None,
                "message": "FINCO could not check that the building costs are paid. Nothing was saved. Try again."}
    return None


def _timeline_inputs_from_snapshot(snapshot: Mapping[str, Any]):
    from app.workbook.input_set import ProjectInputSet

    clean = dict(snapshot)
    clean[SNAPSHOT_KEY] = ""
    return ProjectInputSet.from_snapshot(clean).to_projectinputs()


def resolve_equity_shl_calendar(
    snapshot: Mapping[str, Any],
    *,
    scenario_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve canonical construction & operating periods without wedging on stale config."""
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model

    effective = dict(snapshot)
    if scenario_overrides:
        from app.persistence.scenarios_repository import resolve_scenario_snapshot
        effective = resolve_scenario_snapshot(effective, dict(scenario_overrides))

    pi = _timeline_inputs_from_snapshot(effective)
    op_res = run_operating_model(from_project_inputs(pi))
    periods = tuple(op_res.periods)
    construction_periods = [p for p in periods if p.is_construction]
    operating_periods = [p for p in periods if p.is_operation]
    senior_tenor_years = int(pi.financing.senior_tenor_years)
    # Canonical senior maturity period index on the operating grid:
    op_idx = [p.period_index for p in operating_periods]
    ppy = 1 if getattr(pi.info.period_frequency, "value", "Semestrial").upper() == "ANNUAL" else 2
    senior_periods = senior_tenor_years * ppy
    senior_mat_idx = op_idx[senior_periods - 1] if 0 < senior_periods <= len(op_idx) else (op_idx[-1] if op_idx else None)
    post_senior_idx = op_idx[senior_periods] if 0 <= senior_periods < len(op_idx) else None

    return {
        "pi": pi,
        "cod_date": pi.info.cod_date.isoformat(),
        "financial_close": pi.info.financial_close.isoformat(),
        "construction_months": int(pi.info.construction_months),
        "horizon_years": int(pi.info.horizon_years),
        "senior_tenor_years": senior_tenor_years,
        "construction_period_count": len(construction_periods),
        "senior_maturity_period_index": senior_mat_idx,
        "default_cod_relative_start_index": post_senior_idx,
        "default_cod_relative_maturity_index": op_idx[-1] if op_idx else None,
        "operating_periods": [
            {
                "period_index": p.period_index,
                "period_start": p.period_start.isoformat(),
                "period_end": p.period_end.isoformat(),
                "label": f"Period {p.period_index} ({p.period_end.isoformat()})",
            }
            for p in operating_periods
        ],
    }


def bind_scenario_equity_shl(effective: dict[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and bind Solar/Wind Equity & SHL overrides at scenario boundary."""
    if SNAPSHOT_KEY not in overrides:
        return effective
    project_type = str(effective.get("project_type") or "").strip().lower()
    if project_type and project_type not in ADMITTED_TECHNOLOGIES:
        raise ValueError("EQUITY_SHL_UNSUPPORTED_VERTICAL: Equity & SHL overrides apply to Solar and Wind only.")
    raw = overrides[SNAPSHOT_KEY]
    if raw is None or str(raw).strip() == "":
        effective[SNAPSHOT_KEY] = ""
    else:
        effective[SNAPSHOT_KEY] = canonical_json(raw)
    return effective


def stored_equity_shl_scope_and_state(
    draft_snapshot: Mapping[str, Any],
    scenario_overrides: Mapping[str, Any] | None,
    scenario_id: str | None,
    is_base_case: bool,
) -> tuple[str, dict[str, str]]:
    if scenario_id and not is_base_case and scenario_overrides is not None:
        scope = f"scenario:{scenario_id}"
        src = scenario_overrides
    else:
        scope = "base"
        src = draft_snapshot
    return scope, {SNAPSHOT_KEY: str(src.get(SNAPSHOT_KEY) or "")}


def equity_shl_document_token(
    *,
    project_id: str,
    scope: str,
    state: Mapping[str, str],
) -> str:
    payload = json.dumps(
        {
            "project_id": str(project_id),
            "scope": scope,
            "state": {k: state.get(k, "") for k in sorted(state)},
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(b"finco-equity-shl-token-v1\0" + payload.encode("utf-8")).hexdigest()


def verify_equity_shl_base_token(
    *,
    expected_token: str | None,
    project_id: str,
    scope: str,
    state: Mapping[str, str],
    require: bool = True,
) -> None:
    token_str = str(expected_token or "").strip()
    if not token_str:
        if require:
            raise ValueError(
                "EQUITY_SHL_BASE_TOKEN_REQUIRED: Reload and review the saved Equity & SHL terms before saving. Nothing was saved."
            )
        return
    actual = equity_shl_document_token(project_id=project_id, scope=scope, state=state)
    if not hmac.compare_digest(token_str, actual):
        raise ValueError(
            "EQUITY_SHL_BASE_TOKEN_STALE: Saved Equity & SHL terms changed after this page loaded; reload before saving. Nothing was saved."
        )


def _doc_from_project_inputs(pi: Any) -> dict[str, Any]:
    fin = pi.financing
    mode = getattr(getattr(fin, "sponsor_funding_mode", None), "name", "SHARE_CAPITAL_THEN_SHL")
    timing_pol = getattr(getattr(fin, "sponsor_funding_timing_policy", None), "name", "PRO_RATA_CONSTRUCTION")
    base = {
        "schema_version": VERSION,
        "amount_unit": "kEUR",
        "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": mode,
        "share_capital_keur": float(fin.share_capital_keur),
        "share_premium_keur": float(fin.share_premium_keur),
        "other_equity_before_shl_keur": float(fin.other_equity_funding_before_shl_keur),
        "sponsor_funding_timing_policy": timing_pol,
        "shl": None,
    }
    if mode == "EQUITY_ONLY":
        return base
    timing_basis = getattr(getattr(fin, "shl_timing_basis", None), "name", "ABSOLUTE_INDEX")
    repay = getattr(getattr(fin, "clean_shl_repayment_method", None), "name", "CASH_SWEEP")
    if repay == "PARTIAL_PAY_SWEEP":
        repay = "CASH_SWEEP"
    if repay not in _VALID_REPAYMENT_METHODS:
        repay = "CASH_SWEEP"
    pik_enabled = bool((getattr(fin, "shl_construction_day_count_fraction", None) or 0.0) > 0.0)
    con_method = getattr(getattr(fin, "shl_construction_interest_method", None), "name", "SIMPLE")
    if not pik_enabled:
        con_method = "SIMPLE"
    dcc = str(getattr(fin, "shl_day_count_convention", None) or "PERIOD_AXIS_ACTUAL_YEAR")
    if dcc not in _VALID_DAY_COUNTS:
        dcc = "PERIOD_AXIS_ACTUAL_YEAR"
    base["shl"] = {
        "annual_coupon_pct": round(float(fin.shl_rate) * 100.0, 6),
        "day_count_convention": dcc,
        "construction_pik_enabled": pik_enabled,
        "construction_interest_method": con_method,
        "repayment_method": repay,
        "priority": "SUBORDINATED_AFTER_SENIOR",
        "timing_basis": timing_basis,
        "principal_eligibility_start_period": (
            None if timing_basis == "COD_RELATIVE" else fin.shl_principal_eligibility_start_period
        ),
        "maturity_period_index": (
            None if timing_basis == "COD_RELATIVE" else fin.shl_maturity_period_index
        ),
    }
    return base


def _last_run_equity_shl_summary(ws: Any) -> dict[str, Any]:
    rs = getattr(ws, "last_runtime_summary", None)
    if not isinstance(rs, Mapping):
        return {"available": False}
    su = rs.get("sources_uses") if isinstance(rs.get("sources_uses"), Mapping) else {}
    fe = rs.get("financing_evidence") if isinstance(rs.get("financing_evidence"), Mapping) else {}
    fc = fe.get("financial_core_v1") if isinstance(fe.get("financial_core_v1"), Mapping) else {}
    ext = fe.get("equity_shl_credit_v1") if isinstance(fe.get("equity_shl_credit_v1"), Mapping) else {}
    terms = (
        ext.get("equity_shl_terms_evidence")
        if isinstance(ext.get("equity_shl_terms_evidence"), Mapping)
        else fc.get("equity_shl_terms_evidence") if isinstance(fc.get("equity_shl_terms_evidence"), Mapping) else {}
    )
    ss = getattr(ws, "last_runtime_sponsor_schedule", None)
    ss_summary = ss.get("summary") if isinstance(ss, Mapping) and isinstance(ss.get("summary"), Mapping) else {}
    kpis = rs.get("kpis") if isinstance(rs.get("kpis"), Mapping) else {}

    return {
        "available": bool(su or terms),
        "senior_debt_keur": su.get("senior_debt_keur", kpis.get("senior_debt_keur")),
        "total_uses_keur": su.get("total_uses_keur", kpis.get("total_project_uses_keur")),
        "total_sponsor_commitment_keur": (
            su.get("total_sponsor_funding_keur")
            if su.get("total_sponsor_funding_keur") is not None
            else (
                (su.get("share_capital_and_other_equity_keur") or 0.0)
                + (su.get("shareholder_loan_cash_keur") or 0.0)
                if su else None
            )
        ),
        "pure_equity_keur": su.get("share_capital_and_other_equity_keur"),
        "share_capital_keur": terms.get("share_capital_keur"),
        "share_premium_keur": terms.get("share_premium_keur"),
        "other_equity_keur": terms.get("other_equity_funding_before_shl_keur"),
        "additional_equity_keur": terms.get("additional_equity_keur"),
        "derived_shl_cash_keur": su.get("shareholder_loan_cash_keur", terms.get("derived_shl_cash_principal_keur")),
        "shl_construction_pik_keur": terms.get("shl_construction_pik_keur"),
        "opening_operating_shl_keur": terms.get("opening_operating_shl_balance_keur"),
        "sponsor_funding_mode": terms.get("sponsor_funding_mode"),
        "pure_equity_xirr": kpis.get("equity_irr"),
        "total_sponsor_xirr": ss_summary.get("total_sponsor_xirr", kpis.get("total_sponsor_xirr")),
        "pure_equity_npv_keur": kpis.get("pure_equity_npv_keur"),
        "sponsor_npv_keur": kpis.get("sponsor_npv_keur"),
        "terms_persisted": bool(terms),
        "run_snapshot_id": getattr(ws, "last_runtime_snapshot_id", None) or None,      # whose amounts these are
    }


_SHL_TIMING_BASES = ("COD_RELATIVE", "ABSOLUTE_INDEX")


def shl_timing_authority(
    effective: dict[str, Any], raw_cfg: str, parse_error: str, config_doc: dict[str, Any] | None
) -> dict[str, Any]:
    """F-13 (read-only): which saved document the Run's SHL timing basis comes from.

    Mirrors ``app.input_adapter``: the valuation policy (``debt.valuation.configuration``) is applied first and a saved
    Equity & SHL document with SHL terms is applied after it, so the latter's ``timing_basis`` is the one the Run uses and
    the policy's ``shl_timing_basis`` is then not effective. A saved document the Run would reject (either one) makes the
    source ``UNAVAILABLE``. Nothing is recomputed, defaulted or written here.
    """
    from app.workbook.financial_core_config import SNAPSHOT_KEY as FIN_KEY, parse_config as parse_policy

    policy_basis: str | None = None
    policy_invalid = False
    raw_policy = str(effective.get(FIN_KEY) or "").strip()
    if raw_policy:
        # The same strict parser the Run applies: a policy the Run would reject sets no basis here either.
        try:
            parsed_policy = parse_policy(raw_policy)
        except (ValueError, TypeError, KeyError):
            parsed_policy, policy_invalid = None, True
        candidate = parsed_policy[0].get("shl_timing_basis") if parsed_policy else None
        policy_basis = candidate if candidate in _SHL_TIMING_BASES else None
    shl = (config_doc or {}).get("shl") if isinstance(config_doc, dict) else None
    if policy_invalid or (raw_cfg and parse_error):
        source, effective_basis = "UNAVAILABLE", None
    elif raw_cfg and shl is not None:
        source, effective_basis = "EQUITY_SHL_TERMS", shl.get("timing_basis")
    elif raw_cfg:
        source, effective_basis = "NO_SHL", None
    elif policy_basis is not None:
        source, effective_basis = "VALUATION_POLICY", policy_basis
    else:
        source, effective_basis = "MODEL_DEFAULT", (shl or {}).get("timing_basis")
    return {
        "source": source,
        "effective_basis": effective_basis if effective_basis in _SHL_TIMING_BASES else None,
        "valuation_policy_basis": policy_basis,
        "valuation_policy_basis_used": source == "VALUATION_POLICY",
    }


def non_admitted_shl_timing_authority(ws: Any, record: Any, owner: str) -> dict[str, Any]:
    """F-17 (read-only): SHL timing authority for a project type without editable Equity & SHL terms (e.g. Storage).

    Such a project cannot save Equity & SHL terms (every writer refuses ``EQUITY_SHL_UNSUPPORTED_VERTICAL``). The source is
    ``NO_SHL_FOR_PROJECT_TYPE`` only when the Run's own adapter, on the scenario-resolved snapshot, yields no shareholder loan at
    all (EQUITY_ONLY sponsor funding, no clean SHL principal and no legacy SHL amount): the valuation policy's
    ``shl_timing_basis`` then has no effect. Any other outcome (a funding mode that derives an SHL, an SHL amount, a document
    the Run would reject, an adapter error) is ``UNAVAILABLE`` - not determined here, never guessed.
    Nothing is recomputed, defaulted or written here.
    """
    from app.persistence.scenarios_repository import get_scenario, resolve_scenario_snapshot
    from app.workbook.input_set import ProjectInputSet

    effective = dict(getattr(ws, "draft_snapshot", None) or {})
    active_scenario_id = getattr(ws, "active_scenario_id", None)
    scenario = get_scenario(active_scenario_id, owner) if active_scenario_id else None
    if (scenario is not None and scenario.project_id == record.project_id and not scenario.archived
            and not scenario.is_base_case and scenario.overrides):
        effective = resolve_scenario_snapshot(effective, dict(scenario.overrides))
    authority = shl_timing_authority(effective, "", "", {"shl": None})
    unavailable = {"source": "UNAVAILABLE", "effective_basis": None, "valuation_policy_basis": None,
                   "valuation_policy_basis_used": False}
    if authority["source"] == "UNAVAILABLE":
        return unavailable
    try:
        financing = ProjectInputSet.from_snapshot(effective).to_projectinputs().financing
    except Exception:  # noqa: BLE001 - a read never fails on an input the Run would reject; it reports UNAVAILABLE
        return unavailable
    # The engine derives an SHL from the funding residual under SHARE_CAPITAL_THEN_SHL whatever the clean/legacy amounts say
    # (financial_engine.financing), so "no SHL" requires the EQUITY_ONLY structure AND no clean or legacy SHL amount.
    from finco_core.inputs._models import SponsorFundingMode

    clean = getattr(financing, "clean_shl_principal_keur", None)
    legacy = getattr(financing, "shl_amount_keur", None)
    try:
        no_shl = (getattr(financing, "sponsor_funding_mode", None) is SponsorFundingMode.EQUITY_ONLY
                  and float(clean or 0.0) == 0.0 and float(legacy or 0.0) == 0.0)
    except (TypeError, ValueError):
        no_shl = False
    if not no_shl:
        return unavailable
    return {"source": "NO_SHL_FOR_PROJECT_TYPE", "effective_basis": None,
            "valuation_policy_basis": authority["valuation_policy_basis"], "valuation_policy_basis_used": False}


def build_equity_shl_projection(pis: Any, ws: Any, record: Any, owner: str) -> dict[str, Any]:
    """Build complete server-authoritative GET projection for Equity & SHL terms."""
    from app.persistence.scenarios_repository import get_scenario, resolve_scenario_snapshot
    from app.ui.protected_reference_service import is_protected_reference
    from app.workbook import no_senior
    from app.workbook.input_set import ProjectInputSet
    from app.workbook.registry import WORKBOOK
    from app.workbook.runtime_authority import resolve_runtime_freshness
    from app.workbook.workbook_identity import assemble_for_workspace

    project_type = str(getattr(record, "project_type", "") or "").strip().lower()
    if project_type not in ADMITTED_TECHNOLOGIES:
        return {
            "applicable": False,
            "reason": "Editable Equity & SHL terms apply to Solar and Wind projects only.",
            "project_type": project_type,
            "shl_timing_authority": non_admitted_shl_timing_authority(ws, record, owner),
        }

    draft = dict(getattr(ws, "draft_snapshot", None) or {})
    active_scenario_id = getattr(ws, "active_scenario_id", None)
    scenario = get_scenario(active_scenario_id, owner) if active_scenario_id else None
    is_base_case = True
    scenario_name = "Project inputs / Base"
    scenario_overrides: dict[str, Any] = {}
    if scenario is not None and scenario.project_id == record.project_id and not scenario.archived:
        scenario_name = scenario.scenario_name
        is_base_case = bool(scenario.is_base_case)
        if not is_base_case:
            scenario_overrides = dict(scenario.overrides or {})

    effective = dict(draft)
    if not is_base_case and scenario_overrides:
        effective = resolve_scenario_snapshot(effective, scenario_overrides)

    calendar = resolve_equity_shl_calendar(draft, scenario_overrides=scenario_overrides if not is_base_case else None)
    raw_cfg = str(effective.get(SNAPSHOT_KEY) or "").strip()
    parse_error = ""
    effective_pi = calendar["pi"]
    if raw_cfg:
        try:
            effective_pi = ProjectInputSet.from_snapshot(effective).to_projectinputs()
        except Exception as exc:  # noqa: BLE001 - expose validation issue cleanly without crashing read
            parse_error = str(exc)

    config_doc = _doc_from_project_inputs(effective_pi)
    if raw_cfg and not parse_error:
        stored = parse_config(raw_cfg) or {}
        config_doc.update({key: stored[key] for key in _OPTIONAL_KEYS if key in stored})
    has_base_cfg = bool(str(draft.get(SNAPSHOT_KEY) or "").strip())
    overridden_in_scenario = (not is_base_case) and (SNAPSHOT_KEY in scenario_overrides)
    if overridden_in_scenario:
        authority_state = "CONFIGURED_SCENARIO"
    elif has_base_cfg and not is_base_case:
        authority_state = "INHERITED_FROM_BASE"
    elif has_base_cfg:
        authority_state = "CONFIGURED_BASE"
    else:
        authority_state = "LEGACY_DEFAULT"

    identity = assemble_for_workspace(
        ws, user_id=owner, project_id=record.project_id, workbook_version=WORKBOOK.version
    )
    freshness = resolve_runtime_freshness(ws, current_composite_hash=identity.composite_hash)
    scope, scope_state = stored_equity_shl_scope_and_state(
        draft,
        scenario_overrides if not is_base_case else None,
        active_scenario_id,
        is_base_case,
    )
    base_token = equity_shl_document_token(project_id=record.project_id, scope=scope, state=scope_state)

    return {
        "applicable": True,
        "protected_reference": is_protected_reference(record),
        "project_type": project_type,
        "authority_state": authority_state,
        "raw_json": raw_cfg,
        "parse_error": parse_error,
        "config": config_doc,
        "calendar": {
            "cod_date": calendar["cod_date"],
            "financial_close": calendar["financial_close"],
            "construction_months": calendar["construction_months"],
            "horizon_years": calendar["horizon_years"],
            "senior_tenor_years": calendar["senior_tenor_years"],
            "construction_period_count": calendar["construction_period_count"],
            "senior_maturity_period_index": calendar["senior_maturity_period_index"],
            "default_cod_relative_start_index": calendar["default_cod_relative_start_index"],
            "default_cod_relative_maturity_index": calendar["default_cod_relative_maturity_index"],
            "operating_periods": calendar["operating_periods"],
        },
        "scope": {
            "label": scenario_name,
            "scenario_id": active_scenario_id,
            "is_base_case": is_base_case,
            "overridden_in_scenario": overridden_in_scenario,
            "has_base_configuration": has_base_cfg,
        },
        "freshness": {
            "state": freshness.state.value,
            "is_stale": freshness.is_stale,
        },
        "last_run": _last_run_equity_shl_summary(ws),
        "capabilities": {
            "construction_cash_pay_supported": False,
            "solar_wind_zero_senior_supported": no_senior.available(project_type),
            "solar_wind_zero_senior_note": "The owners can pay a solar or wind project alone, with capital or with capital and a shareholder loan." if no_senior.available(project_type) else "100% Pure Equity without SHL (zero SHL) is supported for Solar/Wind; removing Senior debt altogether remains closed to Storage candidate mode.",
        },
        "base_token": base_token,
        "shl_timing_authority": shl_timing_authority(effective, raw_cfg, parse_error, config_doc),
    }
