"""M7 native serialized contract and capability admission; no finance calculator."""
from dataclasses import fields, replace
from datetime import date
import json

from finco_core.inputs.bess_calendar import parse_native_contract
from finco_core.inputs.bess_native import NativeBessTechnicalParams
from finco_core.inputs._models import TechnicalParams

FIELD_ID = "project_setup.bess.configuration"
SNAPSHOT_KEY = "bess_native_config_json"
ACTIVATION_ENABLED = True
CONTRACT_SAVE_CSRF_PURPOSE = "bess-contract-save-v1"
RELEASE_CLOSED = "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED"
RELEASE_CLOSED_MESSAGE = "Storage V1 is closed. This project is available to read and cannot be edited."


def storage_v1_edits_closed(project_record) -> bool:
    """Keep projects created by the Storage wizard read-only during rollback."""
    if ACTIVATION_ENABLED or str(getattr(project_record, "project_type", "") or "").strip().lower() != "storage":
        return False
    from app.persistence.projects_repository import CREATE_COMPLETE, CREATE_REQUEST_KEY

    creation = (getattr(project_record, "replay_metadata", None) or {}).get(CREATE_REQUEST_KEY)
    return isinstance(creation, dict) and creation.get("state") == CREATE_COMPLETE


def storage_runtime_closed(project_record) -> bool:
    """FINCO53G: the Storage release is closed (rollback) and this is a Storage project (wizard-created OR the protected
    reference). Draft input assembly then refuses (``BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED``): callers return a typed
    refusal instead of letting it surface as an unhandled 500."""
    return not ACTIVATION_ENABLED and str(getattr(project_record, "project_type", "") or "").strip().lower() == "storage"


CREATOR_REQUIRED = "BESS_STORAGE_CREATOR_REQUIRED"
CREATOR_REQUIRED_MESSAGE = ("This Storage project was not created with New project, so it cannot be edited or run in the limited Storage "
                            "release. Create a Storage project with New project. Nothing was changed.")
CONTRACT_REQUIRED = "BESS_STORAGE_CONTRACT_REQUIRED"
CONTRACT_REQUIRED_MESSAGE = ("Save the Storage battery and dispatch inputs (Inputs > Technical, Storage panel) before Run. "
                             "Only the supported standalone merchant setup can run. Nothing was run or saved.")


def storage_creator_provenance(project_record) -> bool:
    """FINCO53G D6 "dedicated Create only": a user Storage project is editable/runnable only when the canonical New project
    creator made it (template ``generic_storage_reference`` and an explicitly COMPLETE request-keyed create). Rows written by
    any other path (legacy forms, historical copies) stay inert: readable, never edited or run."""
    if str(getattr(project_record, "project_type", "") or "").strip().lower() != "storage":
        return False
    if (getattr(project_record, "template_source", None) or "") != "generic_storage_reference":
        return False
    from app.persistence.projects_repository import CREATE_COMPLETE, CREATE_REQUEST_KEY
    creation = (getattr(project_record, "replay_metadata", None) or {}).get(CREATE_REQUEST_KEY)
    return isinstance(creation, dict) and creation.get("state") == CREATE_COMPLETE


def require_storage_creator_provenance(project_record) -> None:
    if not storage_creator_provenance(project_record):
        raise ValueError(CREATOR_REQUIRED)


def legacy_form_refusal(snapshot) -> str | None:
    """FINCO53G: a legacy form that names Storage is refused BEFORE the legacy helpers resolve (and would write) a project."""
    if str((snapshot or {}).get("project_type", "") or "").strip().lower() not in ("storage", "bess"):
        return None
    if not ACTIVATION_ENABLED:
        return f"{RELEASE_CLOSED}: {RELEASE_CLOSED_MESSAGE} Nothing was run or saved."
    return legacy_run_refusal(type("_Form", (), {"project_type": "Storage"})())


LEGACY_RUN_UNSUPPORTED = "LEGACY_RUN_STORAGE_UNSUPPORTED"


def legacy_run_refusal(project_record) -> str | None:
    """FINCO53G: the legacy ``/run`` and ``/save-run`` paths never compute a Storage project (they bypass the native contract,
    the entered-CIT and cost/tax confirmation gates and the operating envelope). Typed message, or ``None`` for other types."""
    if str(getattr(project_record, "project_type", "") or "").strip().lower() != "storage":
        return None
    if storage_v1_edits_closed(project_record):
        return f"{RELEASE_CLOSED}: {RELEASE_CLOSED_MESSAGE} Nothing was run or saved."
    return (f"{LEGACY_RUN_UNSUPPORTED}: Storage projects are Run from the workbook (Run model), which checks the battery contract, "
            "the entered tax rate, the confirmed costs and tax and the Storage operating envelope. Nothing was run or saved.")


class StorageV1ClosedError(PermissionError):
    """A write reached a Storage project without edit authority."""

    code = RELEASE_CLOSED

    def __init__(self, code: str = RELEASE_CLOSED, message: str = RELEASE_CLOSED_MESSAGE) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def storage_edit_refusal(project_record) -> StorageV1ClosedError | None:
    """Apply the Storage creator rule and rollback guard to generic workbook writes."""
    if str(getattr(project_record, "project_type", "") or "").strip().lower() != "storage":
        return None
    if storage_v1_edits_closed(project_record):
        return StorageV1ClosedError()
    from app.ui.protected_reference_service import is_protected_reference

    if not is_protected_reference(project_record) and not storage_creator_provenance(project_record):
        return StorageV1ClosedError(CREATOR_REQUIRED, CREATOR_REQUIRED_MESSAGE)
    return None


def legacy_storage_edit_refusal(user_id: str, snapshot: dict) -> StorageV1ClosedError | None:
    """Check a legacy form before its resolver can initialize a project or workspace."""
    from app.persistence.projects_repository import get_project_by_code

    project_code = str(snapshot.get("active_project") or "").strip().lower()
    record = get_project_by_code(user_id, project_code) if project_code else None
    if record is not None:
        return storage_edit_refusal(record)
    if project_code in ("generic_storage", "generic_storage_reference") or (
        str(snapshot.get("project_type") or "").strip().lower() in ("storage", "bess")
    ):
        return StorageV1ClosedError(CREATOR_REQUIRED, CREATOR_REQUIRED_MESSAGE)
    return None


LEGACY_FORM_UNSUPPORTED = "LEGACY_FORM_SAVE_STORAGE_UNSUPPORTED"


def legacy_form_write_refusal(project_record) -> StorageV1ClosedError | None:
    """The legacy form Save and draft autosave replace the whole snapshot with the form's fields, which do not carry the battery
    contract or the run confirmation: always refused for Storage, released or not."""
    if str(getattr(project_record, "project_type", "") or "").strip().lower() != "storage":
        return None
    return storage_edit_refusal(project_record) or StorageV1ClosedError(LEGACY_FORM_UNSUPPORTED, (
        "Storage projects are edited and saved in the workbook, which keeps the battery contract and the confirmed costs and tax. "
        "Nothing was saved."))


def legacy_storage_form_write_refusal(user_id: str, snapshot: dict) -> StorageV1ClosedError | None:
    """``legacy_form_write_refusal`` before the form's resolver can initialize a project or workspace."""
    from app.persistence.projects_repository import get_project_by_code

    if refusal := legacy_storage_edit_refusal(user_id, snapshot):
        return refusal
    project_code = str(snapshot.get("active_project") or "").strip().lower()
    return legacy_form_write_refusal(get_project_by_code(user_id, project_code) if project_code else None)


LEGACY_LOAD_UNSUPPORTED = "LEGACY_SCENARIO_LOAD_STORAGE_UNSUPPORTED"


def legacy_scenario_load_refusal(project_record) -> StorageV1ClosedError | None:
    """The legacy ``/scenarios/{id}/load`` replaces draft and saved inputs with the scenario's stored form snapshot, which does
    not carry the battery contract or the run confirmation: always refused for Storage, released or not."""
    if str(getattr(project_record, "project_type", "") or "").strip().lower() != "storage":
        return None
    if storage_v1_edits_closed(project_record):
        return StorageV1ClosedError()
    return StorageV1ClosedError(LEGACY_LOAD_UNSUPPORTED, (
        "Storage scenarios are opened from the workbook scenario selector, which keeps the battery contract and the confirmed "
        "costs and tax. Nothing was changed."))


def assert_storage_v1_open_in_tx(cursor, project_id) -> None:
    """Check Storage edit authority before a transactional scenario write."""
    if not project_id:
        return
    from app.persistence.records import ProjectRecord

    cursor.execute("SELECT * FROM projects WHERE project_id=?", (project_id,))
    row = cursor.fetchone()
    if row is not None and (refusal := storage_edit_refusal(ProjectRecord.from_row(row))):
        raise refusal

# FINCO53G D7 — Storage-only operating envelope (owner-approved selection rule 2026-12-05; see docs/bess53 decision packet §11).
# Until sanitized production host evidence supports a larger approved row, the release uses the SMALLEST approved row:
# horizon <= 25 years and at most ONE Storage Run per web worker process (required free headroom 0.5 GB per web worker
# process in addition to baseline web, OS and other services; aggregate = web worker processes x 0.5 GB; owner decision
# 2026-12-20, decision packet §12, re-measured after the bounded-memory settlement). The cap is
# PROCESS-LOCAL like the shared admission gate (app/runtime/model_execution.py); it does not change the global
# concurrency, execution mode, timeout or any other vertical. The 300,000-hour native contract ceiling is unchanged.
STORAGE_ENVELOPE_ID = "D7_25Y_1_PER_PROCESS"
STORAGE_MAX_HORIZON_YEARS = 25
STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS = 1
STORAGE_REQUIRED_HEADROOM_GB_PER_PROCESS = 0.5
HORIZON_ENVELOPE_EXCEEDED = "BESS_STORAGE_HORIZON_ENVELOPE_EXCEEDED"
ENVELOPE_DISCLOSURE = (f"Storage operating envelope {STORAGE_ENVELOPE_ID}: project horizon up to {STORAGE_MAX_HORIZON_YEARS} years and "
                       f"{STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS} Storage Run at a time per server process; a further Storage Run "
                       "is refused as busy and can be retried. Reason: memory capacity safety for the limited release.")
_STORAGE_LANE = None


def storage_run_lane():
    """The process-local Storage admission lane (created once per process; limit is the literal constant above)."""
    global _STORAGE_LANE
    if _STORAGE_LANE is None:
        from app.runtime.model_execution import AdmissionLane
        _STORAGE_LANE = AdmissionLane("storage", STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS)
    return _STORAGE_LANE


def require_storage_envelope(project_inputs) -> None:
    """Run gate: the effective project horizon (base case or scenario, the SAME inputs the engine gets) fits the envelope."""
    horizon = getattr(getattr(project_inputs, "info", None), "horizon_years", None)
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon > STORAGE_MAX_HORIZON_YEARS:
        raise ValueError(f"{HORIZON_ENVELOPE_EXCEEDED}: the Storage project horizon ({horizon} years) exceeds the released "
                         f"Storage operating envelope of {STORAGE_MAX_HORIZON_YEARS} years. Shorten the horizon in Project & "
                         "Timeline and save it. The previous Last Run is unchanged.")


# FINCO53C candidate: explicit Storage financing structure (closed with the switch above).
FINANCING_MODE_FIELD_ID = "project_setup.bess.financing_mode"
FINANCING_MODE_KEY = "bess_financing_mode"
SENIOR_DEBT = "SENIOR_DEBT"
ALL_EQUITY = "ALL_EQUITY"
NO_SENIOR_DEBT_STATUS = "NOT_APPLICABLE_NO_SENIOR_DEBT"
RUN_CONFIRMATION_FIELD_ID = "project_setup.bess.run_confirmation"
RUN_CONFIRMATION_KEY = "bess_run_confirmation"
TAX_TEMPLATE_DISCLOSURE = ("Generic tax template (GENERIC_MVP_POLICY): the corporate income tax rate is the explicit project input; "
                           "tax losses carry forward up to the template limit and cap. Not a statutory country tax regime.")


def _text(value) -> str:
    """Snapshot value as text without discarding a numeric 0 (``str(value or "")`` would turn 0 into "")."""
    return "" if value is None else str(value).strip()


def financing_mode(snapshot) -> str:
    """The explicit Storage financing structure. Empty means the existing Senior + equity structure; anything else is refused."""
    raw = _text((snapshot or {}).get(FINANCING_MODE_KEY))
    if raw in ("", SENIOR_DEBT):
        return SENIOR_DEBT
    if raw != ALL_EQUITY:
        raise ValueError("BESS_FINANCING_MODE_INVALID")
    return ALL_EQUITY


def validate_proposed_storage_financing(snapshot) -> None:
    """Save All path: an ALL_EQUITY selection must carry an explicit 0 % gearing (other gearing rules are unchanged here)."""
    from app.workbook.update_service import FieldValidationError, FieldErrorClass
    if not validate_proposed_financing_mode(snapshot):
        # FINCO53C-A: a Storage project under the Senior structure never accepts a 0 % gearing on Save All either (it is
        # not read as all equity; the single-field/batch Saves already refuse it). Other verticals are unchanged here.
        if ACTIVATION_ENABLED and str((snapshot or {}).get("project_type") or "").strip().lower() == "storage":
            raw_gear = _text((snapshot or {}).get("gearing_pct"))
            try:
                zero = raw_gear != "" and float(raw_gear) <= 0.0
            except ValueError:
                zero = False
            if zero:
                raise FieldValidationError(
                    "ZERO_SENIOR_GEARING_NOT_SUPPORTED: a 0% gearing under the Senior debt structure is refused; choose the "
                    "all-equity structure explicitly to model a Storage project without Senior debt.", FieldErrorClass.INVALID)
            # FINCO53E: the Senior facility must mature strictly inside the project horizon on Save All as well (the
            # single-field and batch Saves already run this check; Run refused it before). Storage only; all equity has
            # no Senior tenor constraint (returned above). Other verticals keep their existing Save All contract.
            raw_h, raw_t = _text((snapshot or {}).get("horizon_years")), _text((snapshot or {}).get("tenor_years"))
            try:
                horizon_f, tenor_f = (float(raw_h), float(raw_t)) if raw_h and raw_t else (None, None)
            except ValueError:
                horizon_f = tenor_f = None
            if horizon_f is not None and horizon_f <= tenor_f:
                raise FieldValidationError(
                    f"DEBT_TENOR_EXCEEDS_HORIZON: project horizon ({int(horizon_f)} years) must be strictly longer than "
                    f"senior debt tenor ({int(tenor_f)} years).", FieldErrorClass.INVALID)
        return
    raw = _text((snapshot or {}).get("gearing_pct"))
    try:
        explicit_zero = raw != "" and float(raw) == 0.0
    except ValueError:
        explicit_zero = False
    if not explicit_zero:
        raise FieldValidationError("BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING: an all-equity Storage structure needs an explicit 0% gearing.",
                                   FieldErrorClass.INVALID)


def validate_proposed_financing_mode(snapshot) -> bool:
    """Save-time gate. True only for an explicit ALL_EQUITY selection on a Storage project while the release switch is open."""
    from app.workbook.update_service import FieldValidationError, FieldErrorClass
    try:
        mode = financing_mode(snapshot)
    except ValueError as exc:
        raise FieldValidationError(str(exc), FieldErrorClass.INVALID) from exc
    if mode != ALL_EQUITY:
        return False
    if str((snapshot or {}).get("project_type") or "").strip().lower() != "storage":
        raise FieldValidationError("BESS_FINANCING_MODE_STORAGE_ONLY: the all-equity structure exists only for standalone Storage.",
                                   FieldErrorClass.INVALID)
    if not ACTIVATION_ENABLED:
        raise FieldValidationError("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED", FieldErrorClass.INVALID)
    return True


def canonical_json(raw):
    return parse_native_contract(raw).canonical_json


HOURS_METHOD_CLOSED = "BESS_CALENDAR_V2_RELEASE_CLOSED"
HOURLY_PLAN_CLOSED = "BESS_HOURLY_PLAN_RELEASE_CLOSED"


def require_released_hours(configuration) -> None:
    """A plan that includes the last day of operation is refused while that method is not released. Saved plans stay readable."""
    from app.workbook import calculation_methods
    from domain.bess.calendar_v2 import last_day_included
    if last_day_included(configuration) and not calculation_methods.BESS_CALENDAR_V2_ACTIVATION_ENABLED:
        raise ValueError(f"{HOURS_METHOD_CLOSED}: battery hours up to the last day are not available yet.")
    from domain.bess.hourly_columns import HourlyPoints
    if isinstance(configuration.points, HourlyPoints) and not calculation_methods.BESS_HOURLY_PLAN_ACTIVATION_ENABLED:
        raise ValueError(f"{HOURLY_PLAN_CLOSED}: a battery plan with its own values for every hour is not available yet.")


def writable_json(raw):
    """The canonical text of a plan that may be saved."""
    contract = parse_native_contract(raw)
    require_released_hours(contract.configuration)
    return contract.canonical_json


def with_last_day(raw) -> str:
    """The same plan with the last day of operation included. A 24-hour plan repeats; an hourly plan needs its own prices."""
    from datetime import timedelta
    from domain.bess.calendar_v2 import LAST_DAY_PRICES_MISSING, SETTLE_THROUGH_PERIOD_END_DAY, last_day_included
    from domain.bess.contracts import DispatchMode
    contract = parse_native_contract(raw)
    config = contract.configuration
    if last_day_included(config):
        return contract.canonical_json
    if config.mode is DispatchMode.EXPLICIT_HOURLY:
        raise ValueError(f"BESS_LAST_DAY_PRICES_MISSING: {LAST_DAY_PRICES_MISSING}")
    document = json.loads(contract.canonical_json)
    document["configuration"]["settlement_policy"] = SETTLE_THROUGH_PERIOD_END_DAY
    document["configuration"]["end"] = (config.end + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return writable_json(json.dumps(document, allow_nan=False))


def require_complete_hours(configuration, first_day, last_day) -> None:
    """The plan covers the hours from the first to the last financial period, by its own method."""
    from domain.bess.calendar_v2 import LAST_DAY_PRICES_MISSING, last_day_included, operating_end, policy_of
    from domain.bess.contracts import DispatchMode
    end = operating_end(last_day, policy_of(configuration))
    if configuration.start.date() == first_day and configuration.end == end:
        return
    if (last_day_included(configuration) and configuration.mode is DispatchMode.EXPLICIT_HOURLY
            and configuration.start.date() == first_day and configuration.end.date() == last_day):
        raise ValueError(f"BESS_LAST_DAY_PRICES_MISSING: {LAST_DAY_PRICES_MISSING}")
    raise ValueError("BESS_FINANCE_AXIS: configuration must cover complete canonical horizon")


def admitted(snapshot):
    if not ACTIVATION_ENABLED or not (snapshot or {}).get(SNAPSHOT_KEY):
        return False
    try:
        contract = parse_native_contract(snapshot[SNAPSHOT_KEY])
        return not contract.configuration.events and not contract.configuration.battery.initial_energy_mwh and not contract.configuration.battery.terminal_energy_mwh
    except ValueError:
        return False


def native_base_inputs():
    """Original synthetic baseline; existing accounting/financing policy, explicit defaults."""
    from app.project_factories import create_default_bess_project, _GENERIC_CLEAN_ACCOUNTING_POLICY, _generic_clean_senior_interest_config
    from finco_core.inputs._models import SponsorFundingMode, GearingBasisMode, DebtSizingMode, DebtSizingCaseConfig, YieldScenario, DebtServiceReserveSupportMode, SHLRepaymentMethod
    project = create_default_bess_project()
    return replace(project, accounting_policy_config=_GENERIC_CLEAN_ACCOUNTING_POLICY,
        financing=replace(project.financing, sponsor_funding_mode=SponsorFundingMode.EQUITY_ONLY,
            gearing_basis_mode=GearingBasisMode.TOTAL_PROJECT_USES, debt_sizing_mode=DebtSizingMode.FLAT_DSCR_SCULPTED,
            debt_sizing_case=DebtSizingCaseConfig(production_yield_scenario=YieldScenario.P50),
            clean_shl_principal_keur=0.0, shl_amount_keur=0.0, dsra_months=0,
            clean_shl_repayment_method=SHLRepaymentMethod.CASH_SWEEP, shl_day_count_convention="PERIOD_AXIS_ACTUAL_YEAR",
            shl_principal_eligibility_start_period=2, shl_maturity_period_index=51,
            dsra_support_mode=DebtServiceReserveSupportMode.NONE,
            senior_debt_interest_config=_generic_clean_senior_interest_config(annual_all_in_rate=.055, tenor_years=15)),
        tax=replace(project.tax, clean_cash_tax_timing_enabled=True))


def apply_config(project, raw, mode=SENIOR_DEBT):
    if not ACTIVATION_ENABLED:
        raise ValueError("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED")
    if mode not in (SENIOR_DEBT, ALL_EQUITY):
        raise ValueError("BESS_FINANCING_MODE_INVALID")
    contract = parse_native_contract(raw)
    config = contract.configuration
    require_released_hours(config)
    if not project.technical.bess_enabled or project.technical.operating_hours_p50 or project.technical.operating_hours_p90_10y:
        raise ValueError("BESS_STANDALONE_SCOPE_REQUIRED")
    if config.events:
        raise ValueError("BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED")
    if config.battery.initial_energy_mwh or config.battery.terminal_energy_mwh:
        raise ValueError("BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED")
    tech = NativeBessTechnicalParams(**{f.name: getattr(project.technical, f.name) for f in fields(TechnicalParams)},
                                    bess_native_config_json=contract.canonical_json)
    tech = replace(tech, capacity_mw=float(config.battery.discharge_power_mw), bess=None)
    # No legacy annual spread/ancillary/certificate authority may coexist.
    if getattr(project.revenue, "multistream_config_json", "") or project.revenue.co2_enabled:
        raise ValueError("BESS_DUPLICATE_REVENUE_AUTHORITY")
    project = replace(project, technical=tech,
        revenue=replace(project.revenue, ppa_base_tariff=0, ppa_term_years=0, ppa_production_share=0))
    if mode == ALL_EQUITY:
        # Explicit all-equity structure: exactly zero gearing and no fixed debt, never a reinterpretation of either.
        from finco_core.inputs._models import DebtSizingMode
        if project.financing.gearing_ratio != 0.0 or (project.financing.fixed_debt_keur or 0.0) != 0.0:
            raise ValueError("BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING")
        if project.financing.shl_amount_keur or project.financing.clean_shl_principal_keur or project.financing.dsra_months:
            raise ValueError("BESS_ALL_EQUITY_SHL_OR_DSRA_NOT_SUPPORTED")
        # FINCO53C-C (review hardening): no lender costs or other debt-like funding may ride along silently. These are 0 /
        # unset in the generic Storage project today; any non-zero value is refused, never dropped or reinterpreted.
        from finco_core.inputs._models import SponsorFundingMode
        if project.financing.sponsor_funding_mode == SponsorFundingMode.SHARE_CAPITAL_THEN_SHL:
            raise ValueError("BESS_ALL_EQUITY_SHL_OR_DSRA_NOT_SUPPORTED")
        if float(getattr(project.financing, "junior_or_other_project_funding_keur", 0.0) or 0.0) != 0.0:
            raise ValueError("BESS_ALL_EQUITY_OTHER_DEBT_FUNDING_NOT_SUPPORTED")
        lender_costs = [name for name in ("idc_keur", "commitment_fees_keur", "bank_fees_keur", "vat_costs_keur",
                                          "vat_facility_idc_keur", "vat_facility_commitment_fee_keur")
                        if float(getattr(project.capex, name, 0.0) or 0.0) != 0.0]
        if lender_costs:
            raise ValueError("BESS_ALL_EQUITY_LENDER_COSTS_NOT_SUPPORTED:" + ",".join(lender_costs))
        project = replace(project, financing=replace(project.financing, debt_sizing_mode=DebtSizingMode.NO_SENIOR_FACILITY))
    if project.financing.senior_debt_interest_config is None:
        from app.project_factories import _generic_clean_senior_interest_config
        project = replace(project, financing=replace(project.financing,
            senior_debt_interest_config=_generic_clean_senior_interest_config(
                annual_all_in_rate=project.financing.base_rate + project.financing.margin_bps / 10000,
                tenor_years=project.financing.senior_tenor_years)))
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import _build_period_engine
    periods = tuple(p for p in _build_period_engine(from_project_inputs(project)).periods() if p.is_operation)
    from app.workbook.exact_dates import EXACT_DATES_VERSION, HOURS_REQUIRED
    from domain.bess.calendar_v2 import last_day_included
    if project.info.date_authority_version == EXACT_DATES_VERSION and not last_day_included(config):
        raise ValueError(f"{HOURS_REQUIRED}: with exact dates the battery plan includes its last day of operation.")
    require_complete_hours(config, periods[0].start_date, periods[-1].end_date)
    return project


_SENIOR_METRICS = ("min_dscr", "avg_dscr", "min_llcr", "llcr_contractual_maturity", "llcr_actual_repayment",
                   "llcr_at_first_senior_opening", "min_rolling_llcr", "plcr", "target_dscr", "periods_in_lockup")


def run_financing_structure(project_inputs, kpis) -> dict:
    """Run-bound record of the Storage financing structure (read from the SAME inputs the Run used; no calculation).

    For ALL_EQUITY every Senior coverage metric is NOT_APPLICABLE_NO_SENIOR_DEBT with a null value: never zero,
    infinity or "compliant". The committed Senior result must be exactly zero, otherwise the Run is refused.
    """
    from finco_core.inputs._models import DebtSizingMode
    all_equity = project_inputs.financing.debt_sizing_mode == DebtSizingMode.NO_SENIOR_FACILITY
    if not all_equity:
        return {"bess_financing_structure": {"mode": SENIOR_DEBT}}
    import math
    for key in ("senior_debt_keur", "total_senior_ds_keur"):
        value = kpis.get(key)                    # missing != zero: the committed result must state an exact 0
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value != 0.0:
            raise ValueError(f"NO_SENIOR_FACILITY_SENIOR_RESULT_NOT_ZERO:{key}")
    statuses = {key: NO_SENIOR_DEBT_STATUS for key in _SENIOR_METRICS}
    return {**{key: None for key in _SENIOR_METRICS},
            "bess_financing_structure": {
                "mode": ALL_EQUITY, "senior_facility": "NONE", "metric_status": statuses,
                "sources": "100% ordinary equity (share capital + additional equity); no shareholder loan, no DSRA, no lender fees",
                "project_irr_basis": "unlevered dated project cash flows",
                "equity_irr_basis": "dated equity injections and distributions"}}


CIT_SOURCE_ENTERED = "ENTERED_BY_USER"
CIT_SOURCE_TEMPLATE = "TEMPLATE_DEFAULT_NOT_ENTERED"
CIT_NOT_ENTERED = "BESS_RUN_CIT_RATE_NOT_ENTERED"
CIT_NOT_ENTERED_MESSAGE = ("Enter the corporate income tax rate for this project in Inputs > Tax and save it (0 % is valid). "
                           "Storage does not Run on the template default rate. Then confirm the Storage costs and tax and Run.")
_CIT_KEY = "tax_corporate_rate_pct"


def cit_rate_source(draft_snapshot, scenario_overrides=None) -> str:
    """Whether the effective CIT rate was typed by the user (Working Copy or the active scenario) or is the template default.

    A numeric 0 is an entered value; only an absent / blank value is the template default (never ``value or ""``)."""
    for source in (scenario_overrides or {}, draft_snapshot or {}):
        if _CIT_KEY in source and _text(source.get(_CIT_KEY)):
            return CIT_SOURCE_ENTERED
    return CIT_SOURCE_TEMPLATE


def run_confirmation_values(project_inputs, cit_source: str = CIT_SOURCE_TEMPLATE, cost_mode: str | None = None) -> dict:
    """The exact effective cost and tax inputs a Storage Run will use (read only; the SAME object handed to the engine).

    ``cit_source`` says whether the effective CIT rate was entered or is the template default; it is part of the digest, so
    a confirmation of a template default never carries over to the same number typed later (or vice versa)."""
    import dataclasses
    tax = project_inputs.tax
    capex = [{"name": i.name, "amount_keur": i.amount_keur, "asset_class": getattr(i.asset_class, "value", str(i.asset_class)),
              "useful_life_override": i.useful_life_override, "is_depreciable": i.is_depreciable,
              "y0_share": i.y0_share, "spending_profile": list(i.spending_profile)}
             for i in project_inputs.capex.capex_items()]
    opex = [dataclasses.asdict(i) for i in (project_inputs.opex or ())]
    try:
        contract = json.loads(getattr(project_inputs.technical, "bess_native_config_json", "") or "{}")
    except ValueError:
        contract = {}
    variable_om = contract.get("variable_om_eur_per_dc_mwh") if isinstance(contract, dict) else None
    override_rate = getattr(tax, "corporate_rate_override", None)
    effective_rate = float(tax.corporate_rate if override_rate is None else override_rate)
    return {
        "cit_rate_pct": round(float(tax.corporate_rate) * 100.0, 12),
        "effective_cit_rate_pct": round(effective_rate * 100.0, 12),
        "cit_rate_source": cit_source,
        "variable_om_eur_per_dc_mwh": float(variable_om) if variable_om is not None else 0.0,
        "cit_rate_override_pct": (None if getattr(tax, "corporate_rate_override", None) is None
                                  else round(float(tax.corporate_rate_override) * 100.0, 12)),
        "country_tax_policy_id": getattr(tax, "country_tax_policy_id", None),
        "loss_carryforward_years": tax.loss_carryforward_years,
        "loss_carryforward_cap": tax.loss_carryforward_cap,
        "hard_capex_total_keur": round(sum(i["amount_keur"] for i in capex), 9),
        "fixed_opex_y1_total_keur": round(sum(float(i.get("y1_amount_keur") or 0.0) for i in opex), 9),
        "capex_items": capex,
        "fixed_opex_items": opex,
        "tax_params": {f.name: getattr(tax, f.name) for f in dataclasses.fields(tax)
                       if isinstance(getattr(tax, f.name), (bool, int, float, str, type(None)))},
        "tax_template": TAX_TEMPLATE_DISCLOSURE,
    } | _hours_method_values(contract) | _cost_authority_values(cost_mode)


def _hours_method_values(contract) -> dict:
    """The method that includes the last day is part of what the user confirms; the earlier method adds nothing."""
    from domain.bess.calendar_v2 import BESS_CALENDAR_V2, SETTLE_THROUGH_PERIOD_END_DAY
    configuration = contract.get("configuration") if isinstance(contract, dict) else None
    policy = configuration.get("settlement_policy") if isinstance(configuration, dict) else None
    return {"battery_hours_method": BESS_CALENDAR_V2} if policy == SETTLE_THROUGH_PERIOD_END_DAY else {}


def _cost_authority_values(cost_mode: str | None) -> dict:
    """FINCO53D: ITEMIZED Storage costs add their authority and tax-life basis to the digest. Total-only (absent / TOTAL_ONLY)
    adds nothing, so an existing total-only confirmation stays valid exactly as before."""
    if cost_mode != "ITEMIZED":
        return {}
    from app.workbook.bess_costs import COST_AUTHORITY_ITEMIZED, TAX_LIFE_DISCLOSURE, TIMING_DISCLOSURE
    return {"cost_authority": COST_AUTHORITY_ITEMIZED, "tax_depreciation_basis": TAX_LIFE_DISCLOSURE,
            "cost_timing_basis": TIMING_DISCLOSURE}


def run_confirmation_digest(values: dict) -> str:
    import hashlib
    text = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)
    return hashlib.sha256(b"finco53c-storage-run-confirmation-v1\0" + text.encode("utf-8")).hexdigest()


class StorageRunConfirmationRequired(ValueError):
    def __init__(self, code: str, values: dict, digest: str):
        super().__init__(code)
        self.code, self.values, self.digest = code, values, digest


BASE_SCOPE = "base"
_SCOPE_RE = r"(base|[A-Za-z0-9_.:-]{1,80})"
_MAX_SCOPES = 64


def confirmation_scope(active_scenario_id, is_base_case: bool) -> str:
    """The scope a confirmation belongs to: the base case, or the exact active non-base scenario."""
    return BASE_SCOPE if (not active_scenario_id or is_base_case) else str(active_scenario_id)


def confirmation_map(raw) -> dict:
    """Parse the persisted confirmation map ``{"version": 2, "scopes": {scope: digest}}``; ``{}`` when absent.

    Raises ``ValueError("BESS_RUN_CONFIRMATION_SCHEMA")`` for anything else (never coerced, never partially read)."""
    import re
    text = raw if isinstance(raw, str) else ("" if raw is None else None)
    if text is None:
        raise ValueError("BESS_RUN_CONFIRMATION_SCHEMA")
    text = text.strip()
    if not text:
        return {}
    def _no_duplicates(pairs):
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("BESS_RUN_CONFIRMATION_SCHEMA")
        return dict(pairs)
    try:
        obj = json.loads(text, object_pairs_hook=_no_duplicates)
    except ValueError:
        raise ValueError("BESS_RUN_CONFIRMATION_SCHEMA") from None
    scopes = obj.get("scopes") if isinstance(obj, dict) else None
    if (not isinstance(obj, dict) or set(obj) != {"version", "scopes"} or obj.get("version") != 2 or type(obj["version"]) is not int
            or not isinstance(scopes, dict) or not scopes or len(scopes) > _MAX_SCOPES
            or any(not isinstance(k, str) or not re.fullmatch(_SCOPE_RE, k) or not isinstance(v, str)
                   or not re.fullmatch(r"[0-9a-f]{64}", v) for k, v in scopes.items())):
        raise ValueError("BESS_RUN_CONFIRMATION_SCHEMA")
    return dict(scopes)


def confirmation_json(scopes: dict) -> str:
    return json.dumps({"version": 2, "scopes": dict(sorted(scopes.items()))}, sort_keys=True, separators=(",", ":"))


def require_run_confirmation(project_inputs, confirmation_raw, scope: str = BASE_SCOPE,
                             cit_source: str = CIT_SOURCE_TEMPLATE, cost_mode: str | None = None) -> dict:
    """Run gate (Storage candidate): the user must have confirmed exactly these effective hard CAPEX, fixed OPEX,
    variable O&M and CIT/tax inputs for THIS scope (base case or the active scenario).

    The seeded/reference costs and the template tax rate are never treated as reviewed: without a confirmation whose digest
    equals the digest of the inputs this Run would use, the Run is refused (typed, nothing written). Any later change to a
    cost line, amount, timing, asset class, life, OPEX item, variable O&M or the tax inputs changes the digest.
    """
    values = run_confirmation_values(project_inputs, cit_source, cost_mode)
    digest = run_confirmation_digest(values)
    # D2-M (owner decision 2026-12-05, FINCO53G): an explicit effective CIT rate is mandatory before a Storage Run. 0 % is a valid
    # entered rate; a blank rate (template default, never entered) is refused even when a matching confirmation exists, so a
    # previously confirmed template default can never be Run. Checked BEFORE the confirmation so no offer is issued for it.
    if cit_source != CIT_SOURCE_ENTERED:
        raise StorageRunConfirmationRequired(CIT_NOT_ENTERED, values, digest)
    try:
        scopes = confirmation_map(confirmation_raw)
    except ValueError:
        raise StorageRunConfirmationRequired("BESS_RUN_CONFIRMATION_INVALID", values, digest) from None
    if scope not in scopes:
        raise StorageRunConfirmationRequired("BESS_RUN_CONFIRMATION_REQUIRED", values, digest)
    if scopes[scope] != digest:
        raise StorageRunConfirmationRequired("BESS_RUN_CONFIRMATION_STALE", values, digest)
    return {"digest": digest, "scope": scope, **{k: values[k] for k in (
        "cit_rate_pct", "effective_cit_rate_pct", "cit_rate_source", "variable_om_eur_per_dc_mwh", "hard_capex_total_keur",
        "fixed_opex_y1_total_keur", "loss_carryforward_years", "loss_carryforward_cap", "tax_template")},
        "cost_mode": "ITEMIZED" if cost_mode == "ITEMIZED" else "TOTAL_ONLY"}


def parse_run_confirmation(raw: str) -> str:
    """Save-time shape check for the confirmation field (the digest itself is verified against the Run's inputs at Run)."""
    scopes = confirmation_map(raw)
    return confirmation_json(scopes) if scopes else ""


CONFIRMATION_OFFER_PURPOSE = "bess-run-confirmation-v2"

import contextlib as _contextlib
import contextvars as _contextvars

_CONFIRMATION_WRITE_GATE = _contextvars.ContextVar("bess_run_confirmation_write_gate", default=False)


@_contextlib.contextmanager
def confirmation_write_gate():
    """Open ONLY by ``POST /v2/workbook/bess/run-confirmation`` (bound offer: scope + CAS + digest + owner checks).

    Every other writer (generic field update, batch, Save All, import) validates the field with the gate closed and is refused,
    so a digest copied from a refusal text can never be saved around the offer."""
    token = _CONFIRMATION_WRITE_GATE.set(True)
    try:
        yield
    finally:
        _CONFIRMATION_WRITE_GATE.reset(token)


def confirmation_write_open() -> bool:
    return bool(_CONFIRMATION_WRITE_GATE.get())


def offer_purpose(scope: str, content_hash: str, digest: str) -> str:
    """Bound-CSRF purpose pinning one confirmation offer: scope + composite-hash CAS + digest the server computed."""
    return f"{CONFIRMATION_OFFER_PURPOSE}|{scope}|{content_hash}|{digest}"


def offer_payload(values: dict, digest: str, scope: str, content_hash: str, workbook_version: str, token: str) -> dict:
    """Typed, structured confirmation offer returned with a Run refusal (the UI never parses the message)."""
    return {
        "scope": scope, "content_hash": content_hash, "workbook_version": workbook_version, "digest": digest,
        "csrf_token": token, "confirm_url": "/v2/workbook/bess/run-confirmation",
        "values": {k: values[k] for k in ("effective_cit_rate_pct", "cit_rate_pct", "cit_rate_source", "variable_om_eur_per_dc_mwh",
                                          "hard_capex_total_keur", "fixed_opex_y1_total_keur", "loss_carryforward_years",
                                          "loss_carryforward_cap", "tax_template")},
        "capex_lines": [{"name": i["name"], "amount_keur": i["amount_keur"], "asset_class": i["asset_class"],
                         "book_life_years": i["useful_life_override"], "is_depreciable": i["is_depreciable"],
                         "y0_share": i["y0_share"], "spending_profile": i["spending_profile"]}
                        for i in values["capex_items"]],
        "fixed_opex_lines": [{"name": i.get("name"), "y1_amount_keur": i.get("y1_amount_keur"),
                              "indexation_pct": round(float(i.get("annual_inflation") or 0.0) * 100.0, 9)}
                             for i in values["fixed_opex_items"]],
        "cost_mode": "ITEMIZED" if values.get("cost_authority") else "TOTAL_ONLY",
        "tax_depreciation_basis": values.get("tax_depreciation_basis"),
    }


def apply_no_senior_evidence(project_inputs, result: dict) -> None:
    """ALL_EQUITY only: replace Senior sizing/coverage evidence that was never computed with explicit not-applicable statuses.

    No DSCR capacity solve and no Senior facility exist on this path, so a persisted ``0.0`` DSCR capacity, a sizing target
    DSCR or a "0 periods in lock-up" count would be fabricated facts. Amounts that ARE exact facts (Senior balance, service,
    interest and DSRA all exactly 0) stay as they are and are checked to be exactly zero first. No-op for SENIOR_DEBT.
    """
    import math
    from finco_core.inputs._models import DebtSizingMode
    if project_inputs.financing.debt_sizing_mode != DebtSizingMode.NO_SENIOR_FACILITY:
        return
    def _zero(value, what):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value != 0.0:
            raise ValueError(f"NO_SENIOR_FACILITY_SENIOR_RESULT_NOT_ZERO:{what}")
    bank = (result.get("financing_evidence") or {}).get("bankability")
    if isinstance(bank, dict):
        _zero(bank.get("final_senior_commitment_keur"), "final_senior_commitment_keur")
        for key in ("dscr_debt_capacity_keur", "gearing_debt_capacity_keur"):
            if key in bank:
                _zero(bank[key], key)
                bank[key] = None
        bank["binding_senior_constraint"] = None
        bank["status"] = NO_SENIOR_DEBT_STATUS
        bank["senior_facility"] = "NONE"
    schedule = result.get("debt_schedule")
    if isinstance(schedule, dict):
        summary = schedule.get("summary")
        if isinstance(summary, dict):
            _zero(summary.get("total_senior_ds_keur"), "total_senior_ds_keur")
            for key in ("target_dscr", "periods_in_lockup", "actual_min_dscr", "actual_avg_dscr", "min_llcr"):
                if key in summary:
                    summary[key] = None
            summary["status"] = NO_SENIOR_DEBT_STATUS
        for row in schedule.get("periods") or ():
            for key in ("senior_balance_keur", "senior_ds_keur", "senior_interest_keur", "senior_principal_keur"):
                if row.get(key) is not None:
                    _zero(row[key], f"period.{key}")
            for key in ("dscr", "lockup_active", "sizing_target_dscr", "target_dscr"):
                if key in row:
                    row[key] = None
