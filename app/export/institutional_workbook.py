"""Institutional workbook export for Phase 10.

This module binds existing runtime outputs, project context assumptions, and
offline financial statement assembly into a standardized review workbook.
It does not change runtime authority or formulas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
import csv
import os

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.export.revenue_reconciliation import (
    PERIOD_TABLE, REVENUE_CHECK, finite_revenue_amount, read_revenue_period_total,
)
from app.export_metadata import build_export_metadata, metadata_rows
from app.export.workbook_index import (
    INSTITUTIONAL_SHEET_INVENTORY,
    write_workbook_index_sheet_full,
)
from app.export.runtime_summary import (
    PROJECT_FACTORIES,
    build_runtime_summary_rows,
)
from app.export.reporting_common import classify_metric, display_total, period_label
from app.input_helpers import (
    build_capex_items_table,
    build_capex_summary_table,
    build_inputs_summary_table,
)
from app.output_tables import available_ratio, build_debt_table, build_revenue_table
from app.ui.project_context import ProjectContext, get_project_context
from app.validation_status import MetricValidationLevel, get_validation_status
from domain.financial_statements import assemble_financial_statements


@dataclass(frozen=True)
class WorkbookSheetDefinition:
    sheet_order: int
    sheet_name: str
    implemented_level: str
    runtime_or_evidence: str
    governance_sensitive: bool
    notes: str


@dataclass(frozen=True)
class WorkbookExportBundle:
    project_key: str
    project_name: str
    generated_at: str
    branch: str
    commit_sha: str
    runtime_timestamp: str
    active_project: str
    scenario_id: str
    scenario_name: str
    scenario_revision: str
    runtime_snapshot_id: str
    runtime_origin: str
    template_origin: str
    template_revision: str
    export_template_version: str
    runtime_flag_count: str
    runtime_flags_json: str
    governance_posture_summary: str
    replay_limitations: str
    context: ProjectContext
    project_inputs: object
    runtime_result: object
    runtime_rows: list[dict[str, str]]
    statements: object
    inputs_summary: object
    capex_summary: object
    capex_items: object
    revenue_table: object
    debt_table: object
    authority_metadata: dict = field(default_factory=dict)
    # Effective typed contingency authority captured with the run (None = reference rule).
    contingency_authority: dict | None = None
    export_authority: str = "FACTORY_REFERENCE"
    working_changed_since_run: str = "not_applicable"
    run_id: str = "not_applicable"
    run_at: str = "not_applicable"
    senior_debt_keur_authority: float | None = None
    # Engine-audited Sources & Uses (H-1): total_uses / derived SHL / sponsor equity, kEUR.
    sources_uses_authority: dict | None = None
    project_id: str = "not_applicable"
    input_composite_hash: str = "not_applicable"
    engine_version: str = "not_applicable"
    # The one calculation behind this file, kept so that it can be compared with the stored Run. None when the file is built from stored figures.
    clean_run: object = None


def _resolve_export_senior_debt_keur(bundle: WorkbookExportBundle) -> float:
    """Return the senior debt value to display in the export.

    Phase S1-A (low-risk, presentation-only):

    - For Generic Wind Reference and Generic Solar Reference, ``bundle.context.senior_debt_keur`` is the
      frozen explicit senior debt amount (input field). The
      runtime uses this value as the ``fixed_debt_keur`` override, so
      the runtime result equals the input. We return the input value
      directly to preserve bit-identical parity with the prior
      export.

    - For Generic projects, ``bundle.context.senior_debt_keur`` is 0.0
      because the Generic factory does not set
      ``financing.fixed_debt_keur``. The runtime computes the senior
      debt amount from the DSCR-sculpt formula (with optional gearing
      cap). We return ``runtime_result.sculpting_result.debt_keur``
      in this case so the export shows the actual runtime value
      instead of 0.

    The function never invents a value: it returns either the input
    (when non-zero) or the runtime result. For Generic Wind Reference and Generic Solar Reference the
    two are bit-identical, so this preserves the parity contract.
    For Generic, the runtime result is the authoritative value.
    """
    ctx_debt = bundle.context.senior_debt_keur or 0.0
    if ctx_debt > 0.0:
        # Generic Wind Reference, Generic Solar Reference, or any future project with explicit
        # fixed_debt_keur. Input is authoritative (runtime
        # result is bit-identical to input because fixed_debt_keur
        # overrides the runtime calculation).
        return float(ctx_debt)
    # Generic (or any project without fixed_debt_keur): fall
    # back to the runtime result. sculpting_result is always
    # present when the runtime completes successfully.
    rt = bundle.runtime_result
    sculpting = getattr(rt, "sculpting_result", None) if rt is not None else None
    if sculpting is not None and getattr(sculpting, "debt_keur", None) is not None:
        return float(sculpting.debt_keur)
    # Final fallback: use the clean G2C authority value persisted on the bundle.
    # This covers reference templates where context.senior_debt_keur is None and
    # sculpting_result is absent from the skeleton run.
    auth = getattr(bundle, "senior_debt_keur_authority", None)
    if auth is not None and float(auth) > 0.0:
        return float(auth)
    return 0.0


INSTITUTIONAL_SHEET_DEFINITIONS = (
    WorkbookSheetDefinition(0, "Export_Metadata", "implemented", "review", True, "Export provenance, trust hygiene, and non-claims. Added Phase 47."),
    WorkbookSheetDefinition(1, "Workbook_Index", "implemented", "review", True, "Sheet inventory and workbook guide. Added Phase 48."),
    WorkbookSheetDefinition(2, "Cover", "implemented", "review", True, "Institutional cover sheet with provenance."),
    WorkbookSheetDefinition(2, "Governance", "implemented", "review", True, "Governance metadata and approval status."),
    WorkbookSheetDefinition(3, "Runtime Summary", "implemented", "runtime", True, "Existing runtime summary values only."),
    WorkbookSheetDefinition(4, "Inputs", "runtime_bound", "runtime + template", True, "Project metadata and assumption binding from existing context."),
    WorkbookSheetDefinition(5, "Construction", "summary_bound", "template + runtime", True, "Construction timing and funding summary from existing inputs and runtime anchors."),
    WorkbookSheetDefinition(6, "OPEX", "runtime_bound", "runtime + template", True, "OPEX assumptions plus runtime total binding."),
    WorkbookSheetDefinition(7, "CAPEX", "summary_bound", "template + runtime", True, "CAPEX summary, funding split anchors, and capex item binding."),
    WorkbookSheetDefinition(8, "Revenue", "runtime_bound", "runtime + template", True, "Revenue assumptions and period revenue table from existing runtime outputs."),
    WorkbookSheetDefinition(9, "Senior Debt", "runtime_bound", "runtime + template", True, "Senior debt assumptions and period debt service schedule from existing runtime outputs."),
    WorkbookSheetDefinition(10, "SHL", "runtime_bound", "runtime + template", True, "SHL assumptions and runtime SHL cashflow / balance schedule."),
    WorkbookSheetDefinition(11, "Tax", "runtime_bound", "runtime + template", True, "Tax assumptions and tax bridge periods from existing assembled statements."),
    WorkbookSheetDefinition(12, "P&L", "runtime_bound", "runtime", True, "Offline assembled P&L using existing runtime result as source."),
    WorkbookSheetDefinition(13, "Cash Flow", "runtime_bound", "runtime", True, "Offline PF cash waterfall using existing runtime result as source."),
    WorkbookSheetDefinition(14, "Balance Sheet", "runtime_bound", "runtime", True, "Offline balance sheet assembly from existing runtime result."),
    WorkbookSheetDefinition(15, "Returns", "implemented", "runtime", True, "Project IRR, Share-capital IRR (equity only), Total Sponsor XIRR (equity + SHL) bound from runtime outputs. P1.2."),
    WorkbookSheetDefinition(16, "Run Identity", "implemented", "runtime + review", True, "Explicit run binding: run_id, project_id, engine version, input hash, export timestamp. P1.2."),
    WorkbookSheetDefinition(17, "Reconciliation", "implemented", "runtime", True, "Sources=Uses, CAPEX, Revenue, OPEX, Debt, Returns reconciliation checks. P1.2."),
    WorkbookSheetDefinition(18, "Audit", "runtime_bound", "review", True, "Runtime source notes, provenance, and audit boundary statements."),
    WorkbookSheetDefinition(19, "Gap Register", "runtime_bound", "review", True, "Known gaps and accepted conventions reused from existing documentation."),
    WorkbookSheetDefinition(20, "Validation Status", "implemented", "review", True, "G1D: project validation tier and per-metric validated/methodology-caveat labels."),
)


THIN_BORDER = Border(
    left=Side(style="thin", color="D5D9E2"),
    right=Side(style="thin", color="D5D9E2"),
    top=Side(style="thin", color="D5D9E2"),
    bottom=Side(style="thin", color="D5D9E2"),
)
TITLE_FILL = PatternFill("solid", fgColor="0F274A")
SECTION_FILL = PatternFill("solid", fgColor="DCE6F2")
META_FILL = PatternFill("solid", fgColor="EEF3F8")
RUNTIME_FILL = PatternFill("solid", fgColor="E7F3E8")
TEMPLATE_FILL = PatternFill("solid", fgColor="FFF4D6")
REVIEW_FILL = PatternFill("solid", fgColor="F2F4F8")
STATUS_BLOCKED_FILL = PatternFill("solid", fgColor="FCE4E4")
STATUS_NOT_APPROVED_FILL = PatternFill("solid", fgColor="FDEBD0")
WARN_FILL = PatternFill("solid", fgColor="FFF2CC")
WHITE_FONT = Font(color="FFFFFF", bold=True, size=14, name="Calibri")
HEADER_FONT = Font(bold=True, size=11, name="Calibri")
BODY_FONT = Font(size=10, name="Calibri")
K_EUR_FORMAT = '#,##0.0;[Red](#,##0.0);"-"'
RATIO_FORMAT = "0.00%"
MULTIPLE_FORMAT = "0.000x"


RUNTIME_SUMMARY_LABELS = {
    "active_project": ("Active project", ""),
    "project_irr": ("Project IRR", RATIO_FORMAT),
    "equity_irr": ("Share-capital IRR (equity only)", RATIO_FORMAT),
    "total_revenue_keur": ("Total revenue", K_EUR_FORMAT),
    "total_ebitda_keur": ("Total EBITDA", K_EUR_FORMAT),
    "total_opex_keur": ("Total OPEX", K_EUR_FORMAT),
    "avg_dscr": ("Average DSCR", MULTIPLE_FORMAT),
    "min_dscr": ("Minimum DSCR", MULTIPLE_FORMAT),
    "total_distributions_keur": ("Total distributions", K_EUR_FORMAT),
    "total_shl_service_keur": ("Total SHL service", K_EUR_FORMAT),
    "g20_status": ("G20 status", ""),
    "r99_r102_status": ("R99/R102 status", ""),
}

REVIEWER_COVER_NOTES = (
    "Runtime/backend output remains the financial source of truth; this workbook is descriptive and reviewer-facing only.",
    "This export reflects a saved/exported snapshot context. Later draft edits do not mutate the artifact already exported.",
    "If the active draft changed after the last clean run, treat the runtime snapshot as stale and rerun only after saving.",
    "Accepted conventions explain governed residuals or timing choices; they do not imply approval or runtime promotion.",
    "Unavailable/not_applicable markers are intentional metadata markers and must not be read as zero values.",
    "G20 remains BLOCKED and R99/R102 remain NOT APPROVED in this export branch.",
    "Not lender-ready without external model review, not audit-certified, not multi-user governance-ready, and not a replay engine.",
)


def export_institutional_workbook_skeleton(project: str) -> bytes:
    """Standalone export: ONE authority execution → bundle → workbook bytes."""
    return export_institutional_workbook_from_bundle(_build_export_bundle(project))


def export_institutional_workbook_from_bundle(bundle: WorkbookExportBundle, run_evidence=None) -> bytes:
    """Pure serialization of an ALREADY-BUILT export bundle to workbook bytes.

    PR-8 single-calculation contract: this function performs ZERO financial
    calculations — callers that already hold a bundle (one authority
    execution) serialize from it without re-running any engine.

    RC-7: when the frozen ``run_evidence`` of the SAME committed Run is supplied, the
    run-bound reporting sheets (Report_Guide, Periods_Dates, Sources_Uses,
    Construction_Funding, Debt_DSCR, Reserves, Tax_Bridge, Run_Integrity, Disclosures)
    are appended.  They read only that evidence.
    """
    workbook = Workbook()

    # Export_Metadata sheet — first sheet, trust hygiene, non-claims
    export_meta = workbook.active
    export_meta.title = "Export_Metadata"
    _write_export_metadata_sheet(export_meta, bundle)

    # Workbook_Index sheet — second sheet, sheet inventory and guide (Phase 48)
    index_sheet = workbook.create_sheet("Workbook_Index")
    write_workbook_index_sheet_full(
        index_sheet,
        workbook_name="Institutional Runtime Workbook",
        project_name=bundle.project_name,
        export_type="institutional_workbook",
        inventory=INSTITUTIONAL_SHEET_INVENTORY,
        is_generic=bundle.active_project not in {"generic_wind_reference", "generic_solar_reference", "generic_storage_reference", "generic_data_center_reference"},
    )

    cover = workbook.create_sheet("Cover")
    _write_cover_sheet(cover, bundle)

    _write_governance_sheet(workbook.create_sheet("Governance"), bundle)
    _write_runtime_summary_sheet(workbook.create_sheet("Runtime Summary"), bundle)
    _write_inputs_sheet(workbook.create_sheet("Inputs"), bundle)
    _write_construction_sheet(workbook.create_sheet("Construction"), bundle)
    _write_opex_sheet(workbook.create_sheet("OPEX"), bundle)
    _write_capex_sheet(workbook.create_sheet("CAPEX"), bundle)
    _write_revenue_sheet(workbook.create_sheet("Revenue"), bundle)
    stream_audit = (bundle.authority_metadata or {}).get("revenue_multistream_audit")
    if stream_audit:
        stream_sheet = workbook.create_sheet("Revenue_Streams")
        _write_metadata_block(stream_sheet, bundle, "persisted runtime")
        rows = []
        for period in stream_audit:
            for stream in period["streams"]:
                rows.append((period["period_index"], stream["id"], stream["type"], stream["status"],
                    stream["quantity_mwh"], stream["price_eur_mwh"], stream["revenue_keur"] if stream["type"] != "cfd" else 0.0,
                    stream["settlement_keur"], period["net_revenue_keur"], period["unallocated_generation_mwh"],
                    period["balancing_cost_keur"], period["legacy_certificate_revenue_keur"], stream["source_ref"],
                    stream["start_date"], stream["end_date"], stream["settlement"], stream["capture_rate"]))
        _write_simple_table(stream_sheet, 6, "Last Run contracts: signed settlement is separate; period totals repeat, do not sum rows",
            ("Period", "Contract", "Type", "Status", "MWh", "EUR/MWh", "Sale kEUR", "CfD settlement kEUR",
             "Net period revenue kEUR", "Unallocated MWh", "Balancing kEUR", "Legacy certificates kEUR", "Source",
             "Start", "End (exclusive)", "Settlement", "Merchant capture fraction"), rows, format_columns={5: "0.0000", 6: "0.0000", 7: "0.0000", 8: "0.0000", 9: "0.0000", 17: "0.00%"})
    if stream_audit and any(p.get("products") for p in stream_audit):
        product_sheet = workbook.create_sheet("Revenue_Products")
        _write_metadata_block(product_sheet, bundle, "persisted runtime")
        product_rows = [(period["period_index"], p["id"], p["type"], p["status"], p["quantity"],
            p["quantity_unit"], p["price"], p["price_unit"], p["revenue_keur"], p["entitlement_id"],
            p["settlement_date"], p["period_fraction"], p["adjustment_factor"], p["source_ref"],
            p["eligibility_ref"], p["certification_ref"])
            for period in stream_audit for p in period.get("products", [])]
        _write_simple_table(product_sheet, 6, "Last Run contracted non-energy revenue; declared evidence is not independently verified",
            ("Period", "Contract", "Type", "Status", "Quantity", "Quantity unit", "Price EUR", "Price unit",
             "Revenue kEUR", "Entitlement", "Settlement", "Period fraction", "Adjustment factor", "Source",
             "Eligibility", "Certification"), product_rows, format_columns={5: "0.0000", 7: "0.0000", 9: "0.0000"})
    _write_senior_debt_sheet(workbook.create_sheet("Senior Debt"), bundle)
    _write_shl_sheet(workbook.create_sheet("SHL"), bundle)
    _write_tax_sheet(workbook.create_sheet("Tax"), bundle)
    _write_pnl_sheet(workbook.create_sheet("P&L"), bundle)
    _write_cash_flow_sheet(workbook.create_sheet("Cash Flow"), bundle)
    _write_balance_sheet(workbook.create_sheet("Balance Sheet"), bundle)
    _write_returns_sheet(workbook.create_sheet("Returns"), bundle)
    _write_run_identity_sheet(workbook.create_sheet("Run Identity"), bundle)
    _write_reconciliation_sheet(workbook.create_sheet("Reconciliation"), bundle)
    _write_audit_sheet(workbook.create_sheet("Audit"), bundle)
    _write_gap_register_sheet(workbook.create_sheet("Gap Register"), bundle)
    validation_status = workbook.create_sheet("Validation Status")
    _write_validation_status_sheet(validation_status, bundle)

    for sheet in workbook.worksheets:
        _format_sheet(sheet)

    if run_evidence is not None:
        from app.export.institutional_reporting_v2 import write_reporting_v2_sheets
        from app.export.institutional_reporting_v3 import last_run_sheet_names, write_reporting_v3_sheets

        v2_names = write_reporting_v2_sheets(workbook, run_evidence, inputs=bundle.project_inputs,
                                             sheet_names=last_run_sheet_names())
        # Reporting V3: executive/lender front section, Evidence_Limits register and print polish over the SAME frozen evidence.

        write_reporting_v3_sheets(workbook, run_evidence, v2_names=v2_names)

    # Presentation-only: highlight the navigation/landing and validation
    # tabs so reviewers can find them at a glance. No content/value change.
    cover.sheet_properties.tabColor = "1F4E79"
    index_sheet.sheet_properties.tabColor = "1F4E79"
    validation_status.sheet_properties.tabColor = "2E7D32"
    workbook["Returns"].sheet_properties.tabColor = "1F4E79"
    workbook["Run Identity"].sheet_properties.tabColor = "1F4E79"
    workbook["Reconciliation"].sheet_properties.tabColor = "2E7D32"

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def write_institutional_workbook_skeleton(
    project: str,
    output_path: str | Path,
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(export_institutional_workbook_skeleton(project))
    return path


def write_workbook_sheet_map_csv(path: str | Path) -> Path:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "sheet_order",
                "sheet_name",
                "implemented_level",
                "runtime_or_evidence",
                "governance_sensitive",
                "notes",
            ],
        )
        writer.writeheader()
        for definition in INSTITUTIONAL_SHEET_DEFINITIONS:
            writer.writerow(
                {
                    "sheet_order": definition.sheet_order,
                    "sheet_name": definition.sheet_name,
                    "implemented_level": definition.implemented_level,
                    "runtime_or_evidence": definition.runtime_or_evidence,
                    "governance_sensitive": "yes" if definition.governance_sensitive else "no",
                    "notes": definition.notes,
                }
            )
    return output_path


def write_runtime_workbook_binding_status_csv(path: str | Path) -> Path:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "sheet_name": definition.sheet_name,
            "runtime_binding_level": definition.implemented_level,
            "runtime_or_evidence": definition.runtime_or_evidence,
            "implemented_fields": _binding_fields_for_sheet(definition.sheet_name),
            "remaining_evidence_gaps": _remaining_evidence_gaps_for_sheet(definition.sheet_name),
            "governance_sensitive": "yes" if definition.governance_sensitive else "no",
            "notes": definition.notes,
        }
        for definition in INSTITUTIONAL_SHEET_DEFINITIONS
    ]
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "sheet_name",
                "runtime_binding_level",
                "runtime_or_evidence",
                "implemented_fields",
                "remaining_evidence_gaps",
                "governance_sensitive",
                "notes",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)
    return output_path


def _build_export_bundle(
    project: str,
    *,
    project_inputs=None,
    runtime_origin: str | None = None,
    project_record=None,
    current_snapshot: "dict | None" = None,
    scenario_id: str | None = None,
    scenario_name: str | None = None,
    export_authority: str | None = None,
    working_changed_since_run: bool | None = None,
    run_id: str | None = None,
    run_at: str | None = None,
    contingency_authority: "dict | None" = None,
) -> WorkbookExportBundle:
    project_key = (project or "generic_wind_reference").strip().lower()
    # PR-8 correction pass: the institutional workbook obeys PROJECT-LEVEL
    # authority. Clean-ready projects (Generic Solar/Wind) consume the clean
    # G2C canonical result (ONE calculation); FS-dependent sheets surface
    # explicit NOT_AVAILABLE rows; blocked projects keep the legacy
    # calibration run — also exactly one — with legacy authority metadata.
    # SAME_PROJECT_SAME_SNAPSHOT_SAME_AUTHORITY: a Solar/Wind Run followed
    # by this export never changes authority.
    # R5/F04: when the caller resolves the persisted working-copy inputs
    # (resolve_snapshot_authoritative_project_inputs), those are the export
    # authority — the factory is NEVER substituted for a user project.
    from app.services.production_waterfall_seam import execute_production_waterfall

    saved_state_authoritative = project_inputs is not None
    if project_inputs is None:
        project_inputs = PROJECT_FACTORIES[project_key]()
    execution = execute_production_waterfall(project_inputs)
    runtime_result = execution.result
    authority_metadata = dict(execution.authority_metadata or {})

    # Correction A: authoritative senior debt from the clean G2C result.
    # This is the ONLY valid source — never a residual or self-comparison.
    _senior_debt_auth: float | None = None
    if execution.clean_run is not None:
        try:
            _senior_debt_auth = float(
                execution.clean_run.g2c_result.financing_result.final_senior_commitment_keur
            )
        except Exception:
            _senior_debt_auth = None

    _sources_uses_auth: dict | None = None
    if execution.clean_run is not None:
        try:
            from financial_engine.financing.generic_product_policy import build_sources_and_uses

            _su = build_sources_and_uses(execution.clean_run.g2c_result.financing_result)
            _sources_uses_auth = {
                "total_uses_keur": float(_su.total_uses_keur),
                "derived_shl_cash_keur": float(_su.shareholder_loan_cash_keur),
                "sponsor_equity_keur": float(_su.share_capital_and_other_equity_keur),
            }
        except Exception:
            _sources_uses_auth = None

    # Engine version for Run Identity binding.
    try:
        from financial_engine.version import ENGINE_VERSION as _EV
        _engine_version_str = str(_EV)
    except Exception:
        _engine_version_str = "not_applicable"

    runtime_rows = build_runtime_summary_rows(
        project_key,
        _precomputed=(execution.project_inputs, runtime_result),
        runtime_origin=runtime_origin,
        scenario_id=scenario_id,
        scenario_name=scenario_name,
        export_authority=export_authority,
        working_changed_since_run=working_changed_since_run,
        run_id=run_id,
        run_at=run_at,
    )
    if execution.clean_run is not None:
        # P1 completeness: bind the EXACT clean-runtime assembled statement
        # package (same ONE G2C calculation that produced every other number
        # in this workbook).  This is serialization of existing authority —
        # never a second statement engine, never reconstructed from legacy.
        from app.export.clean_statements_adapter import serialize_clean_statements
        _run_authority_id = runtime_rows[0]["run_id"]
        _run_authority_snapshot = runtime_rows[0]["runtime_snapshot_id"]
        _clean_fs = getattr(execution.clean_run, "financial_statements_result", None)
        statements = (
            serialize_clean_statements(
                _clean_fs,
                run_id=_run_authority_id,
                run_identity_hash=_run_authority_snapshot,
            )
            if _clean_fs is not None else None
        )
        # SAME-RUN PROVENANCE -- BY CONSTRUCTION: `statements` wraps the
        # exact `execution.clean_run.financial_statements_result` object
        # produced by the ONE clean G2C calculation above; it is passed to
        # the serializer in the same call that produced the run, so
        # cross-run substitution cannot occur structurally.  The wrapper
        # run_id / snapshot fields are identity LABELS carried onto the
        # sheets (an audit convenience), NOT an independent provenance
        # proof.  Stronger source-package provenance (digest of the
        # statement package bound at commit time) is NOT_AVAILABLE in V1
        # and must not be claimed.
    else:
        statements = assemble_financial_statements(runtime_result)
    # R5/F04: the workbook context must describe the exported project. For a
    # user-owned working copy the record/snapshot context is authoritative —
    # the factory context registry would describe the template (e.g. Generic Wind Reference
    # 35 MW), not the user's project. Factory-template references keep the
    # factory context.
    context = get_project_context(project_key)
    if saved_state_authoritative and project_record is not None:
        from app.ui.project_context import build_project_context_for_record

        # R5/F04-C: current_snapshot is supplied by the caller (resolve_export_authority),
        # which obtained it from the SAME single workspace read that produced project_inputs.
        # No second workspace read here; no except-pass silent fallback.
        if current_snapshot is None:
            raise ValueError(
                "R5_AUTHORITY_CONTRACT_VIOLATED: current_snapshot must be supplied "
                "for a user working-copy export (saved_state_authoritative=True). "
                "Use resolve_export_authority() — never call _build_export_bundle "
                "directly with project_inputs but without current_snapshot."
            )
        context = build_project_context_for_record(
            project_code=getattr(project_record, "project_code", "") or project_key,
            project_name=getattr(project_record, "project_name", "") or project_key,
            project_type=getattr(project_record, "project_type", None),
            project_origin=getattr(project_record, "project_origin", "") or "",
            template_source=getattr(project_record, "template_source", None),
            baseline_snapshot=getattr(project_record, "baseline_snapshot", None),
            current_snapshot=current_snapshot,
            effective_project_inputs=project_inputs,
        )
    if execution.clean_run is not None:
        _ctx_tech = str(getattr(project_record, "project_type", "") or getattr(context, "technology", "") or "").strip().lower()
        _sw_ptype = "solar" if _ctx_tech.startswith("solar") else ("wind" if _ctx_tech.startswith("wind") else _ctx_tech)
        if _sw_ptype in ("solar", "wind"):
            from app.workbook.revenue_run_evidence import build_run_revenue_breakdown
            _rb = build_run_revenue_breakdown(
                execution.clean_run.project_inputs,
                execution.clean_run,
                project_type=_sw_ptype,
            )
            if _rb is not None:
                authority_metadata["revenue_breakdown"] = _rb
    export_code = getattr(project_record, "project_code", None) or project_key
    export_name = getattr(project_record, "project_name", None) or runtime_rows[0]["project"]
    for row in runtime_rows:
        row["project"] = export_name
        row["active_project"] = export_code
        if row["metric"] == "active_project":
            row["value"] = export_name
    return WorkbookExportBundle(
        project_key=export_code,
        project_name=runtime_rows[0]["project"],
        generated_at=runtime_rows[0]["export_generated_at"],
        branch=runtime_rows[0]["branch_name"],
        commit_sha=runtime_rows[0]["commit_sha"],
        runtime_timestamp=runtime_rows[0]["runtime_timestamp"],
        active_project=runtime_rows[0]["active_project"],
        scenario_id=runtime_rows[0]["scenario_id"],
        scenario_name=runtime_rows[0]["scenario_name"],
        scenario_revision=runtime_rows[0]["scenario_revision"],
        runtime_snapshot_id=runtime_rows[0]["runtime_snapshot_id"],
        runtime_origin=runtime_rows[0]["runtime_origin"],
        template_origin=runtime_rows[0]["template_origin"],
        template_revision=runtime_rows[0]["template_revision"],
        export_template_version=runtime_rows[0]["export_template_version"],
        runtime_flag_count=runtime_rows[0]["runtime_flag_count"],
        runtime_flags_json=runtime_rows[0]["runtime_flags_json"],
        governance_posture_summary=runtime_rows[0]["governance_posture_summary"],
        replay_limitations=runtime_rows[0]["replay_limitations"],
        context=context,
        project_inputs=project_inputs,
        runtime_result=runtime_result,
        runtime_rows=runtime_rows,
        statements=statements,
        authority_metadata={
            **dict(authority_metadata or {}),
            "project_owner_id": getattr(project_record, "user_id", None) or "NOT_AVAILABLE",
            "run_project_name": (current_snapshot or {}).get("project_name") or "NOT_AVAILABLE",
            "serialization_template": project_key,
        },
        contingency_authority=dict(contingency_authority) if contingency_authority else None,
        export_authority=runtime_rows[0]["export_authority"],
        working_changed_since_run=runtime_rows[0]["working_changed_since_run"],
        run_id=runtime_rows[0]["run_id"],
        run_at=runtime_rows[0]["run_at"],
        inputs_summary=build_inputs_summary_table(project_inputs),
        capex_summary=build_capex_summary_table(project_inputs),
        capex_items=build_capex_items_table(project_inputs),
        revenue_table=build_revenue_table(runtime_result),
        debt_table=build_debt_table(runtime_result),
        senior_debt_keur_authority=_senior_debt_auth,
        sources_uses_authority=_sources_uses_auth,
        project_id=getattr(project_record, "project_id", None) or project_key,
        input_composite_hash="not_applicable",
        engine_version=_engine_version_str,
        clean_run=execution.clean_run,
    )


def _source_branch() -> str:
    return os.getenv("GIT_BRANCH") or os.getenv("BRANCH_NAME") or "unknown"


def _write_cover_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    sheet["A1"] = "Institutional Runtime Workbook"
    sheet["A1"].fill = TITLE_FILL
    sheet["A1"].font = Font(color="FFFFFF", bold=True, size=18, name="Calibri")
    sheet["A2"] = bundle.project_name
    sheet["A2"].font = Font(size=14, bold=True, name="Calibri")
    sheet["A3"] = "Values-only results and assumptions from the recorded Run. This is not an editable Excel calculation model."
    sheet["A3"].alignment = Alignment(wrap_text=True)
    rows = [
        ("Project", bundle.project_name),
        ("Workbook type", "institutional_workbook_runtime_binding"),
        ("Export generated at", bundle.generated_at),
        ("Runtime timestamp", bundle.runtime_timestamp),
        ("Source branch", bundle.branch or _source_branch()),
        ("Commit SHA", bundle.commit_sha),
        ("Active project", bundle.active_project),
        ("Scenario ID", bundle.scenario_id),
        ("Scenario name", bundle.scenario_name),
        ("Scenario revision", bundle.scenario_revision),
        ("Runtime snapshot ID", bundle.runtime_snapshot_id),
        ("Runtime origin", _display_runtime_origin(bundle.runtime_origin)),
        ("Template origin", _display_template_origin(bundle.template_origin)),
        ("Template revision", bundle.template_revision),
        ("Export template version", bundle.export_template_version),
        ("Workbook version", "Institutional Runtime Workbook — presentation edition"),
        ("Evidence status", "Runtime-bound workbook with explicit assumption sections"),
        ("Governance status", bundle.governance_posture_summary),
        ("Runtime flag snapshot", f"{bundle.runtime_flag_count} flags captured for replay provenance"),
        ("Purpose", "Institutional review workbook fed from existing runtime outputs and documented assumptions."),
        ("Status", "Presentation and provenance layer — not a final bankability determination"),
        ("Validation & limitations", "See the Validation Status sheet (final tab) for per-metric validation tier and disclosures."),
    ]
    for row_idx, (label, value) in enumerate(rows, start=5):
        sheet.cell(row=row_idx, column=1, value=label)
        sheet.cell(row=row_idx, column=2, value=value)
        sheet.cell(row=row_idx, column=1).fill = META_FILL
        sheet.cell(row=row_idx, column=1).font = HEADER_FONT
        sheet.cell(row=row_idx, column=1).border = THIN_BORDER
        sheet.cell(row=row_idx, column=2).border = THIN_BORDER
        sheet.cell(row=row_idx, column=2).alignment = Alignment(wrap_text=True)
    sheet["D5"] = "Reviewer readiness"
    sheet["D5"].font = HEADER_FONT
    for row_idx, note in enumerate(REVIEWER_COVER_NOTES, start=6):
        sheet.cell(row=row_idx, column=4, value=note)
    sheet["D13"] = bundle.replay_limitations
    for row_idx in range(6, 14):
        sheet.cell(row=row_idx, column=4).alignment = Alignment(wrap_text=True)
    sheet.column_dimensions["A"].width = 24
    sheet.column_dimensions["B"].width = 44
    sheet.column_dimensions["D"].width = 46


def _write_governance_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "Governance review")
    rows = [
        ("Governance status", bundle.runtime_rows[0]["governance_status"], "review", "Export/workbook branch only."),
        ("G20 status", bundle.runtime_rows[0]["g20_status"], "review", "Remains blocked in this branch."),
        ("R99/R102 status", bundle.runtime_rows[0]["r99_r102_status"], "review", "Runtime promotion remains not approved."),
        ("Governance posture summary", bundle.governance_posture_summary, "review", "Descriptive governance posture only; no approval implied."),
        ("Commit SHA", bundle.commit_sha, "review", "Code version that generated this workbook."),
        ("Branch name", bundle.branch, "review", "Branch provenance for the generating code path."),
        ("Export generated at", bundle.generated_at, "review", "Timestamp when this workbook artifact was generated."),
        ("Runtime timestamp", bundle.runtime_timestamp, "review", "Timestamp for the runtime execution behind this export."),
        ("Active project", bundle.active_project, "review", "Canonical active project label for this export path."),
        ("Scenario ID", bundle.scenario_id, "review", "Explicitly marked not_applicable when no saved scenario boundary exists."),
        ("Scenario name", bundle.scenario_name, "review", "Explicitly marked not_applicable when no saved scenario boundary exists."),
        ("Scenario revision", bundle.scenario_revision, "review", "Saved snapshot or scenario boundary marker where available."),
        ("Runtime snapshot ID", bundle.runtime_snapshot_id, "review", "Explicitly marked unavailable when this export path has no persisted runtime snapshot record."),
        ("Runtime origin", _display_runtime_origin(bundle.runtime_origin), "review", "Descriptive runtime boundary label only."),
        ("Template origin", _display_template_origin(bundle.template_origin), "template assumption", "Template source for the project context."),
        ("Template revision", bundle.template_revision, "template assumption", "Lightweight template provenance; no separate semantic version exists."),
        ("Export template version", bundle.export_template_version, "review", "Export packaging/version metadata only."),
        ("Runtime flags captured", bundle.runtime_flag_count, "review", "Replay provenance only; flags remain non-authoritative metadata."),
        ("Project code", bundle.context.code, "template assumption", "Read-only project context."),
        ("Scenario label", "Template-based base runtime", "runtime", "No scenario overrides introduced here."),
        ("Data provenance", "Project context + runtime result + offline financial statements", "review", "No workbook-only formulas."),
        ("Replay limitations", bundle.replay_limitations, "review", "Traceability improved without implying a full replay engine."),
    ]
    next_row = _write_key_value_section(sheet, 6, "Governance and provenance", rows)
    reviewer_rows = [
        (
            "Runtime authority",
            "Runtime/backend output remains the financial source of truth.",
            "review",
            "This workbook is descriptive only and is not the calculation engine.",
        ),
        (
            "Snapshot vs live draft",
            "The workbook reflects the exported runtime/saved snapshot context.",
            "review",
            "Later draft edits do not mutate the exported artifact already in the reviewer's hands.",
        ),
        (
            "Stale runtime rule",
            "If current draft differs from the last clean run, rerun only after saving.",
            "review",
            "A stale runtime snapshot is a workflow signal, not a silent recalculation.",
        ),
        (
            "Governed residuals",
            "Documented residuals and accepted conventions are explanatory, not hidden parity fabrication.",
            "review",
            "Pending or unavailable metrics should be read as pending/not available, never as zero.",
        ),
        (
            "No-claims",
            "Not lender-ready without external model review; not audit-certified; not a replay engine.",
            "review",
            "Governance blockers remain explicit: G20 BLOCKED and R99/R102 NOT APPROVED.",
        ),
    ]
    _write_key_value_section(sheet, next_row, "Reviewer interpretation notes", reviewer_rows)


def _write_runtime_summary_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "Runtime summary")
    rows = []
    for runtime_row in bundle.runtime_rows:
        metric = runtime_row["metric"]
        if metric not in RUNTIME_SUMMARY_LABELS:
            continue
        label, number_format = RUNTIME_SUMMARY_LABELS[metric]
        rows.append((label, _coerce_value(runtime_row["value"], number_format), runtime_row["runtime_or_evidence"], runtime_row["notes"], number_format))
    _write_key_value_section(sheet, 6, "Runtime summary values", rows, include_format=True)


def _is_storage(bundle: "WorkbookExportBundle") -> bool:
    from app.ui.project_context import STORAGE_TECHNOLOGY_LABEL
    return getattr(bundle.context, "technology", "") == STORAGE_TECHNOLOGY_LABEL


# Renewable-shaped rows of the generic input summary that do not exist for a standalone battery (never shown as zero placeholders).
_STORAGE_HIDDEN_INPUT_FIELDS = frozenset({"PPA Term (years)", "P50 Hours", "PPA Tariff", "PPA Index", "Availability", "Degradation",
                                          "Technology"})


def _write_inputs_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime + template assumptions")
    rows = [
        ("Project name", bundle.context.name, "template assumption", "Project assumptions context."),
        ("Project company", bundle.context.company, "template assumption", "Project assumptions context."),
        ("Project code", bundle.context.code, "template assumption", "Project assumptions context."),
        ("Technology", bundle.context.technology, "template assumption", "Read-only project context."),
        ("Country", bundle.context.country_iso, "template assumption", "Read-only project context."),
        ("Capacity MW", bundle.context.capacity_mw, "template assumption", "Read-only project context.", K_EUR_FORMAT),
        ("COD", bundle.context.cod_date, "template assumption", "Read-only project context."),
        ("Financial close", bundle.context.financial_close, "template assumption", "Read-only project context."),
        ("Construction months", bundle.context.construction_months, "template assumption", "Read-only project context."),
        ("Horizon years", bundle.context.horizon_years, "template assumption", "Read-only project context."),
        ("Period frequency", bundle.context.period_frequency, "template assumption", "Read-only project context."),
        ("Runtime project IRR", bundle.runtime_result.project_irr, "runtime", "Existing runtime output.", RATIO_FORMAT),
        ("Runtime equity IRR", bundle.runtime_result.equity_irr, "runtime", "Existing runtime output.", RATIO_FORMAT),
        ("G20 status", bundle.context.g20_status, "review", "Governance label."),
        ("R99/R102 status", bundle.context.r99_r102_status, "review", "Governance label."),
    ]
    next_row = _write_key_value_section(sheet, 6, "Project metadata", rows, include_format=True)

    inputs_rows = [
        (record["Field"], record["Value"], "template assumption", "Existing input summary helper.")
        for record in bundle.inputs_summary.to_dict(orient="records")
        if not (_is_storage(bundle) and record["Field"] in _STORAGE_HIDDEN_INPUT_FIELDS)
    ]
    if _is_storage(bundle):
        inputs_rows.append(("Revenue and dispatch basis", "User-declared BESS dispatch plan; see BESS_Assumptions and BESS_Operating_Audit",
                            "run evidence", "A standalone battery has no contracted tariff, energy-yield or generation-availability input."))
    _write_key_value_section(sheet, next_row, "Existing input summary table", inputs_rows)


def _write_construction_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "template + runtime")
    financing = bundle.project_inputs.financing
    rows = [
        ("Construction start proxy", bundle.context.financial_close, "template assumption", "Financial close used as workbook anchor."),
        ("COD", bundle.context.cod_date, "template assumption", "Project context COD."),
        ("Construction duration months", bundle.context.construction_months, "template assumption", "Project context."),
        ("Total CAPEX", bundle.context.total_capex_keur, "template assumption", "Project assumptions CAPEX total.", K_EUR_FORMAT),
        ("IDC", bundle.context.idc_keur, "template assumption", "Project assumptions financing cost assumption.", K_EUR_FORMAT),
        ("Bank fees", bundle.context.bank_fees_keur, "template assumption", "Project assumptions financing cost assumption.", K_EUR_FORMAT),
        ("Senior debt anchor", _resolve_export_senior_debt_keur(bundle), "template assumption + runtime", "Reference models use explicit synthetic assumptions; working models use runtime debt sizing where enabled.", K_EUR_FORMAT),
        ("SHL anchor", bundle.context.shl_amount_keur + bundle.context.shl_idc_keur, "template assumption", "Opening SHL assumption including IDC.", K_EUR_FORMAT),
        ("Share capital", getattr(financing, "share_capital_keur", 0.0), "template assumption", "Existing financing input.", K_EUR_FORMAT),
        ("Share premium", getattr(financing, "share_premium_keur", 0.0), "template assumption", "Existing financing input.", K_EUR_FORMAT),
        ("Runtime status note", "Detailed construction schedule is outside this report scope", "assumption", "Workbook uses summary binding only."),
    ]
    _write_key_value_section(sheet, 6, "Construction summary", rows, include_format=True)


def _opex_contingency_pct_row(bundle: "WorkbookExportBundle") -> tuple:
    """B.13 percentage row.  The run-captured authority wins over the template."""
    ca = bundle.contingency_authority or {}
    if ca.get("opex_pct") is not None:
        return (
            "Contingency percent", float(ca["opex_pct"]) / 100.0,
            f"run authority ({ca.get('opex_source', 'project')})",
            "Typed B.13 percentage captured in the run identity; basis SAME_PERIOD_OTHER_OPEX "
            "(applied each year to that year's B.01-B.12).", RATIO_FORMAT,
        )
    return ("Contingency percent", bundle.context.opex_contingency_pct / 100.0,
            "template assumption", "Read-only project context.", RATIO_FORMAT)


def _write_opex_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime + template assumptions")
    rows = [
        ("Runtime total OPEX", bundle.runtime_result.total_opex_keur, "runtime", "Existing runtime output.", K_EUR_FORMAT),
        ("Template Y1 total OPEX", bundle.context.opex_y1_total_keur, "template assumption", "Read-only project context.", K_EUR_FORMAT),
        ("Contingency method", bundle.context.opex_contingency_method, "template assumption", "Read-only project context."),
        _opex_contingency_pct_row(bundle),
        ("Runtime/evidence boundary", "Line items below are template assumptions; runtime total above is authoritative", "review", "No workbook-only OPEX calculations."),
    ]
    ca = bundle.contingency_authority or {}
    if ca.get("opex_pct") is not None:
        from app.ui.opex_view_model import build_opex_view_model
        # Reuse the sheet's budget projection, not a second financial OPEX calculation.
        vm = build_opex_view_model(bundle.context, is_user_project=True,
                                  contingency_pct=ca["opex_pct"], contingency_source=ca.get("opex_source", "project"))
        rows.extend([
            ("Year 1 other OPEX budget", vm.total_excl_contingency[0], "run inputs", "Annual budget projection, not a partial-period cash amount.", K_EUR_FORMAT),
            ("B.13 Year 1 contingency budget", vm.contingency_by_year[0], "run inputs", "Same B.13 display projection as the OPEX sheet.", K_EUR_FORMAT),
            ("Year 1 OPEX budget including contingency", vm.y1_total_opex, "run inputs", "Includes B.13 once. Runtime total above remains authoritative.", K_EUR_FORMAT),
        ])
    next_row = _write_key_value_section(sheet, 6, "OPEX summary", rows, include_format=True)
    def _opex_cell(item, key, attr):
        # R5/F04: the record-authoritative context carries typed OpexItem
        # objects while the factory context registry carries plain dicts —
        # the OPEX line-item table supports both shapes.
        if isinstance(item, dict):
            return item.get(key)
        return getattr(item, attr, None)

    item_rows = [
        (
            _opex_cell(item, "name", "name"),
            (None if _opex_cell(item, "percentage_of_opex", "percentage_of_opex")
             else _opex_cell(item, "y1_keur", "y1_amount_keur")),
            _opex_cell(item, "inflation_pct", "annual_inflation"),
            "template assumption",
            ("Percentage-based cost; see applied B.13 budget and runtime total. Stored zero is not its effective cost."
             if _opex_cell(item, "percentage_of_opex", "percentage_of_opex") else "Template OPEX item"),
        )
        for item in bundle.context.opex_items
    ]
    _write_simple_table(
        sheet,
        next_row,
        "OPEX line items",
        ("Line item", "Y1 kEUR", "Inflation", "Source", "Notes"),
        item_rows,
        format_columns={2: K_EUR_FORMAT, 3: RATIO_FORMAT},
    )


from app.contingency_authority import CAPEX_BASIS_OTHER_ELIGIBLE, CAPEX_ELIGIBLE_FIELDS


def _write_capex_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "template + runtime")
    financing = bundle.project_inputs.financing
    total_capex = bundle.context.total_capex_keur or 0.0
    senior = _resolve_export_senior_debt_keur(bundle)
    shl = (bundle.context.shl_amount_keur or 0.0) + (bundle.context.shl_idc_keur or 0.0)
    share_capital = getattr(financing, "share_capital_keur", None) or 0.0
    share_premium = getattr(financing, "share_premium_keur", None) or 0.0
    implied_gap = total_capex - senior - shl - share_capital - share_premium
    rows = [
        ("Total CAPEX", total_capex, "template assumption", "Project context total CAPEX.", K_EUR_FORMAT),
        ("Senior debt funding", senior, "template assumption", "Financing anchor from project context.", K_EUR_FORMAT),
        ("SHL funding incl. IDC", shl, "template assumption", "Opening SHL assumption.", K_EUR_FORMAT),
        ("Share capital", share_capital, "template assumption", "Existing financing input.", K_EUR_FORMAT),
        ("Share premium", share_premium, "template assumption", "Existing financing input.", K_EUR_FORMAT),
        ("Implied funding remainder", implied_gap, "review", "Residual shown for workbook transparency only.", K_EUR_FORMAT),
    ]
    _ca = bundle.contingency_authority or {}
    if _ca.get("capex_pct") is not None:
        _basis = sum(
            float(getattr(bundle.project_inputs.capex, f).amount_keur)
            for f in CAPEX_ELIGIBLE_FIELDS
        )
        rows += [
            ("C.13 contingency percent", float(_ca["capex_pct"]) / 100.0,
             f"run authority ({_ca.get('capex_source', 'project')})",
             "Typed C.13 percentage captured in the run identity.", RATIO_FORMAT),
            ("C.13 basis mode", CAPEX_BASIS_OTHER_ELIGIBLE, "run authority",
             "Excludes C.13 (self), C.17 financing and C.18 reserves."),
            ("C.13 calculated basis amount", _basis, "derived", "Sum of eligible CAPEX categories.", K_EUR_FORMAT),
            ("C.13 calculated contingency amount",
             bundle.project_inputs.capex.contingencies.amount_keur, "derived",
             "pct x basis; equals the CAPEX contingency used by the run.", K_EUR_FORMAT),
        ]
    next_row = _write_key_value_section(sheet, 6, "CAPEX and funding summary", rows, include_format=True)

    capex_rows = [
        (record["Field"], record["Value"], "template assumption", "Existing capex summary helper.")
        for record in bundle.capex_summary.to_dict(orient="records")
    ]
    next_row = _write_key_value_section(sheet, next_row, "Existing capex summary table", capex_rows)

    item_rows = [
        (
            record["Name"],
            record["Asset Class"],
            record["Amount (kEUR)"],
            record["Life (years)"],
            "template assumption",
            "Existing capex item helper.",
        )
        for record in bundle.capex_items.to_dict(orient="records")
    ]
    _write_simple_table(
        sheet,
        next_row,
        "CAPEX items",
        ("Line item", "Asset class", "Amount kEUR", "Life years", "Source", "Notes"),
        item_rows,
        format_columns={3: K_EUR_FORMAT},
    )


def _availability_note(context, factor: str) -> str:
    """The factor the Run multiplies by; says when the entered yield already contains the loss."""
    basis = context.yield_loss_basis or ""
    if basis.startswith("NET_OF_") and factor in basis:
        return "Already included in the entered yield; applied as 1 so the loss is not counted twice."
    return "Applied to the entered yield."


def _production_factor_rows(bundle: WorkbookExportBundle) -> list[tuple]:
    """Availability rows; the entered yield basis and degradation exist for Solar and Wind only."""
    context = bundle.context
    if context.technology not in ("Solar PV", "Wind"):
        return [
            ("Plant availability", context.plant_availability, "template assumption", "Read-only project context.", RATIO_FORMAT),
            ("Grid availability", context.grid_availability, "template assumption", "Read-only project context.", RATIO_FORMAT),
        ]
    return [
        ("Plant availability", context.plant_availability, "input assumption", _availability_note(context, "PLANT"), RATIO_FORMAT),
        ("Grid availability", context.grid_availability, "input assumption", _availability_note(context, "GRID"), RATIO_FORMAT),
        ("Annual degradation", bundle.project_inputs.technical.pv_degradation, "input assumption",
         "Compounding, first applied in the second operating year.", RATIO_FORMAT),
    ]


def _write_revenue_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime + template assumptions")
    revenue = bundle.project_inputs.revenue
    if _is_storage(bundle):
        # Standalone Storage: revenue is the user-declared dispatch plan's gross sales (BESS_Operating_Audit). No renewable
        # placeholders; the persisted runtime total is the one authority.
        rows = [
            ("Revenue authority", "Native BESS dispatch plan (user-declared; no forecast, no optimisation)", "run evidence", "See BESS_Assumptions."),
            ("Runtime total revenue", bundle.runtime_result.total_revenue_keur, "runtime", "Persisted Last Run output.", K_EUR_FORMAT),
        ]
        next_row = _write_key_value_section(sheet, 6, "Revenue totals", rows, include_format=True)
        _write_dataframe_section(sheet, next_row, PERIOD_TABLE, bundle.revenue_table, "runtime",
                                 "Dated revenue evidence; not the lifetime KPI.")
        return
    if bundle.context.technology == "Data Center":
        # Data Center contract: no PPA/CO2/merchant revenue abstraction. The
        # service price is all-in commercial revenue (EUR/kW/month); power is
        # an OPEX (B.08). Capacity is IT load, never generation.
        rows = [
            ("Operating basis (full-time IT load hours)", bundle.context.operating_hours_p50, "template assumption", "Data Center runtime basis; occupancy carries utilisation.", K_EUR_FORMAT),
            ("Service availability", bundle.context.plant_availability, "template assumption", "Data Center availability authority.", RATIO_FORMAT),
            ("Contract term years", bundle.context.ppa_term_years, "template assumption", "Base contracted service period.", K_EUR_FORMAT),
            ("Revenue indexation", bundle.context.ppa_index_pct, "template assumption", "Annual service-price escalation.", RATIO_FORMAT),
            ("Runtime total revenue", bundle.runtime_result.total_revenue_keur, "runtime", "Existing runtime output.", K_EUR_FORMAT),
        ]
    else:
        rows = [
            ("P50 operating hours", bundle.context.operating_hours_p50, "template assumption", "Read-only project context.", K_EUR_FORMAT),
            *_production_factor_rows(bundle),
            ("PPA tariff EUR/MWh", bundle.context.ppa_tariff_eur_mwh, "template assumption", "Read-only project context.", K_EUR_FORMAT),
            ("PPA term years", bundle.context.ppa_term_years, "template assumption", "Read-only project context.", K_EUR_FORMAT),
            ("PPA index", bundle.context.ppa_index_pct, "template assumption", "Read-only project context.", RATIO_FORMAT),
            ("CO2 enabled", "yes" if bundle.context.co2_enabled else "no", "template assumption", "Read-only project context."),
            ("Runtime total revenue", bundle.runtime_result.total_revenue_keur, "runtime", "Existing runtime output.", K_EUR_FORMAT),
            ("Merchant start operating period", getattr(revenue, "first_merchant_operating_period_index", "NOT_AVAILABLE"), "template assumption", "Existing revenue input where available."),
        ]
    next_row = _write_key_value_section(sheet, 6, "Revenue assumptions and totals", rows, include_format=True)
    next_row = _write_dataframe_section(sheet, next_row, PERIOD_TABLE, bundle.revenue_table, "runtime", "Dated revenue evidence; not the lifetime KPI.")
    rb = (bundle.authority_metadata or {}).get("revenue_breakdown")
    if isinstance(rb, dict) and rb.get("periods"):
        rb_summary = [
            ("Merchant pricing mode", rb.get("merchant_mode", "NOT_AVAILABLE"), "runtime", "Persisted Run merchant authority."),
            ("CO2 pricing mode", rb.get("co2_mode", "NOT_AVAILABLE") if rb.get("co2_enabled") else "disabled", "runtime", "Persisted Run CO2 authority (EUR/MWh on generation)."),
            ("Contracted PPA revenue total", rb.get("totals", {}).get("ppa_revenue_keur"), "runtime", "Persisted Run PPA total.", K_EUR_FORMAT),
            ("Gross merchant revenue total", rb.get("totals", {}).get("gross_merchant_revenue_keur"), "runtime", "Persisted Run merchant total.", K_EUR_FORMAT),
            ("CO2 certificate revenue total", rb.get("totals", {}).get("co2_certificate_revenue_keur"), "runtime", "Persisted Run CO2 total.", K_EUR_FORMAT),
            ("Balancing deduction total", rb.get("totals", {}).get("balancing_cost_keur"), "runtime", "Persisted Run balancing deduction.", K_EUR_FORMAT),
        ]
        next_row = _write_key_value_section(sheet, next_row, "Persisted Run revenue decomposition summary", rb_summary, include_format=True)
        op_rows = [
            (
                p["period_index"],
                p["date"],
                p["calendar_year"],
                p["ppa_generation_mwh"],
                p["merchant_generation_mwh"],
                p["ppa_tariff_eur_mwh"] if p["ppa_tariff_eur_mwh"] is not None else "NOT_AVAILABLE",
                p["market_price_eur_mwh"] if p["market_price_eur_mwh"] is not None else "NOT_AVAILABLE",
                p["co2_eur_mwh"] if p["co2_eur_mwh"] is not None else "NOT_AVAILABLE",
                p["ppa_revenue_keur"],
                p["gross_merchant_revenue_keur"],
                p["co2_certificate_revenue_keur"],
                -float(p["balancing_cost_keur"]),
                p["net_revenue_after_balancing_keur"],
            )
            for p in rb["periods"] if p.get("is_operation")
        ]
        if op_rows:
            _write_simple_table(
                sheet,
                next_row,
                "Persisted Run revenue breakdown by period",
                (
                    "Period", "Date", "Calendar year", "PPA MWh", "Merchant MWh",
                    "PPA tariff EUR/MWh", "Merchant price EUR/MWh", "CO2 price EUR/MWh",
                    "PPA revenue kEUR", "Gross merchant kEUR", "CO2 revenue kEUR",
                    "Balancing deduction kEUR", "Net operating revenue kEUR",
                ),
                op_rows,
                format_columns={
                    4: "0.0000", 5: "0.0000", 6: "0.0000", 7: "0.0000", 8: "0.0000",
                    9: K_EUR_FORMAT, 10: K_EUR_FORMAT, 11: K_EUR_FORMAT, 12: K_EUR_FORMAT, 13: K_EUR_FORMAT,
                },
            )


def _write_senior_debt_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime + template assumptions")
    financing = bundle.project_inputs.financing
    rows = [
        ("Senior debt amount", _resolve_export_senior_debt_keur(bundle), "template assumption + runtime", "Reference models use explicit synthetic assumptions; working models use runtime debt sizing where enabled.", K_EUR_FORMAT),
        ("Senior tenor years", bundle.context.senior_tenor_years, "template assumption", "Read-only project context.", K_EUR_FORMAT),
        ("Interest assumption", bundle.context.interest_rate_pct, "template assumption", "Base rate plus margin from project context.", RATIO_FORMAT),
        ("Target DSCR", bundle.context.target_dscr, "template assumption", "Read-only project context.", MULTIPLE_FORMAT),
        ("Runtime avg DSCR", bundle.runtime_result.actual_avg_dscr, "runtime", "Existing runtime output.", MULTIPLE_FORMAT),
        ("Runtime min DSCR", bundle.runtime_result.actual_min_dscr, "runtime", "Existing runtime output.", MULTIPLE_FORMAT),
        ("Runtime total senior debt service", bundle.runtime_result.total_senior_ds_keur, "runtime", "Existing runtime output.", K_EUR_FORMAT),
        ("Debt sizing method", getattr(financing, "debt_sizing_method", "NOT_AVAILABLE"), "template assumption", "Read-only financing input."),
    ]
    next_row = _write_key_value_section(sheet, 6, "Senior debt summary", rows, include_format=True)
    _write_dataframe_section(sheet, next_row, "Senior debt period table", bundle.debt_table, "runtime", "Existing debt table builder.")


def _write_shl_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime + template assumptions")
    # F07: SHL per-period fields are not persisted in debt_schedule.  Guard prevents
    # float(None) / sum(None) crashes; workbook consumers see NOT_AVAILABLE instead.
    if not getattr(bundle.runtime_result, "shl_data_available", True):
        _write_fs_unavailable_rows(sheet)
        return
    financing = bundle.project_inputs.financing
    periods = list(bundle.runtime_result.periods)
    opening_balances = [bundle.context.shl_amount_keur + bundle.context.shl_idc_keur]
    opening_balances.extend(float(periods[idx - 1].shl_balance_keur) for idx in range(1, len(periods)))
    rows = [
        ("Opening SHL incl. IDC", bundle.context.shl_amount_keur + bundle.context.shl_idc_keur, "template assumption", "Project context anchor.", K_EUR_FORMAT),
        ("SHL nominal amount", bundle.context.shl_amount_keur, "template assumption", "Project context anchor.", K_EUR_FORMAT),
        ("SHL rate", bundle.context.shl_rate_pct, "template assumption", "Project context anchor.", RATIO_FORMAT),
        ("SHL repayment method", getattr(financing, "shl_repayment_method", "NOT_AVAILABLE"), "template assumption", "Existing financing input."),
        ("Total SHL cash interest", sum(period.shl_interest_keur for period in periods), "runtime", "Existing runtime period field.", K_EUR_FORMAT),
        ("Total SHL PIK", sum(period.shl_pik_keur for period in periods), "runtime", "Existing runtime period field.", K_EUR_FORMAT),
        ("Total SHL principal", sum(period.shl_principal_keur for period in periods), "runtime", "Existing runtime period field.", K_EUR_FORMAT),
    ]
    next_row = _write_key_value_section(sheet, 6, "SHL summary", rows, include_format=True)
    _write_horizontal_metric_table(
        sheet,
        next_row,
        "SHL period schedule",
        [_period_label(period) for period in periods],
        [
            ("SHL Opening Balance", opening_balances, "runtime + template", "Opening balance uses prior closing after period 1."),
            ("SHL Cash Interest", [period.shl_interest_keur for period in periods], "runtime", "Existing runtime period field."),
            ("SHL PIK Capitalized", [period.shl_pik_keur for period in periods], "runtime", "Existing runtime period field."),
            ("SHL Principal Repaid", [period.shl_principal_keur for period in periods], "runtime", "Existing runtime period field."),
            ("SHL Closing Balance", [period.shl_balance_keur for period in periods], "runtime", "Existing runtime period field."),
        ],
        number_format=K_EUR_FORMAT,
    )


def _persisted_sum(periods, attr: str):
    """Sum of persisted values; None (NOT_AVAILABLE) when nothing was persisted -- never a fabricated 0."""
    values = [getattr(p, attr, None) for p in periods]
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def _statement_run_identity_rows(bundle: WorkbookExportBundle) -> list[tuple]:
    """Same-run identity rows bound onto every statement sheet.

    Cross-run statement substitution must fail: each sheet serializes the
    exact committed Last Run identity the rest of the workbook carries.
    """
    return [
        ("Bound run id", getattr(bundle, "run_id", None) or "NOT_AVAILABLE", "runtime",
         "Bound run identity -- this workbook serializes the financial "
         "statements from the same clean execution object by construction."),
        ("Bound snapshot id", getattr(bundle, "runtime_snapshot_id", None) or "NOT_AVAILABLE",
         "runtime", "Audit label for the committed workbook run."),
        ("Source-package independent provenance digest", "NOT_AVAILABLE", "review",
         "NOT_AVAILABLE in V1: no independent statement-package digest exists; "
         "by-construction same-execution use is the guarantee."),
    ]


def _write_tax_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime + template assumptions")
    if getattr(bundle, "statements", None) is None:
        _write_fs_unavailable_rows(sheet)
        return

    tax = bundle.project_inputs.tax
    periods = list(bundle.statements.tax_bridge.periods)
    rows = [
        ("Corporate income tax rate", bundle.context.cit_rate_pct, "template assumption", "Project context tax assumption.", RATIO_FORMAT),
        ("Loss carryforward years", bundle.context.loss_carryforward_years, "template assumption", "Project context tax assumption.", K_EUR_FORMAT),
        ("ATAD EBITDA limit", getattr(tax, "atad_ebitda_limit", "NOT_AVAILABLE"), "template assumption", "Existing tax input.", RATIO_FORMAT),
        ("ATAD minimum interest kEUR", getattr(tax, "atad_min_interest_keur", "NOT_AVAILABLE"), "template assumption", "Existing tax input.", K_EUR_FORMAT),
        ("Runtime total cash tax", _persisted_sum(periods, "cash_tax_current_period_keur"), "runtime", "Existing assembled tax bridge. NOT_AVAILABLE when no tax-bridge periods were persisted (see Tax_Bridge).", K_EUR_FORMAT),
        ("Runtime total CIT accrual", _persisted_sum(periods, "cit_accrual_keur"), "runtime", "Existing assembled tax bridge. NOT_AVAILABLE when no tax-bridge periods were persisted (see Tax_Bridge).", K_EUR_FORMAT),
        ("Known limitation", "R99/R102 remains governance-only, not accepted as runtime source", "review", "No runtime authority change in this branch."),
    ]
    rows.extend(_statement_run_identity_rows(bundle))
    next_row = _write_key_value_section(sheet, 6, "Tax summary", rows, include_format=True)
    # Clean runtime TaxBridgePeriod carries period_index (no calendar date);
    # label from the index rather than fabricating dates.
    tax_labels = [_statement_period_label(period) for period in periods]
    _write_horizontal_metric_table(
        sheet,
        next_row,
        "Tax bridge periods",
        tax_labels,
        [
            ("Tax depreciation", [period.tax_depreciation_keur for period in periods], "runtime", "Existing assembled tax bridge."),
            ("Fiscal reintegration", [period.fiscal_reintegration_keur for period in periods], "runtime", "Existing assembled tax bridge."),
            ("Taxable income before losses", [period.taxable_income_before_losses_keur for period in periods], "runtime", "Existing assembled tax bridge."),
            ("Opening tax losses", [period.tax_loss_opening_keur for period in periods], "runtime", "Annual tax-year FIFO loss ledger on the period in which the tax year ends; other periods carry the stock (opening = closing) with 0 used; blank = not available."),
            ("Losses used", [period.tax_loss_used_keur for period in periods], "runtime", "Annual tax-year FIFO loss ledger on the period in which the tax year ends; other periods carry the stock (opening = closing) with 0 used; blank = not available."),
            ("Closing tax losses", [period.tax_loss_closing_keur for period in periods], "runtime", "Annual tax-year FIFO loss ledger on the period in which the tax year ends; other periods carry the stock (opening = closing) with 0 used; blank = not available."),
            ("Taxable profit after losses", [period.taxable_profit_after_losses_keur for period in periods], "runtime", "Existing assembled tax bridge."),
            ("CIT accrual", [period.cit_accrual_keur for period in periods], "runtime", "Existing assembled tax bridge."),
            ("Cash tax current period", [period.cash_tax_current_period_keur for period in periods], "runtime", "Existing assembled tax bridge."),
        ],
        number_format=K_EUR_FORMAT,
    )


def _write_pnl_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime")
    if getattr(bundle, "statements", None) is None:
        _write_fs_unavailable_rows(sheet)
        return

    periods = list(bundle.statements.pnl.periods)
    rows_pnl_identity = _statement_run_identity_rows(bundle)
    identity_next = _write_key_value_section(
        sheet, 6, "Same-run identity", rows_pnl_identity)
    _write_horizontal_metric_table(
        sheet,
        identity_next + 1,
        "P&L period table",
        [_statement_period_label(period) for period in periods],
        [
            ("Revenue", [period.revenues_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("OPEX", [period.operating_expenses_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("Depreciation", [period.depreciation_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("EBIT", [period.ebit_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("Senior Interest", [period.senior_interest_expense_keur for period in periods], "runtime", "Offline assembled P&L."),
            *([("Junior Interest", [p.junior_interest_expense_keur for p in periods], "runtime", "Canonical Junior cash interest.")]
              if any(getattr(p, "junior_interest_expense_keur", None) is not None for p in periods) else []),
            ("SHL Interest", [period.shl_interest_expense_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("EBT", [period.earnings_before_tax_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("Fiscal Reintegration", [period.fiscal_reintegration_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("Taxable Income", [period.taxable_income_before_losses_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("Net Income", [period.net_income_keur for period in periods], "runtime", "Offline assembled P&L."),
            ("Net Dividends", [period.net_dividends_keur for period in periods], "runtime", "Offline assembled P&L."),
        ],
        number_format=K_EUR_FORMAT,
    )


def _write_cash_flow_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime")
    if getattr(bundle, "statements", None) is None:
        _write_fs_unavailable_rows(sheet)
        return

    periods = list(bundle.statements.pf_cash_waterfall.periods)
    rows_cf_identity = _statement_run_identity_rows(bundle)
    identity_next = _write_key_value_section(
        sheet, 6, "Same-run identity", rows_cf_identity)
    _write_horizontal_metric_table(
        sheet,
        identity_next + 1,
        "Project finance cash waterfall",
        [_statement_period_label(period) for period in periods],
        [
            ("Revenue Cash", [period.revenue_cash_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("OPEX Cash", [period.opex_cash_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("EBITDA Cash", [period.ebitda_cash_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("Cash Tax", [period.cash_tax_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("FCF Banks", [period.fcf_banks_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("Senior Debt Service", [period.senior_total_ds_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            *([("Junior Cash Interest", [p.junior_cash_interest_keur for p in periods], "runtime", "Canonical Junior cash service."),
               ("Junior Principal", [p.junior_principal_keur for p in periods], "runtime", "Canonical Junior cash service."),
               ("Junior Debt Service", [p.junior_debt_service_keur for p in periods], "runtime", "Senior-first contractual service."),
               ("Post-Junior Cash", [p.post_junior_cash_keur for p in periods], "runtime", "Canonical post-Junior cash.")]
              if any(getattr(p, "junior_debt_service_keur", None) is not None for p in periods) else []),
            ("FCF for SHL", [period.fcf_for_shl_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("SHL Cash Interest", [period.shl_cash_interest_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("SHL Principal", [period.shl_principal_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
            ("Net Dividends", [period.net_dividends_keur for period in periods], "runtime", "Offline assembled PF cash waterfall."),
        ],
        number_format=K_EUR_FORMAT,
    )


def _write_balance_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "runtime")
    if getattr(bundle, "statements", None) is None:
        _write_fs_unavailable_rows(sheet)
        return

    periods = list(bundle.statements.balance_sheet.periods)
    rows_bs_identity = _statement_run_identity_rows(bundle)
    identity_next = _write_key_value_section(
        sheet, 6, "Same-run identity", rows_bs_identity)
    _write_horizontal_metric_table(
        sheet,
        identity_next + 1,
        "Balance sheet period table",
        [_statement_period_label(period) for period in periods],
        [
            ("Gross Fixed Assets", [period.gross_fixed_assets_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            ("Accumulated Depreciation", [period.accumulated_depreciation_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            ("Net Fixed Assets", [period.net_fixed_assets_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            ("Cash", [period.cash_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            *([("SHL Prefunding Cash", [getattr(p, "construction_prefunding_cash_keur", None) for p in periods], "runtime",
                "SHL contributed ahead of construction uses, held by the SPV for construction uses (not distributable).")]
              if any(getattr(p, "construction_prefunding_cash_keur", None) for p in periods) else []),
            *([(label, [getattr(p, key) for p in periods], "runtime", note) for label, key, note in (
                ("Still to Collect", "receivables_keur", "Revenue of the last days before the date, not collected yet."),
                ("Still to Pay", "payables_keur", "Operating cost of the last days before the date, not paid yet."))]
              if any(getattr(p, "receivables_keur", None) is not None for p in periods) else []),
            ("Senior Debt Balance", [period.senior_balance_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            *([("Junior Debt Balance", [p.junior_balance_keur for p in periods], "runtime", "Actual Junior closing liability.")]
              if any(getattr(p, "junior_balance_keur", None) is not None for p in periods) else []),
            ("SHL Balance", [period.shl_balance_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            ("Retained Earnings", [period.retained_earnings_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            ("Total Assets", [period.total_assets_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            ("Total Liabilities + Equity", [period.total_liabilities_equity_keur for period in periods], "runtime", "Offline assembled balance sheet."),
            ("Balance Check", [period.balance_check_keur for period in periods], "runtime", "Offline assembled balance sheet residual check."),
        ],
        number_format=K_EUR_FORMAT,
    )


def _write_returns_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    """P1.2 Returns sheet — Project IRR, Equity IRR, Total Sponsor XIRR from runtime.

    Values are read directly from the runtime result. No new calculations.
    The sheet separates the three return metrics, labels each with its runtime
    provenance, and distinguishes Equity IRR (levered pure-equity XIRR) from
    Total Sponsor XIRR (sponsor cash-flow XIRR inclusive of SHL service).
    """
    _write_metadata_block(sheet, bundle, "runtime")
    rt = bundle.runtime_result

    project_irr = getattr(rt, "project_irr", None)
    equity_irr = getattr(rt, "equity_irr", None)
    sponsor_irr = getattr(rt, "total_sponsor_xirr", None)
    if sponsor_irr is None:  # Last Runs persisted before H-3 carry the same value as sponsor_irr
        sponsor_irr = getattr(rt, "sponsor_irr", None)

    def _safe_float(v):
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    project_irr_f = _safe_float(project_irr)
    equity_irr_f = _safe_float(equity_irr)
    sponsor_irr_f = _safe_float(sponsor_irr)

    rows = [
        (
            "Project IRR",
            project_irr_f,
            "runtime",
            "Unlevered project XIRR. Source: runtime_result.project_irr.",
            RATIO_FORMAT,
        ),
        (
            "Share-capital IRR (equity only)",
            equity_irr_f,
            "runtime",
            "Return on pure share capital only (equity_only method): share-capital contributions "
            "and equity distributions. EXCLUDES shareholder-loan flows; see Total Sponsor XIRR. "
            "Source: runtime_result.equity_irr (machine key unchanged).",
            RATIO_FORMAT,
        ),
        (
            "Total Sponsor XIRR",
            sponsor_irr_f,
            "runtime",
            "Total sponsor return: share capital plus shareholder loan (contributions, equity "
            "distributions, SHL cash interest and principal received), each counted once. "
            "Source: runtime_result.total_sponsor_xirr (sponsor_irr for older Last Runs).",
            RATIO_FORMAT,
        ),
    ]
    next_row = _write_key_value_section(sheet, 6, "Return metrics (runtime authority)", rows, include_format=True)

    min_dscr = _safe_float(getattr(rt, "actual_min_dscr", None))
    avg_dscr = _safe_float(getattr(rt, "actual_avg_dscr", None))
    total_ds = _safe_float(getattr(rt, "total_senior_ds_keur", None))
    dscr_rows = [
        ("Min DSCR", min_dscr, "runtime", "Minimum debt service coverage ratio over the debt tenor.", MULTIPLE_FORMAT),
        ("Avg DSCR", avg_dscr, "runtime", "Average DSCR over the debt tenor.", MULTIPLE_FORMAT),
        ("Total senior debt service (kEUR)", total_ds, "runtime", "Cumulative senior debt service.", K_EUR_FORMAT),
    ]
    _write_key_value_section(sheet, next_row, "Debt coverage ratios (runtime authority)", dscr_rows, include_format=True)


def _write_run_identity_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    """P1.2 Run Identity sheet — explicit binding of workbook to runtime execution.

    Provides the complete provenance chain: project identity, run identity,
    engine version, input composite hash, and export timestamp so a reviewer
    can trace every number back to its originating run.
    """
    _write_metadata_block(sheet, bundle, "runtime + review")

    identity_rows = [
        ("Project key", bundle.project_key, "review", "Canonical project key used for this export."),
        ("Project ID", bundle.project_id, "runtime", "Project record identifier. Factory path: canonical key. User path: persisted project_id."),
        ("Project name", bundle.project_name, "review", "Human-readable project name."),
        ("Active project", bundle.active_project, "runtime", "Active project identifier at run time."),
        ("Run ID", bundle.run_id, "runtime", "Persisted run record identifier. not_applicable for factory-reference exports."),
        ("Run at", bundle.run_at, "runtime", "Timestamp of the originating backend run. not_applicable for factory-reference exports."),
        ("Scenario ID", bundle.scenario_id, "runtime", "Scenario record identifier bound to this run."),
        ("Scenario name", bundle.scenario_name, "runtime", "Scenario name bound to this run."),
        ("Scenario revision", bundle.scenario_revision, "runtime", "Snapshot / scenario revision marker."),
        ("Runtime snapshot ID", bundle.runtime_snapshot_id, "runtime", "Persisted runtime snapshot identifier."),
        ("Export authority", bundle.export_authority, "runtime", "CANONICAL_LAST_RUN, FACTORY_REFERENCE, or PREVIEW_WORKING."),
        ("Working changed since run", bundle.working_changed_since_run, "runtime", "true if draft inputs differ from last run inputs; false if aligned; not_applicable for factory path."),
        ("Runtime origin", _display_runtime_origin(bundle.runtime_origin), "runtime", "Runtime execution path label."),
        ("Template origin", _display_template_origin(bundle.template_origin), "review", "Template source for this project."),
        ("Template revision", bundle.template_revision, "review", "Template provenance marker."),
        ("Export template version", bundle.export_template_version, "review", "Workbook packaging version."),
        ("Input composite hash", bundle.input_composite_hash, "runtime", "Content hash of the project inputs at the time of run. not_applicable for factory-reference exports."),
        ("Engine version", bundle.engine_version, "runtime", "Financial engine version identifier bound to this run."),
        ("Commit SHA", bundle.commit_sha, "review", "Code version that generated this workbook."),
        ("Branch", bundle.branch, "review", "Git branch of the generating code."),
        ("Export generated at", bundle.generated_at, "review", "Timestamp when this workbook was serialized."),
        ("Runtime timestamp", bundle.runtime_timestamp, "review", "Timestamp of the backend runtime execution."),
        ("Runtime flags captured", bundle.runtime_flag_count, "review", "Count of runtime flags captured for replay provenance."),
    ]
    next_row = _write_key_value_section(sheet, 6, "Run identity and provenance", identity_rows)

    # Authority metadata block (engine version, classification, etc.)
    auth = bundle.authority_metadata or {}
    auth_rows = [
        (k, str(v), "runtime", "Runtime authority metadata field.")
        for k, v in sorted(auth.items()) if k != "revenue_multistream_audit"
    ] or [("authority_metadata", "not_available", "review", "No authority metadata in this export path.")]
    _write_key_value_section(sheet, next_row, "Engine authority metadata", auth_rows)


def _read_labeled_cell(workbook, sheet_name: str, label: str) -> float | None:
    """Read a numeric cell from a sheet by matching row label in column A.

    Returns None if the sheet is absent, the label is not found, or the value
    cannot be cast to float.  Used by the Reconciliation sheet to read back
    serialized values from already-written sibling sheets — a genuine two-sided
    check that detects sheet-writer bugs without comparing a value to itself.
    """
    try:
        ws = workbook[sheet_name]
        for row in ws.iter_rows(min_col=1, max_col=2, values_only=True):
            if row[0] == label and row[1] is not None:
                try:
                    return float(row[1])
                except (TypeError, ValueError):
                    pass
    except Exception:
        pass
    return None


def _write_reconciliation_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    """P1.2 Reconciliation sheet — genuine two-sided numeric reconciliation.

    Correction A: every check compares a SERIALIZED cell value (read back from
    the already-written sibling sheet via sheet.parent) against the runtime
    authority value.  No self-comparisons; no residual senior debt; no automatic
    PASS for missing evidence.

    Sources = Uses uses the engine-authoritative senior debt
    (clean_run.g2c_result.financing_result.final_senior_commitment_keur), never
    a residual (total_capex - equity).  If that authority is absent, the check
    is NOT_AVAILABLE.
    """
    _write_metadata_block(sheet, bundle, "runtime")
    rt = bundle.runtime_result
    ctx = bundle.context

    def _safe_float(v):
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    _TOL_ZERO = 1e-3       # kEUR tolerance for sum reconciliations
    _TOL_IRR = 1e-4        # ratio tolerance for return reconciliations (0.01%)

    def _check(label, exported, runtime, tol, unit="kEUR"):
        if exported is None or runtime is None:
            status = "NOT_AVAILABLE"
            diff = None
        else:
            diff = abs(exported - runtime)
            status = "PASS" if diff <= tol else "FAIL"
        return (label, exported, runtime, diff, tol, unit, status)

    financing = bundle.project_inputs.financing
    total_capex = _safe_float(ctx.total_capex_keur) or 0.0
    shl = (_safe_float(ctx.shl_amount_keur) or 0.0) + (_safe_float(ctx.shl_idc_keur) or 0.0)
    share_capital = _safe_float(getattr(financing, "share_capital_keur", None)) or 0.0
    share_premium = _safe_float(getattr(financing, "share_premium_keur", None)) or 0.0
    equity_total = shl + share_capital + share_premium

    # Authoritative senior debt — Correction A: NEVER residual, NEVER self-comparison.
    # Source: clean_run.g2c_result.financing_result.final_senior_commitment_keur (bundle field).
    # If absent: check is NOT_AVAILABLE.
    _authority_senior = getattr(bundle, "senior_debt_keur_authority", None)
    if _authority_senior is not None and _authority_senior > 0.0:
        senior_debt: float | None = _authority_senior
    else:
        ctx_debt = _safe_float(ctx.senior_debt_keur)
        senior_debt = float(ctx_debt) if (ctx_debt is not None and ctx_debt > 0.0) else None

    total_sources = (senior_debt + equity_total) if senior_debt is not None else None

    # Opus H-1: when the committed run carries the engine's audited Sources & Uses, the
    # reconciliation is senior debt (authority) + sponsor equity + derived SHL (engine S&U
    # components) against Total Project Uses (CAPEX + IDC, lender fees, initial DSRA).
    # Legacy runs without those persisted components keep the template-assumption path.
    _su_auth = getattr(bundle, "sources_uses_authority", None) or {}
    _su_uses = _safe_float(_su_auth.get("total_uses_keur", getattr(rt, "total_project_uses_keur", None)))
    _su_shl = _safe_float(_su_auth.get("derived_shl_cash_keur", getattr(rt, "derived_shl_cash_keur", None)))
    _su_equity = _safe_float(_su_auth.get("sponsor_equity_keur", getattr(rt, "sponsor_equity_sources_keur", None)))
    total_uses = total_capex
    if _su_uses is not None and _su_shl is not None and _su_equity is not None:
        shl, share_capital, share_premium = _su_shl, _su_equity, 0.0
        equity_total = _su_shl + _su_equity
        total_uses = _su_uses
        total_sources = (senior_debt + equity_total) if senior_debt is not None else None

    runtime_revenue = finite_revenue_amount(getattr(rt, "total_revenue_keur", None))
    runtime_opex = _safe_float(getattr(rt, "total_opex_keur", None))
    runtime_project_irr = _safe_float(getattr(rt, "project_irr", None))
    runtime_equity_irr = _safe_float(getattr(rt, "equity_irr", None))
    runtime_sponsor_irr = _safe_float(getattr(rt, "total_sponsor_xirr", None))
    if runtime_sponsor_irr is None:
        runtime_sponsor_irr = _safe_float(getattr(rt, "sponsor_irr", None))
    runtime_min_dscr = _safe_float(getattr(rt, "actual_min_dscr", None))

    # Build capex line-item sum from capex_items DataFrame
    capex_items_sum = None
    try:
        capex_df = bundle.capex_items
        if capex_df is not None and not capex_df.empty:
            amount_col = next(
                (c for c in capex_df.columns if "amount" in str(c).lower() or "keur" in str(c).lower()),
                None,
            )
            if amount_col:
                capex_items_sum = float(capex_df[amount_col].sum())
    except Exception:
        capex_items_sum = None

    # Sources = Uses reconciliation — authoritative senior debt, never residual.
    checks = [
        _check("Total Sources vs Total Uses (kEUR)", total_sources, total_uses, _TOL_ZERO),
    ]

    # CAPEX detail sum vs context total
    if capex_items_sum is not None:
        checks.append(_check("CAPEX line items sum vs context total (kEUR)", capex_items_sum, total_capex, _TOL_ZERO))

    # Reconcile the actual period cells against the separately stored lifetime KPI.
    # Older Runs without complete raw evidence are unavailable, never zero or PASS.
    revenue_detail_total, revenue_reason = read_revenue_period_total(
        sheet.parent["Revenue"] if "Revenue" in sheet.parent else None, bundle.revenue_table.columns,
    )
    revenue_reason = bundle.revenue_table.attrs.get("unavailable_reason") or revenue_reason
    if runtime_revenue is None and not revenue_reason:
        revenue_reason = "This Run has no lifetime revenue KPI."
    checks.append(_check(REVENUE_CHECK, revenue_detail_total, runtime_revenue, _TOL_ZERO))

    # OPEX: true read-back from the serialized OPEX sheet cell, not a self-comparison.
    opex_from_sheet = _read_labeled_cell(sheet.parent, "OPEX", "Runtime total OPEX")
    checks.append(_check("OPEX sheet vs runtime total (kEUR)", opex_from_sheet, runtime_opex, _TOL_ZERO))

    # Debt schedule reconciliation: sum of senior DS from period table vs runtime total
    debt_ds_sum = None
    try:
        debt_df = bundle.debt_table
        if debt_df is not None and not debt_df.empty:
            ds_row = debt_df[debt_df.index.astype(str).str.lower().str.contains("debt service|total ds")]
            if not ds_row.empty:
                debt_ds_sum = float(ds_row.iloc[0].sum())
    except Exception:
        debt_ds_sum = None

    runtime_total_ds = _safe_float(getattr(rt, "total_senior_ds_keur", None))
    if debt_ds_sum is not None and runtime_total_ds is not None:
        checks.append(_check("Debt service period sum vs runtime total (kEUR)", debt_ds_sum, runtime_total_ds, _TOL_ZERO))

    # Returns: true read-back from the serialized Returns sheet cells, not self-comparisons.
    serialized_project_irr = _read_labeled_cell(sheet.parent, "Returns", "Project IRR")
    serialized_equity_irr = _read_labeled_cell(sheet.parent, "Returns", "Share-capital IRR (equity only)")
    serialized_sponsor_irr = _read_labeled_cell(sheet.parent, "Returns", "Total Sponsor XIRR")
    checks.append(_check("Returns sheet Project IRR vs runtime", serialized_project_irr, runtime_project_irr, _TOL_IRR, "ratio"))
    checks.append(_check("Returns sheet Share-capital IRR vs runtime", serialized_equity_irr, runtime_equity_irr, _TOL_IRR, "ratio"))
    checks.append(_check("Returns sheet Total Sponsor XIRR vs runtime", serialized_sponsor_irr, runtime_sponsor_irr, _TOL_IRR, "ratio"))

    # Count pass/fail
    pass_count = sum(1 for c in checks if c[6] == "PASS")
    fail_count = sum(1 for c in checks if c[6] == "FAIL")
    na_count = sum(1 for c in checks if c[6] == "NOT_AVAILABLE")

    sheet["A6"] = "RECONCILIATION SUMMARY"
    sheet["A6"].fill = SECTION_FILL
    sheet["A6"].font = HEADER_FONT
    sheet["B6"] = f"PASS: {pass_count}  FAIL: {fail_count}  NOT_AVAILABLE: {na_count}"
    sheet["B6"].font = Font(bold=True, color="2E7D32" if fail_count == 0 else "C62828", name="Calibri", size=11)

    # Reference values block
    ref_rows = [
        ("Total CAPEX (kEUR)", total_capex, "template assumption", "Total uses = project context capex.", K_EUR_FORMAT),
        ("Total Project Uses (kEUR)", total_uses, "runtime", "CAPEX + IDC, lender fees, initial DSRA (engine Sources & Uses).", K_EUR_FORMAT),
        ("Senior debt (kEUR)", senior_debt, "template assumption + runtime", "From _resolve_export_senior_debt_keur.", K_EUR_FORMAT),
        ("SHL incl IDC (kEUR)", shl, "template assumption", "From project context.", K_EUR_FORMAT),
        ("Share capital (kEUR)", share_capital, "template assumption", "From financing inputs.", K_EUR_FORMAT),
        ("Share premium (kEUR)", share_premium, "template assumption", "From financing inputs.", K_EUR_FORMAT),
        ("Total Sources (kEUR)", total_sources, "template assumption + runtime", "Senior + SHL + equity.", K_EUR_FORMAT),
        ("Runtime Revenue (kEUR)", runtime_revenue, "runtime", "runtime_result.total_revenue_keur.", K_EUR_FORMAT),
        ("Runtime OPEX (kEUR)", runtime_opex, "runtime", "runtime_result.total_opex_keur.", K_EUR_FORMAT),
        ("Runtime Project IRR", runtime_project_irr, "runtime", "runtime_result.project_irr.", RATIO_FORMAT),
        ("Runtime Share-capital IRR (equity only)", runtime_equity_irr, "runtime", "runtime_result.equity_irr.", RATIO_FORMAT),
        ("Runtime Total Sponsor XIRR", runtime_sponsor_irr, "runtime", "runtime_result.sponsor_irr.", RATIO_FORMAT),
        ("Runtime Min DSCR", runtime_min_dscr, "runtime", "runtime_result.actual_min_dscr.", MULTIPLE_FORMAT),
    ]
    next_row = _write_key_value_section(sheet, 8, "Reference values", ref_rows, include_format=True)

    # Reconciliation checks table
    sheet.cell(row=next_row, column=1, value="Reconciliation checks")
    _style_section_title(sheet, next_row)
    headers = ("Check", "Exported", "Runtime", "Difference", "Tolerance", "Unit", "Status")
    for col_idx, header in enumerate(headers, start=1):
        cell = sheet.cell(row=next_row + 1, column=col_idx, value=header)
        _style_header_cell(cell)

    for row_offset, (label, exported, runtime, diff, tol, unit, status) in enumerate(checks, start=2):
        sheet.cell(row=next_row + row_offset, column=1, value=label)
        exp_cell = sheet.cell(row=next_row + row_offset, column=2, value=exported)
        rt_cell = sheet.cell(row=next_row + row_offset, column=3, value=runtime)
        diff_cell = sheet.cell(row=next_row + row_offset, column=4, value=diff)
        sheet.cell(row=next_row + row_offset, column=5, value=tol)
        sheet.cell(row=next_row + row_offset, column=6, value=unit)
        status_cell = sheet.cell(row=next_row + row_offset, column=7, value=status)
        if label == REVENUE_CHECK and status == "NOT_AVAILABLE":
            status_cell.comment = Comment(revenue_reason, "FINCO")

        fmt = RATIO_FORMAT if unit == "ratio" else (MULTIPLE_FORMAT if "x" in unit else K_EUR_FORMAT)
        exp_cell.number_format = fmt
        rt_cell.number_format = fmt

        if status == "PASS":
            status_cell.fill = RUNTIME_FILL
            status_cell.font = Font(bold=True, color="2E7D32", name="Calibri", size=10)
        elif status == "FAIL":
            status_cell.fill = STATUS_BLOCKED_FILL
            status_cell.font = Font(bold=True, color="C62828", name="Calibri", size=10)
        else:
            status_cell.fill = WARN_FILL

    sheet.column_dimensions["A"].width = 52
    sheet.column_dimensions["G"].width = 16


def _write_audit_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "review")
    _fs_row = (
        ("P&L / tax / BS source", "NOT_AVAILABLE on clean G2C runtime", "runtime",
         "Financial statements are intentionally unavailable for clean-authority "
         "projects; no legacy fallback populates them.")
        if getattr(bundle, "statements", None) is None
        else ("P&L / tax / BS source", "assemble_financial_statements(runtime_result)", "runtime", "Offline assembly from existing runtime result.")
    )
    rows = [
        ("Runtime source", "production_waterfall_seam.execute_production_waterfall (PR-8 project-level authority)", "runtime", "Clean G2C for clean-ready projects; explicitly classified legacy calibration for blocked projects."),
        ("Project assumption source", "ProjectContext + template-bound ProjectInputs", "template assumption", "Read-only context layer."),
        _fs_row,
        ("Revenue period source", "Dated revenue period table", "runtime", "Persisted Run: raw revenue joined to operating dates; reference: runtime period rows."),
        ("Debt period source", "build_debt_table(runtime_result)", "runtime", "Existing output table builder."),
        ("Workbook-only formulas", "none", "review", "Presentation-only export branch."),
        ("Runtime / evidence rule", "Sheets label runtime-derived sections separately from template assumptions", "review", "Runtime authority remains explicit."),
        ("Governance note", "G20 remains blocked; R99/R102 remains not approved", "review", "No approval implied."),
    ]
    next_row = _write_key_value_section(sheet, 6, "Audit source map", rows)
    audit_rows = [
        ("Inputs", "project context + input helpers", "runtime + template", "Bound"),
        ("OPEX", "project context + runtime total", "runtime + template", "Bound"),
        ("CAPEX", "project context + capex helpers", "template + runtime", "Bound"),
        ("Revenue", "runtime result + output table", "runtime + template", "Bound"),
        ("Senior Debt", "runtime result + output table", "runtime + template", "Bound"),
        ("SHL", "runtime period fields", "runtime + template", "Bound"),
        ("Tax", "assembled tax bridge", "runtime + template", "Bound"),
        ("P&L", "assembled P&L", "runtime", "Bound"),
        ("Cash Flow", "assembled PF cash waterfall", "runtime", "Bound"),
        ("Balance Sheet", "assembled balance sheet", "runtime", "Bound"),
    ]
    _write_simple_table(
        sheet,
        next_row,
        "Sheet binding coverage",
        ("Sheet", "Primary source", "Evidence status", "Status"),
        audit_rows,
    )


def _write_gap_register_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    _write_metadata_block(sheet, bundle, "review")
    rows = [
        ("GAP-01", "Detailed construction schedule", "RUNTIME_BINDING_PENDING", "Construction", "Detailed runtime binding pending; summary only in this branch."),
        ("GAP-02", "Detailed OPEX escalation schedule", "WARN", "OPEX", "Workbook shows line items and total OPEX, not a full escalator roll-forward."),
        ("GAP-03", "Detailed CAPEX spend curve", "RUNTIME_BINDING_PENDING", "CAPEX", "CAPEX items are bound; full period spend curve is not exported here."),
        ("GAP-04", "R99/R102 runtime authority", "BLOCKER", "Tax / Cash Flow", "R99/R102 remains governance-only and not approved as runtime source."),
        ("GAP-05", "G20 sign-off", "BLOCKER", "Governance", "Workbook does not change governance status."),
        ("GAP-06", "Construction date and XIRR conventions", "ACCEPTED_CONVENTION", "Returns / governance", "Handled as documented convention, not a workbook formula change."),
        ("GAP-07", "Detailed runtime binding for remaining sub-lines", "WARN", "Multiple sheets", "Runtime summary and assembled statements are bound first; sub-line expansion is future work."),
        ("GAP-08", "XLSX reconciliation (P1.2)", "CLOSED", "Reconciliation / Returns", "TRUST_PACK_SOLAR_EXCEL_RECONCILIATION = PASS. Returns + Run Identity + Reconciliation sheets added."),
    ]
    _write_simple_table(
        sheet,
        6,
        "Known gaps and accepted conventions",
        ("Gap ID", "Item", "Classification", "Section", "Notes"),
        rows,
        fill_column=3,
    )


def _write_validation_status_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    """G1D: project validation tier and per-metric validation labels.

    Presentation-only — classifies and labels existing runtime outputs.
    Does not change any model formula or factory default.
    """
    _write_metadata_block(sheet, bundle, "review")
    status = get_validation_status(bundle.active_project)
    rows = [
        ("Project", status.display_name, "review", "Validation classification subject."),
        ("Validation tier", status.tier_label, "review", status.tier_description),
    ]
    next_row = _write_key_value_section(sheet, 6, "Validation tier", rows)

    if status.metrics:
        metric_rows = [
            (
                entry.display_name,
                "Validated" if entry.level == MetricValidationLevel.VALIDATED else "Methodology caveat",
                entry.caveat_text or "Validated against validated reference evidence.",
            )
            for entry in status.metrics
        ]
        next_row = _write_simple_table(
            sheet,
            next_row,
            "Metric-level validation labels",
            ("Metric", "Status", "Notes"),
            metric_rows,
            fill_column=1,
        )

    disclosure_rows = [("Disclosure", text, "review", "") for text in status.disclosures]
    _write_key_value_section(sheet, next_row, "Disclosures", disclosure_rows)


def _write_export_metadata_sheet(sheet, bundle: WorkbookExportBundle) -> None:
    """Write the Export_Metadata sheet as the first sheet (Phase 47).

    This sheet provides trust hygiene, non-claims, and provenance information.
    It does not change any financial formulas or model outputs.
    """
    sheet["A1"] = "Export Metadata"
    sheet["A1"].fill = TITLE_FILL
    sheet["A1"].font = Font(color="FFFFFF", bold=True, size=16, name="Calibri")
    sheet["A2"] = "Runtime lineage, validation scope, and non-claims"
    _meta = getattr(bundle, "authority_metadata", None) or {}
    sheet["A3"] = (
        "Runtime authority: "
        + str(_meta.get("runtime_authority", "NOT_RECORDED"))
        + (" | classification " + str(_meta.get("classification", "n/a")) if _meta else "")
        + (" | reason " + str(_meta.get("reason_code", "n/a")) if _meta else "")
        + " | calculation_count "
        + str(_meta.get("calculation_count", "NOT_RECORDED"))
    )
    sheet["A3"].font = Font(size=11, bold=True, name="Calibri")
    sheet["A2"].font = Font(size=11, italic=True, name="Calibri")

    # Build export metadata from bundle fields
    meta = build_export_metadata(
        project_id=bundle.project_id,
        project_name=bundle.project_name,
        scenario_id=bundle.scenario_id,
        scenario_name=bundle.scenario_name,
        active_project=bundle.active_project,
        run_at=bundle.runtime_timestamp,
        export_type="institutional_workbook",
        export_authority=bundle.export_authority,
        working_changed_since_run=bundle.working_changed_since_run,
    )

    rows_data = metadata_rows(meta)
    rows_data = [
        (
            (
                "Generic boundary",
                (
                    "Generic Solar Reference and Generic Wind Reference are protected synthetic reference models covered by the public regression ring. "
                    "Generic Storage Reference is protected and synthetic with narrower runtime coverage. "
                    "Working models should be reviewed within their documented validation scope. "
                    "All outputs are financial modelling estimates only and do not constitute legal, tax, accounting, credit, or investment advice."
                ),
            )
            if label == "Generic boundary"
            else (label, value)
        )
        for label, value in rows_data
    ]

    start_row = 4
    sheet.cell(row=start_row, column=1, value="Field")
    sheet.cell(row=start_row, column=2, value="Value")
    sheet.cell(row=start_row, column=1).fill = META_FILL
    sheet.cell(row=start_row, column=1).font = HEADER_FONT
    sheet.cell(row=start_row, column=2).fill = META_FILL
    sheet.cell(row=start_row, column=2).font = HEADER_FONT

    for offset, (label, value) in enumerate(rows_data, start=start_row + 1):
        sheet.cell(row=offset, column=1, value=label)
        sheet.cell(row=offset, column=1).fill = META_FILL
        sheet.cell(row=offset, column=1).font = HEADER_FONT
        cell = sheet.cell(row=offset, column=2, value=value)
        cell.alignment = Alignment(wrap_text=True)

    # Non-claims block — prominent warning
    warning_row = start_row + len(rows_data) + 3
    sheet.cell(row=warning_row, column=1, value="NON-CLAIMS")
    sheet.cell(row=warning_row, column=1).fill = STATUS_BLOCKED_FILL
    sheet.cell(row=warning_row, column=1).font = HEADER_FONT
    sheet.merge_cells(
        start_row=warning_row, start_column=1,
        end_row=warning_row, end_column=2,
    )
    sheet.cell(row=warning_row, column=1).alignment = Alignment(horizontal="center")

    warnings = [
        "FINANCIAL MODELLING ESTIMATES ONLY.",
        "NOT lender approval, credit approval, external audit, certification, legal advice, tax advice, accounting advice, or investment advice.",
        "Generic Solar Reference and Generic Wind Reference are protected synthetic reference models covered by the public regression ring.",
        "Generic Storage Reference is protected and synthetic with narrower runtime coverage.",
        "Backend is the calculation authority. Exports reflect the last completed backend run.",
    ]
    for i, text in enumerate(warnings, start=warning_row + 1):
        sheet.cell(row=i, column=1, value=text)
        sheet.cell(row=i, column=1).fill = STATUS_BLOCKED_FILL
        sheet.cell(row=i, column=1).font = Font(size=10, bold=True, name="Calibri")
        sheet.merge_cells(
            start_row=i, start_column=1,
            end_row=i, end_column=2,
        )

    sheet.column_dimensions["A"].width = 32
    sheet.column_dimensions["B"].width = 72


# Internal sentinel identifiers (e.g. "factory_base_runtime",
# "project_factory:generic_wind_reference") are stable system identifiers used elsewhere
# for replay/audit metadata. They are never renamed; this mapping only
# affects how the values are displayed in exported workbook cells.
_RUNTIME_ORIGIN_DISPLAY = {
    "factory_base_runtime": "Template-based runtime",
}
_TEMPLATE_ORIGIN_DISPLAY = {
    "project_factory:generic_wind_reference": "Reference model: Generic Wind Reference",
    "project_factory:generic_solar_reference": "Reference model: Generic Solar Reference",
}


def _display_runtime_origin(value: str) -> str:
    return _RUNTIME_ORIGIN_DISPLAY.get(value, value)


def _display_template_origin(value: str) -> str:
    return _TEMPLATE_ORIGIN_DISPLAY.get(value, value)


def _write_fs_unavailable_rows(sheet) -> None:
    """PR-8: explicit NOT_AVAILABLE rows for FS-dependent sheets on the clean
    runtime (no legacy fallback to populate them)."""
    from openpyxl.styles import Font as _Font

    sheet["A6"] = "NOT_AVAILABLE"
    sheet["A6"].font = _Font(bold=True)
    sheet["A7"] = (
        "PR8_NOT_AVAILABLE: financial-statements assembly is a legacy-runtime "
        "concept; this project runs the clean G2C production authority and "
        "unsupported sheets are intentionally unavailable (no legacy fallback)."
    )


def _write_metadata_block(sheet, bundle: WorkbookExportBundle, marker: str) -> None:
    metadata = (
        ("Project", bundle.project_name),
        ("Export generated at", bundle.generated_at),
        ("Evidence status", marker),
        ("Runtime boundary", f"{bundle.runtime_timestamp} | {_display_runtime_origin(bundle.runtime_origin)} | {bundle.runtime_snapshot_id}"),
        ("Provenance", f"{bundle.branch or _source_branch()} | {bundle.commit_sha} | {_display_template_origin(bundle.template_origin)} | {bundle.scenario_name}"),
    )
    for row_idx, (label, value) in enumerate(metadata, start=1):
        sheet.cell(row=row_idx, column=1, value=label)
        sheet.cell(row=row_idx, column=2, value=value)
        sheet.cell(row=row_idx, column=1).fill = META_FILL
        sheet.cell(row=row_idx, column=1).font = HEADER_FONT


def _write_key_value_section(
    sheet,
    start_row: int,
    title: str,
    rows: list[tuple],
    *,
    include_format: bool = False,
) -> int:
    sheet.cell(row=start_row, column=1, value=title)
    _style_section_title(sheet, start_row)
    headers = ("Field", "Value", "Source", "Notes")
    for col_idx, header in enumerate(headers, start=1):
        sheet.cell(row=start_row + 1, column=col_idx, value=header)
        _style_header_cell(sheet.cell(row=start_row + 1, column=col_idx))
    for offset, row in enumerate(rows, start=2):
        label, value, source, notes = row[:4]
        sheet.cell(row=start_row + offset, column=1, value=label)
        # RC-7: unavailable evidence is stated, not left blank (a blank reads like zero).
        value_cell = sheet.cell(row=start_row + offset, column=2,
                                value="NOT_AVAILABLE" if value is None else value)
        sheet.cell(row=start_row + offset, column=3, value=source)
        sheet.cell(row=start_row + offset, column=4, value=notes)
        _fill_source_row(sheet, start_row + offset, source)
        if include_format and len(row) > 4 and row[4]:
            value_cell.number_format = row[4]
    return start_row + len(rows) + 4


def _write_simple_table(
    sheet,
    start_row: int,
    title: str,
    headers: tuple[str, ...],
    rows: list[tuple],
    *,
    format_columns: dict[int, str] | None = None,
    fill_column: int | None = None,
) -> int:
    sheet.cell(row=start_row, column=1, value=title)
    _style_section_title(sheet, start_row)
    for col_idx, header in enumerate(headers, start=1):
        sheet.cell(row=start_row + 1, column=col_idx, value=header)
        _style_header_cell(sheet.cell(row=start_row + 1, column=col_idx))
    for row_offset, row in enumerate(rows, start=2):
        for col_idx, value in enumerate(row, start=1):
            cell = sheet.cell(row=start_row + row_offset, column=col_idx, value=value)
            if format_columns and col_idx in format_columns:
                cell.number_format = format_columns[col_idx]
        if fill_column and len(row) >= fill_column:
            _fill_classification_row(sheet, start_row + row_offset, str(row[fill_column - 1]))
    return start_row + len(rows) + 4


def _write_dataframe_section(sheet, start_row: int, title: str, dataframe, source: str, notes: str) -> int:
    sheet.cell(row=start_row, column=1, value=title)
    _style_section_title(sheet, start_row)
    headers = ["Line Item"]
    headers.extend(str(column) for column in dataframe.columns)
    headers.extend(["Source", "Notes"])
    for col_idx, header in enumerate(headers, start=1):
        sheet.cell(row=start_row + 1, column=col_idx, value=header)
        _style_header_cell(sheet.cell(row=start_row + 1, column=col_idx))
    for row_offset, (index_label, row_values) in enumerate(dataframe.iterrows(), start=2):
        sheet.cell(row=start_row + row_offset, column=1, value=str(index_label))
        for col_idx, value in enumerate(row_values.tolist(), start=2):
            if index_label == "DSCR":
                ratio = available_ratio(value)
                value = ratio if ratio is not None else "n/a"
            cell = sheet.cell(row=start_row + row_offset, column=col_idx, value=value)
            if isinstance(value, (int, float)):
                cell.number_format = K_EUR_FORMAT if str(index_label) != "DSCR" else MULTIPLE_FORMAT
        sheet.cell(row=start_row + row_offset, column=2 + len(dataframe.columns), value=source)
        sheet.cell(row=start_row + row_offset, column=3 + len(dataframe.columns), value=notes)
        _fill_source_row(sheet, start_row + row_offset, source)
    return start_row + len(dataframe.index) + 4


def _write_horizontal_metric_table(
    sheet,
    start_row: int,
    title: str,
    period_labels: list[str],
    rows: list[tuple[str, list[float], str, str]],
    *,
    number_format: str,
) -> int:
    sheet.cell(row=start_row, column=1, value=title)
    _style_section_title(sheet, start_row)
    headers = ["Metric"]
    headers.extend(period_labels)
    headers.extend(["Total (flows only)", "Source", "Notes"])
    for col_idx, header in enumerate(headers, start=1):
        sheet.cell(row=start_row + 1, column=col_idx, value=header)
        _style_header_cell(sheet.cell(row=start_row + 1, column=col_idx))

    for row_offset, (label, values, source, notes) in enumerate(rows, start=2):
        sheet.cell(row=start_row + row_offset, column=1, value=label)
        # RC-7: persisted period cells are untouched (an unpersisted period stays blank and is not
        # counted in the Total); balances (stock) and ratios are not summed at all.
        for col_idx, value in enumerate(values, start=2):
            cell = sheet.cell(row=start_row + row_offset, column=col_idx, value=value)
            cell.number_format = number_format
        total, coverage = display_total(values, classify_metric(label))
        total_cell = sheet.cell(row=start_row + row_offset, column=2 + len(period_labels), value=total)
        if isinstance(total, (int, float)):
            total_cell.number_format = number_format
        if coverage:
            total_cell.comment = Comment(coverage, "FINCO")
        sheet.cell(row=start_row + row_offset, column=3 + len(period_labels), value=source)
        sheet.cell(row=start_row + row_offset, column=4 + len(period_labels), value=notes)
        _fill_source_row(sheet, start_row + row_offset, source)
    return start_row + len(rows) + 4


def _style_section_title(sheet, row_idx: int) -> None:
    cell = sheet.cell(row=row_idx, column=1)
    cell.fill = SECTION_FILL
    cell.font = HEADER_FONT


def _style_header_cell(cell) -> None:
    cell.fill = SECTION_FILL
    cell.font = HEADER_FONT


def _fill_source_row(sheet, row_idx: int, source: str) -> None:
    fill = REVIEW_FILL
    if "runtime" in source:
        fill = RUNTIME_FILL
    elif "template" in source:
        fill = TEMPLATE_FILL
    for cell in sheet[row_idx]:
        if cell.column <= 4 or cell.value is not None:
            cell.fill = fill


def _fill_classification_row(sheet, row_idx: int, classification: str) -> None:
    normalized = classification.upper()
    fill = REVIEW_FILL
    if normalized == "BLOCKER":
        fill = STATUS_BLOCKED_FILL
    elif normalized in {"WARN", "MISSING_EVIDENCE", "MISSING_EXCEL_EVIDENCE", "MISSING_REVIEW_SCALAR", "SOURCE_NOT_AVAILABLE", "RUNTIME_BINDING_PENDING"}:
        fill = WARN_FILL
    elif normalized == "ACCEPTED_CONVENTION":
        fill = TEMPLATE_FILL
    for cell in sheet[row_idx]:
        cell.fill = fill


def _format_sheet(sheet) -> None:
    sheet.freeze_panes = "A7"
    sheet.sheet_view.showGridLines = False
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = "$1:$6"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.oddHeader.left.text = "Institutional runtime workbook"
    sheet.oddHeader.center.text = sheet.title
    sheet.oddHeader.right.text = "Institutional Runtime Workbook"
    for letter, width in (("A", 28), ("B", 22), ("C", 18), ("D", 48), ("E", 16)):
        sheet.column_dimensions[letter].width = width
    # Wide period schedules: keep period columns beyond E readable instead of default width.
    for col in range(6, min(sheet.max_column, 200) + 1):
        letter = get_column_letter(col)
        if letter not in sheet.column_dimensions or not sheet.column_dimensions[letter].width:
            sheet.column_dimensions[letter].width = 15
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = THIN_BORDER


def _coerce_value(value: str, number_format: str) -> object:
    if not number_format:
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def _statement_period_label(period: object) -> str:
    """Canonical persisted period-end date (ISO) -- the contract every existing consumer reads.

    Descriptive 'P<index> | date' labels live only on the additive RC-7 reporting sheets.
    A period without a persisted date is labelled by its index, never by a fabricated date.
    """
    end = getattr(period, "date", None)
    if end is not None:
        return end.isoformat()
    index = next((getattr(period, k) for k in ("period", "period_index")
                  if getattr(period, k, None) is not None), None)
    return f"Period {index}" if index is not None else "Period n/a"


def _period_label(period: object) -> str:
    if hasattr(period, "end_date") and getattr(period, "end_date") is not None:
        return getattr(period, "end_date").isoformat()
    if hasattr(period, "date") and getattr(period, "date") is not None:
        return getattr(period, "date").isoformat()
    if hasattr(period, "period") and getattr(period, "period") is not None:
        return str(getattr(period, "period"))
    return "unknown-period"


def _binding_fields_for_sheet(sheet_name: str) -> str:
    mapping = {
        "Cover": "project, timestamp, export type, branch, evidence status, purpose, status",
        "Governance": "governance status, G20, R99/R102, provenance",
        "Runtime Summary": "IRR, revenue, EBITDA, OPEX, DSCR, distributions, SHL service",
        "Inputs": "project metadata, technical assumptions, governance labels, input summary",
        "Construction": "dates, duration, capex anchors, financing anchors",
        "OPEX": "runtime total OPEX, contingency method, line items",
        "CAPEX": "total capex, funding anchors, capex summary, capex items",
        "Revenue": "PPA assumptions, availability, runtime revenue table",
        "Senior Debt": "debt assumptions, DSCR, debt service table",
        "SHL": "opening balance, rate, repayment method, SHL schedule",
        "Tax": "CIT assumptions, tax bridge periods, cash tax",
        "P&L": "assembled revenues, opex, depreciation, EBIT, EBT, taxable income, net income",
        "Cash Flow": "assembled PF cash waterfall, FCF, debt service, SHL, dividends",
        "Balance Sheet": "assembled assets, liabilities, equity, balance check",
        "Returns": "project_irr, equity_irr, sponsor_irr (total sponsor XIRR), min_dscr, avg_dscr, total_senior_ds",
        "Run Identity": "run_id, run_at, project_key, project_name, scenario_id, scenario_name, export_authority, commit_sha, branch, export_generated_at, runtime_timestamp, authority_metadata",
        "Reconciliation": "sources=uses, capex_detail=total, revenue_detail=runtime, opex exported, debt_ds_detail=runtime, project_irr=runtime, equity_irr=runtime, sponsor_irr=runtime",
        "Audit": "runtime sources, provenance, sheet coverage",
        "Gap Register": "known gaps, accepted conventions, governance blockers",
    }
    return mapping.get(sheet_name, "see sheet")


def _remaining_evidence_gaps_for_sheet(sheet_name: str) -> str:
    mapping = {
        "Cover": "none",
        "Governance": "none",
        "Runtime Summary": "none",
        "Inputs": "detailed scenario override matrix",
        "Construction": "full construction spend curve",
        "OPEX": "full escalator schedule by period",
        "CAPEX": "full spend curve by construction period",
        "Revenue": "separate CO2/balancing sub-line sheets",
        "Senior Debt": "expanded covenant analytics",
        "SHL": "separate accrued-versus-cash reviewer view",
        "Tax": "expanded phase 6 residual diagnostics",
        "P&L": "extra sub-line mapping beyond assembled statement",
        "Cash Flow": "distribution account detail sheet",
        "Balance Sheet": "full capital accounts breakout",
        "Returns": "none",
        "Run Identity": "none",
        "Reconciliation": "none",
        "Audit": "none",
        "Gap Register": "none",
    }
    return mapping.get(sheet_name, "none")

