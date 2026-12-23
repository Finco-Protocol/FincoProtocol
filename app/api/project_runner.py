"""Production financial run API — Phase B4 clean-only single authority."""
from app.output_tables import build_waterfall_table, build_revenue_table, build_debt_table, build_returns_table, aggregate_period_table_annual


def _period_label(period) -> str:
    """Build a human-readable period label from the backend period object."""
    year_index = getattr(period, "year_index", None)
    period_in_year = getattr(period, "period_in_year", None)
    period_number = getattr(period, "period", None)

    if year_index is not None and period_in_year is not None:
        # RC-7B: a quarterly Run carries period_frequency_months=3 in its view.
        prefix = "Q" if getattr(period, "period_frequency_months", 6) == 3 else "H"
        return f"Y{int(year_index)}-{prefix}{int(period_in_year)}"
    if period_number is not None:
        return f"P{int(period_number)}"
    return "Selected period"


def _build_runtime_derivation_evidence(result, project_inputs=None):
    """Return read-only derivation evidence sourced from WaterfallResult."""
    operation_periods = [
        period
        for period in getattr(result, "periods", [])
        if getattr(period, "is_operation", False)
    ]
    paying_periods = [
        p for p in operation_periods if float(getattr(p, "senior_ds_keur", 0.0) or 0.0) > 0.0
    ]
    # A raw cash movement may be real but too small to support a coverage ratio.
    # Match the published DSCR cohort, without removing that cash period from CFADS.
    from app.workbook.dscr_contract_terms import DEBT_SERVICE_DUE_KEUR
    dscr_periods = [
        p for p in paying_periods
        if p.senior_ds_keur > DEBT_SERVICE_DUE_KEUR and getattr(p, "dscr", None) is not None
    ]
    if not operation_periods:
        return {}

    operation_period_count = len(operation_periods)
    representative_operation_period = min(operation_periods, key=lambda period: getattr(period, "period", 0))
    paying_cfads = sum(float(getattr(p, "cf_after_tax_keur", 0.0) or 0.0) for p in paying_periods)
    covered_cfads = sum(float(getattr(p, "cf_after_tax_keur", 0.0) or 0.0) for p in dscr_periods)
    total_senior_ds = sum(float(getattr(period, "senior_ds_keur", 0.0) or 0.0) for period in dscr_periods)

    capex = getattr(project_inputs, "capex", None)
    capex_items_attr = getattr(capex, "capex_items", None)
    capex_items = capex_items_attr() if callable(capex_items_attr) else ()

    evidence = {
        "senior_debt": {},
        "capex": {
            "display_value_keur": getattr(capex, "total_capex", None),
            "summary_method": (
                "CAPEX Total is sourced from the authoritative CAPEX structure used by the backend run. "
                "When upstream user sub-line materialization or scenario overrides are present, this displayed total "
                "reflects that authoritative structure."
            ),
            "authoritative_source": "CapexStructure.total_capex",
            "category_count": len(capex_items),
            "hierarchy_source": "CapexStructure named fields surfaced through capex.capex_items().",
            "audit_source": "ProjectInputs.capex.total_capex and ProjectInputs.capex.capex_items()",
        },
        "revenue": {
            "display_value_keur": getattr(result, "total_revenue_keur", None),
            "summary_method": "Total revenue from backend operating periods.",
            "period_formula": "Revenue_t = WaterfallPeriod.revenue_keur",
            "period_count": operation_period_count,
            "sample_period_label": _period_label(representative_operation_period),
            "sample_generation_mwh": getattr(representative_operation_period, "generation_mwh", None),
            "sample_revenue_keur": getattr(representative_operation_period, "revenue_keur", None),
            "audit_source": "WaterfallResult.total_revenue_keur and WaterfallResult.periods[].revenue_keur, generation_mwh",
            # Full operating-period series — authoritative WaterfallResult.periods[].
            # Formatted/summed by the presentation layer; economics are unchanged.
            "revenue_periods": [
                {
                    "period_label": _period_label(p),
                    "generation_mwh": getattr(p, "generation_mwh", None),
                    "revenue_keur": getattr(p, "revenue_keur", None),
                }
                for p in operation_periods
            ],
        },
        "ebitda": {
            "display_value_keur": getattr(result, "total_ebitda_keur", None),
            "summary_method": "Total EBITDA from backend operating periods.",
            "period_formula": "EBITDA_t = Revenue_t - OPEX_t",
            "period_count": operation_period_count,
            "sample_period_label": _period_label(representative_operation_period),
            "sample_revenue_keur": getattr(representative_operation_period, "revenue_keur", None),
            "sample_opex_keur": getattr(representative_operation_period, "opex_keur", None),
            "sample_ebitda_keur": getattr(representative_operation_period, "ebitda_keur", None),
            "audit_source": "WaterfallResult.total_ebitda_keur and WaterfallResult.periods[].revenue_keur, opex_keur, ebitda_keur",
        },
        "opex": {
            "display_value_keur": getattr(result, "total_opex_keur", None),
            "summary_method": "Total OPEX from backend operating periods.",
            "period_formula": "OPEX_t = WaterfallPeriod.opex_keur",
            "period_count": operation_period_count,
            "sample_period_label": _period_label(representative_operation_period),
            "sample_opex_keur": getattr(representative_operation_period, "opex_keur", None),
            "audit_source": "WaterfallResult.total_opex_keur and WaterfallResult.periods[].opex_keur",
        },
    }

    sample_senior_balance = getattr(representative_operation_period, "senior_balance_keur", None)
    sample_senior_principal = getattr(representative_operation_period, "senior_principal_keur", None)
    sample_senior_interest = getattr(representative_operation_period, "senior_interest_keur", None)
    sample_senior_ds = getattr(representative_operation_period, "senior_ds_keur", None)
    if sample_senior_balance is not None and sample_senior_principal is not None:
        evidence["senior_debt"] = {
            "display_value_keur": float(sample_senior_balance or 0.0) + float(sample_senior_principal or 0.0),
            "summary_method": (
                "Opening senior debt amount from backend operating-period debt schedule evidence. "
                "The displayed amount is anchored to the first operating-period senior balance and principal repayment fields."
            ),
            "period_count": operation_period_count,
            "sample_period_label": _period_label(representative_operation_period),
            "sample_senior_interest_keur": sample_senior_interest,
            "sample_senior_principal_keur": sample_senior_principal,
            "sample_senior_debt_service_keur": sample_senior_ds,
            "audit_source": (
                "WaterfallResult.periods[].senior_balance_keur, senior_principal_keur, "
                "senior_interest_keur, senior_ds_keur"
            ),
        }
    if paying_periods:
        paying_sample = min(paying_periods, key=lambda p: getattr(p, "period", 0))
        evidence["cfads"] = {
            "display_value_keur": paying_cfads,
            "summary_method": "Total CFADS across operating periods with positive senior debt service.",
            "period_formula": "CFADS_t = WaterfallPeriod.cf_after_tax_keur",
            "period_count": len(paying_periods),
            "sample_period_label": _period_label(paying_sample),
            "sample_ebitda_keur": getattr(paying_sample, "ebitda_keur", None),
            "sample_tax_keur": getattr(paying_sample, "tax_keur", None),
            "sample_cfads_keur": getattr(paying_sample, "cf_after_tax_keur", None),
            "audit_source": "WaterfallResult.periods[].cf_after_tax_keur (supporting fields shown: ebitda_keur, tax_keur)",
        }
    if dscr_periods:
        representative_dscr_period = min(dscr_periods, key=lambda p: getattr(p, "period", 0))
        evidence["dscr"] = {
            "display_value": getattr(result, "actual_avg_dscr", None),
            "summary_method": "Average of operating-period DSCR values with a reported ratio and material senior debt service.",
            "period_formula": "DSCR_t = CFADS_t / Senior Debt Service_t",
            "period_count": len(dscr_periods),
            "total_cfads_keur": covered_cfads,
            "total_senior_debt_service_keur": total_senior_ds,
            "sample_period_label": _period_label(representative_dscr_period),
            "sample_cfads_keur": getattr(representative_dscr_period, "cf_after_tax_keur", None),
            "sample_senior_debt_service_keur": getattr(representative_dscr_period, "senior_ds_keur", None),
            "sample_dscr": getattr(representative_dscr_period, "dscr", None),
            "audit_source": "WaterfallResult.periods[].cf_after_tax_keur, senior_ds_keur, dscr",
        }
    return evidence


def _sanitize_df(df):
    """Replace inf/nan floats in a DataFrame with None for JSON safety.

    Uses astype(object).replace() rather than map() because pandas map()
    silently drops inf values without actually replacing them when the
    dtype is float64.
    """
    return df.astype(object).replace({float('inf'): None, float('-inf'): None, float('nan'): None})


def run_project(project_type: str, scenario: str, period_view: str = "Semiannual",
               project_inputs_override=None, use_dualrun_validation: bool = False,
               investor_evidence_requested: bool = False):
    """Phase B4 production run — ONE clean financial engine, no legacy switch.

    resolve typed inputs → classify clean production authority → one clean
    G2C calculation → read-only presentation serialization. Blocked or
    unregistered inputs fail closed with a typed error and
    calculation_count == 0 — there is no legacy financial execution seam in
    production; unsupported compatibility paths fail closed.
    """
    return _run_project_impl(
        project_type, scenario, period_view, project_inputs_override,
        use_dualrun_validation,
        investor_evidence_requested,
    )


def _run_project_impl(project_type: str, scenario: str, period_view: str = "Semiannual",
                      project_inputs_override=None, use_dualrun_validation: bool = False,
                      investor_evidence_requested: bool = False):
    # ── Phase B4: single production financial authority, clean-only ──────────
    #   CLEAN_PRODUCTION_READY → ONE clean G2C calculation + read-only adapter
    #                            (no legacy waterfall, no legacy sponsor engine);
    #   blocked / unclassified  → typed fail-closed error, zero calculations.
    # Never a silent fallback; never both engines in one run; NO legacy
    # execution seam exists anywhere in the production app surface.
    clean_run = None
    authority_decision = None
    _pr8_inputs = None
    if project_type != "Portfolio":
        # PR-8 correction pass: NO exception-driven fallback. Resolution and
        # classification plumbing failures raise the typed
        # ProductionAuthorityResolutionError and execute ZERO engines (clean
        # or legacy). Validation ERRORS on user overrides are input problems,
        # not routing problems: they surface as UNCLASSIFIED fail-closed
        # errors below (no engine executes on that path).
        from app.services.production_financial_authority import (
            ProductionAuthorityResolutionError,
        )
        from app.services.production_waterfall_seam import classify_or_fail

        _override_validation_errors = []
        if project_inputs_override is not None:
            from domain.validation import validate_project_inputs
            issues = list(validate_project_inputs(project_inputs_override))
            _override_validation_errors = [i for i in issues if i.severity == "error"]
            if not _override_validation_errors:
                _pr8_inputs = project_inputs_override
        elif project_type in (
            "Generic Wind Reference", "Generic Solar Reference",
            "Generic Data Center Reference", "Generic EV Charging Reference",
            "Test 1", "Test 2", "Solar", "Wind",
        ):
            from app import project_factories as _pf
            try:
                _pr8_inputs = {
                    "Generic Wind Reference": _pf.create_generic_wind_reference,
                    "Generic Solar Reference": _pf.create_generic_solar_reference,
                    "Generic Data Center Reference": _pf.create_generic_data_center_reference,
                    "Generic EV Charging Reference": _pf.create_generic_ev_charging_reference,
                    "Test 1": _pf.create_default_solar_project,
                    "Test 2": _pf.create_default_wind_project,
                    "Solar": _pf.create_default_solar_project,
                    "Wind": _pf.create_default_wind_project,
                }[project_type]()
            except ProductionAuthorityResolutionError:
                raise
            except Exception as exc:
                raise ProductionAuthorityResolutionError(
                    reason_code="PR8_FACTORY_RESOLUTION_FAILURE",
                    detail=(
                        f"factory resolution for project_type={project_type!r} "
                        f"raised {type(exc).__name__}: {exc}. Production "
                        "routing fails closed — no engine executes."
                    ),
                ) from exc

        if _pr8_inputs is not None:
            authority_decision = classify_or_fail(_pr8_inputs)

        if (
            authority_decision is not None
            and authority_decision.promoted
            and use_dualrun_validation
        ):
            # The dual-run flag is an unsupported diagnostic; it may
            # never pull a clean-ready production project back to legacy.
            raise ProductionAuthorityResolutionError(
                reason_code="PR8_DUALRUN_DIAGNOSTIC_UNAVAILABLE_ON_CLEAN_ROUTE",
                detail=(
                    "use_dualrun_validation is not available on the clean "
                    "production route; this diagnostic contract is not "
                    "registered for production execution."
                ),
            )

    if (
        clean_run is None
        and authority_decision is not None
        and authority_decision.promoted
    ):
        # Deliberately OUTSIDE the try/except above: a clean production
        # failure is a fail-closed error (CleanProductionRunUnavailable) and
        # must surface — never a silent legacy fallback.
        from app.services.production_financial_authority import run_clean_production

        clean_run = run_clean_production(_pr8_inputs, scenario, project_type=project_type)

    if clean_run is not None:
        from app.demo_result import DemoResult
        from app.services.clean_presentation_adapter import (
            build_clean_waterfall_view,
        )
        demo = DemoResult(
            project_type=project_type,
            result=build_clean_waterfall_view(clean_run),
            project_inputs=clean_run.project_inputs,
            messages=[],
            integration_status="full",
            integration_note="Clean production financial authority (PR-8): "
                             "single G2C calculation, read-only presentation adapter.",
        )
    elif (
        authority_decision is not None
        and not authority_decision.promoted
    ):
        # Phase B4: fail-closed — no legacy production fallthrough.
        # A classified-but-not-promoted project raises a typed error.
        # Production callers receive CLEAN_NOT_READY; calculation_count == 0.
        # There is no production legacy engine to fall back to.
        from app.services.production_financial_authority import CleanNotReadyError

        raise CleanNotReadyError(
            classification=authority_decision.classification.value,
            reason_code=authority_decision.reason_code,
            detail=(
                f"{authority_decision.detail}  "
                "(Phase B4: the production financial authority is clean-only; "
                "this contract is not registered for production execution. "
                "No alternate runtime is permitted.)"
            ),
            runtime_authority="clean_not_ready",
            calculation_count=0,
        )
    elif _override_validation_errors:
        from app.services.production_financial_authority import CleanProductionRunUnavailable

        msgs = "; ".join(f"{getattr(i, 'field', '')}: {getattr(i, 'message', str(i))}" for i in _override_validation_errors)
        lower = msgs.lower()
        prefix = ""
        if "tenor" in lower and "horizon" in lower:
            _info = getattr(project_inputs_override, "info", None)
            _fin = getattr(project_inputs_override, "financing", None)
            if (
                _info is not None
                and _fin is not None
                and getattr(_info, "horizon_years", None) is not None
                and getattr(_fin, "senior_tenor_years", None) is not None
            ):
                prefix = (
                    f"DEBT_TENOR_EXCEEDS_HORIZON: project horizon ({int(_info.horizon_years)} years) "
                    f"is not longer than the senior debt tenor ({int(_fin.senior_tenor_years)} years). "
                )
            else:
                prefix = "DEBT_TENOR_EXCEEDS_HORIZON: "
        elif "capex" in lower:
            prefix = "INVALID_CAPEX_INPUT: "
        raise CleanProductionRunUnavailable(
            reason_code="PR8_INPUT_VALIDATION_FAIL_CLOSED",
            detail=f"{prefix}{msgs}",
        )
    else:
        # Unclassified type (Portfolio / unknown project_type / override with
        # validation errors) on the production path — Phase B4 fail-closed.
        from app.services.production_financial_authority import CleanNotReadyError

        raise CleanNotReadyError(
            classification="UNCLASSIFIED",
            reason_code="PR8_PROJECT_TYPE_NOT_CLASSIFIED",
            detail=(
                f"project_type={project_type!r} was not resolved to a typed "
                "ProjectInputs and could not be classified. Phase B4: the "
                "production financial authority is clean-only; this project "
                "type is not registered for production execution."
            ),
            runtime_authority="clean_not_ready",
            calculation_count=0,
        )
    result = demo.result

    # Build tables
    wf = build_waterfall_table(result)
    rev = build_revenue_table(result)
    debt = build_debt_table(result)
    returns = build_returns_table(result)

    if period_view == "Annual":
        wf = aggregate_period_table_annual(wf)
        rev = aggregate_period_table_annual(rev)
        debt = aggregate_period_table_annual(debt)

    # Sanitize inf/nan (e.g. DSCR col has inf when debt is fully repaid)
    wf = _sanitize_df(wf)
    rev = _sanitize_df(rev)
    debt = _sanitize_df(debt)
    returns = _sanitize_df(returns)

    # Phase D1: assemble financial statements from the already-computed waterfall result.
    # assemble_financial_statements() is an offline assembly step — no new financial
    # calculations are performed here; it reads from WaterfallResult.periods fields that
    # run_waterfall() already computed. waterfall_core.py does NOT import this module
    # (separation of concerns verified by test_excel_parity_characterization.py C8).
    # C3 handoff: build_clean_waterfall_view() passes financial_statements_result
    # through from CleanProductionRun onto CleanWaterfallView (result). Serialize it
    # using the existing _serialize_financial_statements() — no new calculations.
    financial_statements_payload = None
    try:
        _fs_result = getattr(result, "financial_statements_result", None)
        if _fs_result is not None:
            financial_statements_payload = _serialize_financial_statements(
                _fs_result, clean_run=clean_run,
            )
    except Exception:
        # FS serialization failure must never break the run path.
        financial_statements_payload = None

    # Phase E2: assemble senior debt schedule from the already-computed waterfall result.
    # _serialize_debt_schedule() reads per-period fields already computed by the waterfall
    # engine. No new financial calculations are performed here.
    debt_schedule_payload = None
    try:
        debt_schedule_payload = _serialize_debt_schedule(result, clean_run=clean_run)
    except Exception:
        # Debt schedule serialization failure must never break the run path.
        debt_schedule_payload = None

    # Phase F2: assemble tax schedule from the already-computed waterfall result.
    # _serialize_tax_schedule() reads per-period fields already computed by the waterfall
    # engine. No new financial calculations are performed here.
    tax_schedule_payload = None
    try:
        tax_schedule_payload = _serialize_tax_schedule(result)
    except Exception:
        # Tax schedule serialization failure must never break the run path.
        tax_schedule_payload = None

    # Phase G1: assemble distribution schedule from the already-computed waterfall result.
    # _serialize_distribution_schedule() reads per-period fields already computed by the
    # waterfall engine. No new financial calculations are performed here.
    distribution_schedule_payload = None
    try:
        distribution_schedule_payload = _serialize_distribution_schedule(result)
    except Exception:
        # Distribution schedule serialization failure must never break the run path.
        distribution_schedule_payload = None

    # Phase H2: call the Sponsor engine AFTER the waterfall completes.
    # project_runner.py calls the Sponsor engine's public interface — standard dependency
    # direction (runner calls engine). Neither engine is modified. No circular imports.
    # _serialize_sponsor_schedule() reads from SponsorCashflowResult / SponsorIrrResult /
    # SponsorMoicResult — no new sponsor economics are computed here.
    # PR-8 promoted (clean) runs: the legacy sponsor engine (hardcoded capital
    # structures) is NOT invoked — the G2C sponsor result is serialized
    # read-only instead.
    # Phase B4: sponsor schedule is serialized read-only from the clean G2C
    # result (the legacy sponsor engine with hardcoded capital structures no
    # longer exists in production).
    from app.services.clean_presentation_adapter import (
        build_clean_sponsor_schedule,
    )
    sponsor_schedule_payload = build_clean_sponsor_schedule(clean_run)
    # M6: optional read-only full-precision source facts. Source failures never
    # change canonical Run success, while acquisition evaluation fails closed.
    acquisition_source = None
    try:
        from app.model_v2.acquisition.evidence import extract as extract_acquisition_source
        acquisition_source = extract_acquisition_source(clean_run.g2c_result)
    except (ValueError, TypeError, AttributeError):
        pass
    investor_receipts = None
    if investor_evidence_requested:
        from app.model_v2.investor_f4 import extract_equity_receipts
        investor_receipts = extract_equity_receipts(clean_run.g2c_result)

    payload = {
        "project_type": project_type,
        "scenario": scenario,
        # RC-7B: the native (non-annual) view of a quarterly Run is quarterly,
        # never labelled semiannual; every 6/6 payload is unchanged.
        "period_view": ("Quarterly" if period_view != "Annual" and getattr(getattr(
            getattr(demo, "project_inputs", None), "info", None), "operating_calendar_policy", None) is not None
            else period_view),
        "integration_status": getattr(demo, 'integration_status', 'full'),
        "integration_note": getattr(demo, 'integration_note', None),
        "messages": getattr(demo, 'messages', []),
        "debt_schedule": debt_schedule_payload,
        "tax_schedule": tax_schedule_payload,
        "distribution_schedule": distribution_schedule_payload,
        "kpis": {
            # CapEx and debt
            "total_capex_keur": getattr(getattr(demo, "project_inputs", None), "capex", None).total_capex if getattr(getattr(demo, "project_inputs", None), "capex", None) is not None else None,
            # Revenue / EBITDA / OpEx
            "total_revenue_keur": result.total_revenue_keur,
            "total_ebitda_keur": result.total_ebitda_keur,
            "total_opex_keur": getattr(result, 'total_opex_keur', None),
            # Distributions
            "total_distributions_keur": getattr(result, 'total_distribution_keur', None),
            # Returns
            "project_irr": result.project_irr,
            # H-3: ``equity_irr`` keeps its meaning (pure share-capital return, method
            # equity_only). The two explicit fields below name what each return is;
            # ``sponsor_irr`` is retained for compatibility and equals total_sponsor_xirr.
            "equity_irr": result.equity_irr,
            "share_capital_irr": result.equity_irr,
            "sponsor_irr": getattr(result, 'sponsor_irr', None),
            "total_sponsor_xirr": clean_run.g2c_result.total_sponsor_xirr,
            "share_capital_irr_status": _status_name(clean_run.g2c_result.pure_equity_xirr_status),
            "total_sponsor_xirr_status": _status_name(clean_run.g2c_result.total_sponsor_xirr_status),
            "project_npv_keur": getattr(result, 'project_npv', None),
            "equity_npv_keur": getattr(result, 'equity_npv', None),
            # Debt service
            "total_senior_ds_keur": getattr(result, 'total_senior_ds_keur', None),
            "total_shl_service_keur": getattr(result, 'total_shl_service_keur', None),
            # Tax
            "total_tax_keur": getattr(result, 'total_tax_keur', None),
            # DSCR / LLCR
            "target_dscr": getattr(result, 'target_dscr', None),
            "min_dscr": result.actual_min_dscr,
            "avg_dscr": result.actual_avg_dscr,
            "min_llcr": getattr(result, 'min_llcr', None),
            # Lockup
            "periods_in_lockup": getattr(result, 'periods_in_lockup', None),
        },
        "dualrun_validation": getattr(result, '_dualrun_validation', None),
        "derivation_evidence": _build_runtime_derivation_evidence(result, demo.project_inputs),
        "financial_statements": financial_statements_payload,
        "sponsor_schedule": sponsor_schedule_payload,
        "tables": {
            "waterfall": wf.to_dict(orient="records"),
            "revenue": rev.to_dict(orient="records"),
            "debt": debt.to_dict(orient="records"),
            "returns": returns.to_dict(orient="records"),
        }
    }
    if acquisition_source is not None:
        payload["acquisition_source_candidate_v1"] = acquisition_source
    if investor_receipts is not None:
        payload["investor_equity_receipts"] = investor_receipts
    developer_result = getattr(clean_run, "developer_economics_result", None)
    if developer_result is not None:
        # Run-bound Developer Economics V1 evidence: a pass-through serialisation of the canonical
        # calculator's result and the exact typed input it was computed from. Absent when disabled.
        from app.model_v2.developer_evidence import serialize_developer_evidence
        payload["developer_economics"] = serialize_developer_evidence(
            demo.project_inputs.development_economics, developer_result)
    if getattr(demo.project_inputs.revenue, "multistream_config_json", ""):
        import json
        provenance = clean_run.g2c_result.financing_result.project_model_result.provenance
        revenue_evidence = next(e for e in provenance.derivation_evidence if e.output_path == "operating_schedules.revenue_keur")
        payload["revenue_multistream_audit"] = [json.loads(note) for note in revenue_evidence.notes]
        # RC-7 / C1: physical-energy ledger over the SAME committed evidence (classification only, no second revenue calculation).
        from app.workbook.revenue_energy_ledger import build_contract_energy_ledger
        payload["revenue_energy_ledger"] = build_contract_energy_ledger(payload["revenue_multistream_audit"])
    if getattr(demo.project_inputs.technical, "bess_native_config_json", ""):
        import json
        provenance = clean_run.g2c_result.financing_result.project_model_result.provenance
        evidence = next(e for e in provenance.derivation_evidence if e.output_path == "operating_schedules.revenue_keur")
        payload["bess_operating_audit"] = [json.loads(note) for note in evidence.notes]
    if clean_run is not None and (project_type or "").strip().lower() in ("solar", "wind"):
        from app.workbook.revenue_run_evidence import build_run_revenue_breakdown
        rb = build_run_revenue_breakdown(
            clean_run.project_inputs,
            clean_run,
            project_type=project_type,
        )
        if rb is not None:
            payload["revenue_breakdown"] = rb
    # Gearing fields from the same clean_run — no second engine calculation.
    try:
        _fr = clean_run.g2c_result.financing_result
        # Gearing is measured on the gearing basis (Total Project Uses, which now
        # include capitalised IDC, lender fees and the initial DSRA funding), never on
        # hard CAPEX alone, so actual gearing cannot exceed its cap by construction.
        _gearing_basis = getattr(_fr, "gearing_basis_keur", None)
        if _gearing_basis and _gearing_basis > 0:
            payload["kpis"]["actual_gearing_pct"] = (
                _fr.final_senior_commitment_keur / _gearing_basis
            )
        payload["kpis"]["gearing_cap_pct"] = getattr(_fr, "gearing_ratio", None)
        payload["kpis"]["senior_debt_keur"] = getattr(_fr, "final_senior_commitment_keur", None)
    except Exception:
        pass

    # H-1: explicit Sources & Uses from the engine's own audited financing result.
    # Missing evidence stays absent (never zero); no plug — difference is reported.
    from dataclasses import asdict as _asdict

    from financial_engine.financing.generic_product_policy import build_sources_and_uses

    _sources_uses = build_sources_and_uses(clean_run.g2c_result.financing_result)
    payload["sources_uses"] = {k: round(v, 6) for k, v in _asdict(_sources_uses).items()}

    # F1 Correction A: same completed clean run, full-precision typed finance
    # evidence (no second calculation and no alternative S&U reconciliation).
    # Legacy payload["sources_uses"] remains unchanged for API compatibility.
    from datetime import date as _finance_date

    _fin = clean_run.g2c_result.financing_result
    _fund = _fin.construction_funding

    def _fin_json(value):
        if isinstance(value, _finance_date):
            return value.isoformat()
        if isinstance(value, dict):
            return {k: _fin_json(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [_fin_json(v) for v in value]
        return value

    payload["financing_evidence"] = {
        "schema_version": "FINANCING_F1_V1",
        "authority": "CANONICAL_PROJECT_FINANCING_RESULT",
        "units": "kEUR",
        "sources_uses": _asdict(_sources_uses),
        "bankability": {
            key: getattr(_fin, key, None)
            for key in (
                "dscr_debt_capacity_keur",
                "gearing_debt_capacity_keur",
                "final_senior_commitment_keur",
                "binding_senior_constraint",
                "gearing_basis_keur",
                "gearing_ratio",
                "fixed_point_iteration_count",
                "fixed_point_maximum_difference_keur",
            )
        },
        "construction_funding": _fin_json(_asdict(_fund)),
    }
    # The same cover until the last date: the limits are those of the cover the lender asks for, not of the higher cover the
    # finished plan is repaid with (at which both limits meet by construction).
    _repayment = clean_run.authority_metadata.get("loan_repayment")
    if _repayment is not None and _repayment["limit"] == "GEARING":
        payload["financing_evidence"]["bankability"].update(
            binding_senior_constraint="GEARING",
            dscr_debt_capacity_keur=_repayment["capacity_at_required_cover_keur"])
    # FIN-V2-C1-FIX-1a: read-only Senior debt transparency evidence (maturity vs payoff, binding
    # constraint, DSCR bases) projected from the SAME completed run. Nothing is recalculated and the
    # block lives inside financing_evidence so it inherits the Run's run_binding.
    from app.run_integrity.senior_debt_evidence import EVIDENCE_KEY as _SD_KEY, build_from_clean_run as _sd_evidence
    payload["financing_evidence"][_SD_KEY] = _sd_evidence(clean_run, project_type=project_type)
    from app.services.financial_core_evidence import attach_financial_core
    attach_financial_core(payload, clean_run)
    from app.services.financing_tax_reserve_evidence import attach_evidence
    attach_evidence(payload, clean_run, project_type=project_type)
    # RC-7B: the committed Run records its own operating calendar (quarterly only;
    # every 6/6 evidence payload is unchanged and absence means 6/6).
    from app.workbook.quarterly_frequency_config import run_evidence as _calendar_evidence
    payload["financing_evidence"].update(_calendar_evidence(clean_run.project_inputs))
    from financial_engine.financing.multisenior import MultiSeniorFinancingResult
    from financial_engine.financing.junior_debt import JuniorFinancingResult
    if isinstance(_fin, JuniorFinancingResult):
        payload["financing_evidence"].update({
            "facility_authority": _fin.financing_authority,
            "collection_digest": _fin.financing_collection_digest,
            "junior_policy_digest": clean_run.project_inputs.junior_debt_policy.content_digest(),
            "senior_facility": _fin_json(_asdict(_fin.senior_facility)),
            "junior_facility": _fin_json(_asdict(_fin.junior_facility)),
            "junior_cash_idc": _fin_json(_asdict(_fin.construction_financing.junior_cash_idc)),
        })
    if isinstance(_fin, MultiSeniorFinancingResult):
        payload["financing_evidence"].update({
            "facility_authority": "F3_TWO_SENIOR_EXPLICIT_COMMITMENTS_V1",
            "collection_digest": _fin.financing_collection_digest,
            "facility_schedules": _fin_json([_asdict(f) for f in _fin.facility_schedules]),
            "aggregate_period_rates": _fin_json([_asdict(r) for r in _fin.aggregate_period_rates]),
        })

    # H-4b: full-precision evidence recorded with the committed Last Run so integrity can
    # be checked later without re-running the model.
    from app.run_integrity import build_run_integrity_evidence

    payload["integrity_evidence"] = build_run_integrity_evidence(clean_run)
    payload["kpis"]["total_project_uses_keur"] = payload["sources_uses"]["total_uses_keur"]
    # Sources & Uses components persisted with the run summary so exports reconcile against
    # the engine's own audited S&U (never a template assumption).
    payload["kpis"]["derived_shl_cash_keur"] = payload["sources_uses"]["shareholder_loan_cash_keur"]
    payload["kpis"]["sponsor_equity_sources_keur"] = payload["sources_uses"][
        "share_capital_and_other_equity_keur"]

    # Phase B4: machine-readable clean production-authority lineage.
    payload["runtime_authority"] = (
        getattr(demo.result, "_authority_metadata", None)
        or clean_run.authority_metadata
    )
    return payload


def _serialize_construction_bridge(clean_run, _fmt_date, _f) -> dict | None:
    """Serialize authoritative construction uses/sources & COD funding from CleanProductionRun."""
    fr = getattr(getattr(clean_run, "g2c_result", None), "financing_result", None)
    cf = getattr(fr, "construction_financing", None)
    cfu = getattr(fr, "construction_funding", None)
    if cf is None:
        return None
    ends = getattr(cf, "period_end_dates", ()) or ()
    starts = getattr(cf, "period_start_dates", ()) or ()

    def _at(seq, idx):
        return _f(seq[idx]) if isinstance(seq, (tuple, list)) and idx < len(seq) else None

    periods = []
    for idx in range(len(ends)):
        periods.append({
            "period_index": idx + 1,
            "period_start": _fmt_date(starts[idx]) if idx < len(starts) else None,
            "period_end": _fmt_date(ends[idx]),
            "hard_capex_uses_keur": _at(getattr(cf, "hard_capex_uses_keur", None), idx),
            "senior_idc_accrual_keur": _at(getattr(cf, "senior_idc_accrual_keur", None), idx),
            "senior_idc_capitalized_uses_keur": _at(getattr(cf, "senior_idc_capitalized_uses_keur", None), idx),
            "senior_commitment_fee_accrual_keur": _at(getattr(cf, "senior_commitment_fee_accrual_keur", None), idx),
            "structuring_fee_keur": _at(getattr(cf, "structuring_fee_keur", None), idx),
            "total_period_uses_keur": _at(getattr(cf, "total_period_uses_keur", None), idx),
            "senior_draw_keur": _at(getattr(cf, "senior_draws_keur", None), idx),
            "cumulative_senior_keur": _at(getattr(cf, "cumulative_senior_keur", None), idx),
            "junior_draw_keur": _at(getattr(cf, "junior_draws_keur", None), idx),
            "share_capital_draw_keur": _at(getattr(cf, "share_capital_draws_keur", None), idx),
            "share_premium_draw_keur": _at(getattr(cf, "share_premium_draws_keur", None), idx),
            "other_committed_equity_draw_keur": _at(getattr(cf, "other_committed_equity_draws_keur", None), idx),
            "additional_equity_draw_keur": _at(getattr(cf, "additional_equity_draws_keur", None), idx),
            "shl_cash_contribution_keur": _at(getattr(cf, "shl_cash_contribution_keur", None), idx),
            "shl_construction_pik_keur": _at(getattr(cf, "shl_pik_accrual_keur", None), idx),
            "period_sources_uses_residual_keur": _at(getattr(cf, "period_sources_uses_residual_keur", None), idx),
        })

    nc = getattr(cfu, "non_construction_fc_use", None)
    non_construction_fc_use = None
    if nc is not None:
        non_construction_fc_use = {
            "uses_keur": _f(getattr(nc, "uses_keur", None)),
            "senior_draw_keur": _f(getattr(nc, "senior_draw_keur", None)),
            "shl_draw_keur": _f(getattr(nc, "shl_draw_keur", None)),
            "junior_draw_keur": _f(getattr(nc, "junior_draw_keur", None)),
            "share_capital_draw_keur": _f(getattr(nc, "share_capital_draw_keur", None)),
            "share_premium_draw_keur": _f(getattr(nc, "share_premium_draw_keur", None)),
            "other_committed_equity_draw_keur": _f(getattr(nc, "other_committed_equity_draw_keur", None)),
            "additional_equity_draw_keur": _f(getattr(nc, "additional_equity_draw_keur", None)),
            "total_sources_keur": _f(getattr(nc, "total_sources_keur", None)),
            "residual_keur": _f(getattr(nc, "residual_keur", None)),
        }

    return {
        "axis": "CONSTRUCTION",
        "periods": periods,
        "non_construction_fc_use": non_construction_fc_use,
        "summary": {
            "total_capitalized_financing_keur": _f(getattr(cf, "total_capitalized_financing_keur", None)),
            "senior_commitment_fee_capitalized_keur": _f(getattr(cf, "senior_commitment_fee_capitalized_keur", None)),
            "shl_construction_pik_keur": _f(getattr(cf, "shl_construction_pik_keur", None)),
            "final_senior_commitment_keur": _f(getattr(cf, "final_senior_commitment_keur", None)),
            "opening_operating_shl_keur": _f(getattr(cf, "opening_operating_shl_keur", None)),
            "final_total_project_uses_keur": _f(getattr(cf, "final_total_project_uses_keur", None)),
            "sources_uses_residual_keur": _f(getattr(cf, "sources_uses_residual_keur", None)),
        },
        "source": "ConstructionFinancingResult + ConstructionFundingResult",
    }


def _serialize_financial_statements(fs, *, clean_run=None) -> dict:
    """Serialize FinancialStatementsResult to a JSON-safe dict for sessionStorage.

    Phase D1: read-only serialization of already-assembled engine output.
    No financial calculations are performed here.

    Structure returned:
      {
        "pnl": {"periods": [...], "row_labels": {...}},
        "balance_sheet": {"periods": [...]},
        "pf_cash_waterfall": {"periods": [...]},
      }
    """
    def _fmt_date(d):
        return d.isoformat() if d else None

    def _f(v):
        """Round to 2dp for display; handle non-finite values."""
        try:
            f = float(v)
            if f != f or abs(f) == float("inf"):
                return None
            return round(f, 2)
        except (TypeError, ValueError):
            return None

    # P&L periods — FinancialStatementsResult uses income_statement_periods;
    # retained_earnings_keur comes from the parallel retained_earnings_periods.
    re_by_idx = {
        rp.period_index: rp
        for rp in (fs.retained_earnings_periods or ())
    }
    pnl_periods = []
    for p in fs.income_statement_periods:
        rp = re_by_idx.get(p.period_index)
        pnl_periods.append({
            "period": p.period_index,
            "date": _fmt_date(p.period_end),
            "revenues_keur": _f(p.revenue_keur),
            "operating_expenses_keur": _f(p.opex_keur),
            "depreciation_keur": _f(p.book_depreciation_keur),
            "ebit_keur": _f(p.ebit_keur),
            "senior_interest_expense_keur": _f(p.senior_interest_expense_keur),
            "shl_interest_expense_keur": _f(p.shl_interest_expense_keur),
            "earnings_before_tax_keur": _f(p.earnings_before_tax_keur),
            "cit_accrual_keur": _f(p.cit_accrual_keur),
            "net_income_keur": _f(p.net_income_keur),
            "retained_earnings_keur": _f(rp.closing_retained_earnings_keur if rp else None),
            "net_dividends_keur": _f(rp.legal_equity_distribution_keur if rp else None),
        })
        if hasattr(p, "junior_interest_expense_keur"):
            pnl_periods[-1]["junior_interest_expense_keur"] = _f(p.junior_interest_expense_keur)

    # Balance sheet periods — FinancialStatementsResult.balance_sheet_periods
    from app.export.clean_statements_adapter import _bs_complete_totals

    fa_by_idx = {
        fp.period_index: fp
        for fp in (getattr(fs, "fixed_asset_periods", None) or ())
    }
    # Construction flag from the income statement's own period classification (D-6: a construction column can
    # now carry a balance check, so "no balance check" is no longer a construction proxy).
    _is_con_by_idx = {
        ip.period_index: bool(getattr(ip, "is_construction", False))
        for ip in (getattr(fs, "income_statement_periods", None) or ())
    }
    bs_periods = []
    for p in fs.balance_sheet_periods:
        fa = fa_by_idx.get(p.period_index)
        if p.gross_fixed_assets_keur is not None and p.accumulated_book_depreciation_keur is not None:
            net_fixed = _f(float(p.gross_fixed_assets_keur) - float(p.accumulated_book_depreciation_keur))
        else:
            net_fixed = _f(fa.net_fixed_assets_keur if fa else None)
        ta, tle = _bs_complete_totals(p)
        is_con = getattr(p, "is_construction", None)
        if is_con is None:
            is_con = _is_con_by_idx.get(p.period_index)
        if is_con is None:
            is_con = p.balance_check_keur is None
        bs_periods.append({
            "period_index": p.period_index,
            "date": _fmt_date(p.period_end),
            "is_construction": bool(is_con),
            "gross_fixed_assets_keur": _f(p.gross_fixed_assets_keur),
            "accumulated_book_depreciation_keur": _f(p.accumulated_book_depreciation_keur),
            "net_fixed_assets_keur": net_fixed,
            "dsra_balance_keur": _f(p.dsra_balance_keur),
            "distribution_account_keur": _f(getattr(p, "distribution_account_balance_keur", None)),
            "cash_keur": _f(p.unrestricted_cash_keur),
            # D-6: SHL prefunding cash held for construction uses (posted construction columns; else None).
            "construction_prefunding_cash_keur": _f(getattr(p, "construction_prefunding_cash_keur", None)),
            "total_assets_keur": _f(ta),
            "share_capital_keur": _f(p.share_capital_keur),
            "share_premium_keur": _f(getattr(p, "share_premium_keur", None)),
            "additional_equity_keur": _f(getattr(p, "additional_equity_keur", None)),
            "legal_reserve_keur": _f(getattr(p, "legal_reserve_keur", None)),
            "retained_earnings_keur": _f(p.retained_earnings_keur),
            "shl_balance_keur": _f(p.shl_balance_keur),
            "senior_balance_keur": _f(p.senior_debt_balance_keur),
            "net_cit_payable_keur": _f(getattr(p, "net_cit_payable_keur", None)),
            "total_liabilities_equity_keur": _f(tle),
            "balance_check_keur": _f(p.balance_check_keur),
        })
        if hasattr(p, "junior_debt_balance_keur"):
            bs_periods[-1]["junior_balance_keur"] = _f(p.junior_debt_balance_keur)

    # PF Cash Waterfall periods — FinancialStatementsResult.pf_cash_waterfall_periods
    pf_periods = []
    for p in fs.pf_cash_waterfall_periods:
        # senior_total_ds = cash interest + principal
        senior_ds = _f(
            (p.senior_cash_interest_keur or 0) + (p.senior_principal_keur or 0)
        )
        # dsra_funding = top-up minus draw
        dsra_fund = _f(
            (p.dsra_top_up_keur or 0) - (p.dsra_draw_keur or 0)
        )
        # fcf_junior = post_senior_cash after DSRA movements
        fcf_jr = _f(
            (p.post_senior_cash_keur or 0)
            - (p.dsra_top_up_keur or 0)
            + (p.dsra_draw_keur or 0)
            + (p.dsra_release_keur or 0)
        )
        # fcf_for_distribution = distribution_account inflow (before SHL/equity)
        fcf_dist = _f(p.distribution_account_inflow_keur)
        # net_dividends = legal equity distributions
        net_div = _f(p.legal_equity_distribution_keur)
        pf_periods.append({
            "period_index": p.period_index,
            "date": _fmt_date(p.cashflow_date),
            "is_construction": bool(getattr(p, "is_construction", False)),
            "revenue_cash_keur": _f(p.revenue_cash_keur),
            "opex_cash_keur": _f(p.opex_cash_keur),
            "ebitda_cash_keur": _f(p.ebitda_keur),
            "cash_tax_keur": _f(p.cash_tax_keur),
            "fcf_banks_keur": _f(p.fcf_banks_keur),
            "senior_cash_interest_keur": _f(getattr(p, "senior_cash_interest_keur", None)),
            "senior_principal_keur": _f(getattr(p, "senior_principal_keur", None)),
            "senior_total_ds_keur": senior_ds,
            "post_senior_cash_keur": _f(getattr(p, "post_senior_cash_keur", None)),
            "dsra_top_up_keur": _f(getattr(p, "dsra_top_up_keur", None)),
            "dsra_draw_keur": _f(getattr(p, "dsra_draw_keur", None)),
            "dsra_funding_keur": dsra_fund,
            "dsra_release_keur": _f(p.dsra_release_keur),
            "fcf_junior_keur": fcf_jr,
            "fcf_for_distribution_keur": fcf_dist,
            "distribution_account_inflow_keur": _f(getattr(p, "distribution_account_inflow_keur", None)),
            "distribution_account_release_keur": _f(getattr(p, "distribution_account_release_keur", None)),
            "distribution_account_closing_keur": _f(getattr(p, "distribution_account_closing_keur", None)),
            "shl_cash_interest_keur": _f(getattr(p, "shl_cash_interest_keur", None)),
            "shl_pik_keur": _f(getattr(p, "shl_pik_keur", None)),
            "shl_principal_paid_keur": _f(getattr(p, "shl_principal_paid_keur", None)),
            "shl_unpaid_principal_keur": _f(getattr(p, "shl_unpaid_principal_keur", None)),
            "net_dividends_keur": net_div,
        })
        if hasattr(p, "junior_debt_service_keur"):
            pf_periods[-1].update({"junior_cash_interest_keur": _f(p.junior_cash_interest_keur),
                "junior_principal_keur": _f(p.junior_principal_keur),
                "junior_debt_service_keur": _f(p.junior_debt_service_keur),
                "post_junior_cash_keur": _f(p.post_junior_cash_keur)})

    out = {
        "pnl": {"periods": pnl_periods},
        "balance_sheet": {"periods": bs_periods},
        "pf_cash_waterfall": {"periods": pf_periods},
        "source": "assemble_financial_statements(WaterfallResult)",
    }
    if getattr(getattr(getattr(clean_run, "project_inputs", None), "technical", None), "bess_native_config_json", ""):
        # A completed native Storage calculation is not an accounting opinion.
        # Keep the engine's actual statement statuses next to the returned evidence.
        out["status"] = _status_name(fs.status)
        out["balance_sheet"]["status"] = _status_name(fs.balance_sheet_status)
    bridge = _serialize_construction_bridge(clean_run, _fmt_date, _f) if clean_run is not None else None
    if bridge is not None:
        out["construction_bridge"] = bridge
    kept = getattr(getattr(clean_run, "g2c_result", None), "terminal_cash", None)
    if kept is not None:
        out["terminal_cash"] = _serialize_terminal_cash(kept, fs, _fmt_date, _f)
    dated = getattr(getattr(getattr(clean_run, "g2c_result", None), "return_summary", None), "dated_returns", None)
    if dated is not None:
        out["return_dates"] = _serialize_return_dates(dated, _fmt_date)
    return out


def _serialize_return_dates(dated, _fmt_date) -> dict:
    """The dated list behind each IRR, unrounded, so that a user can repeat the calculation."""
    def _f(v):
        return None if v is None else float(v)

    def series(s) -> dict:
        kinds = list(dict.fromkeys(m.kind for m in s.movements))
        rows = {day: {"date": _fmt_date(day), "net_keur": _f(net), **{k: 0.0 for k in kinds}} for day, net in s.net}
        for m in s.movements:
            rows[m.cashflow_date][m.kind] += float(m.amount_keur)
        return {"xirr": _f(s.xirr), "xirr_status": s.xirr_status, "more_than_one_solution_possible": s.sign_changes > 1,
                "kinds": kinds, "rows": list(rows.values())}
    first = dated.first_difference
    return {
        "method": dated.method_id, "construction_dates": dated.construction_dates,
        "construction": [{"period_start": _fmt_date(r.period_start), "period_end": _fmt_date(r.period_end),
                          "building_costs_keur": _f(r.building_costs_keur), "developer_costs_keur": _f(r.developer_costs_keur),
                          "equity_paid_in_keur": _f(r.equity_paid_in_keur),
                          "shareholder_loan_paid_in_keur": _f(r.shareholder_loan_paid_in_keur)} for r in dated.construction],
        "project": series(dated.project), "equity": series(dated.equity), "sponsor": series(dated.sponsor),
        "project_xirr_before": _f(dated.project_xirr_before),
        "first_difference": None if first is None else {
            "date": _fmt_date(first[0]), "project_keur": _f(first[1]), "equity_keur": _f(first[2])},
    }


def _serialize_terminal_cash(kept, fs, _fmt_date, _f) -> dict:
    """Cash kept for coming payments, one row per date, with the balance sheet of every date after operation."""
    from financial_engine.terminal_cash import after_operation_balances

    last = fs.balance_sheet_periods[-1]
    cash = sum(float(getattr(last, name, None) or 0.0) for name in (
        "unrestricted_cash_keur", "dsra_balance_keur", "distribution_account_balance_keur"))
    balances = {b.balance_date: b for b in after_operation_balances(
        kept, closing_cash_keur=cash, closing_tax_payable_keur=float(last.net_cit_payable_keur or 0.0),
        closing_balance_check_keur=float(last.balance_check_keur or 0.0))} if kept.rows_after_operation else {}
    first_after = max((r.period_index for r in kept.rows if not r.after_operation), default=0) + 1
    periods = []
    for number, row in enumerate(kept.rows_after_operation):
        balance = balances[row.cash_date]
        periods.append((first_after + number, row, {
            "total_cash_keur": _f(balance.cash_keur), "net_cit_payable_keur": _f(balance.tax_payable_keur),
            "balance_check_keur": _f(balance.balance_check_keur)}))
    return {
        "method": kept.method_id,
        "first_shortfall_date": _fmt_date(kept.first_shortfall_date),
        "first_shortfall_keur": None if kept.first_shortfall_keur is None else _f(kept.first_shortfall_keur),
        "periods": [{
            "period_index": index, "date": _fmt_date(row.cash_date), "after_operation": row.after_operation,
            "opening_cash_keur": _f(row.opening_keur), "cash_needed_keur": _f(row.required_keur),
            "cash_kept_keur": _f(row.kept_keur), "cash_released_keur": _f(row.released_keur),
            "payment_keur": _f(row.payment_keur), "closing_cash_keur": _f(row.closing_keur), **extra,
        } for index, row, extra in [*((r.period_index, r, {}) for r in kept.rows if not r.after_operation), *periods]],
    }


def _status_name(status) -> str | None:
    """Stable string for an engine ReturnMetricStatus (None stays None, never 'OK' by default)."""
    if status is None:
        return None
    return getattr(status, "value", None) or getattr(status, "name", None) or str(status)


def _serialize_debt_construction(clean_run, sd, _fmt_date, _f) -> tuple[list[dict] | None, dict | None]:
    """Serialize construction-phase senior debt bridge & COD FC DSRA funding."""
    fr = getattr(getattr(clean_run, "g2c_result", None), "financing_result", None)
    cf = getattr(fr, "construction_financing", None)
    cfu = getattr(fr, "construction_funding", None)
    if cf is None:
        return None, None
    ends = getattr(cf, "period_end_dates", ()) or ()
    starts = getattr(cf, "period_start_dates", ()) or ()
    draws = getattr(cf, "senior_draws_keur", ()) or ()
    cums = getattr(cf, "cumulative_senior_keur", ()) or ()
    idcs = getattr(cf, "senior_idc_accrual_keur", ()) or ()
    idc_caps = getattr(cf, "senior_idc_capitalized_uses_keur", ()) or ()
    fees = getattr(cf, "senior_commitment_fee_accrual_keur", ()) or ()
    structs = getattr(cf, "structuring_fee_keur", ()) or ()

    con_periods = []
    prev_cum = 0.0
    for idx in range(len(ends)):
        closing = float(cums[idx]) if idx < len(cums) else prev_cum
        con_periods.append({
            "period_index": idx + 1,
            "period_start": _fmt_date(starts[idx]) if idx < len(starts) else None,
            "period_end": _fmt_date(ends[idx]),
            "senior_opening_keur": _f(prev_cum),
            "senior_draw_keur": _f(draws[idx]) if idx < len(draws) else None,
            "senior_idc_accrual_keur": _f(idcs[idx]) if idx < len(idcs) else None,
            "senior_idc_capitalized_keur": _f(idc_caps[idx]) if idx < len(idc_caps) else None,
            "senior_commitment_fee_keur": _f(fees[idx]) if idx < len(fees) else None,
            "structuring_fee_keur": _f(structs[idx]) if idx < len(structs) else None,
            "senior_closing_keur": _f(closing),
        })
        prev_cum = closing

    nc = getattr(cfu, "non_construction_fc_use", None)
    cod_fc_funding = None
    if nc is not None:
        last_con_senior = float(cums[-1]) if cums else 0.0
        cod_sr_draw = float(getattr(nc, "senior_draw_keur", 0.0) or 0.0)
        sd_openings = getattr(sd, "senior_debt_opening_keur", ()) or () if sd is not None else ()
        first_op_open = float(sd_openings[0]) if sd_openings else None
        bridge_residual = (last_con_senior + cod_sr_draw - first_op_open) if first_op_open is not None else None
        cod_fc_funding = {
            "uses_keur": _f(getattr(nc, "uses_keur", None)),
            "senior_draw_keur": _f(cod_sr_draw),
            "total_sources_keur": _f(getattr(nc, "total_sources_keur", None)),
            "residual_keur": _f(getattr(nc, "residual_keur", None)),
            "last_construction_senior_closing_keur": _f(last_con_senior),
            "first_operating_senior_opening_keur": _f(first_op_open),
            "bridge_residual_keur": _f(bridge_residual),
        }
    return con_periods, cod_fc_funding


def _serialize_debt_schedule(result, *, clean_run=None) -> dict:
    """Serialize the senior debt schedule from WaterfallResult to a JSON-safe dict.

    Phase E2/E5: read-only serialization of already-computed engine output.
    No financial calculations are performed here — only reads fields already
    set by the waterfall engine on each WaterfallPeriod.

    Structure returned:
      {
        "periods": [
          {
            "period": int,
            "date": str (ISO),
            "year_index": int,
            "period_in_year": int,
            "is_operation": bool,
            "senior_balance_keur": float | None,
            "senior_principal_keur": float | None,
            "senior_interest_keur": float | None,
            "senior_ds_keur": float | None,
            "dscr": float | None,
            "dsra_balance_keur": float | None,
            "dsra_contribution_keur": float | None,
          },
          ...
        ],
        "summary": {
          "total_senior_ds_keur": float | None,
          "actual_min_dscr": float | None,
          "actual_avg_dscr": float | None,
          "target_dscr": float | None,
        },
        "source": "WaterfallResult.periods (per-period engine output)",
      }
    """
    def _fmt_date(d):
        return d.isoformat() if d else None

    def _f(v):
        """Round to 2dp for display; handle non-finite values."""
        try:
            f = float(v)
            if f != f or abs(f) == float("inf"):
                return None
            return round(f, 2)
        except (TypeError, ValueError):
            return None

    sd = None
    senior_opening_map: dict[int, Any] = {}
    if clean_run is not None:
        fr = getattr(getattr(clean_run, "g2c_result", None), "financing_result", None)
        sd = getattr(getattr(fr, "project_model_result", None), "senior_debt", None)
        if sd is not None:
            for idx, op in zip(getattr(sd, "period_indices", ()) or (), getattr(sd, "senior_debt_opening_keur", ()) or ()):
                senior_opening_map[int(idx)] = op

    periods_out = []
    for p in getattr(result, "periods", []):
        p_idx = getattr(p, "period", None)
        is_op = bool(getattr(p, "is_operation", False))
        sr_open = (
            _f(senior_opening_map[int(p_idx)])
            if (is_op and isinstance(p_idx, (int, float)) and not isinstance(p_idx, bool) and int(p_idx) in senior_opening_map)
            else None
        )
        periods_out.append({
            "period": p_idx,
            "date": _fmt_date(getattr(p, "date", None)),
            "year_index": getattr(p, "year_index", None),
            "period_in_year": getattr(p, "period_in_year", None),
            "is_operation": is_op,
            "axis": "OPERATING" if is_op else "CONSTRUCTION",
            "senior_opening_keur": sr_open,
            "senior_balance_keur": _f(getattr(p, "senior_balance_keur", None)),
            "senior_principal_keur": _f(getattr(p, "senior_principal_keur", None)),
            "senior_interest_keur": _f(getattr(p, "senior_interest_keur", None)),
            "senior_ds_keur": _f(getattr(p, "senior_ds_keur", None)),
            "dscr": _f(getattr(p, "dscr", None)),
            "dsra_balance_keur": _f(getattr(p, "dsra_balance_keur", None)),
            "dsra_contribution_keur": _f(getattr(p, "dsra_contribution_keur", None)),
        })

    out = {
        "periods": periods_out,
        "summary": {
            "total_senior_ds_keur": _f(getattr(result, "total_senior_ds_keur", None)),
            "actual_min_dscr": _f(getattr(result, "actual_min_dscr", None)),
            "actual_avg_dscr": _f(getattr(result, "actual_avg_dscr", None)),
            "target_dscr": _f(getattr(result, "target_dscr", None)),
            "min_llcr": _f(getattr(result, "min_llcr", None)),
            "periods_in_lockup": getattr(result, "periods_in_lockup", None),
        },
        "source": "WaterfallResult.periods (per-period engine output)",
    }
    if clean_run is not None:
        con_periods, cod_fc = _serialize_debt_construction(clean_run, sd, _fmt_date, _f)
        if con_periods is not None:
            out["construction_periods"] = con_periods
        if cod_fc is not None:
            out["cod_fc_funding"] = cod_fc
    return out


def _serialize_tax_schedule(result) -> dict:
    """Serialize the tax schedule from WaterfallResult to a JSON-safe dict.

    Phase F2: read-only serialization of already-computed engine output.
    No financial calculations are performed here — only reads fields already
    set by the waterfall engine on each WaterfallPeriod.

    Structure returned:
      {
        "periods": [
          {
            "period": int,
            "date": str (ISO),
            "year_index": int,
            "period_in_year": int,
            "is_operation": bool,
            "taxable_profit_keur": float | None,
            "tax_keur": float | None,
            "cf_after_tax_keur": float | None,
            "corporate_tax_cash_keur": float | None,
            "tax_depreciation_audit_keur": float | None,
            "taxable_income_before_losses_audit_keur": float | None,
            "tax_loss_opening_audit_keur": float | None,
            "tax_loss_used_audit_keur": float | None,
            "tax_loss_closing_audit_keur": float | None,
            "taxable_profit_after_losses_audit_keur": float | None,
            "cit_accrual_audit_keur": float | None,
            "cash_tax_current_period_audit_keur": float | None,
          },
          ...
        ],
        "summary": {
          "total_tax_keur": float | None,
        },
        "source": "WaterfallResult.periods (per-period engine output)",
      }
    """
    def _fmt_date(d):
        return d.isoformat() if d else None

    def _f(v):
        """Round to 2dp for display; handle non-finite values."""
        try:
            f = float(v)
            if f != f or abs(f) == float("inf"):
                return None
            return round(f, 2)
        except (TypeError, ValueError):
            return None

    periods_out = []
    for p in getattr(result, "periods", []):
        periods_out.append({
            "period": getattr(p, "period", None),
            "date": _fmt_date(getattr(p, "date", None)),
            "year_index": getattr(p, "year_index", None),
            "period_in_year": getattr(p, "period_in_year", None),
            "is_operation": bool(getattr(p, "is_operation", False)),
            "taxable_profit_keur": _f(getattr(p, "taxable_profit_keur", None)),
            "tax_keur": _f(getattr(p, "tax_keur", None)),
            "cf_after_tax_keur": _f(getattr(p, "cf_after_tax_keur", None)),
            "corporate_tax_cash_keur": _f(getattr(p, "corporate_tax_cash_keur", None)),
            "tax_depreciation_audit_keur": _f(getattr(p, "tax_depreciation_audit_keur", None)),
            "taxable_income_before_losses_audit_keur": _f(getattr(p, "taxable_income_before_losses_audit_keur", None)),
            "tax_loss_opening_audit_keur": _f(getattr(p, "tax_loss_opening_audit_keur", None)),
            "tax_loss_used_audit_keur": _f(getattr(p, "tax_loss_used_audit_keur", None)),
            "tax_loss_closing_audit_keur": _f(getattr(p, "tax_loss_closing_audit_keur", None)),
            "taxable_profit_after_losses_audit_keur": _f(getattr(p, "taxable_profit_after_losses_audit_keur", None)),
            "cit_accrual_audit_keur": _f(getattr(p, "cit_accrual_audit_keur", None)),
            "cash_tax_current_period_audit_keur": _f(getattr(p, "cash_tax_current_period_audit_keur", None)),
        })

    return {
        "periods": periods_out,
        "summary": {
            "total_tax_keur": _f(getattr(result, "total_tax_keur", None)),
        },
        # Annual FIFO tax-loss ledger with its tax-year-end period assignment (shared placement);
        # the per-period loss rows above come from the same placement. None = not available.
        "annual_loss_ledger": getattr(result, "tax_loss_ledger", None),
        "source": "WaterfallResult.periods (per-period engine output)",
    }


def _serialize_distribution_schedule(result) -> dict:
    """Serialize the distribution schedule from WaterfallResult to a JSON-safe dict.

    Phase G1: read-only serialization of already-computed engine output.
    No financial calculations are performed here — only reads fields already
    set by the waterfall engine on each WaterfallPeriod.

    Structure returned:
      {
        "periods": [...],
        "summary": {...},
        "source": "WaterfallResult.periods (per-period engine output)",
      }
    """
    def _fmt_date(d):
        return d.isoformat() if d else None

    def _f(v):
        """Round to 2dp for display; handle non-finite values."""
        try:
            f = float(v)
            if f != f or abs(f) == float("inf"):
                return None
            return round(f, 2)
        except (TypeError, ValueError):
            return None

    periods_out = []
    for p in getattr(result, "periods", []):
        periods_out.append({
            "period": getattr(p, "period", None),
            "date": _fmt_date(getattr(p, "date", None)),
            "year_index": getattr(p, "year_index", None),
            "period_in_year": getattr(p, "period_in_year", None),
            "is_operation": bool(getattr(p, "is_operation", False)),
            "distribution_keur": _f(getattr(p, "distribution_keur", None)),
            "cash_sweep_keur": _f(getattr(p, "cash_sweep_keur", None)),
            "cum_distribution_keur": _f(getattr(p, "cum_distribution_keur", None)),
            "lockup_active": bool(getattr(p, "lockup_active", False)),
            "cf_after_reserves_keur": _f(getattr(p, "cf_after_reserves_keur", None)),
            "dsra_balance_keur": _f(getattr(p, "dsra_balance_keur", None)),
            "dsra_contribution_keur": _f(getattr(p, "dsra_contribution_keur", None)),
            "mra_balance_keur": _f(getattr(p, "mra_balance_keur", None)),
            "mra_contribution_keur": _f(getattr(p, "mra_contribution_keur", None)),
            "legacy_distribution_keur": _f(getattr(p, "legacy_distribution_keur", None)),
            "da_paid_distribution_keur": _f(getattr(p, "da_paid_distribution_keur", None)),
            "distribution_source": getattr(p, "distribution_source", "") or "",
            "distribution_wiring_delta_keur": _f(getattr(p, "distribution_wiring_delta_keur", None)),
        })

    total_dist = getattr(result, "total_distribution_keur", None)
    raw_source = getattr(result, "distribution_source", "") or ""
    # Normalise empty distribution_source to a meaningful label
    distribution_source_label = raw_source if raw_source else (
        "waterfall" if (total_dist and total_dist > 0) else "none"
    )
    return {
        "periods": periods_out,
        "summary": {
            "total_distribution_keur": _f(total_dist),
            "legacy_distribution_keur": _f(getattr(result, "legacy_distribution_keur", None)),
            "da_paid_distribution_keur": _f(getattr(result, "da_paid_distribution_keur", None)),
            "distribution_source": distribution_source_label,
            "distribution_wiring_delta_keur": _f(getattr(result, "distribution_wiring_delta_keur", None)),
        },
        "source": "WaterfallResult.periods (per-period engine output)",
    }


def _serialize_sponsor_schedule(cashflow_result, irr_result, moic_result) -> dict:
    """Serialize sponsor engine results to a JSON-safe dict for sessionStorage.

    Phase H2: read-only serialization of already-computed engine output.
    No sponsor economic calculations are performed here — only reads fields
    from SponsorCashflowResult, SponsorIrrResult, SponsorMoicResult.

    Structure returned:
      {
        "periods": [
          {
            "period_index": int,
            "equity_injected_keur": float | None,
            "distribution_received_keur": float | None,
            "wht_on_distribution_keur": float | None,
            "net_cashflow_keur": float | None,
            "capital_account_balance_keur": float | None,
          },
          ...
        ],
        "summary": {
          "total_equity_injected_keur": float | None,
          "total_distributions_received_keur": float | None,
          "total_wht_keur": float | None,
          "total_net_cashflow_keur": float | None,
          "gross_sponsor_return_multiple": float | None,
          "gross_sponsor_irr": float | None,
          "gross_sponsor_moic": float | None,
          "xirr_converged": bool,
          "investor_id": str,
          "entity_code": str,
        },
        "source": "SponsorCashflowRunner + SponsorIrrRunner + SponsorMoicRunner",
      }
    """
    def _f(v):
        """Round to 2dp for display; handle non-finite values."""
        try:
            f = float(v)
            if f != f or abs(f) == float("inf"):
                return None
            return round(f, 2)
        except (TypeError, ValueError):
            return None

    periods_out = []
    for p in getattr(cashflow_result, "period_results", []):
        periods_out.append({
            "period_index": getattr(p, "period_index", None),
            "equity_injected_keur": _f(getattr(p, "equity_injected_keur", None)),
            "distribution_received_keur": _f(getattr(p, "distribution_received_keur", None)),
            "wht_on_distribution_keur": _f(getattr(p, "wht_on_distribution_keur", None)),
            "net_cashflow_keur": _f(getattr(p, "net_cashflow_keur", None)),
            "capital_account_balance_keur": _f(getattr(p, "capital_account_balance_keur", None)),
        })

    # IRR from SponsorIrrResult
    gross_irr = getattr(irr_result, "gross_sponsor_irr", None)
    xirr_converged = bool(getattr(irr_result, "xirr_converged", False))

    # MOIC from SponsorMoicResult
    gross_moic = getattr(moic_result, "gross_sponsor_moic", None)

    return {
        "periods": periods_out,
        "summary": {
            "total_equity_injected_keur": _f(getattr(cashflow_result, "total_equity_injected_keur", None)),
            "total_distributions_received_keur": _f(getattr(cashflow_result, "total_distributions_received_keur", None)),
            "total_wht_keur": _f(getattr(cashflow_result, "total_wht_keur", None)),
            "total_net_cashflow_keur": _f(getattr(cashflow_result, "total_net_cashflow_keur", None)),
            "gross_sponsor_return_multiple": _f(getattr(cashflow_result, "gross_sponsor_return_multiple", None)),
            "gross_sponsor_irr": _f(gross_irr),
            "gross_sponsor_moic": _f(gross_moic),
            "xirr_converged": xirr_converged,
            "investor_id": getattr(cashflow_result, "investor_id", ""),
            "entity_code": getattr(cashflow_result, "entity_code", ""),
        },
        "source": "SponsorCashflowRunner + SponsorIrrRunner + SponsorMoicRunner",
    }
