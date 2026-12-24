"""Agreed-loan analysis of one saved Run: the loan stays as signed, price or operating cost changes.

This module finds the Run and its inputs, proves that they still give that Run, and passes them to
``financial_engine.agreed_loan``. It stores nothing and never changes a Run, a scenario or the saved project.

Run History keeps the results of a Run, not its inputs. The inputs come from the workspace (last Run) or the saved scenario, and are
accepted only when a new calculation gives every stored figure of the chosen Run. Otherwise the analysis is refused with the reason.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

MAX_CASES = 5
MAX_CHANGE_PCT = 90.0
REPRODUCTION_TOLERANCE = 1e-6
DRIVERS: dict[str, dict[str, Any]] = {
    "price": {"label": "Power prices (contract and market)", "levels": (0.0, -10.0, -20.0, -30.0)},
    "contract_price": {"label": "Contract price", "levels": (0.0, -10.0, -20.0, -30.0)},
    "market_price": {"label": "Market price", "levels": (0.0, -10.0, -20.0, -30.0)},
    "opex": {"label": "Operating cost", "levels": (0.0, 10.0, 20.0, 30.0)},
}
SCHEMA = "FINCO_AGREED_LOAN_V1"


class AgreedLoanRefusal(ValueError):
    """A refusal the user can read: ``code`` is stable, ``message`` is a sentence."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


_SENTENCES = {
    "AGREED_LOAN_STORAGE_NOT_SUPPORTED": "This analysis covers Solar and Wind only.",
    "AGREED_LOAN_CALENDAR_NOT_SUPPORTED": "This analysis covers projects with half-year periods only.",
    "AGREED_LOAN_DIVIDEND_LIMIT_NOT_SUPPORTED": "This Run limits dividends by accounting profit. The analysis does not cover that yet.",
    "AGREED_LOAN_CASH_INTEREST_NOT_SUPPORTED": "This Run earns interest on cash. The analysis does not cover that yet.",
    "AGREED_LOAN_PAYMENT_DAYS_NOT_SUPPORTED": "This Run collects revenue and pays cost some days later. The analysis does not cover that yet.",
    "AGREED_LOAN_TAX_RULES_NOT_SUPPORTED": "This Run follows tax rules by year. The analysis does not cover that yet.",
    "AGREED_LOAN_KEPT_CASH_NOT_SUPPORTED": "This Run keeps cash for coming payments. The analysis does not cover that yet.",
    "AGREED_LOAN_JUNIOR_NOT_SUPPORTED": "This Run has a junior loan. The analysis does not cover that yet.",
    "AGREED_LOAN_RESERVE_FACILITY_NOT_SUPPORTED": "This Run uses a reserve facility instead of a cash reserve. The analysis does not cover that yet.",
    "AGREED_LOAN_SCHEDULE_INCOMPLETE": "This Run does not contain a complete repayment plan, so its loan cannot be used.",
    "AGREED_LOAN_OWNER_LOAN_SHORT_IN_RUN": "In this Run the shareholder loan is not repaid by its date. Correct that and run the project again.",
    "AGREED_LOAN_NOT_SETTLED": "Tax and the shareholder loan did not settle in this case.",
}


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse_levels(raw: str, driver: str) -> tuple[float, ...]:
    if driver not in DRIVERS:
        raise AgreedLoanRefusal("AGREED_LOAN_DRIVER_UNKNOWN", "Choose a price or operating cost.")
    if not raw.strip():
        return DRIVERS[driver]["levels"]
    try:
        levels = tuple(float(part) for part in raw.split(","))
    except ValueError:
        raise AgreedLoanRefusal("AGREED_LOAN_LEVELS_INVALID", "Changes must be numbers in percent, separated by commas.") from None
    if not levels or len(levels) > MAX_CASES or len(set(levels)) != len(levels):
        raise AgreedLoanRefusal("AGREED_LOAN_LEVELS_INVALID", f"Enter one to {MAX_CASES} different changes.")
    if any(not _finite(v) or abs(v) > MAX_CHANGE_PCT for v in levels):
        raise AgreedLoanRefusal("AGREED_LOAN_LEVELS_INVALID", f"A change can be at most {MAX_CHANGE_PCT:g} % up or down.")
    return levels


def changed_contracts(raw: str, driver: str, factor: float) -> str:
    """The same sales contracts with other prices: dates, shares, quantities, indexation and rounding stay as signed.

    The price of a contract for difference is a contract price; what the market pays for the same power is the price of its market stream.
    """
    book = json.loads(raw)
    if book.get("version") == 3:
        raise AgreedLoanRefusal("AGREED_LOAN_CONTRACT_PRODUCTS_NOT_SUPPORTED",
                                "This project also sells products other than power. A change of prices is not available for it yet.")
    kinds = {"price": ("ppa", "cfd", "merchant"), "contract_price": ("ppa", "cfd"), "market_price": ("merchant",)}[driver]
    changed = [row for row in book["streams"] if row["type"] in kinds]
    if not changed:
        raise AgreedLoanRefusal("AGREED_LOAN_NO_EFFECT", "This project does not use what you changed, so nothing is different.")
    for row in changed:
        for priced in (row, *row.get("price_curve", ())):
            priced["price_eur_mwh"] *= factor
    from app.workbook.revenue_multistream import canonical_json
    return canonical_json(json.dumps(book, sort_keys=True, separators=(",", ":"), allow_nan=False))


def loan_life_cover(clean_run: Any, cfads_by_period: Mapping[int, float] | None = None) -> tuple[float | None, str | None]:
    """(LLCR, why there is none) from the start of the first period in which the loan is owed until its last payment is due.

    The method, discount rate and dates are those of the Run (``calculate_loan_life_coverage``); only the cash of the periods is another.
    At that first date nothing can be late yet, so the balance is the agreed loan in every case.
    """
    from financial_engine.valuation.loan_life import LoanLifeStatus, calculate_loan_life_coverage
    from app.run_integrity.senior_debt_evidence import build_from_clean_run
    from finco_core.inputs.valuation import CoverageCfadsCase

    run = clean_run.g2c_result
    model, coverage = run.financing_result.project_model_result, clean_run.project_inputs.valuation.coverage
    if coverage is not None and coverage.cfads_case is not None and coverage.cfads_case is not CoverageCfadsCase.BASE:
        return None, "LLCR of this Run uses the cash of the bank's case, which this analysis does not change."
    if len(facilities := getattr(run.financing_result, "facility_schedules", None) or ()) > 1:
        return None, f"LLCR is not defined for {len(facilities)} loans together."
    if cfads_by_period is not None and model.tax_and_cfads is not None:
        old = model.tax_and_cfads
        model = replace(model, tax_and_cfads=replace(old, cfads_keur=tuple(
            cfads_by_period.get(i, v) for i, v in zip(old.period_indices, old.cfads_keur))))
    found = calculate_loan_life_coverage(model, coverage, build_from_clean_run(clean_run),
                                         run.return_summary.terminal.senior)
    if found.status is LoanLifeStatus.OK:
        return found.actual_repayment.ratio, None
    return None, {LoanLifeStatus.NOT_CONFIGURED: "No discount rate for LLCR is set in this Run.",
                  LoanLifeStatus.NOT_APPLICABLE_NO_SENIOR: "There is no loan."}.get(found.status, "LLCR is not available for this Run.")


def changed_inputs(inputs: Any, driver: str, level: float) -> Any:
    """The Run's inputs with one change, in every form in which a project can hold a price or a cost.

    Fixed deductions per MWh (such as balancing in Wind) and CO2 income keep their own amounts.
    """
    if level == 0.0:
        return inputs
    factor = 1.0 + level / 100.0
    if driver == "opex":
        return replace(inputs, opex=tuple(
            replace(o, y1_amount_keur=o.y1_amount_keur * factor,
                    step_changes=tuple((y, a * factor) for y, a in o.step_changes),
                    annual_overrides=tuple((y, a * factor) for y, a in o.annual_overrides)) for o in inputs.opex))
    revenue = inputs.revenue
    if getattr(revenue, "multistream_config_json", ""):
        return replace(inputs, revenue=replace(revenue, multistream_config_json=changed_contracts(revenue.multistream_config_json, driver, factor)))
    scaled = lambda values: tuple(v * factor for v in values)                                         # noqa: E731
    changes: dict[str, Any] = {}
    if driver in ("price", "contract_price"):
        changes.update(ppa_base_tariff=revenue.ppa_base_tariff * factor, ppa_tariff_by_operating_period=scaled(revenue.ppa_tariff_by_operating_period))
    if driver in ("price", "market_price"):
        changes.update(market_prices_curve=scaled(revenue.market_prices_curve),
                       market_prices_by_calendar_year_eur_mwh=scaled(revenue.market_prices_by_calendar_year_eur_mwh))
    return replace(inputs, revenue=replace(revenue, **changes))


def _first_difference(stored: Any, now: Any, path: str = "") -> str | None:
    if isinstance(stored, Mapping) and isinstance(now, Mapping):
        if set(stored) != set(now):
            return path or "record"
        return next((d for k in sorted(stored) if (d := _first_difference(stored[k], now[k], f"{path}.{k}" if path else k))), None)
    if isinstance(stored, list) and isinstance(now, (list, tuple)):
        if len(stored) != len(now):
            return path
        return next((d for n, (a, b) in enumerate(zip(stored, now)) if (d := _first_difference(a, b, f"{path}[{n}]"))), None)
    if _finite(stored) and _finite(now):
        return None if abs(stored - now) <= REPRODUCTION_TOLERANCE else path
    return None if stored == now else path


def require_same_run(stored_evidence: Mapping[str, Any], stored_facilities: Any, clean_run: Any) -> None:
    """Every figure stored with the Run must come out of the inputs again."""
    from app.run_integrity import build_run_integrity_evidence
    from app.run_integrity.evidence import canonical_json

    now = json.loads(canonical_json(build_run_integrity_evidence(clean_run)))
    kept = {k: v for k, v in stored_evidence.items() if k != "digest"}
    where = _first_difference(kept, {k: v for k, v in now.items() if k != "digest"})
    facilities = getattr(clean_run.g2c_result.financing_result, "facility_schedules", None)
    if where is None and facilities is not None:
        from dataclasses import asdict
        where = _first_difference(stored_facilities, json.loads(json.dumps([asdict(f) for f in facilities], default=str)), "facility_schedules")
    if where is not None:
        raise AgreedLoanRefusal("AGREED_LOAN_RUN_NOT_REPRODUCED",
                                "The saved inputs no longer give the figures of this Run, so its loan cannot be tested. "
                                f"Run the project again and choose the new Run. First difference: {where}.")


# ── Worker ────────────────────────────────────────────────────────────────────

def _case_json(case: Any, driver: str, level: float, llcr: float | None = None) -> dict[str, Any]:
    day = lambda d: None if d is None else d.isoformat()                                             # noqa: E731
    owners = {o.period_index: o for o in case.owners if not o.is_construction}
    operating = {row[0]: row for row in case.operating}
    return {
        "status": "OK", "driver": driver, "level": level, "outcome": case.outcome.value, "complete": case.is_complete,
        "problems": list(case.problems),
        "summary": {
            "min_dscr": case.min_dscr, "min_dscr_date": day(case.min_dscr_date), "average_dscr": case.average_dscr, "llcr": llcr,
            "first_unpaid_date": day(case.first_unpaid_date), "highest_overdue_keur": case.highest_overdue_keur,
            "overdue_at_last_due_date_keur": case.overdue_at_last_due_date_keur, "overdue_at_end_keur": case.overdue_at_end_keur,
            "reserve_used_keur": case.reserve_used_keur, "operating_shortfall_at_end_keur": case.operating_shortfall_at_end_keur,
            "tax_after_last_period_keur": case.tax_after_last_period_keur, "owner_loan_late_keur": case.owner_loan_late_keur,
            "owner_loan_unpaid_at_end_keur": case.owner_loan_unpaid_at_end_keur,
            "settled_date": day(case.settled_date), "project_irr": case.project_irr, "equity_irr": case.equity_irr,
            "sponsor_irr": case.sponsor_irr,
        },
        "periods": [{
            "period": r.period_index, "date": day(r.period_end), "revenue_keur": operating[r.period_index][2],
            "operating_cost_keur": operating[r.period_index][3], "tax_keur": operating[r.period_index][4], "cfads_keur": r.cfads_keur,
            "due_keur": r.due_keur, "paid_keur": r.paid_current_keur, "unpaid_keur": r.unpaid_this_period_keur,
            "late_paid_keur": r.paid_late_keur, "overdue_keur": r.overdue_closing_keur, "dscr": r.dscr,
            "reserve_opening_keur": r.reserve_opening_keur, "reserve_used_keur": r.reserve_used_for_loan_keur,
            "reserve_filled_keur": r.reserve_top_up_keur, "reserve_released_keur": r.reserve_released_keur,
            "reserve_closing_keur": r.reserve_closing_keur, "reserve_target_keur": r.reserve_target_keur,
            "operating_shortfall_keur": r.operating_shortfall_closing_keur,
            "operating_shortfall_paid_keur": r.operating_shortfall_paid_keur, "held_opening_keur": r.held_opening_keur,
            "held_keur": r.held_closing_keur, "blocked_by": list(r.payout_block_reasons),
            "owner_loan_interest_keur": owners[r.period_index].loan_interest_received_keur,
            "owner_loan_principal_keur": owners[r.period_index].loan_principal_received_keur,
            "owner_loan_closing_keur": owners[r.period_index].loan_closing_keur,
            "distribution_keur": owners[r.period_index].distribution_keur,
            "facilities": [{
                "id": f.facility_id, "interest_due_keur": f.interest_due_keur, "principal_due_keur": f.principal_due_keur,
                "interest_paid_keur": f.interest_paid_keur, "principal_paid_keur": f.principal_paid_keur,
                "late_interest_paid_keur": f.late_interest_paid_keur, "late_principal_paid_keur": f.late_principal_paid_keur,
                "overdue_interest_keur": f.overdue_interest_keur, "overdue_principal_keur": f.overdue_principal_keur,
                "not_yet_due_keur": f.not_yet_due_principal_keur} for f in r.facilities],
        } for r in case.rows],
    }


def _sentence(exc: Exception) -> tuple[str, str]:
    code = getattr(exc, "code", "")
    if isinstance(exc, AgreedLoanRefusal):
        return exc.code, exc.message
    if code in _SENTENCES:
        return code, _SENTENCES[code]
    return code or "AGREED_LOAN_CASE_FAILED", "This case could not be calculated."


def run_agreed_loan_cases(project_type: str, inputs: Any, stored_evidence: Mapping[str, Any], stored_facilities: Any,
                          driver: str, levels: Sequence[float]) -> dict[str, Any]:
    """Worker (module level, so it can run in the model process): the Run once, then each case on its loan."""
    from app.services.production_financial_authority import run_clean_production
    from financial_engine.agreed_loan import AgreedLoanError, facilities_of_run, require_run_reproduced, run_agreed_loan_case
    from financial_engine.run_scope import engine_run_scope

    try:
        clean = run_clean_production(inputs, project_type=project_type)
        require_same_run(stored_evidence, stored_facilities, clean)
        run, own = clean.g2c_result, clean.project_inputs
        with engine_run_scope():
            zero = run_agreed_loan_case(run, own)
            proof = require_run_reproduced(zero, run)
            facilities = facilities_of_run(run)
            no_llcr = loan_life_cover(clean)[1]
            cases = []
            for level in levels:
                try:
                    case = zero if level == 0.0 else run_agreed_loan_case(run, own, changed_inputs=changed_inputs(own, driver, level))
                    if level != 0.0 and [r[:4] for r in case.operating] == [r[:4] for r in zero.operating]:
                        raise AgreedLoanRefusal("AGREED_LOAN_NO_EFFECT", "This project does not use what you changed, so nothing is different.")
                    cover = None if no_llcr else loan_life_cover(clean, {r.period_index: r.cfads_keur for r in case.rows})[0]
                    cases.append(_case_json(case, driver, level, cover))
                except Exception as exc:  # noqa: BLE001 - one case that cannot be calculated does not remove the others
                    code, message = _sentence(exc)
                    cases.append({"status": "FAILED", "driver": driver, "level": level, "code": code, "message": message})
    except (AgreedLoanError, AgreedLoanRefusal) as exc:
        code, message = _sentence(exc)
        return {"refused": {"code": code, "message": message}}
    except Exception:  # noqa: BLE001 - the Run itself does not complete any more
        return {"refused": {"code": "AGREED_LOAN_RUN_NOT_REPRODUCED",
                            "message": "The saved inputs of this Run could not be calculated again, so its loan cannot be tested."}}
    ends = {p.period_index: p.period_end.isoformat() for p in run.financing_result.project_model_result.periods}
    return {
        "loan": {
            "amount_keur": sum(f.commitment_keur for f in facilities),
            "last_due_date": None if zero.last_contracted_due_date is None else zero.last_contracted_due_date.isoformat(),
            "facilities": [{"id": f.facility_id, "amount_keur": f.commitment_keur, "schedule": [
                {"period": i, "date": ends[i], "interest_keur": a, "principal_keur": b}
                for i, a, b in zip(f.period_indices, f.interest_due_keur, f.principal_due_keur)]} for f in facilities],
        },
        "no_llcr": no_llcr, "payout_limit_dscr": zero.payout_limit_dscr, "default_interest_rate": zero.default_interest_rate, "method": zero.method_id,
        "largest_difference_from_run": max(proof.values()), "cases": cases,
    }


# ── The chosen Run and its inputs ─────────────────────────────────────────────

@dataclass(frozen=True)
class SavedRun:
    history_id: str
    snapshot_id: str
    ran_at: str
    scenario: str
    composite_hash: str | None
    engine_version: str | None
    evidence_digest: str
    evidence: dict[str, Any]
    facilities: Any
    inputs: Any


NOT_KEPT = "The inputs of this Run are not kept, only its results. Choose the last Run, or run the project again."


def _as_run(ws: Any, entry: Any) -> Any:
    """The workspace as it was for that Run: the kept input snapshot with the Run's scenario."""
    return replace(ws, draft_snapshot=ws.last_runtime_snapshot, active_scenario_id=entry.last_runtime_scenario_id,
                   active_scenario_name=entry.active_scenario_name)


def inputs_are_kept(ws: Any, owner: str, entry: Any) -> bool:
    """True when the kept snapshot, today's cost lines and today's scenario still have the identity stored with the Run.

    A Run whose scenario was put away or cannot be read is not usable; the other Runs of the project stay so.
    """
    from app.persistence.scenarios_repository import get_scenario
    from app.workbook.workbook_identity import WorkbookIdentityError, assemble_for_workspace

    if not ws.last_runtime_snapshot or not entry.composite_hash:
        return False
    try:
        if entry.last_runtime_scenario_id:
            scenario = get_scenario(scenario_id=entry.last_runtime_scenario_id, user_id=owner)
            if scenario is None or scenario.archived or scenario.project_id != ws.project_id:
                return False
        identity = assemble_for_workspace(_as_run(ws, entry), user_id=owner, project_id=ws.project_id, workbook_version="")
    except (WorkbookIdentityError, ValueError):
        return False
    return identity.composite_hash == entry.composite_hash


def has_loan_record(entry: Any) -> bool:
    evidence = entry.integrity_evidence or {}
    return bool((evidence.get("senior_debt") or {}).get("periods") and evidence.get("digest"))


def inputs_as_a_run(record: Any, owner: str, pis: Any, scenario_id: str | None, scenario_name: str | None, run_key: str | None = None) -> Any:
    """The engine inputs that a Run would build from these saved values, in the same order (``app/v2/router.py``, steps 7 to 10)."""
    from app.opex_annual_exceptions import apply_annual_exceptions_to_opex, effective_raw
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.persistence.scenarios_repository import get_scenario
    from app.services import on08_shl_index_authority as on08
    from app.services import sensitivity_matrix as svc
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.services.opex_sub_lines_integration import apply_user_sub_lines_to_opex
    from app.services.reference_seed_service import get_reference_inputs
    from app.v2.sensitivity_matrix_projection import vertical_key
    from app.workbook.developer_economics_config import SNAPSHOT_KEY as DEVELOPER_KEY, apply_config as apply_developer
    from app.workbook.scenario_override_authority import resolve_effective_scenario_inputs
    from app.workbook.service import WorkbookService

    pi = WorkbookService.to_projectinputs(pis)
    scenario = None
    if scenario_id:
        scenario = get_scenario(scenario_id=scenario_id, user_id=owner)
        if scenario is None or scenario.archived or scenario.project_id != record.project_id:
            raise AgreedLoanRefusal("AGREED_LOAN_INPUTS_NOT_KEPT", "The scenario of this Run is not available any more.")
        pi, _binding = resolve_effective_scenario_inputs(pis, pi, project_id=record.project_id, sc_rec=scenario)
    own = None if scenario is None or scenario.is_base_case else scenario
    overrides = None if own is None else own.overrides
    pi = replace(pi, capex=apply_user_sub_lines_replacing_base(pi.capex, project_id=record.project_id, scenario_overrides=overrides),
                 opex=apply_user_sub_lines_to_opex(pi.opex, project_id=record.project_id, scenario_overrides=overrides))
    yearly = effective_raw(pis.snapshot_origin, scenario)
    if yearly:
        pi = replace(pi, opex=apply_annual_exceptions_to_opex(pi.opex, yearly, horizon_years=pi.info.horizon_years))
    if own is not None and (own.overrides or {}).get(DEVELOPER_KEY):
        pi = apply_developer(pi, own.overrides[DEVELOPER_KEY])
    basis = svc.Basis(pis, record.project_id, overrides, "base" if own is None else own.scenario_id, scenario_name or "Base Case",
                      scenario_id)
    pi = svc.materialise_financing(basis, pi, pis)
    generic = record.template_source in ("generic_solar_reference", "generic_wind_reference")
    reference = get_reference_by_template_source(record.template_source) if generic else None
    pi, _outcome = on08.apply_generic_shl_index_authority(
        pi, project_record=record, actor_user_id=owner, owner_user_id=owner,
        runtime_project_key=run_key or svc.RUNTIME_KEYS[vertical_key(record.project_type)], canonical_reference=reference,
        factory_reference_inputs=get_reference_inputs(record.template_source) if reference is not None else None,
        grid_last_provider=on08.effective_grid_last_index)
    return pi


def _inputs_of_run(record: Any, owner: str, ws: Any, entry: Any) -> Any:
    from app.workbook.service import WorkbookService

    if not inputs_are_kept(ws, owner, entry):
        raise AgreedLoanRefusal("AGREED_LOAN_INPUTS_NOT_KEPT", NOT_KEPT)
    pi = inputs_as_a_run(record, owner, WorkbookService.build_draft_input_set_from_workspace(_as_run(ws, entry)),
                         entry.last_runtime_scenario_id, entry.active_scenario_name)
    if not inputs_are_kept(ws, owner, entry):              # a cost line or the scenario was changed while the inputs were read
        raise AgreedLoanRefusal("AGREED_LOAN_INPUTS_NOT_KEPT", NOT_KEPT)
    return pi


def load_saved_run(*, record: Any, owner: str, ws: Any, history_id: str) -> SavedRun:
    """The chosen Run with its stored figures and inputs. Reads only."""
    from app.persistence.run_history_repository import RunHistoryError, get_run_history_entry
    from app.run_integrity.evidence import evidence_digest

    try:
        entry = get_run_history_entry(owner, record.project_id, history_id) if history_id else None
    except RunHistoryError:
        raise AgreedLoanRefusal("AGREED_LOAN_RUN_DAMAGED", "The stored record of this Run cannot be read.") from None
    if entry is None:
        raise AgreedLoanRefusal("AGREED_LOAN_RUN_NOT_FOUND", "Choose a saved Run of this project.")
    evidence = dict(entry.integrity_evidence or {})
    if not has_loan_record(entry):
        raise AgreedLoanRefusal("AGREED_LOAN_SCHEDULE_INCOMPLETE", _SENTENCES["AGREED_LOAN_SCHEDULE_INCOMPLETE"])
    if evidence_digest(evidence) != evidence["digest"]:
        raise AgreedLoanRefusal("AGREED_LOAN_RUN_DAMAGED", "The stored record of this Run does not match its own checksum.")
    try:
        inputs = _inputs_of_run(record, owner, ws, entry)
    except AgreedLoanRefusal:
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise AgreedLoanRefusal("AGREED_LOAN_RUN_NOT_REPRODUCED", "The saved inputs of this Run cannot be read any more.") from exc
    return SavedRun(
        entry.history_id, entry.runtime_snapshot_id, entry.ran_at, entry.active_scenario_name or "Base Case", entry.composite_hash,
        entry.engine_version, evidence["digest"], evidence, (entry.runtime_summary.get("financing_evidence") or {}).get("facility_schedules"),
        inputs)


def result_digest(payload: Mapping[str, Any]) -> str:
    """Same Run, same change, same method: same digest on screen and in the file."""
    from app.run_integrity.evidence import canonical_json

    return hashlib.sha256(canonical_json({k: payload[k] for k in ("schema", "run", "driver", "levels", "result")}).encode("utf-8")).hexdigest()


def build_payload(run: SavedRun, driver: str, levels: Sequence[float], result: Mapping[str, Any]) -> dict[str, Any]:
    payload = {
        "schema": SCHEMA,
        "run": {"history_id": run.history_id, "snapshot_id": run.snapshot_id, "ran_at": run.ran_at, "scenario": run.scenario,
                "composite_hash": run.composite_hash, "engine_version": run.engine_version, "evidence_digest": run.evidence_digest},
        "driver": {"key": driver, "label": DRIVERS[driver]["label"]}, "levels": list(levels), "result": dict(result),
    }
    payload["result_digest"] = result_digest(payload)
    return payload


__all__ = ["AgreedLoanRefusal", "DRIVERS", "MAX_CASES", "SCHEMA", "SavedRun", "build_payload", "changed_contracts", "changed_inputs",
           "load_saved_run", "loan_life_cover", "parse_levels", "require_same_run", "result_digest", "run_agreed_loan_cases"]
