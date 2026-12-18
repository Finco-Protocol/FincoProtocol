"""Read-only Solar financing candidate service. Nothing here can Save or commit a Run."""
from __future__ import annotations

from dataclasses import replace
import json
from math import fsum
from threading import BoundedSemaphore

from app.capex_profiles.runtime import refuse_unbound_surface
from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
from app.services.opex_sub_lines_integration import apply_user_sub_lines_to_opex
from app.workbook.financing_csrf import extract_bound_token, issue_token
from app.workbook.multisenior_config import SNAPSHOT_KEY as LIVE_STACK, activation_financing_params, parse_state
from finco_core.inputs.solar_layered_preview import SolarReviewError, SolarReviewTerms, solar_review_refusals
from financial_engine.financing.solar_layered_preview import review_solar_layered_financing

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


@solar_review_refusals
def _inputs(context, value):
    from app.input_adapter import SnapshotInputError
    from app.opex_annual_exceptions import apply_annual_exceptions_to_opex, effective_raw
    from app.workbook.bankability_config import SNAPSHOT_KEY as BANKABILITY, parse_config
    draft = context.draft_inputs
    # This candidate deliberately replaces financing assumptions only in memory.
    # Refuse incompatible existing authorities; do not strip an active contract.
    snapshot = draft.snapshot_origin
    currency = str((draft.to_snapshot() or {}).get("currency") or "EUR").strip().upper()
    if currency and currency != "EUR":
        raise SolarReviewError("SOLAR_REVIEW_CURRENCY_UNSUPPORTED", "Only saved EUR models can be reviewed.")
    try:
        refuse_unbound_surface(snapshot, "the fixed Solar financing review")
    except SnapshotInputError as exc:
        raise SolarReviewError("SOLAR_REVIEW_CAPEX_PROFILES_UNSUPPORTED",
                               "A custom CAPEX spending profile is outside this review.") from exc
    if (parse_state(snapshot.get(LIVE_STACK))["scopes"].get("base", {}).get("activation") is not None
            or any(stored is not None for key, stored in parse_config(snapshot.get(BANKABILITY)).items() if key != "version")):
        raise SolarReviewError("SOLAR_REVIEW_CONFLICTING_FINANCING_AUTHORITY",
                             "Review needs a Base case without active structured lender or reserve terms.")
    pi = draft.to_projectinputs()
    if not 1 <= pi.info.horizon_years <= 35:
        raise SolarReviewError("SOLAR_REVIEW_HORIZON_UNSUPPORTED", "Model horizon must be at most 35 years in this review.")
    # Exactly the existing cost-layer folding functions. The caller rechecks
    # the full workbook snapshot token after this read-only calculation.
    capex = apply_user_sub_lines_replacing_base(pi.capex, project_id=context.project_id)
    opex = apply_user_sub_lines_to_opex(pi.opex, project_id=context.project_id)
    annual_opex = effective_raw(snapshot, None)
    if annual_opex:
        opex = apply_annual_exceptions_to_opex(opex, annual_opex, horizon_years=pi.info.horizon_years)
    fin = activation_financing_params(pi.financing)  # refuses non-neutral saved reserves
    terms = SolarReviewTerms.from_request(value)
    proposed = terms.bind_lenders(replace(pi, capex=capex, opex=opex, financing=fin))
    return proposed, terms.sponsor_bullet, terms.haircut


def _numbered_evidence(r, name):
    cash_review, fs = r.cash_review, r.financial_statements_result
    fin = cash_review.financing_result
    tax = fin.project_model_result.tax_and_cfads
    cfads = dict(zip(tax.period_indices, tax.cfads_keur))
    cash_tax = dict(zip(tax.period_indices, tax.corporate_tax_cash_keur))
    shl_tax_allowed = dict(zip(tax.period_indices, tax.shl_deductible_interest_audit_keur))
    rows, senior_ratios, lender_ratios = [], [], []
    for wp in cash_review.waterfall_periods:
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
            shl_service_keur=wp.shl_cash_interest_receipt_keur + wp.actual_shl_principal_paid_keur,
            senior_close_keur=senior_close, mezzanine_close_keur=j["junior_closing_keur"],
            shl_close_keur=wp.actual_shl_closing_balance_keur, cash_tax_keur=cash_tax[i],
            shl_gross_interest_keur=wp.shl_gross_interest_keur, shl_deductible_interest_keur=shl_tax_allowed.get(i),
            residual_cash_after_service_keur=fsum((wp.signed_post_junior_keur,
                                                  -wp.shl_cash_interest_receipt_keur,
                                                  -wp.actual_shl_principal_paid_keur))))
    funding = [dict(start=p.period_start.isoformat(), end=p.period_end.isoformat(), uses_keur=p.project_cash_uses_keur,
                    senior_draw_keur=p.senior_draw_keur, mezzanine_draw_keur=p.junior_or_other_main_funding_draw_keur,
                    shl_draw_keur=p.shl_cash_draw_keur, sponsor_equity_draw_keur=fsum((p.share_capital_draw_keur,
                        p.share_premium_draw_keur, p.other_committed_equity_draw_keur, p.additional_equity_draw_keur)),
                    sources_keur=p.total_sources_keur) for p in fin.construction_funding.periods]
    return {"case": name, "status": "RECONCILED", "summary": {
        "uses_keur": fin.project_uses.total_project_uses_keur, "senior_keur": fin.final_senior_commitment_keur,
        "mezzanine_keur": fin.junior_facility.commitment_keur, "shl_keur": fin.derived_shl_cash_principal_keur,
        "sponsor_equity_keur": cash_review.total_legal_equity_contributed_keur,
        "min_senior_dscr": min(senior_ratios, default=None), "min_lender_coverage": min(lender_ratios, default=None),
        "max_bs_residual_keur": max(abs(row.balance_check_keur) for row in fs.balance_sheet_periods),
    }, "funding_periods": funding, "periods": rows}


def _case(pi, bullet, name, factor):
    try:
        result = review_solar_layered_financing(pi, bullet, project_technology="solar", ppa_price_factor=factor)
        return _numbered_evidence(result, name)
    except SolarReviewError as exc:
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
        elif exc.code == "SOLAR_LAYERED_SENIOR_LOCKUP_NOT_IN_REVIEW":
            response["message"] = "The Senior distribution lock-up binds in this case. This preview does not model its cash retention."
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
        raise SolarReviewError("SOLAR_REVIEW_BUSY", "A financing review is already running. Try again shortly.")
    try:
        pi, bullet, haircut = _inputs(context, terms)
        output = [_case(pi, bullet, "BASE", 1.0)]
        if haircut is not None:
            output.append(_case(pi, bullet, "FIXED_PPA_DOWNSIDE", 1.0 - haircut))
        return {"ok": True, "committed_run": False, "cases": output}
    finally:
        _RUNNING.release()
