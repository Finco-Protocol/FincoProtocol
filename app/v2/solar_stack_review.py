"""Read-only Solar financing candidate service. Nothing here can Save or commit a Run."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
import json
from math import fsum, isfinite
from threading import BoundedSemaphore

from app.capex_profiles.config import SNAPSHOT_KEY as CAPEX_PROFILES
from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
from app.services.opex_sub_lines_integration import apply_user_sub_lines_to_opex
from app.workbook.financing_csrf import extract_bound_token, issue_token
from app.workbook.multisenior_config import SNAPSHOT_KEY as LIVE_STACK, activation_financing_params, parse_state
from finco_core.inputs.financing_instruments import (
    DrawdownEntry, FinancingCollection, FinancingError, FinancingInstrument, InstrumentType, InterestTerms,
    RateMode, RepaymentMode, RepaymentTerms,
)
from finco_core.inputs.junior_debt import JuniorDebtPolicy, activate_collection
from finco_core.inputs.senior_rate_schedule import SeniorDayCountConvention
from financial_engine.financing.solar_layered_preview import SolarSponsorBulletTerms, review_solar_layered_financing

_MAX_REQUEST_BYTES = 8192
_PURPOSE = "solar-senior-mezz-shl-preview-v1"
_RUNNING = BoundedSemaphore(1)  # one preview per worker; no queued model batch


def available(user, owner, context) -> bool:
    from app.ui.protected_reference_service import is_protected_reference
    record = context.project_record
    scenario = context.workspace.active_scenario_id
    is_base = not scenario or any(s.scenario_id == scenario and s.is_base_case for s in context.scenarios)
    return (not user.is_demo and user.user_id == owner and not record.archived and str(record.project_type or "").lower() == "solar"
            and not is_protected_reference(record) and bool(is_base))


def review_token(request, project):
    return issue_token(request, project, purpose=_PURPOSE)


def valid_token(request, project, token):
    from app.auth import validate_csrf_token
    return validate_csrf_token(extract_bound_token(request, project, token, purpose=_PURPOSE))


async def request_json(request):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise ValueError("JSON request required")
    # Bound even chunked requests. Don't accept a client-supplied snapshot or arbitrary runtime parameter.
    buf = bytearray()
    async for portion in request.stream():
        if len(buf) + len(portion) > _MAX_REQUEST_BYTES:
            raise ValueError("Review request too large")
        buf.extend(portion)
    parsed = json.loads(buf)
    if not isinstance(parsed, dict) or set(parsed) != {"project", "csrf_token", "content_hash", "workbook_version", "terms"}:
        raise ValueError("Unexpected review request fields")
    if (not all(isinstance(parsed[k], str) for k in ("project", "csrf_token", "content_hash", "workbook_version"))
            or not parsed["project"] or len(parsed["project"]) > 120 or len(parsed["content_hash"]) != 64):
        raise ValueError("Invalid review identity")
    return parsed


def _check_fields(value, expected):
    if not isinstance(value, dict) or set(value) != expected:
        raise FinancingError("SOLAR_REVIEW_INVALID_TERMS", "Enter all explicit facility and funding terms.")
    return value


def _number(value, lower, upper, *, zero_ok=False, integer=False):
    if (type(value) not in ((int,) if integer else (int, float))
            or not lower <= value <= upper or not isfinite(value) or (not zero_ok and value == 0)):
        raise FinancingError("SOLAR_REVIEW_INVALID_VALUE", "Enter valid amounts, rates and terms.")
    return value


def _date(value):
    try:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError()
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError()
        return day
    except ValueError as exc:
        raise FinancingError("SOLAR_REVIEW_DATE_REQUIRED", "Enter exact draw and maturity dates.") from exc


def _facility(value, junior):
    v = _check_fields(value, {"commitment_keur", "rate_pct", "draw_date", "maturity_date", "repayment"})
    amount = _number(v["commitment_keur"], 0, 1_000_000_000)
    if v["repayment"] not in ("LEVEL_PRINCIPAL", "BULLET"):
        raise FinancingError("SOLAR_REVIEW_AMORTIZATION_REQUIRED", "Choose Level principal or Bullet.")
    return FinancingInstrument(instrument_id="review-mezzanine" if junior else "review-senior",
        instrument_type=InstrumentType.JUNIOR_DEBT if junior else InstrumentType.SENIOR_TERM_LOAN,
        name="Mezzanine" if junior else "Senior", seniority_rank=2 if junior else 1, commitment_keur=amount,
        drawdowns=(DrawdownEntry(_date(v["draw_date"]), amount),),
        interest=InterestTerms(RateMode.FIXED, fixed_rate=_number(v["rate_pct"], 0, 100, zero_ok=True) / 100),
        repayment=RepaymentTerms(RepaymentMode(v["repayment"]), maturity_date=_date(v["maturity_date"])))


def _inputs(context, value):
    from app.opex_annual_exceptions import apply_annual_exceptions_to_opex, effective_raw
    from app.workbook.bankability_config import SNAPSHOT_KEY as BANKABILITY, parse_config
    v = _check_fields(value, {"senior", "mezzanine", "shl", "day_count", "junior_idc_book_life_years",
                              "max_lender_gearing_pct", "committed_additional_equity_keur", "ppa_haircut_pct"})
    if v["day_count"] not in ("act_360", "act_365"):
        raise FinancingError("SOLAR_REVIEW_DAY_COUNT_REQUIRED", "Choose lender ACT/360 or ACT/365.")
    draft = context.draft_inputs
    # This candidate deliberately replaces financing assumptions only in memory.
    # Refuse incompatible existing authorities; do not strip an active contract.
    snapshot = draft.snapshot_origin
    currency = str((draft.to_snapshot() or {}).get("currency") or "EUR").strip().upper()
    if currency and currency != "EUR":
        raise FinancingError("SOLAR_REVIEW_CURRENCY_UNSUPPORTED", "Only saved EUR models can be reviewed.")
    if snapshot.get(CAPEX_PROFILES):
        raise FinancingError("SOLAR_REVIEW_CAPEX_PROFILES_UNSUPPORTED",
                             "A custom CAPEX spending profile is outside this review.")
    if (parse_state(snapshot.get(LIVE_STACK))["scopes"].get("base", {}).get("activation") is not None
            or any(stored is not None for key, stored in parse_config(snapshot.get(BANKABILITY)).items() if key != "version")):
        raise FinancingError("SOLAR_REVIEW_CONFLICTING_FINANCING_AUTHORITY",
                             "Review needs a Base case without active structured lender or reserve terms.")
    pi = draft.to_projectinputs()
    if not 1 <= pi.info.horizon_years <= 35:
        raise FinancingError("SOLAR_REVIEW_HORIZON_UNSUPPORTED", "Model horizon must be at most 35 years in this review.")
    # Exactly the existing cost-layer folding functions. The caller rechecks
    # the full workbook snapshot token after this read-only calculation.
    capex = apply_user_sub_lines_replacing_base(pi.capex, project_id=context.project_id)
    opex = apply_user_sub_lines_to_opex(pi.opex, project_id=context.project_id)
    annual_opex = effective_raw(snapshot, None)
    if annual_opex:
        opex = apply_annual_exceptions_to_opex(opex, annual_opex, horizon_years=pi.info.horizon_years)
    fin = activation_financing_params(pi.financing)  # refuses non-neutral saved reserves
    fin = replace(fin, senior_debt_interest_config=replace(fin.senior_debt_interest_config,
                                                          day_count=SeniorDayCountConvention(v["day_count"])))
    senior = _facility(v["senior"], False)
    mezz = _facility(v["mezzanine"], True)
    policy = JuniorDebtPolicy(junior_instrument_id=mezz.instrument_id, day_count=v["day_count"],
        idc_book_life_years=_number(v["junior_idc_book_life_years"], 1, 100, integer=True),
        idc_tax_treatment="BOOK_BASED_POLICY" if pi.tax.tax_dep_basis_source_owned else "EXCLUDED_BY_EXISTING_POLICY",
        maximum_total_debt_gearing=_number(v["max_lender_gearing_pct"], 0, 100) / 100)
    proposed = activate_collection(replace(pi, capex=capex, opex=opex, financing=fin),
                                  FinancingCollection((senior, mezz)), policy)
    shl = _check_fields(v["shl"], {"commitment_keur", "rate_pct", "draw_date", "maturity_date"})
    amount = _number(shl["commitment_keur"], 0, 1_000_000_000)
    bullet = SolarSponsorBulletTerms(commitment_keur=amount, annual_fixed_coupon=_number(shl["rate_pct"], 0, 100) / 100,
        drawdowns=(DrawdownEntry(_date(shl["draw_date"]), amount),), maturity_date=_date(shl["maturity_date"]),
        committed_additional_equity_keur=_number(v["committed_additional_equity_keur"], 0, 1_000_000_000, zero_ok=True))
    haircut = v["ppa_haircut_pct"]
    return proposed, bullet, None if haircut is None else _number(haircut, 0, 99.99) / 100


def _numbered_evidence(r, name):
    g2c, fs = r.g2c_result, r.financial_statements_result
    fin = g2c.financing_result
    tax = fin.project_model_result.tax_and_cfads
    cfads = dict(zip(tax.period_indices, tax.cfads_keur))
    cash_tax = dict(zip(tax.period_indices, tax.corporate_tax_cash_keur))
    shl_tax_allowed = dict(zip(tax.period_indices, tax.shl_deductible_interest_audit_keur))
    rows, senior_ratios, lender_ratios = [], [], []
    for wp in g2c.waterfall_periods:
        if wp.is_construction:
            continue
        i = wp.period_index
        j = fin.junior_values(i)
        s_schedule = fin.senior_facility
        pos = s_schedule.period_indices.index(i) if i in s_schedule.period_indices else None
        senior_service = s_schedule.debt_service_keur[pos] if pos is not None else 0.
        senior_close = s_schedule.closing_keur[pos] if pos is not None else 0.
        lender_service = senior_service + j["junior_debt_service_keur"]
        if senior_service > 1e-6:
            senior_ratios.append(cfads[i] / senior_service)
        if lender_service > 1e-6:
            lender_ratios.append(cfads[i] / lender_service)
        rows.append(dict(date=wp.cashflow_date.isoformat(), cfads_keur=cfads[i],
            senior_service_keur=senior_service, mezzanine_service_keur=j["junior_debt_service_keur"],
            shl_service_keur=wp.shl_cash_interest_receipt_keur + wp.shl_principal_receipt_keur,
            senior_close_keur=senior_close, mezzanine_close_keur=j["junior_closing_keur"],
            shl_close_keur=wp.actual_shl_closing_balance_keur, cash_tax_keur=cash_tax[i],
            shl_gross_interest_keur=wp.shl_gross_interest_keur, shl_deductible_interest_keur=shl_tax_allowed.get(i),
            dividend_keur=wp.gross_dividend_paid_keur))
    funding = [dict(start=p.period_start.isoformat(), end=p.period_end.isoformat(), uses_keur=p.project_cash_uses_keur,
                    senior_draw_keur=p.senior_draw_keur, mezzanine_draw_keur=p.junior_or_other_main_funding_draw_keur,
                    shl_draw_keur=p.shl_cash_draw_keur, sponsor_equity_draw_keur=fsum((p.share_capital_draw_keur,
                        p.share_premium_draw_keur, p.other_committed_equity_draw_keur, p.additional_equity_draw_keur)),
                    sources_keur=p.total_sources_keur) for p in fin.construction_funding.periods]
    return {"case": name, "status": "RECONCILED", "summary": {
        "uses_keur": fin.project_uses.total_project_uses_keur, "senior_keur": fin.final_senior_commitment_keur,
        "mezzanine_keur": fin.junior_facility.commitment_keur, "shl_keur": fin.derived_shl_cash_principal_keur,
        "sponsor_equity_keur": g2c.total_legal_equity_contributed_keur,
        "min_senior_dscr": min(senior_ratios, default=None), "min_lender_coverage": min(lender_ratios, default=None),
        "max_bs_residual_keur": max(abs(row.balance_check_keur) for row in fs.balance_sheet_periods),
    }, "funding_periods": funding, "periods": rows}


def _case(pi, bullet, name, factor):
    try:
        result = review_solar_layered_financing(pi, bullet, project_technology="solar", ppa_price_factor=factor)
        return _numbered_evidence(result, name)
    except FinancingError as exc:
        response = {"case": name, "status": "REFUSED", "code": exc.code,
                    "message": "These proposed terms are outside the verified financing slice. No statements were posted."}
        if exc.code == "SOLAR_LAYERED_CONTRACTUAL_SERVICE_CASH_SHORTFALL":
            d = json.loads(str(exc).split(": ", 1)[1])
            response.update(message="Cash does not cover contractual service. No arrears or equity plug were assumed.",
                shortfall=dict(date=d["period_end"], cash_keur=d["base_cfads_keur"], senior_due_keur=d["senior_due_keur"],
                    mezzanine_due_keur=d["mezzanine_due_keur"], shl_due_keur=fsum((d["shl_cash_coupon_due_keur"], d["shl_bullet_due_keur"])),
                    unfunded_keur=d["unfunded_keur"]))
        elif exc.code == "SOLAR_LAYERED_DRAW_MUST_PRECEDE_COD":
            response["message"] = "All facility draws must be on or after Financial Close and strictly before COD."
        elif exc.code == "SOLAR_LAYERED_CONSTRUCTION_CALENDAR_MISMATCH":
            response["message"] = "The saved operating dates and the construction funding calendar do not align. No statement rows were inferred."
        elif exc.code == "SOLAR_LAYERED_SHL_COUPON_CALENDAR_MISMATCH":
            response["message"] = "The existing coupon calendar does not cover the entered SHL terms from COD. No statement rows were inferred."
        elif exc.code == "SOLAR_LAYERED_FINANCIAL_CLOSE_CASH_SHORTFALL":
            funding_shortfall = json.loads(str(exc).split(": ", 1)[1])
            response.update(message="Financial Close uses are due before the available funding. Later draws do not cover the gap.",
                            construction_shortfall=funding_shortfall)
        elif exc.code == "SOLAR_LAYERED_UNFUNDED_OR_OVERFUNDED_SOURCES":
            amount = json.loads(str(exc).split(": ", 1)[1])["signed_unfunded_keur"]
            response["message"] = f"Approved construction sources differ from uses by {amount:+.10g} kEUR (positive means unfunded)."
        return response
    except (ValueError, NotImplementedError):
        # Classified clean-kernel incompatibility; do not return potentially private equation details.
        return {"case": name, "status": "REFUSED", "code": "SOLAR_REVIEW_CANNOT_RECONCILE",
                "message": "The existing accounting or cash schedules could not reconcile. No statements were posted."}


def evaluate(context, terms):
    if not _RUNNING.acquire(blocking=False):
        raise FinancingError("SOLAR_REVIEW_BUSY", "A financing review is already running. Try again shortly.")
    try:
        pi, bullet, haircut = _inputs(context, terms)
        output = [_case(pi, bullet, "BASE", 1.0)]
        if haircut is not None:
            output.append(_case(pi, bullet, "FIXED_PPA_DOWNSIDE", 1.0 - haircut))
        return {"ok": True, "committed_run": False, "cases": output}
    finally:
        _RUNNING.release()
