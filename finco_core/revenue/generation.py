"""Generation calculation - period-based production in MWh.

Matches Excel CF sheet row 21 formula:
    G21 = $B21 × G$7 × G$6 × G$20 × (1-G$19) × (1-Degradation)

Where:
- B21: capacity (MW)
- G7: day_fraction (period days / 365 or leap-year denominator)
- G6: operation flag (1 if operating, 0 if not)
- G20: operating hours for yield scenario
- G19: curtailment assumption
- Degradation: annual degradation factor

NOTE: This module contains PURE functions only.
Caching is handled in the app layer.

Authoritative location: finco_core.revenue.generation (V2-7).
Legacy location: domain.revenue.generation (compatibility shim).
"""
from math import isfinite as _isfinite
from typing import Sequence, Optional
from finco_core.inputs import TechnicalParams, ProjectInputs, RevenueParams
from finco_core.engine.period_engine import PeriodEngine, PeriodMeta


def _has_positive_effective_schedule(
    sched,
    *,
    operating_periods: Sequence[tuple[int, int, int]] | None = None,
    horizon_years: int | None = None,
) -> bool:
    """Return True iff the winning per-period lookup of ``sched`` is strictly > 0.0."""
    if operating_periods is not None:
        return any(
            float(
                sched.value_for_period(
                    operating_period_index=op_idx,
                    operating_year_index=op_yr,
                    period_in_year=p_in_yr,
                )
            ) > 0.0
            for op_idx, op_yr, p_in_yr in operating_periods
        )
    semi_len = len(getattr(sched, "semiannual_values", ()) or ())
    ann_len = len(getattr(sched, "annual_values", ()) or ())
    if horizon_years is not None and int(horizon_years) > 0:
        hy = int(horizon_years)
        n_slots = (2 * hy + 1) if semi_len > 2 * hy else (2 * hy)
        for op_idx in range(n_slots):
            op_yr = min(hy, (op_idx // 2) + 1)
            p_in_yr = (op_idx % 2) + 1
            if float(
                sched.value_for_period(
                    operating_period_index=op_idx,
                    operating_year_index=op_yr,
                    period_in_year=p_in_yr,
                )
            ) > 0.0:
                return True
        return False
    tail_year = max((semi_len + 1) // 2, ann_len) + 1
    n_slots = max(semi_len, 2 * tail_year)
    for op_idx in range(n_slots):
        op_yr = (op_idx // 2) + 1
        p_in_yr = (op_idx % 2) + 1
        if float(
            sched.value_for_period(
                operating_period_index=op_idx,
                operating_year_index=op_yr,
                period_in_year=p_in_yr,
            )
        ) > 0.0:
            return True
    return False


def validate_balancing_cost_inputs(
    revenue: RevenueParams,
    *,
    operating_periods: Sequence[tuple[int, int, int]] | None = None,
    horizon_years: int | None = None,
) -> None:
    """Reject ambiguous dual nonzero balancing charges (% of merchant + per-MWh).

    Precedence mirrors ``revenue_decomposition_schedule`` exactly:
    ``balancing_cost_schedule`` (presence) > ``balancing_cost_eur_per_mwh`` > ``balancing_cost_wind_eur_mwh``.
    Preserves explicit ``0.0`` (distinct from missing) and validates finiteness / non-negativity.
    """
    pct = float(getattr(revenue, "balancing_cost_pv", 0.0))
    per_mwh = float(getattr(revenue, "balancing_cost_eur_per_mwh", 0.0))
    wind_mwh = float(getattr(revenue, "balancing_cost_wind_eur_mwh", 0.0))
    for name, val in (
        ("balancing_cost_pv", pct),
        ("balancing_cost_eur_per_mwh", per_mwh),
        ("balancing_cost_wind_eur_mwh", wind_mwh),
    ):
        if not _isfinite(val) or val < 0.0:
            raise ValueError(
                f"BALANCING_COST_INVALID: {name} must be finite and zero or greater (got {val!r})."
            )
    sched = getattr(revenue, "balancing_cost_schedule", None)
    if sched is not None:
        sched_vals = (
            getattr(sched, "constant_value", 0.0),
            *(getattr(sched, "annual_values", ()) or ()),
            *(getattr(sched, "semiannual_values", ()) or ()),
        )
        for v in sched_vals:
            fv = float(v)
            if not _isfinite(fv) or fv < 0.0:
                raise ValueError(
                    f"BALANCING_COST_INVALID: balancing_cost_schedule entries must be finite and >= 0 (got {v!r})."
                )
        has_effective_per_mwh = _has_positive_effective_schedule(
            sched,
            operating_periods=operating_periods,
            horizon_years=horizon_years,
        )
    else:
        has_effective_per_mwh = (per_mwh > 0.0) or (wind_mwh > 0.0)
    if pct > 0.0 and has_effective_per_mwh:
        raise ValueError(
            "DUAL_BALANCING_COST_BASIS_FORBIDDEN: Merchant % balancing (balancing_cost_pv) and "
            "per-MWh balancing (balancing_cost_schedule / balancing_cost_eur_per_mwh / balancing_cost_wind_eur_mwh) "
            "cannot both be nonzero. Set the unused basis explicitly to 0."
        )



_P90_10Y_ALIASES = frozenset({"P90-10Y", "P90-10-Y", "P90 10Y"})
_P50_ALIASES = frozenset({"P50", "P-50", "P 50"})


def _normalize_yield_scenario(yield_scenario: object) -> str:
    raw = getattr(yield_scenario, "value", yield_scenario)
    return str(raw).replace("_", "-").strip().upper()


def _is_p90_10y_scenario(yield_scenario: str) -> bool:
    """Normalize common P90-10y spellings used across Excel/app inputs."""
    return _normalize_yield_scenario(yield_scenario) in _P90_10Y_ALIASES


def _selected_operating_hours(tech: TechnicalParams, yield_scenario: str | None = None) -> float:
    """Return operating hours for the selected yield scenario; fail closed on unknown strings."""
    selected = yield_scenario if yield_scenario is not None else tech.yield_scenario
    if selected is None:
        return tech.operating_hours_p50
    raw = getattr(selected, "value", selected)
    if str(raw).strip() == "":
        return tech.operating_hours_p50
    normalized = _normalize_yield_scenario(selected)
    if normalized in _P90_10Y_ALIASES:
        return tech.operating_hours_p90_10y
    if normalized in _P50_ALIASES:
        return tech.operating_hours_p50
    raise ValueError(
        f"UNKNOWN_YIELD_SCENARIO: unrecognized yield_scenario {selected!r}; "
        "expected a documented P50 or P90-10y scenario."
    )


def period_generation(
    tech: TechnicalParams,
    periods: Sequence[PeriodMeta],
    year_index: int,
    yield_scenario: str | None = None,
) -> float:
    """Calculate annual generation (sum of all operating periods in one year)."""
    op_periods = [p for p in periods if p.is_operation and p.year_index == year_index]
    if not op_periods:
        return 0.0

    hours = _selected_operating_hours(tech, yield_scenario)
    availability = tech.plant_availability * tech.grid_availability
    degradation_factor = (1 - tech.pv_degradation) ** (year_index - 1)

    total_generation = 0.0
    for period in op_periods:
        generation = (
            tech.capacity_mw
            * hours
            * period.day_fraction
            * availability
            * degradation_factor
        )
        total_generation += generation

    return total_generation


def annual_generation_mwh(
    tech: TechnicalParams,
    year_index: int,
    yield_scenario: str | None = None,
) -> float:
    """Calculate annual generation in MWh."""
    hours = _selected_operating_hours(tech, yield_scenario)
    availability = tech.plant_availability * tech.grid_availability
    degradation = (1 - tech.pv_degradation) ** (year_index - 1)

    return tech.capacity_mw * hours * availability * degradation


def period_revenue(
    tech: TechnicalParams,
    period: PeriodMeta,
    ppa_tariff_eur_mwh: float,
    market_price_eur_mwh: Optional[float] = None,
    ppa_active: bool = True,
) -> float:
    """Calculate revenue for a single period."""
    if not period.is_operation:
        return 0.0

    hours = _selected_operating_hours(tech)
    availability = tech.plant_availability * tech.grid_availability
    degradation = (1 - tech.pv_degradation) ** (period.year_index - 1)

    generation_mwh = tech.capacity_mw * hours * period.day_fraction * availability * degradation

    if ppa_active:
        price = ppa_tariff_eur_mwh
    elif market_price_eur_mwh is not None:
        price = market_price_eur_mwh
    else:
        price = ppa_tariff_eur_mwh

    return generation_mwh * price / 1000


def full_generation_schedule(
    inputs: ProjectInputs,
    engine: PeriodEngine,
    yield_scenario: str | None = None,
) -> dict[int, float]:
    """Generate full schedule of period generation in MWh."""
    schedule = {}
    hours = _selected_operating_hours(inputs.technical, yield_scenario)

    # OD-TIME-01 versioned date authority: actual-day, COD-anniversary-degradation generation from the SAME
    # dated generator the P50 cap uses; the selected case changes hours only.  Legacy projects fall through unchanged.
    from finco_core.engine.date_authority import date_authority_active, dated_generation_schedule
    if getattr(engine, "dated_life_end_exclusive", None) is not None or date_authority_active(inputs):
        return dated_generation_schedule(inputs, engine, hours)

    for period in engine.periods():
        if not period.is_operation:
            schedule[period.index] = 0.0
            continue

        availability = inputs.technical.combined_availability
        degradation = (1 - inputs.technical.pv_degradation) ** (period.year_index - 1)

        generation = (
            inputs.technical.capacity_mw
            * hours
            * period.day_fraction
            * availability
            * degradation
        )

        schedule[period.index] = generation

    return schedule


def _period_energy_revenue_keur(
    *,
    generation_mwh: float,
    ppa_tariff: float,
    market_price: float,
    ppa_active: bool,
    ppa_share: float,
) -> float:
    """Return energy revenue for one period before balancing and certificates."""
    bounded_ppa_share = min(max(ppa_share, 0.0), 1.0)
    if ppa_active:
        ppa_generation = generation_mwh * bounded_ppa_share
        merchant_generation = generation_mwh - ppa_generation
        return (ppa_generation * ppa_tariff + merchant_generation * market_price) / 1000
    return generation_mwh * market_price / 1000


def _period_merchant_revenue_keur(
    *,
    generation_mwh: float,
    ppa_tariff: float,
    market_price: float,
    ppa_active: bool,
    ppa_share: float,
) -> tuple[float, float, float, float]:
    """Return (ppa_revenue_keur, gross_merchant_revenue_keur, ppa_mwh, merchant_mwh).

    Splits gross electricity revenue into PPA and merchant components for
    accurate merchant-only balancing deduction (Excel CF row 40).
    """
    bounded_ppa_share = min(max(ppa_share, 0.0), 1.0)
    if ppa_active:
        ppa_mwh = generation_mwh * bounded_ppa_share
        merchant_mwh = generation_mwh - ppa_mwh
    else:
        ppa_mwh = 0.0
        merchant_mwh = generation_mwh
    ppa_rev = ppa_mwh * ppa_tariff / 1000
    merchant_rev = merchant_mwh * market_price / 1000
    return ppa_rev, merchant_rev, ppa_mwh, merchant_mwh


def _certificate_revenue_keur(*, generation_mwh: float, enabled: bool, price_eur_mwh: float) -> float:
    """Return certificate/CO2 revenue for one period.

    Kept as a separate pure function because Excel workbooks often expose this
    as its own revenue row. Splitting it from energy revenue makes calibration
    deltas explainable and prevents certificate logic from being hidden inside
    tariff mechanics.
    """
    if not enabled:
        return 0.0
    return generation_mwh * price_eur_mwh / 1000


def resolve_co2_semiannual_from_calendar_schedule(
    inputs: ProjectInputs,
    engine: PeriodEngine,
) -> tuple[float, ...]:
    """Resolve calendar-year CO2 prices (EUR/MWh) onto operating periods.

    Fail-closed: every operating calendar year with positive generation must be
    covered by ``inputs.revenue.co2_prices_by_calendar_year_eur_mwh``.
    On OD-TIME-01/v1, year-crossing operating periods compute the exact
    generation-weighted EUR/MWh across calendar-year subperiods so total period
    CO2 revenue equals ``sum_sub(gen_sub * price_sub) / 1000``.
    """
    rev = inputs.revenue
    cal_prices = tuple(getattr(rev, "co2_prices_by_calendar_year_eur_mwh", ()) or ())
    if not cal_prices:
        if getattr(rev, "co2_price_calendar_start_year", None) is not None:
            raise ValueError(
                "CO2_SCHEDULE_EMPTY: co2_price_calendar_start_year is set but "
                "co2_prices_by_calendar_year_eur_mwh is empty"
            )
        return ()
    start_yr = getattr(rev, "co2_price_calendar_start_year", None)
    if start_yr is None:
        raise ValueError(
            "CO2_SCHEDULE_START_YEAR_MISSING: co2_prices_by_calendar_year_eur_mwh is set "
            "but co2_price_calendar_start_year is None"
        )
    end_yr = start_yr + len(cal_prices) - 1
    dated = getattr(engine, "dated_life_end_exclusive", None) is not None
    op_periods = [p for p in engine.periods() if p.is_operation]
    missing_years: set[int] = set()
    resolved: list[float] = []

    if dated:
        from finco_core.engine.contractual_calendar import (
            contractual_generation_for_interval,
            operating_horizon_interval,
        )
        from finco_core.engine.date_authority import legacy_operating_intervals

        cod = inputs.info.cod_date
        horizon = operating_horizon_interval(cod, int(inputs.info.horizon_years))
        intervals = legacy_operating_intervals(engine, cod)
        deg = float(inputs.technical.pv_degradation)
        for p in op_periods:
            iv = intervals[p.index]
            tot_w, subs = contractual_generation_for_interval(
                iv,
                cod=cod,
                capacity_mw=1.0,
                annual_hours=1.0,
                combined_availability=1.0,
                annual_degradation=deg,
                horizon_end_exclusive=horizon.end_exclusive,
            )
            if not subs or tot_w <= 0.0:
                yr = iv.start.year
                if yr < start_yr or yr > end_yr:
                    missing_years.add(yr)
                    resolved.append(0.0)
                else:
                    resolved.append(float(cal_prices[yr - start_yr]))
                continue
            sub_missing = [s.calendar_year for s in subs if s.calendar_year < start_yr or s.calendar_year > end_yr]
            if sub_missing:
                missing_years.update(sub_missing)
                resolved.append(0.0)
                continue
            unique_years = {s.calendar_year for s in subs}
            if len(unique_years) == 1:
                resolved.append(float(cal_prices[next(iter(unique_years)) - start_yr]))
            else:
                weighted = sum(
                    s.generation_mwh * float(cal_prices[s.calendar_year - start_yr])
                    for s in subs
                ) / tot_w
                resolved.append(weighted)
    else:
        for p in op_periods:
            yr = p.end_date.year
            if yr < start_yr or yr > end_yr:
                missing_years.add(yr)
                resolved.append(0.0)
            else:
                resolved.append(float(cal_prices[yr - start_yr]))

    if missing_years:
        years_str = ", ".join(str(y) for y in sorted(missing_years))
        raise ValueError(
            f"CO2_PRICE_COVERAGE_MISSING: operating calendar year(s) [{years_str}] "
            f"are not covered by CO2 schedule ({start_yr}..{end_yr}). "
            "Supply explicit prices for all operating years (0.0 is valid)."
        )
    return tuple(resolved)


def revenue_decomposition_schedule(
    inputs: ProjectInputs,
    engine: PeriodEngine,
) -> dict[int, dict[str, float | bool]]:
    """Generate period-level revenue decomposition for calibration diagnostics."""
    _dated = getattr(engine, "dated_life_end_exclusive", None) is not None
    if _dated:
        from finco_core.engine.contractual_calendar import operating_year_index as _op_yr_idx
        from finco_core.engine.date_authority import (
            dated_generation_for_interval,
            dated_scalar_revenue_for_period,
            legacy_operating_intervals,
        )
        _intervals = legacy_operating_intervals(engine, inputs.info.cod_date)
        _op_periods = [
            (_p.operating_period_index, _op_yr_idx(inputs.info.cod_date, _intervals[_p.index].start), _p.period_in_year)
            for _p in engine.periods() if _p.is_operation
        ]
    else:
        _op_periods = [
            (_p.operating_period_index, _p.operating_year_index, _p.period_in_year)
            for _p in engine.periods() if _p.is_operation
        ]
    validate_balancing_cost_inputs(inputs.revenue, operating_periods=_op_periods)
    decompositions: dict[int, dict[str, float | bool]] = {}
    generation_schedule = full_generation_schedule(inputs, engine)
    _co2_calendar_values: tuple[float, ...] = ()
    if getattr(inputs.revenue, "co2_prices_by_calendar_year_eur_mwh", ()):
        if inputs.revenue.co2_sales_schedule is not None:
            raise ValueError(
                "CO2_DUAL_SCHEDULE_CONFLICT: cannot supply both co2_sales_schedule and "
                "co2_prices_by_calendar_year_eur_mwh"
            )
        _co2_calendar_values = resolve_co2_semiannual_from_calendar_schedule(inputs, engine)
    multistream = None
    if _dated:
        _hours = _selected_operating_hours(inputs.technical)
    if getattr(inputs.revenue, "multistream_config_json", ""):
        from domain.revenue.multistream_runtime import parse_config
        multistream = parse_config(inputs.revenue.multistream_config_json)
        if getattr(multistream, "has_contractual_indexation", False):
            if engine.cod != inputs.info.cod_date:
                raise ValueError("REVENUE_V2_TIMELINE_COD: Project Timeline and PeriodEngine COD disagree")
            multistream.validate_axis(engine.periods(), project_cod=inputs.info.cod_date, date_aware=_dated)
        else:
            multistream.validate_axis(engine.periods(), project_cod=inputs.info.cod_date, date_aware=_dated)
        if getattr(multistream, "has_rec", False) and inputs.revenue.co2_enabled:
            raise ValueError("REVENUE_V3_REC_LEGACY_CONFLICT: explicit REC cannot coexist with legacy certificate/CO2 authority")
        if getattr(multistream, "has_absolute_annual_quantity", False):
            multistream.validate_global_p50_cap(inputs)

    missing_merchant_years: set[int] = set()
    for period in engine.periods():
        generation_mwh = generation_schedule[period.index]
        if not period.is_operation:
            decompositions[period.index] = {
                "is_operation": False,
                "is_ppa_active": False,
                "generation_mwh": 0.0,
                "ppa_tariff_eur_mwh": 0.0,
                "market_price_eur_mwh": 0.0,
                "ppa_generation_mwh": 0.0,
                "merchant_generation_mwh": 0.0,
                "ppa_revenue_keur": 0.0,
                "gross_merchant_revenue_keur": 0.0,
                "gross_electricity_revenue_keur": 0.0,
                "electricity_revenue_keur": 0.0,
                "co2_certificate_revenue_keur": 0.0,
                "balancing_cost_keur": 0.0,
                "net_revenue_after_balancing_keur": 0.0,
                "energy_revenue_keur": 0.0,
                "balancing_cost_pv_keur": 0.0,
                "balancing_cost_wind_keur": 0.0,
                "co2_revenue_keur": 0.0,
                "co2_eur_mwh": 0.0,
                "balancing_cost_eur_mwh": 0.0,
                "revenue_keur": 0.0,
            }
            continue

        if _dated and multistream is None:
            dated_totals, dated_missing = dated_scalar_revenue_for_period(
                inputs, _intervals[period.index], _hours
            )
            missing_merchant_years.update(dated_missing)
            ppa_revenue_keur = dated_totals["ppa_revenue_keur"]
            gross_merchant_revenue_keur = dated_totals["merchant_revenue_keur"]
            ppa_generation_mwh = dated_totals["ppa_mwh"]
            merchant_generation_mwh = dated_totals["merchant_mwh"]
            energy_revenue_keur = dated_totals["energy_revenue_keur"]
            tariff = dated_totals["ppa_tariff_eur_mwh"]
            market_price = dated_totals["market_price_eur_mwh"]
            ppa_active = bool(dated_totals["is_ppa_active"])
        else:
            # Use per-period tariff schedule when available (policy-driven).
            tariff_pp = inputs.revenue.tariff_at_operating_period(period.operating_period_index)
            tariff = tariff_pp if tariff_pp is not None else inputs.revenue.tariff_at_year(period.year_index)
            # Calendar-year price lookup when schedule is present (matches Excel CF row 30);
            # falls back to operating-year lookup for projects without a CY schedule.
            period_end_year = period.end_date.year
            market_price = inputs.revenue.market_price_for_period(
                period_end_year=period_end_year,
                operating_year=period.year_index,
            )
            ppa_active = period.is_ppa_active
            first_merchant_idx = inputs.revenue.first_merchant_operating_period_index
            if first_merchant_idx is not None:
                ppa_active = period.operating_period_index < first_merchant_idx
            ppa_revenue_keur, gross_merchant_revenue_keur, ppa_generation_mwh, merchant_generation_mwh = (
                _period_merchant_revenue_keur(
                    generation_mwh=generation_mwh,
                    ppa_tariff=tariff,
                    market_price=market_price,
                    ppa_active=ppa_active,
                    ppa_share=inputs.revenue.ppa_production_share,
                )
            )
            if (
                multistream is None
                and merchant_generation_mwh > 0.0
                and inputs.revenue.market_prices_by_calendar_year_eur_mwh
                and inputs.revenue.market_price_calendar_start_year is not None
                and period_end_year < inputs.revenue.market_price_calendar_start_year
            ):
                missing_merchant_years.add(period_end_year)
            energy_revenue_keur = ppa_revenue_keur + gross_merchant_revenue_keur
        stream_evidence = None
        settlement_keur = 0.0
        product_revenue_keur = 0.0
        if multistream is not None:
            from domain.revenue.plan import RevenueStreamType
            if _dated:
                result = multistream.evaluate_dated(
                    period, _intervals[period.index], cod=inputs.info.cod_date,
                    generation_for=lambda iv: dated_generation_for_interval(inputs, iv, _hours))
            else:
                result = multistream.evaluate(period, generation_mwh)
            ppa_rows = [r for r in result.stream_results if r.stream_type is RevenueStreamType.PPA]
            merchant_rows = [r for r in result.stream_results if r.stream_type is RevenueStreamType.MERCHANT]
            ppa_revenue_keur = sum(r.stream_revenue_keur for r in ppa_rows)
            gross_merchant_revenue_keur = sum(r.stream_revenue_keur for r in merchant_rows)
            ppa_generation_mwh = sum(r.allocated_generation_mwh for r in ppa_rows)
            merchant_generation_mwh = sum(r.allocated_generation_mwh for r in merchant_rows)
            settlement_keur = sum(r.support_or_settlement_keur for r in result.stream_results)
            energy_revenue_keur = ppa_revenue_keur + gross_merchant_revenue_keur
            ppa_active = bool(ppa_generation_mwh)
            # A composed contract book has no invented blended tariff.
            prices = {r.price_eur_mwh for r in ppa_rows if r.status.value == "active"}
            tariff = next(iter(prices)) if len(prices) == 1 else None
            prices = {r.price_eur_mwh for r in merchant_rows if r.status.value == "active"}
            market_price = next(iter(prices)) if len(prices) == 1 else None
            sources = {s.stream.stream_id: s for s in multistream.streams}
            stream_evidence = {
                "unallocated_generation_mwh": result.unallocated_generation_mwh,
                "settlement_keur": settlement_keur,
                "streams": [{
                    "id": r.stream_id, "type": r.stream_type.value, "status": r.status.value,
                    "quantity_mwh": r.allocated_generation_mwh, "price_eur_mwh": r.price_eur_mwh,
                    "capture_rate": sources[r.stream_id].stream.merchant.capture_rate_for_tech(multistream.technology)
                                    if r.stream_type is RevenueStreamType.MERCHANT else 1.0,
                    "revenue_keur": r.stream_revenue_keur,
                    "settlement_keur": r.support_or_settlement_keur,
                    "source_ref": sources[r.stream_id].source_ref,
                    "start_date": sources[r.stream_id].start_date.isoformat(),
                    "end_date": sources[r.stream_id].end_date.isoformat(),
                    "settlement": "SAME_PERIOD",
                } for r in result.stream_results],
            }
            if hasattr(multistream, "evaluate_products"):
                products = multistream.evaluate_products(period, generation_mwh, result)
                product_revenue_keur = sum(p["revenue_keur"] for p in products)
                stream_evidence["version"] = 3
                stream_evidence["products"] = products
                stream_evidence["product_revenue_keur"] = product_revenue_keur
                stream_evidence["environmental_rights"] = multistream.environmental_rights
        gross_electricity_revenue_keur = energy_revenue_keur
        # Phase 7: explicit certificate and balancing cost inputs (EUR/MWh)
        # Fallback priority (per PR #90 backward-compat requirement):
        #   schedule > co2_certificate_price_eur_per_mwh > co2_price_eur
        if _dated:
            from finco_core.engine.contractual_calendar import operating_year_index as _op_yr_idx
            _sched_op_year = _op_yr_idx(inputs.info.cod_date, _intervals[period.index].start)
        else:
            _sched_op_year = period.operating_year_index
        if inputs.revenue.co2_sales_schedule is not None:
            co2_eur_mwh = inputs.revenue.co2_sales_schedule.value_for_period(
                operating_period_index=period.operating_period_index,
                operating_year_index=_sched_op_year,
                period_in_year=period.period_in_year,
            )
        elif _co2_calendar_values and period.operating_period_index < len(_co2_calendar_values):
            co2_eur_mwh = _co2_calendar_values[period.operating_period_index]
        elif inputs.revenue.co2_certificate_price_eur_per_mwh != 0.0:
            co2_eur_mwh = inputs.revenue.co2_certificate_price_eur_per_mwh
        else:
            co2_eur_mwh = inputs.revenue.co2_price_eur
        co2_certificate_revenue_keur = _certificate_revenue_keur(
            generation_mwh=generation_mwh,
            enabled=inputs.revenue.co2_enabled,
            price_eur_mwh=co2_eur_mwh,
        )
        # Phase 7: explicit balancing cost EUR/MWh
        # Fallback priority:
        #   schedule > balancing_cost_eur_per_mwh > balancing_cost_wind_eur_mwh
        if inputs.revenue.balancing_cost_schedule is not None:
            balancing_eur_mwh = inputs.revenue.balancing_cost_schedule.value_for_period(
                operating_period_index=period.operating_period_index,
                operating_year_index=_sched_op_year,
                period_in_year=period.period_in_year,
            )
        elif inputs.revenue.balancing_cost_eur_per_mwh != 0.0:
            balancing_eur_mwh = inputs.revenue.balancing_cost_eur_per_mwh
        else:
            balancing_eur_mwh = inputs.revenue.balancing_cost_wind_eur_mwh
        # Balancing deduction applied ONLY to gross merchant electricity revenue,
        # matching Excel CF row 40: = -input_source_ref * Spot_Sales_kEUR.
        # PPA revenue and CO2 revenue are not included in the deduction basis.
        balancing_cost_pv_keur = gross_merchant_revenue_keur * inputs.revenue.balancing_cost_pv
        balancing_cost_wind_keur = generation_mwh * balancing_eur_mwh / 1000
        balancing_cost_keur = balancing_cost_pv_keur + balancing_cost_wind_keur
        # Net revenue after all deductions
        net_revenue_after_balancing_keur = (
            energy_revenue_keur
            - balancing_cost_pv_keur
            - balancing_cost_wind_keur
            + co2_certificate_revenue_keur
        )
        # Legacy total for backward compatibility
        revenue_keur = net_revenue_after_balancing_keur
        if multistream is not None:
            net_revenue_after_balancing_keur += settlement_keur
            if hasattr(multistream, "evaluate_products"):
                net_revenue_after_balancing_keur += product_revenue_keur
                from math import isfinite
                if not isfinite(net_revenue_after_balancing_keur):
                    raise ValueError("REVENUE_V3_VALUE: nonfinite composed revenue")
            revenue_keur = net_revenue_after_balancing_keur

        decompositions[period.index] = {
            **({"multistream_evidence": stream_evidence} if stream_evidence is not None else {}),
            "is_operation": True,
            "is_ppa_active": ppa_active,
            "generation_mwh": generation_mwh,
            "ppa_tariff_eur_mwh": tariff,
            "market_price_eur_mwh": market_price,
            # Merchant decomposition (Stage C2B — Excel CF row 30 / row 40 lineage)
            "ppa_generation_mwh": ppa_generation_mwh,
            "merchant_generation_mwh": merchant_generation_mwh,
            "ppa_revenue_keur": ppa_revenue_keur,
            "gross_merchant_revenue_keur": gross_merchant_revenue_keur,
            "gross_electricity_revenue_keur": gross_electricity_revenue_keur,
            # Phase 7: explicit revenue split
            "electricity_revenue_keur": energy_revenue_keur,
            "co2_certificate_revenue_keur": co2_certificate_revenue_keur,
            "balancing_cost_keur": balancing_cost_keur,
            "net_revenue_after_balancing_keur": net_revenue_after_balancing_keur,
            # Legacy aliases for backward compatibility
            "energy_revenue_keur": energy_revenue_keur,
            "co2_revenue_keur": co2_certificate_revenue_keur,
            "balancing_cost_pv_keur": balancing_cost_pv_keur,
            "balancing_cost_wind_keur": balancing_cost_wind_keur,
            "co2_eur_mwh": co2_eur_mwh,
            "balancing_cost_eur_mwh": balancing_eur_mwh,
            "revenue_keur": revenue_keur,
        }

    if missing_merchant_years:
        years_str = ", ".join(str(y) for y in sorted(missing_merchant_years))
        raise ValueError(
            f"MERCHANT_PRICE_COVERAGE_MISSING: positive merchant volume exists in calendar year(s) "
            f"[{years_str}] before merchant price curve start year "
            f"{inputs.revenue.market_price_calendar_start_year}. "
            "Supply explicit prices for those years (0.0 is valid for an explicit zero price)."
        )

    return decompositions


def full_revenue_schedule(
    inputs: ProjectInputs,
    engine: PeriodEngine,
) -> dict[int, float]:
    """Generate full schedule of period revenue in kEUR."""
    return {
        period_index: float(decomposition["revenue_keur"])
        for period_index, decomposition in revenue_decomposition_schedule(inputs, engine).items()
    }


def contractual_generation_schedule(
    inputs: ProjectInputs,
    *,
    frequency_months: int = 6,
    yield_scenario: str | None = None,
) -> tuple[dict[int, float], tuple]:
    """Compute OD-TIME-01 contractual generation (MWh) on the half-open reporting axis.

    Uses actual calendar days (365/366 per calendar year), COD day included,
    exact ``COD + horizon_years`` operating end (with Feb 29 clamp), and
    annual physical degradation stepping at exact COD anniversaries.
    """
    from finco_core.engine.contractual_calendar import (
        build_contractual_reporting_axis,
        contractual_generation_for_interval,
        operating_horizon_interval,
    )

    cod = inputs.info.cod_date
    horizon_iv = operating_horizon_interval(cod, int(inputs.info.horizon_years))
    periods = build_contractual_reporting_axis(
        cod, int(inputs.info.horizon_years), frequency_months=frequency_months
    )
    hours = _selected_operating_hours(inputs.technical, yield_scenario)
    avail = inputs.technical.combined_availability
    deg = inputs.technical.pv_degradation
    cap = inputs.technical.capacity_mw

    schedule: dict[int, float] = {}
    for p in periods:
        mwh, _ = contractual_generation_for_interval(
            p.interval,
            cod=cod,
            capacity_mw=cap,
            annual_hours=hours,
            combined_availability=avail,
            annual_degradation=deg,
            horizon_end_exclusive=horizon_iv.end_exclusive,
        )
        schedule[p.index] = mwh
    return schedule, periods


__all__ = [
    "validate_balancing_cost_inputs",
    "period_generation",
    "annual_generation_mwh",
    "period_revenue",
    "full_generation_schedule",
    "full_revenue_schedule",
    "revenue_decomposition_schedule",
    "contractual_generation_schedule",
]
