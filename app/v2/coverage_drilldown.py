"""Explanatory display for one selected Run; never changes cash, legal thresholds, or the saved ratio."""
from collections.abc import Mapping
from math import fsum, isfinite, isclose

from app.v2.financing_sources_uses_projection import FinancingEvidenceInvalid, build_sources_uses_projection
from app.v2.financing_trace_projection import _facility
from app.workbook.runtime_projection import thaw_runtime_payload


def finite(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value)


def ratio_display_basis(row, cash_tolerance_keur):
    """Use the existing cash diagnostic scale AND sub-minor-unit balances. Never waive an obligation."""
    service = row.get("debt_service_keur")
    if service == 0 and finite(service):
        return "ZERO_SERVICE"
    balances = [row.get(k) for k in ("senior_opening_keur", "senior_closing_keur")]
    components = [row.get(k) for k in ("principal_keur", "interest_keur")]
    if (finite(service) and 0 < service <= cash_tolerance_keur
            and all(finite(v) and 0 <= v < 0.00001 for v in balances)
            and all(finite(v) and 0 <= v <= cash_tolerance_keur for v in components)
            and isclose(fsum(components), service, rel_tol=1e-10, abs_tol=0.0)):
        return "BELOW_CASH_RESOLUTION"
    return "RAW"


def raw_tail_evidence(series, tolerance, summary_average):
    """Explain a raw ratio below cash resolution separately from the measured covenant population.

    Call only on series built from digest-verified records. An average is affected only
    if that persisted average independently matches the raw (including-tail) population.
    """
    raw = [r for r in series if finite(r.get("raw_recorded_dscr"))]
    tails = [r for r in raw if ratio_display_basis(r, tolerance) == "BELOW_CASH_RESOLUTION"]
    if not tails:
        return None
    r = min(tails, key=lambda x: x["raw_recorded_dscr"])
    mean = fsum(x["raw_recorded_dscr"] / len(raw) for x in raw)
    # Match stored double precision, not a financial or covenant tolerance.
    average_includes_tail = finite(summary_average) and isclose(mean, summary_average, rel_tol=1e-12, abs_tol=1e-12)
    return {**{k:r.get(k) for k in ("period_index", "date", "base_cfads_keur", "debt_service_keur",
                 "principal_keur", "interest_keur", "senior_opening_keur", "senior_closing_keur", "cash_after_senior_keur")},
            "dscr":r["raw_recorded_dscr"], "shortfall_keur":None, "display_basis":"BELOW_CASH_RESOLUTION",
            "facilities":[], "facility_reason":"No individual lender allocation is inferred from this aggregate diagnostic.",
            "observation_count":len(tails), "average_includes_tail":bool(average_includes_tail)}


def weakest_period(entry, series, achieved, state, tolerance):
    """Use the persisted minimum and its native date/index. No selected-history fallback to current inputs."""
    point = achieved.get("period") or {}
    pos = point.get("period_index")
    matches = [r for r in series if r.get("period_index") == pos and pos is not None]
    if (not achieved.get("available") or len(matches) != 1
            or not finite(achieved.get("min")) or achieved["min"] != matches[0].get("dscr")):
        return None
    row = matches[0]
    out = {k: row.get(k) for k in ("period_index", "date", "dscr", "base_cfads_keur", "debt_service_keur",
                                    "principal_keur", "interest_keur", "senior_opening_keur", "senior_closing_keur",
                                    "shortfall_keur", "cash_after_senior_keur")}
    out.update(display_basis=ratio_display_basis(row, tolerance), facilities=[],
               facility_reason="Aggregate Senior evidence only; no facility allocation inferred.")
    raw = getattr(entry, "runtime_summary", None) or {}
    evidence = raw.get("financing_evidence") if isinstance(raw, Mapping) else None
    schedules = evidence.get("facility_schedules") if isinstance(evidence, Mapping) else None
    if not schedules:
        return out
    # Reuse the construction funding and operating-ledger checks, bound to this immutable Run.
    snapshot = getattr(entry, "runtime_snapshot_id", None)
    composite = getattr(entry, "composite_hash", None)
    if not snapshot or not composite:
        return out
    try:
        su = build_sources_uses_projection(runtime_result=entry, freshness="STALE" if state=="HISTORICAL" else state,
            run_kind="HISTORICAL_RUN" if state=="HISTORICAL" else "LAST_RUN",
            integrity_evidence=getattr(entry, "integrity_evidence", None), expected_snapshot_id=snapshot,
            expected_composite_hash=composite, expected_scenario_id=getattr(entry,"last_runtime_scenario_id",None))
        funding = su.get("instrument_view") or {}
        if not funding.get("available") or funding.get("mode") != "TWO_SENIOR" or funding.get("status") != "RECONCILED":
            return out
        dates = {r["period_index"]: r["date"] for r in series if r.get("date")}
        parts = []
        amounts = ("opening_keur", "principal_keur", "interest_keur", "debt_service_keur", "closing_keur")
        for raw_fac, source in zip(schedules, funding["instruments"], strict=True):
            # Persisted structures may be frozen tuples. Use the same well-tested adapter as the trace route.
            facility = _facility(thaw_runtime_payload(raw_fac), source, dates)
            if facility["status"] != "RECONCILED" or raw_fac["instrument_id"] != source["instrument_id"]:
                return out
            axis = list(raw_fac["period_indices"])
            if pos not in axis:
                if pos <= facility["maturity"] or raw_fac["closing_keur"][-1] != 0:
                    return out
                values = dict.fromkeys(amounts, 0.0)  # closed facility after evidenced zero maturity
            else:
                index = axis.index(pos)
                values = {k:raw_fac[k][index] for k in amounts}
            parts.append({"instrument_id": source["instrument_id"], "drawn_keur": source["drawn"].value,
                          "maturity_date": facility["maturity_date"], **values})
        if len(parts)!=2:
            return out
        for key, aggregate in zip(amounts,("senior_opening_keur","principal_keur","interest_keur","debt_service_keur","senior_closing_keur"),strict=True):
            if not finite(row.get(aggregate)) or abs(fsum(p[key] for p in parts)-row[aggregate]) > tolerance:
                return out
        out.update(facilities=parts,facility_reason="")
    except (FinancingEvidenceInvalid, KeyError, TypeError, ValueError):
        out["facility_reason"]="Facility evidence is missing or does not reconcile to this Run; no split is shown."
    return out
