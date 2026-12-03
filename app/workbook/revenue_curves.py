"""Authoritative Solar/Wind annual merchant & CO2 certificate curve helpers.

No second calculator and no browser math:
- Schedule validation enforces strict structural, type, finite, non-negative,
  range, row-count, duplicate, and contiguous-year checks without silent
  interpolation or gap filling.
- Operating calendar year resolution uses the exact canonical PeriodEngine +
  OD-TIME-01/v1 contractual calendar (or LEGACY_CALENDAR/v0 when explicitly
  selected) that Run uses.
- Scenario override binding validates and replaces explicit keys without
  hidden scalar/schedule double-counting.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
from datetime import date
from typing import Any, Mapping, Sequence

MERCHANT_SNAPSHOT_KEY = "rev_merchant_price_curve_json"
CO2_CURVE_SNAPSHOT_KEY = "rev_co2_price_curve_json"
CO2_ENABLED_SNAPSHOT_KEY = "rev_co2_enabled"
CO2_SCALAR_SNAPSHOT_KEY = "rev_co2_price_eur_mwh"

MAX_CURVE_BYTES = 65_536
MAX_CURVE_ROWS = 100
MIN_CALENDAR_YEAR = 1900
MAX_CALENDAR_YEAR = 2200
ADMITTED_TECHNOLOGIES = frozenset({"solar", "wind"})


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def validate_annual_price_curve_json(
    raw: str,
    *,
    label: str = "Merchant curve",
) -> list[dict[str, Any]]:
    """Validate and parse a contiguous annual schedule JSON string.

    Expected format: ``[{"year": 2030, "price_eur_mwh": 75.12}, ...]``.
    Rejects non-strings, oversized payloads, invalid JSON, non-arrays, empty
    lists, >100 rows, booleans (for either year or price), fractional or
    out-of-range years, non-numeric/nonfinite/negative prices, duplicate years,
    and non-contiguous year gaps.
    """
    if not isinstance(raw, str):
        raise ValueError(f"{label} must be a JSON string")
    if len(raw.encode("utf-8")) > MAX_CURVE_BYTES:
        raise ValueError(f"{label} exceeds maximum payload size of {MAX_CURVE_BYTES} bytes")

    try:
        items = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"Invalid JSON: {exc}") from exc

    if not isinstance(items, list):
        raise ValueError(f"{label} must be a JSON array")
    if not items:
        raise ValueError(f"{label} must not be empty")
    if len(items) > MAX_CURVE_ROWS:
        raise ValueError(f"{label} exceeds maximum of {MAX_CURVE_ROWS} rows")

    parsed: list[dict[str, Any]] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Item {i} is not an object")
        if "year" not in item:
            raise ValueError(f"Item {i} missing 'year'")
        if "price_eur_mwh" not in item:
            raise ValueError(f"Item {i} missing 'price_eur_mwh'")

        raw_year = item["year"]
        if _is_bool(raw_year):
            raise ValueError(f"Item {i} 'year' must be an integer, got {raw_year!r}")
        if isinstance(raw_year, float):
            if not math.isfinite(raw_year) or raw_year != int(raw_year):
                raise ValueError(
                    f"Item {i} 'year' must be a whole-number calendar year, "
                    f"got {raw_year!r} (fractional years are not supported)"
                )
            year = int(raw_year)
        elif isinstance(raw_year, int):
            year = raw_year
        elif isinstance(raw_year, str):
            stripped_yr = raw_year.strip()
            if not stripped_yr:
                raise ValueError(f"Item {i} 'year' must be an integer, got {raw_year!r}")
            try:
                as_float = float(stripped_yr)
            except (TypeError, ValueError):
                raise ValueError(f"Item {i} 'year' must be an integer, got {raw_year!r}")
            if not math.isfinite(as_float) or as_float != int(as_float):
                raise ValueError(
                    f"Item {i} 'year' must be a whole-number calendar year, "
                    f"got {raw_year!r} (fractional years are not supported)"
                )
            year = int(as_float)
        else:
            raise ValueError(f"Item {i} 'year' must be an integer, got {raw_year!r}")

        if year < MIN_CALENDAR_YEAR or year > MAX_CALENDAR_YEAR:
            raise ValueError(
                f"Item {i} 'year' {year} is out of range ({MIN_CALENDAR_YEAR}..{MAX_CALENDAR_YEAR})"
            )

        raw_price = item["price_eur_mwh"]
        if _is_bool(raw_price) or raw_price is None or not isinstance(raw_price, (int, float, str)):
            raise ValueError(f"Item {i} 'price_eur_mwh' must be numeric, got {raw_price!r}")
        if isinstance(raw_price, str):
            stripped_price = raw_price.strip()
            if not stripped_price or stripped_price[0] in ("=", "@"):
                raise ValueError(f"Item {i} 'price_eur_mwh' must be numeric, got {raw_price!r}")
            try:
                price = float(stripped_price)
            except (TypeError, ValueError):
                raise ValueError(f"Item {i} 'price_eur_mwh' must be numeric, got {raw_price!r}")
        else:
            price = float(raw_price)

        if math.isnan(price) or math.isinf(price):
            raise ValueError(f"Item {i} 'price_eur_mwh' must be finite, got {price}")
        if price < 0.0:
            raise ValueError(f"Item {i} 'price_eur_mwh' must be non-negative, got {price}")

        parsed.append({"year": year, "price_eur_mwh": price})

    sorted_items = sorted(parsed, key=lambda x: x["year"])
    years = [x["year"] for x in sorted_items]
    if len(years) != len(set(years)):
        raise ValueError(f"{label} contains duplicate years")

    for j in range(1, len(years)):
        if years[j] != years[j - 1] + 1:
            raise ValueError(
                f"{label} years must be contiguous; gap between {years[j - 1]} and {years[j]}"
            )
    return sorted_items


def canonical_annual_curve_json(raw: Any, *, label: str = "Merchant curve") -> str:
    """Validate and return sorted compact JSON for an annual price curve."""
    text = raw if isinstance(raw, str) else json.dumps(raw, allow_nan=False)
    items = validate_annual_price_curve_json(text, label=label)
    return json.dumps(items, separators=(",", ":"), allow_nan=False)


def parse_schedule_to_map(raw: str | None) -> dict[int, float]:
    """Best-effort decode of an already-saved curve JSON into {year: price}."""
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        items = validate_annual_price_curve_json(raw, label="Saved curve")
    except ValueError:
        return {}
    return {int(row["year"]): float(row["price_eur_mwh"]) for row in items}


def assert_complete_coverage(
    items: Sequence[Mapping[str, Any]],
    required_years: Sequence[int],
    *,
    code: str,
    label: str,
) -> None:
    """Fail closed if any required operating calendar year is missing."""
    present = {int(item["year"]) for item in items}
    missing = sorted(y for y in set(required_years) if y not in present)
    if missing:
        years_str = ", ".join(str(y) for y in missing)
        raise ValueError(
            f"{code}: {label} is missing required calendar year(s) [{years_str}]. "
            "Supply explicit values for every required year (0.0 is valid)."
        )


def validate_non_negative_scalar(raw: Any, *, label: str = "CO2 price") -> float:
    """Strict non-bool finite non-negative float validator."""
    if _is_bool(raw) or raw is None or not isinstance(raw, (int, float, str)):
        raise ValueError(f"{label} must be a finite non-negative number, got {raw!r}")
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text[0] in ("=", "@"):
            raise ValueError(f"{label} must be a finite non-negative number, got {raw!r}")
        try:
            val = float(text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} must be a finite non-negative number, got {raw!r}") from exc
    else:
        val = float(raw)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{label} must be a finite non-negative number, got {raw!r}")
    return val


def _snapshot_bool_value(snapshot: Mapping[str, Any], key: str, default: bool = False) -> bool:
    raw = snapshot.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no"):
        return False
    return default


def _timeline_inputs_from_snapshot(snapshot: Mapping[str, Any]):
    """Build ProjectInputs safely for calendar-year axis discovery without mutating DB."""
    from app.workbook.input_set import ProjectInputSet

    clean = dict(snapshot)
    try:
        return ProjectInputSet.from_snapshot(clean).to_projectinputs()
    except Exception:
        # If an existing draft curve/CO2 draft is malformed, strip only curve draft keys
        # so the server-authoritative calendar axis can still be surfaced for repair.
        clean.pop(MERCHANT_SNAPSHOT_KEY, None)
        clean.pop(CO2_CURVE_SNAPSHOT_KEY, None)
        return ProjectInputSet.from_snapshot(clean).to_projectinputs()


def resolve_operating_calendar_years(
    snapshot: Mapping[str, Any],
    *,
    scenario_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive exact server-authoritative operating calendar years and PPA/merchant phases."""
    from finco_core.engine.contractual_calendar import (
        add_calendar_years,
        contractual_ppa_and_merchant_for_interval,
        operating_horizon_interval,
    )
    from finco_core.engine.date_authority import (
        DATE_AUTHORITY_VERSION,
        LEGACY_DATE_AUTHORITY_VERSION,
        date_authority_active,
        legacy_operating_intervals,
    )
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import _build_period_engine
    from financial_engine.ppa_indexation import PpaIndexationStartPolicy

    effective = dict(snapshot)
    if scenario_overrides:
        from app.persistence.scenarios_repository import resolve_scenario_snapshot
        effective = resolve_scenario_snapshot(effective, dict(scenario_overrides))

    pi = _timeline_inputs_from_snapshot(effective)
    engine = _build_period_engine(from_project_inputs(pi))
    dated = date_authority_active(pi) and engine.dated_life_end_exclusive is not None
    da_version = (
        getattr(pi.info, "date_authority_version", None)
        or (DATE_AUTHORITY_VERSION if dated else LEGACY_DATE_AUTHORITY_VERSION)
    )
    calendar_mode = "DATED_CONTRACTUAL" if dated else "LEGACY"

    year_stats: dict[int, dict[str, Any]] = {}
    rev = pi.revenue
    tech = pi.technical
    cod = pi.info.cod_date
    horizon = operating_horizon_interval(cod, int(pi.info.horizon_years))

    if dated:
        intervals = legacy_operating_intervals(engine, cod)
        ppa_years = int(round(float(rev.ppa_term_years)))
        contract_start = cod
        contract_end_exclusive = add_calendar_years(cod, ppa_years) if ppa_years > 0 else cod
        policy = rev.ppa_indexation_start_policy or PpaIndexationStartPolicy.AFTER_FIRST_FULL_OPERATING_YEAR
        op_periods = [p for p in engine.periods() if p.is_operation]
        all_years = set()
        for p in op_periods:
            iv = intervals[p.index]
            for yr in range(iv.start.year, iv.end_exclusive.year + 1):
                all_years.add(yr)
        neutral_market = {yr: 0.0 for yr in all_years}

        for p in op_periods:
            iv = intervals[p.index]
            _, slices = contractual_ppa_and_merchant_for_interval(
                iv,
                cod=cod,
                capacity_mw=float(tech.capacity_mw),
                annual_hours=float(tech.operating_hours_p50 or 1000.0),
                combined_availability=float(tech.combined_availability or 1.0),
                annual_degradation=float(tech.pv_degradation),
                ppa_base_tariff_eur_mwh=float(rev.ppa_base_tariff),
                ppa_index=float(rev.ppa_index),
                ppa_share=float(rev.ppa_production_share),
                ppa_policy=policy,
                contract_start=contract_start,
                contract_end_exclusive=contract_end_exclusive,
                market_price_by_year=neutral_market,
                ppa_indexation_start_date=rev.ppa_indexation_start_date,
                horizon_end_exclusive=horizon.end_exclusive,
            )
            for sl in slices:
                yr = sl.interval.start.year
                st = year_stats.setdefault(
                    yr,
                    {"year": yr, "ppa_mwh": 0.0, "merchant_mwh": 0.0, "days": 0},
                )
                st["ppa_mwh"] += sl.ppa_mwh
                st["merchant_mwh"] += sl.merchant_mwh
                st["days"] += sl.interval.days
    else:
        first_merchant_idx = rev.first_merchant_operating_period_index
        bounded_share = min(max(float(rev.ppa_production_share), 0.0), 1.0)
        for p in engine.periods():
            if not p.is_operation:
                continue
            yr = p.end_date.year
            ppa_active = p.is_ppa_active
            if first_merchant_idx is not None:
                ppa_active = p.operating_period_index < first_merchant_idx
            st = year_stats.setdefault(
                yr,
                {"year": yr, "ppa_mwh": 0.0, "merchant_mwh": 0.0, "days": 0},
            )
            if ppa_active:
                st["ppa_mwh"] += bounded_share
                st["merchant_mwh"] += 1.0 - bounded_share
            else:
                st["merchant_mwh"] += 1.0
            st["days"] += (p.end_date - p.start_date).days + 1

    years_out: list[dict[str, Any]] = []
    required_merchant_years: list[int] = []
    all_operating_years: list[int] = []

    for yr in sorted(year_stats):
        st = year_stats[yr]
        has_ppa = st["ppa_mwh"] > 1e-12
        has_merchant = st["merchant_mwh"] > 1e-12
        if has_ppa and has_merchant:
            phase = "ppa_and_residual_merchant"
        elif has_ppa:
            phase = "ppa_only"
        else:
            phase = "post_ppa_merchant"
        expected_year_days = 366 if (yr % 4 == 0 and (yr % 100 != 0 or yr % 400 == 0)) else 365
        is_partial = st["days"] < expected_year_days
        if has_merchant:
            required_merchant_years.append(yr)
        all_operating_years.append(yr)
        years_out.append({
            "year": yr,
            "phase": phase,
            "ppa_active": has_ppa,
            "residual_merchant": has_ppa and has_merchant,
            "merchant_required": has_merchant,
            "is_partial_year": is_partial,
            "operating_days": st["days"],
        })

    return {
        "calendar_mode": calendar_mode,
        "date_authority_version": str(da_version),
        "cod_date": cod.isoformat(),
        "horizon_years": int(pi.info.horizon_years),
        "ppa_term_years": float(rev.ppa_term_years),
        "ppa_production_share_pct": round(float(rev.ppa_production_share) * 100.0, 6),
        "years": years_out,
        "all_operating_years": all_operating_years,
        "required_merchant_years": required_merchant_years,
        "pi": pi,
    }


def bind_scenario_revenue_curves(
    effective: dict[str, Any],
    overrides: Mapping[str, Any],
) -> dict[str, Any]:
    """Explicitly validate and bind Solar/Wind merchant & CO2 overrides at scenario boundary."""
    from app.workbook.revenue_multistream import SNAPSHOT_KEY as MULTISTREAM_KEY

    curve_keys = (
        MERCHANT_SNAPSHOT_KEY,
        CO2_ENABLED_SNAPSHOT_KEY,
        CO2_SCALAR_SNAPSHOT_KEY,
        CO2_CURVE_SNAPSHOT_KEY,
    )
    if not any(k in overrides for k in curve_keys):
        return effective

    project_type = str(effective.get("project_type") or "").strip().lower()
    if project_type and project_type not in ADMITTED_TECHNOLOGIES:
        raise ValueError("Merchant and CO2 curve scenario overrides are only supported for Solar and Wind.")

    if effective.get(MULTISTREAM_KEY) and MERCHANT_SNAPSHOT_KEY in overrides:
        raw_ovr_m = overrides[MERCHANT_SNAPSHOT_KEY]
        if str(raw_ovr_m or "").strip():
            raise ValueError(
                "REVENUE_V2_SCENARIO: replace the explicit contracts, not merchant price curve overrides"
            )

    if MERCHANT_SNAPSHOT_KEY in overrides:
        raw_m = overrides[MERCHANT_SNAPSHOT_KEY]
        if raw_m is None or str(raw_m).strip() == "":
            effective[MERCHANT_SNAPSHOT_KEY] = ""
        else:
            effective[MERCHANT_SNAPSHOT_KEY] = canonical_annual_curve_json(
                raw_m, label="Merchant curve"
            )

    if CO2_ENABLED_SNAPSHOT_KEY in overrides:
        raw_en = overrides[CO2_ENABLED_SNAPSHOT_KEY]
        if isinstance(raw_en, bool):
            effective[CO2_ENABLED_SNAPSHOT_KEY] = "true" if raw_en else "false"
        else:
            s = str(raw_en).strip().lower()
            if s in ("true", "1", "yes"):
                effective[CO2_ENABLED_SNAPSHOT_KEY] = "true"
            elif s in ("false", "0", "no"):
                effective[CO2_ENABLED_SNAPSHOT_KEY] = "false"
            else:
                raise ValueError(f"Scenario CO2 enabled flag must be true/false, got {raw_en!r}")

    has_sched_override = CO2_CURVE_SNAPSHOT_KEY in overrides and str(
        overrides.get(CO2_CURVE_SNAPSHOT_KEY) or ""
    ).strip() != ""
    has_scalar_override = CO2_SCALAR_SNAPSHOT_KEY in overrides and str(
        overrides.get(CO2_SCALAR_SNAPSHOT_KEY) or ""
    ).strip() != ""

    if has_sched_override and has_scalar_override:
        raise ValueError(
            "CO2_MODE_CONFLICT: scenario cannot override both flat CO2 price and CO2 annual curve."
        )

    if CO2_CURVE_SNAPSHOT_KEY in overrides:
        raw_cs = overrides[CO2_CURVE_SNAPSHOT_KEY]
        if raw_cs is None or str(raw_cs).strip() == "":
            effective[CO2_CURVE_SNAPSHOT_KEY] = ""
        else:
            effective[CO2_CURVE_SNAPSHOT_KEY] = canonical_annual_curve_json(
                raw_cs, label="CO2 certificate curve"
            )
            effective[CO2_SCALAR_SNAPSHOT_KEY] = ""

    if CO2_SCALAR_SNAPSHOT_KEY in overrides:
        raw_cp = overrides[CO2_SCALAR_SNAPSHOT_KEY]
        if raw_cp is None or str(raw_cp).strip() == "":
            effective[CO2_SCALAR_SNAPSHOT_KEY] = ""
        else:
            val = validate_non_negative_scalar(raw_cp, label="CO2 certificate price")
            effective[CO2_SCALAR_SNAPSHOT_KEY] = repr(val)
            effective[CO2_CURVE_SNAPSHOT_KEY] = ""

    return effective


def stored_curves_scope_and_state(
    draft_snapshot: Mapping[str, Any],
    scenario_overrides: Mapping[str, Any] | None,
    scenario_id: str | None,
    is_base_case: bool,
) -> tuple[str, dict[str, str]]:
    """Return (scope_tag, stored_values_for_this_scope) for conflict and base_token checks."""
    if scenario_id and not is_base_case and scenario_overrides is not None:
        scope = f"scenario:{scenario_id}"
        src = scenario_overrides
    else:
        scope = "base"
        src = draft_snapshot
    state = {
        MERCHANT_SNAPSHOT_KEY: str(src.get(MERCHANT_SNAPSHOT_KEY) or ""),
        CO2_ENABLED_SNAPSHOT_KEY: str(src.get(CO2_ENABLED_SNAPSHOT_KEY) or ""),
        CO2_SCALAR_SNAPSHOT_KEY: str(src.get(CO2_SCALAR_SNAPSHOT_KEY) or ""),
        CO2_CURVE_SNAPSHOT_KEY: str(src.get(CO2_CURVE_SNAPSHOT_KEY) or ""),
    }
    return scope, state


def curves_document_token(
    *,
    project_id: str,
    scope: str,
    state: Mapping[str, str],
) -> str:
    """Opaque SHA-256 base token over the stored merchant & CO2 curve fields in scope."""
    payload = json.dumps(
        {
            "project_id": str(project_id),
            "scope": scope,
            "state": {k: state.get(k, "") for k in sorted(state)},
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(b"finco-revenue-curves-token-v1\0" + payload.encode("utf-8")).hexdigest()


def verify_curves_base_token(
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
                "CURVES_BASE_TOKEN_REQUIRED: Reload and review the saved merchant/CO2 schedules before saving. Nothing was saved."
            )
        return
    actual = curves_document_token(project_id=project_id, scope=scope, state=state)
    if not hmac.compare_digest(token_str, actual):
        raise ValueError(
            "CURVES_BASE_TOKEN_STALE: The saved merchant/CO2 schedules changed after this page loaded; "
            "reload and review them before saving. Nothing was saved."
        )


def _last_run_curve_maps(runtime_summary: Mapping[str, Any] | None) -> tuple[dict[int, float], dict[int, float], dict[str, Any]]:
    """Extract persisted Last Run merchant/CO2 prices per year from immutable runtime_summary."""
    if not isinstance(runtime_summary, Mapping):
        return {}, {}, {"available": False}
    rb = runtime_summary.get("revenue_breakdown")
    if not isinstance(rb, Mapping):
        return {}, {}, {"available": False}
    merch_by_yr: dict[int, float] = {}
    co2_by_yr: dict[int, float] = {}
    for row in rb.get("periods") or ():
        if not isinstance(row, Mapping) or not row.get("is_operation"):
            continue
        yr = row.get("calendar_year")
        if not isinstance(yr, int):
            continue
        mp = row.get("market_price_eur_mwh")
        if isinstance(mp, (int, float)) and not isinstance(mp, bool) and math.isfinite(mp):
            merch_by_yr.setdefault(yr, float(mp))
        cp = row.get("co2_eur_mwh")
        if isinstance(cp, (int, float)) and not isinstance(cp, bool) and math.isfinite(cp):
            co2_by_yr.setdefault(yr, float(cp))
    summary = {
        "available": True,
        "merchant_mode": rb.get("merchant_mode"),
        "co2_enabled": rb.get("co2_enabled"),
        "co2_mode": rb.get("co2_mode"),
        "co2_scalar_eur_mwh": rb.get("co2_scalar_eur_mwh"),
        "totals": dict(rb.get("totals") or {}),
    }
    return merch_by_yr, co2_by_yr, summary


def build_revenue_curves_projection(pis: Any, ws: Any, record: Any, owner: str) -> dict[str, Any]:
    """Build complete server-authoritative GET projection for Revenue merchant & CO2 curves."""
    from app.persistence.scenarios_repository import get_scenario
    from app.ui.protected_reference_service import is_protected_reference
    from app.workbook.revenue_multistream import SNAPSHOT_KEY as MULTISTREAM_KEY
    from app.workbook.runtime_authority import resolve_runtime_freshness
    from app.workbook.workbook_identity import assemble_for_workspace
    from app.workbook.registry import WORKBOOK

    project_type = str(getattr(record, "project_type", "") or "").strip().lower()
    if project_type not in ADMITTED_TECHNOLOGIES:
        return {
            "applicable": False,
            "reason": "Annual merchant and CO2 curve editing applies to Solar and Wind projects only.",
            "project_type": project_type,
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
        from app.persistence.scenarios_repository import resolve_scenario_snapshot
        effective = resolve_scenario_snapshot(effective, scenario_overrides)

    timeline = resolve_operating_calendar_years(draft, scenario_overrides=scenario_overrides if not is_base_case else None)
    pi = timeline["pi"]
    rev = pi.revenue

    multistream_active = bool(str(effective.get(MULTISTREAM_KEY) or "").strip())
    raw_merchant_json = str(effective.get(MERCHANT_SNAPSHOT_KEY) or "").strip()
    saved_merchant_map = parse_schedule_to_map(raw_merchant_json)

    # Check if saved calendar schedule misses any required merchant year (pre-existing legacy data).
    req_merch = set(timeline["required_merchant_years"])
    missing_early = sorted(
        y for y in req_merch
        if saved_merchant_map and y < min(saved_merchant_map)
    )
    uncovered_trailing = sorted(
        y for y in req_merch
        if saved_merchant_map and y > max(saved_merchant_map)
    )

    if multistream_active:
        merchant_authority = "multistream_contracts"
    elif saved_merchant_map:
        merchant_authority = "calendar_year_schedule"
    elif getattr(rev, "market_prices_curve", ()):
        merchant_authority = "legacy_operating_year_curve"
    else:
        merchant_authority = "ppa_base_tariff_fallback"

    # Legacy operating-year curve preview values per calendar year (display only when no CY schedule saved).
    legacy_merchant_by_yr: dict[int, float] = {}
    if not saved_merchant_map and not multistream_active:
        cod_yr = int(timeline["cod_date"][:4])
        for row in timeline["years"]:
            op_yr = max(1, row["year"] - cod_yr + 1)
            legacy_merchant_by_yr[row["year"]] = float(rev.market_price_at_year(op_yr))

    # CO2 saved authority
    raw_co2_sched = str(effective.get(CO2_CURVE_SNAPSHOT_KEY) or "").strip()
    saved_co2_map = parse_schedule_to_map(raw_co2_sched)
    co2_enabled = bool(getattr(rev, "co2_enabled", False))
    if saved_co2_map:
        co2_mode = "annual_schedule"
        co2_scalar = 0.0
    else:
        co2_mode = "scalar"
        explicit_scalar = effective.get(CO2_SCALAR_SNAPSHOT_KEY)
        if not co2_enabled:
            co2_scalar = 0.0
        elif explicit_scalar not in (None, ""):
            co2_scalar = float(getattr(rev, "co2_certificate_price_eur_per_mwh", 0.0))
        else:
            co2_scalar = float(getattr(rev, "co2_certificate_price_eur_per_mwh", 0.0) or getattr(rev, "co2_price_eur", 0.0))

    last_run_merch, last_run_co2, last_run_summary = _last_run_curve_maps(getattr(ws, "last_runtime_summary", None))

    rows: list[dict[str, Any]] = []
    for y_info in timeline["years"]:
        yr = y_info["year"]
        rows.append({
            **y_info,
            "merchant_saved_eur_mwh": saved_merchant_map.get(yr),
            "merchant_fallback_eur_mwh": legacy_merchant_by_yr.get(yr) if not saved_merchant_map else None,
            "merchant_last_run_eur_mwh": last_run_merch.get(yr),
            "co2_saved_eur_mwh": (
                saved_co2_map.get(yr)
                if co2_mode == "annual_schedule"
                else (co2_scalar if co2_enabled else 0.0)
            ),
            "co2_last_run_eur_mwh": last_run_co2.get(yr),
        })

    identity = assemble_for_workspace(
        ws, user_id=owner, project_id=record.project_id, workbook_version=WORKBOOK.version
    )
    freshness = resolve_runtime_freshness(ws, current_composite_hash=identity.composite_hash)
    scope, scope_state = stored_curves_scope_and_state(
        draft,
        scenario_overrides if not is_base_case else None,
        active_scenario_id,
        is_base_case,
    )
    base_token = curves_document_token(project_id=record.project_id, scope=scope, state=scope_state)

    return {
        "applicable": True,
        "protected_reference": is_protected_reference(record),
        "project_type": project_type,
        "calendar_mode": timeline["calendar_mode"],
        "date_authority_version": timeline["date_authority_version"],
        "cod_date": timeline["cod_date"],
        "horizon_years": timeline["horizon_years"],
        "ppa_term_years": timeline["ppa_term_years"],
        "ppa_production_share_pct": timeline["ppa_production_share_pct"],
        "scope": {
            "label": scenario_name,
            "scenario_id": active_scenario_id,
            "is_base_case": is_base_case,
            "merchant_overridden": (not is_base_case) and (MERCHANT_SNAPSHOT_KEY in scenario_overrides),
            "co2_overridden": (not is_base_case) and any(
                k in scenario_overrides for k in (CO2_ENABLED_SNAPSHOT_KEY, CO2_SCALAR_SNAPSHOT_KEY, CO2_CURVE_SNAPSHOT_KEY)
            ),
        },
        "multistream_active": multistream_active,
        "merchant": {
            "authority": merchant_authority,
            "has_saved_schedule": bool(saved_merchant_map),
            "saved_years_count": len(saved_merchant_map),
            "required_years": timeline["required_merchant_years"],
            "missing_early_years": missing_early,
            "uncovered_trailing_years": uncovered_trailing,
            "trailing_fallback_note": (
                f"Existing saved curve ends before {max(uncovered_trailing)}; missing trailing years currently escalate from the last entered year at {rev.market_inflation * 100:.2f}%/yr. Saving from this editor requires complete coverage of all required merchant years."
                if uncovered_trailing
                else ""
            ),
            "raw_json": raw_merchant_json,
        },
        "co2": {
            "enabled": co2_enabled,
            "mode": co2_mode,
            "scalar_eur_mwh": co2_scalar,
            "has_saved_schedule": bool(saved_co2_map),
            "unit_note": "EUR/MWh applied to total generation (not EUR/tCO2).",
            "all_operating_years": timeline["all_operating_years"],
            "raw_schedule_json": raw_co2_sched,
        },
        "rows": rows,
        "freshness": {
            "state": freshness.state.value,
            "is_stale": freshness.is_stale,
        },
        "last_run": last_run_summary,
        "base_token": base_token,
    }
