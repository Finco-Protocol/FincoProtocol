"""
Workbook V2 — canonical field registry.

Builds the singleton `WORKBOOK` (WorkbookSpec) mapping every field visible in
the application to a stable semantic ID with a full canonical contract.

Semantic ID convention:  <sheet_id>.<section_id>.<name>
  e.g.  "project_setup.technical.capacity_mw"
        "capex.C.epc_contract"
        "opex.lines.technical_management"
        "revenue.ppa.base_tariff"
        "debt.senior.gearing_pct"

CAPEX editability rules (from capex_view_model.py / sheet_capex.html):
  - C.01–C.12, C.14–C.16 line amounts: editable for user projects (BOUND)
  - C.13 Contingencies: always derived (formula % × other CAPEX) — DISPLAY_ONLY
  - C.17 Financing Costs (IDC, bank_fees, commitment_fees, other_financial,
    vat_costs): always read-only — IDC is engine-computed (circular fixed point);
    bank_fees / commitment_fees / vat_costs are Excel/template anchors — TEMPLATE_LOCKED
  - C.18 Reserve Accounts: always read-only, engine-derived from DSRA — DISPLAY_ONLY
  - Hard CAPEX total, Grand Total: always derived — DISPLAY_ONLY

False-editable surface identified (fields that appear editable in the UI but
whose values are overridden / do not reach the engine as primary inputs):
  - total_capex_keur  (inputs_section): shown editable, but engine derives total
                      from per-line CapexItems — PARTIAL
  - opex_y1_keur      (inputs_section): shown editable, but engine derives OPEX Y1
                      from per-line OpexItems — PARTIAL
  - tariff_eur_mwh    (inputs_section): legacy key; newer projects use rev_ppa_base_tariff
                      as the authoritative revenue input — PARTIAL
  - ppa_term_years    (inputs_section): legacy key; superseded by rev_ppa_term_years — PARTIAL
  - capacity_factor   (inputs_section): shown as calculated/read-only but stored in
                      snapshot; derived from capacity_mw and p50_hours — DISPLAY_ONLY
  - gearing/dscr/rate/tenor in sheet_senior_debt: draft workspace controls
                      (data-grid-source), not the canonical form-submission path
                      (inputs_section IS the BOUND path for these fields) — PARTIAL

Import the singleton:
    from app.workbook.registry import WORKBOOK
"""
from __future__ import annotations

from typing import Literal

from app.workbook.country_options import COUNTRY_CODES as _COUNTRY_CODES
from app.workbook.yield_basis import BASES as _YIELD_BASES, FIELD_IDS as _YIELD_FIELD_IDS
from app.workbook.specs import (
    BindingStatus,
    FieldKind,
    FieldSpec,
    FieldType,
    ScenarioPolicy,
    SectionSpec,
    SheetSpec,
    SourceOfTruth,
    WorkbookSpec,
)

# ---------------------------------------------------------------------------
# Constructor helpers
# ---------------------------------------------------------------------------

def _f(
    field_id: str,
    label: str,
    snapshot_key: str,
    field_type: FieldType,
    sheet_id: str,
    section_id: str,
    *,
    kind: FieldKind = FieldKind.INPUT,
    persisted: bool = True,
    runtime_only: bool = False,
    source_of_truth: SourceOfTruth = SourceOfTruth.INPUT_SET,
    engine_path: str | None = None,
    engine_path_conditional: str | None = None,
    scenario_policy: ScenarioPolicy = ScenarioPolicy.NOT_ALLOWED,
    binding_status: BindingStatus = BindingStatus.BOUND,
    excel_generic_wind_reference: str | None = None,
    excel_generic_solar_reference: str | None = None,
    excel_evidence: Literal["SOURCE_PROVEN", "NOT_APPLICABLE", "UNVERIFIED"] | None = None,
    export_mapping: str | None = None,
    dependencies: tuple[str, ...] = (),
    unit: str | None = None,
    description: str | None = None,
    editable: bool = True,
    required: bool = False,
    options: tuple[str, ...] = (),
    min_value: float | None = None,
    max_value: float | None = None,
    decimals: int | None = None,
    order: int = 0,
) -> FieldSpec:
    return FieldSpec(
        field_id=field_id, label=label, snapshot_key=snapshot_key,
        field_type=field_type, sheet_id=sheet_id, section_id=section_id,
        kind=kind, persisted=persisted, runtime_only=runtime_only,
        source_of_truth=source_of_truth, engine_path=engine_path,
        engine_path_conditional=engine_path_conditional,
        scenario_policy=scenario_policy, binding_status=binding_status,
        excel_generic_wind_reference=excel_generic_wind_reference, excel_generic_solar_reference=excel_generic_solar_reference,
        excel_evidence=excel_evidence,
        export_mapping=export_mapping, dependencies=dependencies,
        unit=unit, description=description, editable=editable,
        required=required, options=options,
        min_value=min_value, max_value=max_value,
        decimals=decimals, order=order,
    )


def _section(section_id: str, label: str, sheet_id: str, fields: list[FieldSpec], order: int = 0) -> SectionSpec:
    return SectionSpec(section_id=section_id, label=label, sheet_id=sheet_id, order=order, fields=tuple(fields))


def _sheet(sheet_id: str, label: str, sections: list[SectionSpec], icon: str | None = None, order: int = 0) -> SheetSpec:
    return SheetSpec(sheet_id=sheet_id, label=label, icon=icon, order=order, sections=tuple(sections))


# ---------------------------------------------------------------------------
# Sheet: project_setup
# ---------------------------------------------------------------------------

_PS = "project_setup"

_ps_identity = _section("identity", "Project Identity", _PS, order=0, fields=[
    _f(f"{_PS}.identity.project_name", "Project Name", "project_name", FieldType.TEXT, _PS, "identity",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="info.name",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Project Name", order=0),

    _f(f"{_PS}.identity.project_type", "Project Type", "project_type", FieldType.SELECT, _PS, "identity",
       kind=FieldKind.TEMPLATE_INPUT, persisted=True,
       source_of_truth=SourceOfTruth.TEMPLATE, engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.TEMPLATE_LOCKED,
       editable=False,
       description="Set at project creation from template; cannot be changed afterwards.",
       options=("wind_onshore", "solar_pv", "bess", "hydro", "gas", "data_center"), required=True,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=1),

    _f(f"{_PS}.identity.country_market", "Country / Market", "country_market", FieldType.SELECT, _PS, "identity",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="info.country_iso",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       description="Canonical country/market code (XA/XB/XC for generic references; ISO 3166-1 alpha-2 for real markets). Persisted as country_market; adapter normalises to country_iso.",
       options=_COUNTRY_CODES,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=2),

    _f(f"{_PS}.identity.currency", "Currency", "currency", FieldType.SELECT, _PS, "identity",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.PARTIAL,
       editable=True,
       description="Display currency label; no direct field in ProjectInputs — engine uses EUR internally.",
       options=("EUR", "USD", "GBP", "HRK", "PLN", "RON"),
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=3),

    _f(f"{_PS}.identity.scenario", "Scenario", "scenario", FieldType.TEXT, _PS, "identity",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.PARTIAL,
       editable=True,
       description="Scenario label (e.g. 'Base', 'Upside'). Drives ScenarioRunner selection but not a ProjectInputs field directly.",
       order=4),
])

_ps_technical = _section("technical", "Technical Parameters", _PS, order=1, fields=[
    _f(f"{_PS}.technical.capacity_mw", "Installed Capacity", "capacity_mw", FieldType.MW, _PS, "technical",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="technical.capacity_mw",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       unit="MW", min_value=0.1, decimals=2,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Capacity (MW)", order=0),

    _f(f"{_PS}.technical.p50_hours", "P50 Operating Hours", "p50_hours", FieldType.MWH, _PS, "technical",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="technical.operating_hours_p50",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       unit="h/yr", min_value=1, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="P50 Hours", order=1),

    _f(f"{_PS}.technical.p90_10y_hours", "P90-10y Operating Hours", "operating_hours_p90_10y", FieldType.MWH, _PS, "technical",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="technical.operating_hours_p90_10y",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       required=False, editable=True,
       unit="h/yr", min_value=1, decimals=0,
       description="Explicit saved P90-10y operating hours (must be <= P50). When not explicitly set, 0.9 x P50 fallback applies visibly.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="P90-10y Hours", order=99),

    _f(f"{_PS}.technical.yield_loss_basis", "Yield already includes", "yield_loss_basis", FieldType.SELECT, _PS, "technical",
       engine_path_conditional="technical.plant_availability / technical.grid_availability (an embedded factor is 1 in the Run)",
       options=_YIELD_BASES,
       description="States which availability losses the entered P50 and P90 hours already contain. An included loss is not applied again. Blank means neither is included.",
       order=100),

    _f(f"{_PS}.technical.plant_availability_pct", "Plant Availability", "plant_availability_pct", FieldType.PCT, _PS, "technical",
       engine_path="technical.plant_availability",
       engine_path_conditional="technical.plant_availability (when the yield basis does not already include it; percent / 100)",
       unit="%", min_value=0, max_value=100, decimals=2,
       description="Blank uses the template value. An entered 0 is 0 %, not blank.", order=101),

    _f(f"{_PS}.technical.grid_availability_pct", "Grid Availability", "grid_availability_pct", FieldType.PCT, _PS, "technical",
       engine_path="technical.grid_availability",
       engine_path_conditional="technical.grid_availability (when the yield basis does not already include it; percent / 100)",
       unit="%", min_value=0, max_value=100, decimals=2,
       description="Blank uses the template value. An entered 0 is 0 %, not blank.", order=102),

    _f(f"{_PS}.technical.annual_degradation_pct", "Annual Degradation", "annual_degradation_pct", FieldType.PCT, _PS, "technical",
       engine_path="technical.pv_degradation",
       unit="%", min_value=0, max_value=100, decimals=3,
       description="Compounding yearly loss, first applied in the second operating year. Blank uses the template value. An entered 0 means no degradation.",
       order=103),

    _f(f"{_PS}.technical.capacity_factor", "Capacity Factor (P50)", "capacity_factor", FieldType.FLOAT, _PS, "technical",
       kind=FieldKind.DERIVED_DISPLAY, persisted=True,
       source_of_truth=SourceOfTruth.DERIVED_UI, engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.DISPLAY_ONLY,
       editable=False,
       unit="%", decimals=1, min_value=0, max_value=100,
       description="Computed on every read: P50 hours / 8,760 h (P50 hours are full-load hours per MW, so capacity cancels). Display only; the engine uses P50 hours.",
       dependencies=(f"{_PS}.technical.capacity_mw", f"{_PS}.technical.p50_hours"),
       order=2),

    _f(f"{_PS}.technical.cod_date", "Commercial Operation Date", "cod_date", FieldType.DATE, _PS, "technical",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="info.cod_date",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=3),

    _f(f"{_PS}.technical.construction_months", "Construction Duration", "construction_months", FieldType.MONTHS, _PS, "technical",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="info.construction_months",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       unit="months", min_value=1, max_value=120,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=4),

    _f(f"{_PS}.technical.horizon_years", "Project Horizon", "horizon_years", FieldType.YEARS, _PS, "technical",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="info.horizon_years",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       unit="years", min_value=1, max_value=50,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Horizon (years)", order=5),
])

_ps_bess = _section("bess", "Standalone Battery", _PS, order=2, fields=[
    _f("project_setup.bess.configuration", "Native BESS configuration", "bess_native_config_json",
       FieldType.TEXT, _PS, "bess", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="technical.bess_native_config_json",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, description="Versioned standalone hourly BESS assumptions; financial activation requires independent review."),
    _f("project_setup.bess.financing_mode", "Storage financing structure", "bess_financing_mode",
       FieldType.SELECT, _PS, "bess", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="financing.debt_sizing_mode",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, options=("SENIOR_DEBT", "ALL_EQUITY"),
       description=("FINCO53C Storage-only candidate (release closed). SENIOR_DEBT (empty = SENIOR_DEBT): one sized Senior "
                    "facility plus ordinary sponsor equity. ALL_EQUITY: no Senior facility; 100 % of uses funded by ordinary "
                    "equity; must be saved together with an explicit 0 % gearing. Never inferred from zero or failed sizing.")),
    _f("project_setup.bess.run_confirmation", "Storage cost and tax confirmation", "bess_run_confirmation",
       FieldType.TEXT, _PS, "bess", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       description=("FINCO53C Storage-only candidate (release closed). {version:2, scopes:{base|scenario: digest}} of the exact effective hard CAPEX "
                    "lines, fixed OPEX items and CIT inputs the user reviewed. A Storage Run is refused unless it equals the "
                    "digest of the inputs that Run would use; any later change invalidates it. Not a cost or tax input.")),
    _f("project_setup.bess.cost_items", "Storage itemized CAPEX / fixed OPEX", "bess_cost_items_json",
       FieldType.TEXT, _PS, "bess", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="capex / opex",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       description=("FINCO53D Storage-only candidate (release closed). Versioned TOTAL_ONLY / ITEMIZED cost document: six proposed "
                    "CAPEX labels (amount, depreciation treatment, asset class, book life, payment profile per construction "
                    "period) and five fixed-OPEX labels (year-1 amount, annual indexation). ITEMIZED replaces the total CAPEX/OPEX "
                    "inputs (one authority). Written only by POST /v2/workbook/bess/costs (conversion preview + acknowledgment).")),
])
_ps_calendar = _section("calendar", "Operating & Debt Frequency", _PS, order=3, fields=[
    _f("project_setup.calendar.operating_frequency", "Operating / debt-service frequency", "operating_frequency_config_json",
       FieldType.TEXT, _PS, "calendar", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="info.operating_calendar_policy",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, description="Empty = released 6/6. RC-7B matched 3/3 is release-closed pending independent financial review."),
    _f("project_setup.calendar.dates", "Operating dates", "date_authority_version",
       FieldType.TEXT, _PS, "calendar", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="info.date_authority_version",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, description="Calendar version of the project. Changed only by the user, on the construction plan, and only while exact dates are released."),
    _f("project_setup.calendar.payment_days", "Days until collection and payment", "payment_days",
       FieldType.TEXT, _PS, "calendar", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="payment_days",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, description="Days until revenue is collected / days until operating cost is paid, for example 45/30. Empty = in the period itself."),
    _f("project_setup.calendar.return_method", "Later payments and return dates", "return_method",
       FieldType.TEXT, _PS, "calendar", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="return_method",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, description="Empty = the earlier method. Changed only by the user, on the construction plan, and only while the method is released."),
])
_ps_financial_core = _section("financial_core", "Valuation and SHL contract", _PS, order=4, fields=[
    _f("debt.valuation.configuration", "Valuation and SHL timing policy", "financial_core_config_json",
       FieldType.TEXT, _PS, "financial_core", engine_path="valuation",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED,
       description="FIN-V2-3 versioned policy. Explicit human-percent rates, Financial Owner authority, dates, CFADS case and SHL timing; absent rates stay NOT_CONFIGURED.")
])
_SHEET_PROJECT_SETUP = _sheet(_PS, "Project Setup", [_ps_identity, _ps_technical, _ps_bess, _ps_calendar, _ps_financial_core], icon="⚙️", order=0)


# ---------------------------------------------------------------------------
# Sheet: capex
#
# C.01–C.12, C.14–C.16: user-editable CapexItem amounts (BOUND for user projects)
# C.13 Contingencies: always derived (DISPLAY_ONLY)
# C.17 Financing Costs: always read-only — IDC engine-computed, others template-locked
# C.18 Reserve Accounts: always read-only — engine-derived from DSRA waterfall
# Subtotals / Grand Total: always derived (DISPLAY_ONLY)
# ---------------------------------------------------------------------------

_CX = "capex"

_cx_group_c = _section("C", "Construction & EPC (C.01–C.16)", _CX, order=0, fields=[
    _f(f"{_CX}.C.epc_contract", "EPC Contract", "capex_epc_contract_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.epc_contract.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="CAPEX EPC Contract (kEUR)", order=0),

    _f(f"{_CX}.C.production_units", "Production Units", "capex_production_units_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.production_units.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=1),

    _f(f"{_CX}.C.epc_other", "EPC Other", "capex_epc_other_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.epc_other.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=2),

    _f(f"{_CX}.C.grid_connection", "Grid Connection", "capex_grid_connection_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.grid_connection.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=3),

    _f(f"{_CX}.C.ops_preparation", "Operations Preparation", "capex_ops_prep_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.ops_prep.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=4),

    _f(f"{_CX}.C.insurances", "Insurances", "capex_insurances_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.insurances.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=5),

    _f(f"{_CX}.C.lease_tax", "Lease & Tax", "capex_lease_tax_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.lease_tax.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=6),

    _f(f"{_CX}.C.construction_mgmt_a", "Construction Management A", "capex_construction_mgmt_a_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.construction_mgmt_a.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=7),

    _f(f"{_CX}.C.commissioning", "Commissioning", "capex_commissioning_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.commissioning.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=8),

    _f(f"{_CX}.C.contingencies", "Contingencies (C.13)", "capex_contingencies_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.DERIVED_DISPLAY, persisted=False,
       source_of_truth=SourceOfTruth.DERIVED_UI, engine_path="capex.contingencies.amount_keur",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.DISPLAY_ONLY,
       editable=False, unit="kEUR", decimals=0,
       description="C.13 — always formula-derived (contingency % × non-contingency CAPEX). Never user-entered.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       dependencies=(f"{_CX}.C.epc_contract", f"{_CX}.C.production_units", f"{_CX}.C.epc_other",
                     f"{_CX}.C.grid_connection", f"{_CX}.C.ops_preparation", f"{_CX}.C.insurances",
                     f"{_CX}.C.lease_tax", f"{_CX}.C.construction_mgmt_a", f"{_CX}.C.commissioning",
                     f"{_CX}.C.taxes"),
       order=9),

    _f(f"{_CX}.C.taxes", "Import Taxes", "capex_taxes_keur", FieldType.KEUR, _CX, "C",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.taxes.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=10),
])

_cx_group_d = _section("D", "Development (C.11, C.12, C.15, C.16)", _CX, order=1, fields=[
    _f(f"{_CX}.D.project_acquisition", "Project Acquisition", "capex_project_acquisition_keur", FieldType.KEUR, _CX, "D",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.project_acquisition.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=0),

    _f(f"{_CX}.D.project_rights", "Project Rights", "capex_project_rights_keur", FieldType.KEUR, _CX, "D",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.project_rights.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=1),

    _f(f"{_CX}.D.audit_legal", "Audit & Legal", "capex_audit_legal_keur", FieldType.KEUR, _CX, "D",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.audit_legal.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=2),

    _f(f"{_CX}.D.construction_mgmt_b", "Construction Management B", "capex_construction_mgmt_b_keur", FieldType.KEUR, _CX, "D",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="capex.construction_mgmt_b.amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=3),
])

# C.17 Financing Costs — always read-only.
# IDC: engine-computed via fixed-point iteration (circular: IDC → total CAPEX → debt → IDC).
# bank_fees, commitment_fees, other_financial, and vat_costs are model-provided financing components.
# _READONLY_GROUP_CODES = frozenset({"C.17", "C.18"}) in capex_view_model.py
_cx_group_f = _section("F", "Financing Costs — C.17 (read-only)", _CX, order=2, fields=[
    _f(f"{_CX}.F.idc", "IDC", "capex_idc_keur", FieldType.KEUR, _CX, "F",
       kind=FieldKind.DERIVED_DISPLAY, persisted=False,
       source_of_truth=SourceOfTruth.ENGINE,
       engine_path="capex.idc_keur",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.DISPLAY_ONLY,
       editable=False, unit="kEUR", decimals=0,
       description="C.17 — IDC computed by the deterministic construction-financing path.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="IDC (kEUR)", order=0),

    _f(f"{_CX}.F.bank_fees", "Bank Fees", "capex_bank_fees_keur", FieldType.KEUR, _CX, "F",
       kind=FieldKind.TEMPLATE_INPUT, persisted=False,
       source_of_truth=SourceOfTruth.TEMPLATE,
       engine_path="capex.bank_fees_keur",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.TEMPLATE_LOCKED,
       editable=False, unit="kEUR", decimals=0,
       description="C.17 — financing fee supplied by the current model configuration.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Bank Fees (kEUR)", order=1),

    _f(f"{_CX}.F.commitment_fees", "Commitment Fees", "capex_commitment_fees_keur", FieldType.KEUR, _CX, "F",
       kind=FieldKind.TEMPLATE_INPUT, persisted=False,
       source_of_truth=SourceOfTruth.TEMPLATE,
       engine_path="capex.commitment_fees_keur",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.TEMPLATE_LOCKED,
       editable=False, unit="kEUR", decimals=0,
       description="C.17 — commitment fee supplied by the current model configuration.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Commitment Fees (kEUR)", order=2),

    _f(f"{_CX}.F.other_financial", "Other Financial", "capex_other_financial_keur", FieldType.KEUR, _CX, "F",
       kind=FieldKind.TEMPLATE_INPUT, persisted=False,
       source_of_truth=SourceOfTruth.TEMPLATE,
       engine_path="capex.other_financial_keur",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.TEMPLATE_LOCKED,
       editable=False, unit="kEUR", decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=3),

    _f(f"{_CX}.F.vat_costs", "VAT Facility Financing Costs", "capex_vat_costs_keur", FieldType.KEUR, _CX, "F",
       kind=FieldKind.TEMPLATE_INPUT, persisted=False,
       source_of_truth=SourceOfTruth.TEMPLATE,
       engine_path="capex.vat_costs_keur",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.TEMPLATE_LOCKED,
       editable=False, unit="kEUR", decimals=0,
       description="C.17 — capitalized VAT facility interest and commitment fees. VAT principal and recoveries are separate.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=4),
])

# C.18 Reserve Accounts — always read-only. Value is derived from DSRA waterfall engine.
_cx_group_r = _section("R", "Reserve Accounts — C.18 (read-only)", _CX, order=3, fields=[
    _f(f"{_CX}.R.reserve_accounts", "Reserve Accounts", "capex_reserve_accounts_keur", FieldType.KEUR, _CX, "R",
       kind=FieldKind.DERIVED_DISPLAY, persisted=False,
       source_of_truth=SourceOfTruth.ENGINE,
       engine_path="capex.reserve_accounts_keur",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.DISPLAY_ONLY,
       editable=False, unit="kEUR", decimals=0,
       description="C.18 — DSRA and other reserve account funding derived from the waterfall engine. "
                   "Reserve accounts are tracked by the model rather than assumed as a public reference calibration.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=0),
])

_cx_summary = _section("summary", "CAPEX Summary", _CX, order=4, fields=[
    # FALSE-EDITABLE: shown as editable in inputs_section.html but derived from per-line CapexItems.
    # Engine derives total_capex from CapexStructure.total_capex (property), not this snapshot field.
    _f(f"{_CX}.summary.total", "Total CAPEX", "total_capex_keur", FieldType.KEUR, _CX, "summary",
       kind=FieldKind.DERIVED_DISPLAY, persisted=True,
       source_of_truth=SourceOfTruth.DERIVED_UI, engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.PARTIAL,
       editable=False, unit="kEUR", decimals=0,
       description="FALSE-EDITABLE: shown editable in inputs_section.html but the engine derives "
                   "CapexStructure.total_capex from per-line CapexItems. Snapshot value is a "
                   "display anchor, not the authoritative engine input.",
       dependencies=(f"{_CX}.C.epc_contract", f"{_CX}.C.production_units", f"{_CX}.C.epc_other",
                     f"{_CX}.C.grid_connection", f"{_CX}.C.ops_preparation", f"{_CX}.C.insurances",
                     f"{_CX}.C.lease_tax", f"{_CX}.C.construction_mgmt_a", f"{_CX}.C.commissioning",
                     f"{_CX}.C.taxes", f"{_CX}.D.project_acquisition", f"{_CX}.D.project_rights",
                     f"{_CX}.D.audit_legal", f"{_CX}.D.construction_mgmt_b",
                     f"{_CX}.F.idc", f"{_CX}.F.bank_fees", f"{_CX}.R.reserve_accounts"),
       export_mapping="Total CAPEX (kEUR)", order=0),
])

_SHEET_CAPEX = _sheet(_CX, "CAPEX", [_cx_group_c, _cx_group_d, _cx_group_f, _cx_group_r, _cx_summary], icon="🏗️", order=1)


# ---------------------------------------------------------------------------
# Sheet: opex
# ---------------------------------------------------------------------------

_OX = "opex"

_ox_lines = _section("lines", "OPEX Line Items (B.01–B.13)", _OX, order=0, fields=[
    _f(f"{_OX}.lines.technical_management", "Technical Management", "opex_technical_management_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[technical_management].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="OPEX Technical Management Y1 (kEUR)", order=0),

    _f(f"{_OX}.lines.om_preventive", "O&M Preventive & Corrective", "opex_o_and_m_preventive_and_corrective_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[o_and_m_preventive_and_corrective].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=1),

    _f(f"{_OX}.lines.site_maintenance", "Site Maintenance", "opex_maintain_site_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[maintain_site].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=2),

    _f(f"{_OX}.lines.cleaning_materials", "Cleaning & Materials", "opex_clean_material_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[clean_material].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=3),

    _f(f"{_OX}.lines.security", "Security", "opex_security_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[security].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=4),

    _f(f"{_OX}.lines.insurance", "Insurance", "opex_insurance_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[insurance].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=5),

    _f(f"{_OX}.lines.lease_property_tax", "Lease & Property Tax", "opex_lease_and_property_tax_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[lease_and_property_tax].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=6),

    _f(f"{_OX}.lines.power_expenses", "Power Expenses", "opex_power_expenses_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[power_expenses].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=7),

    _f(f"{_OX}.lines.audit_accounting_legal", "Audit, Accounting & Legal", "opex_audit_and_accounting_and_legal_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[audit_and_accounting_and_legal].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=8),

    _f(f"{_OX}.lines.bank_fees", "Bank Fees (OPEX)", "opex_bank_fees_opex_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[bank_fees_opex].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=9),

    _f(f"{_OX}.lines.environmental_social", "Environmental & Social Management", "opex_environmental_and_social_management_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="opex[environmental_and_social_management].y1_amount_keur",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, unit="kEUR/yr", min_value=0, decimals=0,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=10),

    _f(f"{_OX}.lines.contingencies", "Contingencies (OPEX)", "opex_contingencies_y1_keur", FieldType.KEUR, _OX, "lines",
       kind=FieldKind.DERIVED_DISPLAY, persisted=False,
       source_of_truth=SourceOfTruth.DERIVED_UI, engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.DISPLAY_ONLY,
       editable=False, unit="kEUR/yr", decimals=0,
       description="B.13 — always formula-derived (contingency % × non-contingency OPEX). Never user-entered.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       dependencies=(
           f"{_OX}.lines.technical_management", f"{_OX}.lines.om_preventive",
           f"{_OX}.lines.site_maintenance", f"{_OX}.lines.cleaning_materials",
           f"{_OX}.lines.security", f"{_OX}.lines.insurance",
           f"{_OX}.lines.lease_property_tax", f"{_OX}.lines.power_expenses",
           f"{_OX}.lines.audit_accounting_legal", f"{_OX}.lines.bank_fees",
           f"{_OX}.lines.environmental_social",
       ),
       order=11),
])

# FALSE-EDITABLE: shown editable in inputs_section.html but derived from per-line OpexItems.
_ox_summary = _section("summary", "OPEX Summary", _OX, order=1, fields=[
    _f(f"{_OX}.summary.total_y1", "Total OPEX Y1", "opex_y1_keur", FieldType.KEUR, _OX, "summary",
       kind=FieldKind.DERIVED_DISPLAY, persisted=True,
       source_of_truth=SourceOfTruth.DERIVED_UI, engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.PARTIAL,
       editable=False, unit="kEUR/yr", decimals=0,
       description="FALSE-EDITABLE: shown editable in inputs_section.html but the engine derives "
                   "OPEX Y1 from per-line OpexItems. Snapshot value is a display anchor.",
       dependencies=tuple(f"{_OX}.lines.{n}" for n in (
           "technical_management", "om_preventive", "site_maintenance", "cleaning_materials",
           "security", "insurance", "lease_property_tax", "power_expenses",
           "audit_accounting_legal", "bank_fees", "environmental_social", "contingencies",
       )),
       export_mapping="Total OPEX Y1 (kEUR)", order=0),
])

_SHEET_OPEX = _sheet(_OX, "OPEX", [_ox_lines, _ox_summary], icon="🔧", order=2)


# ---------------------------------------------------------------------------
# Sheet: revenue
# ---------------------------------------------------------------------------

_RV = "revenue"

_rv_ppa = _section("ppa", "PPA / Commercial", _RV, order=0, fields=[
    _f(f"{_RV}.ppa.base_tariff", "Base Tariff", "rev_ppa_base_tariff", FieldType.FLOAT, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.ppa_base_tariff",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       unit="EUR/MWh", min_value=0, decimals=2,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="PPA Base Tariff (EUR/MWh)", order=0),

    _f(f"{_RV}.ppa.index", "PPA Escalation Index", "rev_ppa_index", FieldType.PCT, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.ppa_index",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%/yr", decimals=2, min_value=0, max_value=100,
       description="Stored as UI percentage (e.g. 2.0); adapter divides by 100 before engine (→ 0.02).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=1),

    _f(f"{_RV}.ppa.term_years", "PPA Term", "rev_ppa_term_years", FieldType.YEARS, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.ppa_term_years",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="years", min_value=1, max_value=50,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=2),

    _f(f"{_RV}.ppa.production_share", "Production Share", "rev_ppa_production_share", FieldType.PCT, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.ppa_production_share",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", decimals=1, min_value=0, max_value=100,
       description="Stored as UI percentage (e.g. 50.0 or 100.0); adapter divides by 100 before engine (→ 0.50 / 1.00).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       excel_evidence="UNVERIFIED",
       order=3),

    _f(f"{_RV}.ppa.indexation_policy", "Escalation Base Year Policy", "rev_ppa_indexation_start_policy",
       FieldType.SELECT, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.ppa_indexation_start_policy",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       options=("FIRST_FULL_CALENDAR_YEAR_AS_BASE", "AFTER_FIRST_FULL_OPERATING_YEAR", "CONTRACT_ANNIVERSARY"),
       description="Determines when PPA tariff escalation begins. "
                   "FIRST_FULL_CALENDAR_YEAR_AS_BASE: escalation starts from the first full "
                   "calendar year after COD (1 Jan boundary, Generic Solar Reference convention). "
                   "AFTER_FIRST_FULL_OPERATING_YEAR: first escalation exactly one year after COD "
                   "(date-anchored COD anniversaries). "
                   "CONTRACT_ANNIVERSARY: escalation follows annual anniversaries of the explicit "
                   "PPA / indexation reference start date (rev_ppa_indexation_start_date, required). "
                   "The first escalation occurs on the first anniversary after that reference date.",
       excel_generic_solar_reference=None, order=4),

    _f(f"{_RV}.ppa.indexation_start_date", "Indexation Start Date", "rev_ppa_indexation_start_date",
       FieldType.DATE, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.ppa_indexation_start_date",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       description="Required when Escalation Base Year Policy is CONTRACT_ANNIVERSARY. "
                   "ISO-8601 date (YYYY-MM-DD) that is the PPA / indexation reference start date "
                   "(the date from which annual anniversaries are counted). "
                   "The first escalation occurs on the first anniversary after this date. "
                   "Omit or leave blank when using FIRST_FULL_CALENDAR_YEAR_AS_BASE or "
                   "AFTER_FIRST_FULL_OPERATING_YEAR.",
       excel_generic_solar_reference=None,
       excel_evidence="UNVERIFIED",
       order=5),

    # Legacy snapshot keys — persist for backward compatibility; canonical rev_ppa_* keys win.
    _f(f"{_RV}.ppa.tariff_legacy", "Tariff (legacy key)", "tariff_eur_mwh", FieldType.FLOAT, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.PARTIAL,
       editable=True,
       unit="EUR/MWh", decimals=2,
       description="Legacy snapshot key. Canonical key rev_ppa_base_tariff wins when present; "
                   "this field is the fallback for snapshots pre-dating C2B2.",
       order=6),

    _f(f"{_RV}.ppa.ppa_term_legacy", "PPA Term (legacy key)", "ppa_term_years", FieldType.YEARS, _RV, "ppa",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.PARTIAL,
       editable=True,
       description="Legacy snapshot key. Canonical key rev_ppa_term_years wins when present.",
       order=7),
])

_rv_balancing = _section("balancing", "Balancing & CO2", _RV, order=1, fields=[
    # Merchant-only balancing: fraction of gross merchant revenue deducted as balancing cost.
    _f(f"{_RV}.balancing.merchant_pct", "Merchant Balancing (% of spot sales)", "rev_merchant_balancing_pct",
       FieldType.FLOAT, _RV, "balancing",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.balancing_cost_pv",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", decimals=2, min_value=0, max_value=100,
       description="Balancing cost as a fraction of gross merchant electricity revenue. "
                   "Applied only to spot sales (not PPA revenue). Excel CF row 40. "
                   "Synthetic reference assumption.",
       excel_generic_solar_reference=None, order=0),

    # Flat EUR/MWh balancing cost applied to total generation (wind projects).
    # Separate from merchant % balancing above — these two fields serve different structures.
    _f(f"{_RV}.balancing.cost_eur_per_mwh", "Balancing Cost (EUR/MWh)", "rev_balancing_cost_eur_per_mwh",
       FieldType.FLOAT, _RV, "balancing",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.balancing_cost_eur_per_mwh",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="EUR/MWh", decimals=2, min_value=0,
       description="Flat balancing cost per MWh of total generation. Used for wind projects "
                   "(Excel CF row 40 wind path). Distinct from merchant % balancing above.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       excel_evidence="UNVERIFIED",
       order=1),

    _f(f"{_RV}.balancing.co2_enabled", "CO2 Revenue Enabled", "rev_co2_enabled", FieldType.BOOL, _RV, "balancing",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.co2_enabled",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       excel_generic_solar_reference=None,
       excel_evidence="UNVERIFIED",
       order=2),

    # CO2 certificate revenue: EUR/MWh applied to total generation (not EUR/tCO2).
        # Maps to co2_certificate_price_eur_per_mwh (canonical) which takes priority over
    # legacy co2_price_eur in the revenue leaf.
    _f(f"{_RV}.balancing.co2_price_eur_mwh", "CO2 Certificate Price", "rev_co2_price_eur_mwh",
       FieldType.FLOAT, _RV, "balancing",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.co2_certificate_price_eur_per_mwh",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="EUR/MWh", decimals=2, min_value=0,
       description="CO2 / GoO certificate revenue per MWh of generation. NOT EUR/tCO2 — "
                   "applied as EUR/MWh to total production (Excel CF row 46). "
                   "Synthetic reference assumption.",
       excel_generic_solar_reference=None, order=3),

    _f(f"{_RV}.balancing.co2_price_curve_json", "CO2 Certificate Price Curve (JSON)", "rev_co2_price_curve_json",
       FieldType.TEXT, _RV, "balancing",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.co2_prices_by_calendar_year_eur_mwh",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       description='Optional annual nominal CO2 certificate price curve (EUR/MWh on generation) as JSON array: '
                   '[{"year": 2030, "price_eur_mwh": 4.0}, ...]. User-entered curve only; '
                   'when present, supersedes the flat CO2 price.',
       excel_generic_solar_reference=None, order=4),
])

# Merchant price curve: calendar-year synthetic price schedule.
# Stored as JSON: [{"year": 2042, "price_eur_mwh": 75.12}, ...].
# When present this schedule wins over the legacy market_prices_curve tuple.
_rv_merchant = _section("merchant", "Merchant Price Curve", _RV, order=2, fields=[
    _f(f"{_RV}.merchant.price_curve_json", "Merchant Price Curve (JSON)", "rev_merchant_price_curve_json",
       FieldType.TEXT, _RV, "merchant",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="revenue.market_prices_by_calendar_year_eur_mwh",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       description='Calendar-year merchant price schedule as JSON array: '
                   '[{"year": 2042, "price_eur_mwh": 75.12}, ...]. '
                   'Sorted ascending by year. When present, overrides market_prices_curve. '
                   'Synthetic illustrative schedule; no external workbook source is embedded.',
       excel_generic_solar_reference=None, order=0),
])

# Data Center operating/revenue drivers (Generic Data Center Reference V1).
# Rate drivers are persisted as UI percentages (repo PCT convention, e.g. 55
# for 55% occupancy); app.data_center_authority converts them to fractions at
# snapshot resolution.  These fields are shown ONLY for Data Center projects;
# the PPA/Balancing/Merchant sections are hidden for Data Center.
_rv_data_center = _section("data_center", "Data Center Service Revenue", _RV, order=3, fields=[
    _f(f"{_RV}.data_center.service_price", "Service Revenue", "dc_service_price_eur_kw_month", FieldType.FLOAT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       required=True, editable=True,
       unit="EUR/kW/month", decimals=2, min_value=0, max_value=100000,
       description="Contracted IT capacity / colocation service price per kW of IT capacity per month. "
                   "All-in commercial service revenue; electricity is an operating expense (B.08). "
                   "SYNTHETIC PUBLIC GENERIC DATA — not a market average.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=0),
    _f(f"{_RV}.data_center.occupancy_y1", "Occupancy Y1", "dc_occupancy_y1", FieldType.PCT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", decimals=2, min_value=0, max_value=100,
       description="Operating year 1 occupancy/utilisation of IT capacity. Stored as percent (e.g. 55).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=1),
    _f(f"{_RV}.data_center.occupancy_y2", "Occupancy Y2", "dc_occupancy_y2", FieldType.PCT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", decimals=2, min_value=0, max_value=100,
       description="Operating year 2 occupancy/utilisation. Stored as percent (e.g. 70).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=2),
    _f(f"{_RV}.data_center.occupancy_stabilized", "Occupancy (Stabilized)", "dc_occupancy_stabilized", FieldType.PCT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", decimals=2, min_value=0, max_value=100,
       description="Stabilized occupancy from operating year 3 onward. Stored as percent (e.g. 85).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=3),
    _f(f"{_RV}.data_center.revenue_escalation", "Revenue Escalation", "dc_revenue_escalation", FieldType.PCT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%/yr", decimals=2, min_value=0, max_value=100,
       description="Annual indexation of the service price. Stored as percent (e.g. 2.0).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=4),
    _f(f"{_RV}.data_center.pue", "PUE", "dc_pue", FieldType.FLOAT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="ratio", decimals=2, min_value=1.0, max_value=3.0,
       description="Power Usage Effectiveness: facility power = IT load × occupancy × PUE. "
                   "Drives the derived B.08 Power Expenses authority.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=5),
    _f(f"{_RV}.data_center.electricity_price", "Electricity Price", "dc_electricity_price_eur_mwh", FieldType.FLOAT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="EUR/MWh", decimals=2, min_value=0, max_value=100000,
       description="Purchased electricity cost input for the derived B.08 power expense. "
                   "This is a cost input, not a sale price.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=6),
    _f(f"{_RV}.data_center.electricity_escalation", "Electricity Escalation", "dc_electricity_price_escalation", FieldType.PCT, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%/yr", decimals=2, min_value=0, max_value=100,
       description="Annual escalation of the electricity price. Stored as percent (e.g. 2.0).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=7),
    _f(f"{_RV}.data_center.availability", "Availability", "dc_availability", FieldType.PCT, _RV, "data_center",
       kind=FieldKind.DERIVED_DISPLAY, persisted=True, source_of_truth=SourceOfTruth.DERIVED_UI,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.DISPLAY_ONLY,
       editable=False,
       unit="%", decimals=2, min_value=100, max_value=100,
       description="V1 policy: Availability is NOT an independent economic revenue driver — the "
                   "canonical revenue identity is IT MW × 1,000 × 12 × EUR/kW/month × Occupancy. "
                   "Runtime availability stays neutral at 100%%; this row is operational metadata only.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=8),
    _f(f"{_RV}.data_center.contract_term", "Contract Term", "dc_contract_term_years", FieldType.YEARS, _RV, "data_center",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path=None,
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="years", decimals=0, min_value=1, max_value=50,
       description="Base contracted service period. After the base term V1 continues service revenue "
                   "under the same indexed convention (deterministic policy A — no merchant curve).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=9),
])

# EV Charging (Correction B): editable driver fields — the TRUE EV authority.
# Each field is bound to its persisted ev_* snapshot key; the runtime adapter
# (app.ev_charging_economics.apply_ev_charging_runtime_adapter) rebuilds
# revenue and the derived B.08 electricity OpexItem from these keys on every
# materialization.  Availability is informational-only (EFLH are net of
# availability in V1) and is therefore a read-only display field.
#
# Correction D: min/max are NOT hardcoded here — they are derived from the
# single canonical EV driver-range authority (EV_DRIVER_BOUNDS in
# app.ev_charging_economics, converted to display units) so the UI validation
# contract and the runtime validation contract cannot drift.
def _ev_driver(field_id_suffix, label, snapshot_key, field_type, *, unit, decimals,
               order, description, display_only=False):
    from app.ev_charging_economics import ev_driver_registry_bounds
    if display_only:
        min_value, max_value = 0, 100  # informational display rows only
    else:
        min_value, max_value = ev_driver_registry_bounds(snapshot_key)
    return _f(f"{_RV}.ev_charging.{field_id_suffix}", label, snapshot_key, field_type, _RV, "ev_charging",
              kind=FieldKind.DERIVED_DISPLAY if display_only else FieldKind.INPUT, persisted=True,
              source_of_truth=SourceOfTruth.DERIVED_UI if display_only else SourceOfTruth.INPUT_SET,
              engine_path=None,
              scenario_policy=ScenarioPolicy.NOT_ALLOWED,
              binding_status=BindingStatus.DISPLAY_ONLY if display_only else BindingStatus.BOUND,
              required=False, editable=not display_only,
              unit=unit, decimals=decimals, min_value=min_value, max_value=max_value,
              description=description,
              excel_generic_wind_reference=None, excel_generic_solar_reference=None, order=order)

_rv_ev_charging = _section("ev_charging", "EV Charging Drivers", _RV, order=4, fields=[
    _ev_driver("hours_y1", "Equivalent Full-Load Hours — Y1", "ev_full_load_hours_y1", FieldType.MWH,
               unit="h", decimals=0, order=0,
               description="Operating-year 1 utilisation. Equivalent full-load hours are NET of availability."),
    _ev_driver("hours_y2", "Equivalent Full-Load Hours — Y2", "ev_full_load_hours_y2", FieldType.MWH,
               unit="h", decimals=0, order=1,
               description="Operating-year 2 utilisation."),
    _ev_driver("hours_stabilized", "Equivalent Full-Load Hours — Stabilized", "ev_full_load_hours_stabilized", FieldType.MWH,
               unit="h", decimals=0, order=2,
               description="Year 3+ utilisation; also the runtime hours authority."),
    _ev_driver("charging_price", "Charging Price", "ev_charging_price_eur_kwh", FieldType.FLOAT,
               unit="EUR/kWh", decimals=3, order=3,
               description="Customer-facing charging service price. SYNTHETIC PUBLIC GENERIC DATA — not a market average."),
    _ev_driver("charging_price_escalation", "Charging Price Escalation", "ev_charging_price_escalation", FieldType.PCT,
               unit="%/yr", decimals=2, order=4,
               description="Annual charging price escalation. Stored as percent (e.g. 2)."),
    _ev_driver("charging_efficiency", "Charging Efficiency", "ev_charging_efficiency", FieldType.PCT,
               unit="%", decimals=2, order=5,
               description="Delivered / purchased energy identity driver. Grid purchase = delivered / efficiency."),
    _ev_driver("electricity_price", "Electricity Procurement Price", "ev_electricity_price_eur_kwh", FieldType.FLOAT,
               unit="EUR/kWh", decimals=3, order=6,
               description="Grid electricity procurement price feeding the derived B.08 power expense."),
    _ev_driver("electricity_price_escalation", "Electricity Price Escalation", "ev_electricity_price_escalation", FieldType.PCT,
               unit="%/yr", decimals=2, order=7,
               description="Annual electricity procurement price escalation. Stored as percent (e.g. 2)."),
    _ev_driver("availability_info", "Availability (informational)", "ev_availability_info", FieldType.PCT,
               unit="%", decimals=0, order=8, display_only=True,
               description="Informational only — equivalent full-load hours are NET of availability; "
                           "this value does not enter the EV economics in V1."),
])

_rv_multistream = _section("multistream", "Dated Revenue Contracts", _RV, order=5, fields=[
    _f("revenue.multistream.contracts", "Revenue contracts", "rev_multistream_config_json",
       FieldType.TEXT, _RV, "multistream", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="revenue.multistream_config_json",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True, description="Explicit Solar/Wind PPA, Merchant and two-way CfD contracts; same-period settlement only.")
])
_SHEET_REVENUE = _sheet(_RV, "Revenue", [_rv_ppa, _rv_balancing, _rv_merchant, _rv_data_center, _rv_ev_charging, _rv_multistream], icon="💰", order=3)

# ── Technology-conditional field visibility (V2 Workbook) ────────────────────
# Data Center shows the Data Center section and hides renewable-only controls;
# every other technology hides the Data Center section.
DATA_CENTER_FIELD_IDS: frozenset[str] = frozenset(f.field_id for f in _rv_data_center.fields)

# EV Charging shows the EV driver section and never the renewable-only
# controls; every other technology hides the EV section (spec §11).
EV_CHARGING_FIELD_IDS: frozenset[str] = frozenset(f.field_id for f in _rv_ev_charging.fields)

# Renewable-only controls that must never render as primary Data Center inputs.
DC_RENEWABLE_EXCLUDED_FIELD_IDS: frozenset[str] = frozenset(
    f.field_id
    for section in (_rv_ppa, _rv_balancing, _rv_merchant, _rv_multistream)
    for f in section.fields
) | {
    f"{_PS}.technical.p50_hours",
    f"{_PS}.technical.capacity_factor",
} | _YIELD_FIELD_IDS

# Renewable/PPA controls that must never render as primary EV Charging inputs.
EV_RENEWABLE_EXCLUDED_FIELD_IDS: frozenset[str] = frozenset(
    f.field_id
    for section in (_rv_ppa, _rv_balancing, _rv_merchant, _rv_multistream)
    for f in section.fields
) | {
    f"{_PS}.technical.p50_hours",
    f"{_PS}.technical.capacity_factor",
} | _YIELD_FIELD_IDS

# Capacity label contract: Data Center capacity_mw is IT Load Capacity.
DC_CAPACITY_LABEL = "IT Capacity (MW)"

# OPEX line whose amount is a DERIVED authority for Data Center (B.08).
DC_DERIVED_OPEX_FIELD_ID = f"{_OX}.lines.power_expenses"


def is_data_center_project_type(project_type: str | None) -> bool:
    value = (project_type or "").strip().lower()
    return value in {"data center", "data_center", "datacenter"}


# ---------------------------------------------------------------------------
# Sheet: debt  (inputs_section is the BOUND path; sheet_senior_debt draft
#               controls are PARTIAL workspace-only workspace-draft)
# ---------------------------------------------------------------------------

_DT = "debt"

_dt_senior = _section("senior", "Senior Debt Inputs", _DT, order=0, fields=[
    _f("debt.financing.instruments", "Two-Senior configuration", "financing_instruments_json",
       FieldType.TEXT, _DT, "senior", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="financing_collection",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, description="Versioned scenario-scoped proposal with explicit activation; canonical Run consumes only the selected scope.", order=5),
    _f("debt.bankability.configuration", "Bankability configuration", "bankability_config_json",
       FieldType.TEXT, _DT, "senior", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="financing",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, description="Atomic project-owned typed financing configuration; canonical adapter and Run consume it.", order=4),
    _f(f"{_DT}.senior.gearing_pct", "Gearing", "gearing_pct", FieldType.PCT, _DT, "senior",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="financing.gearing_ratio",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", min_value=0, max_value=100, decimals=1,
       description="Persisted via inputs_section form. Also shown as workspace-draft control "
                   "in sheet_senior_debt (data-grid-source, not form-submitted — PARTIAL path).",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Gearing (%)", order=0),

    _f(f"{_DT}.senior.target_dscr", "Target DSCR", "target_dscr", FieldType.FLOAT, _DT, "senior",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="financing.target_dscr",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="x", min_value=1.0, max_value=3.0, decimals=2,
       description=("Target DSCR stored as a plain multiple. With no explicit "
                    "schedule the scalar IS the period authority (FLAT); a "
                    "uniform schedule is rewritten flat; a calibrated "
                    "non-uniform schedule — or an unresolved authority — "
                    "locks the control (R8/N02)."),
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Target DSCR (x)", order=1),

    _f(f"{_DT}.senior.interest_rate_pct", "All-in Interest Rate", "interest_rate_pct", FieldType.PCT, _DT, "senior",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="financing.senior_debt_interest_config.rate_schedule.explicit_all_in_rates",
       engine_path_conditional=(
           "FLAT uniform explicit schedule: the % edit rewrites every period "
           "entry (pct→ratio, once). CALIBRATED non-uniform schedule: control "
           "locked, Save rejected (R8/N02 — assert_debt_scalar_edit_allowed)."),
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", min_value=0, max_value=20, decimals=2,
       description=("All-in senior rate stored as PERCENT in the UI/snapshot "
                    "(5.65 == 5.65 %); input_adapter converts to a ratio "
                    "exactly once and rewrites the typed explicit period-rate "
                    "vector (FLAT uniform schedule = editable). A CALIBRATED "
                    "non-uniform schedule — or an unresolved authority — "
                    "locks the control (R8/N02)."),
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Interest Rate (%)", order=2),

    _f(f"{_DT}.senior.tenor_years", "Tenor", "tenor_years", FieldType.YEARS, _DT, "senior",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="financing.senior_tenor_years",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="years", min_value=1, max_value=30,
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Tenor (years)", order=3),
])

# WF-04 (Financial Owner, 2026-10-29, V3): exactly TWO contractual DSCR multiples.  They feed no calculation: the credit projection compares
# each committed Run's own persisted per-period DSCR with the values that were saved when THAT Run was committed (see
# app.workbook.dscr_contract_terms).  The Senior sizing target, sculpting targets and the lock-up threshold are separate, existing controls.
_dt_contract = _section("contract", "Contractual DSCR terms", _DT, order=1, fields=[
    _f(f"{_DT}.contract.min_dscr_eod", "Minimum DSCR", "dscr_min_eod_x", FieldType.FLOAT, _DT, "contract",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="credit_terms.min_dscr_eod",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, unit="x", min_value=0.01, max_value=10.0, decimals=4,
       description=("Project-specific Event-of-Default floor, entered as a DSCR multiple (1.05 means 1.05x). If the DSCR of any period with "
                    "scheduled Senior debt service is strictly below this value, the Run reports a model-evaluated Event of Default "
                    "condition; equal is not a trigger. Leave blank when no floor applies — no value is assumed. This is an input; the "
                    "achieved minimum DSCR is a Run result. It changes no debt sizing, cash flow or other financial result, and it is not a "
                    "legal declaration of default or proof of a missed payment."),
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Minimum DSCR - EoD threshold (x)", order=0),
    _f(f"{_DT}.contract.contractual_dscr", "Contractual DSCR (covenant)", "dscr_contractual_x", FieldType.FLOAT, _DT, "contract",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="credit_terms.contractual_dscr",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, unit="x", min_value=0.01, max_value=10.0, decimals=4,
       description=("The contractual DSCR requirement of the financing, entered as a multiple (1.20 means 1.20x). Each committed Run is "
                    "tested against the value saved when that Run was committed. A DSCR below it is a covenant breach (the debt may "
                    "still be covered from CFADS); it is evaluated separately from the Minimum DSCR, the Senior sizing "
                    "target and the lock-up threshold, none of which it replaces. Leave blank when no covenant applies."),
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       export_mapping="Contractual DSCR (x)", order=1),
])

_dt_equity = _section("equity_shl", "Equity & Shareholder Loan", _DT, order=2, fields=[
    _f(f"{_DT}.equity_shl.configuration", "Equity & SHL configuration", "equity_shl_config_json",
       FieldType.TEXT, _DT, "equity_shl",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="financing",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       description="FINCO58 versioned Solar/Wind Equity & SHL contract (EQUITY_SHL_CONFIG_V1). Empty = legacy/factory terms.",
       order=0),
])

_SHEET_DEBT = _sheet(_DT, "Senior Debt", [_dt_senior, _dt_contract, _dt_equity], icon="🏦", order=4)


# ---------------------------------------------------------------------------
# Sheet: tax
# ---------------------------------------------------------------------------
#
# Tax Assumptions — Registry v2.1.0 expansion.
#
# Only CIT Rate and Loss Carryforward Years are added here; these are the
# two scalar TaxParams fields that:
#   (a) are set in every project factory and carried on every project snapshot,
#   (b) are read directly by the waterfall engine (TaxParams.corporate_rate
#       and TaxParams.loss_carryforward_years),
#   (c) have a clean 1:1 mapping from snapshot → domain without coupling to
#       jurisdiction-specific mechanics.
#
# Other TaxParams fields (loss_carryforward_cap, atad_ebitda_limit, etc.) are
# not added here because they require jurisdiction-specific design decisions
# and dedicated test fixtures that go beyond this PR's scope.
#
# Canonical mapping:
#   field_id                           snapshot_key                  engine path
#   tax.assumptions.cit_rate_pct       tax_corporate_rate_pct        tax.corporate_rate   (stored %→ratio /100)
#                                                                                — CONDITIONAL (R4/F06): when the project
#                                                                                has a selected country_tax_policy_id the
#                                                                                same edit binds to
#                                                                                tax.corporate_rate_override instead
#                                                                                (see engine_path_conditional on the field).
#   tax.assumptions.loss_carryforward_years  tax_loss_carryforward_years  tax.loss_carryforward_years  (int)

_TX = "tax"

_tx_assumptions = _section("assumptions", "Tax Assumptions", _TX, order=0, fields=[
    _f(f"{_TX}.assumptions.cit_rate_pct", "CIT Rate", "tax_corporate_rate_pct", FieldType.PCT, _TX, "assumptions",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="tax.corporate_rate",
       engine_path_conditional=(
           "tax.corporate_rate_override (when tax.country_tax_policy_id is set; "
           "%→ratio /100; the selected policy stays the jurisdiction/default "
           "authority and the explicit edit becomes the project-specific rate)"),
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="%", min_value=0, max_value=100, decimals=2,
       description=(
           "Corporate income tax rate stored as % (0–100); input_adapter divides by 100 "
           "→ domain 0.0–1.0. Dual-mode authority (R4/F06): without a selected "
           "country-tax policy the edit binds to tax.corporate_rate; with a selected "
           "policy it binds to tax.corporate_rate_override over that policy."),
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       excel_evidence="UNVERIFIED",
       order=0),

    _f(f"{_TX}.assumptions.loss_carryforward_years", "Loss Carryforward Years", "tax_loss_carryforward_years",
       FieldType.YEARS, _TX, "assumptions",
       kind=FieldKind.INPUT, persisted=True, source_of_truth=SourceOfTruth.INPUT_SET,
       engine_path="tax.loss_carryforward_years",
       scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
       editable=True,
       unit="years", min_value=0, max_value=30,
       description="Number of years tax losses may be carried forward.",
       excel_generic_wind_reference=None, excel_generic_solar_reference=None,
       excel_evidence="UNVERIFIED",
       order=1),

    _f(f"{_TX}.assumptions.rules_by_year", "Tax rules by year", "tax_rules_json",
       FieldType.TEXT, _TX, "assumptions", kind=FieldKind.INPUT, persisted=True,
       source_of_truth=SourceOfTruth.INPUT_SET, engine_path="tax_rules",
       scenario_policy=ScenarioPolicy.NOT_ALLOWED, binding_status=BindingStatus.BOUND,
       editable=True, description="Rules typed by the user for each first year, with their source. Empty = the one rate and limits of the project.",
       order=2),
])

_SHEET_TAX = _sheet(_TX, "Tax", [_tx_assumptions], icon="📋", order=5)


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_SHEET_INVESTOR = _sheet("investor", "Investor", [
    _section("agreement", "Common-equity agreement", "investor", order=0, fields=[
        _f("investor.agreement.common_equity", "Investor agreement", "investor_agreement_json",
           FieldType.TEXT, "investor", "agreement", kind=FieldKind.INPUT, persisted=True,
           source_of_truth=SourceOfTruth.INPUT_SET,
           engine_path="F4/P1 downstream canonical net-equity receipt allocation",
           scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
           editable=True, description="Explicit dated common-equity contributions and residual-only ownership; no ROC, NAV, carry or SHL allocation.")
    ])
], icon="", order=6)

_SHEET_DEVELOPER = _sheet("developer", "Developer", [
    _section("economics", "Developer Economics", "developer", order=0, fields=[
        _f("developer.economics.configuration", "Developer Economics configuration", "developer_economics_json",
           FieldType.TEXT, "developer", "economics", kind=FieldKind.INPUT, persisted=True,
           source_of_truth=SourceOfTruth.INPUT_SET,
           engine_path="development_economics",
           scenario_policy=ScenarioPolicy.OVERRIDE, binding_status=BindingStatus.BOUND,
           editable=True, description="Typed Developer Economics V1 input (dated spend, reimbursement, developer fee); economics stay in the canonical calculator.")
    ])
], icon="", order=7)

WORKBOOK = WorkbookSpec(
    version="2.3.0",
    sheets=(
        _SHEET_PROJECT_SETUP,
        _SHEET_CAPEX,
        _SHEET_OPEX,
        _SHEET_REVENUE,
        _SHEET_DEBT,
        _SHEET_TAX,
        _SHEET_INVESTOR,
        _SHEET_DEVELOPER,
    ),
)
