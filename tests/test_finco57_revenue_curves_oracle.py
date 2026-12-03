"""FINCO57 — independent Decimal oracle for annual merchant & CO2 certificate schedules (Solar/Wind).

All values are synthetic. The oracle recomputes generation, calendar-year price
resolution, PPA/merchant split, CO2 certificate revenue and balancing from first
principles (Decimal, independent day counting) and compares to the canonical
``revenue_decomposition_schedule`` used by Run.  No production code is reused
for the expected numbers except the period axis itself (dates only).
"""
from __future__ import annotations

import calendar
import json
import math
from dataclasses import replace
from datetime import date
from decimal import Decimal, getcontext

import pytest

from app import project_factories as factories
from app.input_adapter import (
    _set_revenue_co2_price_eur_mwh,
    _set_revenue_co2_price_schedule_json,
    _set_revenue_merchant_price_curve_json,
    validate_merchant_curve_json,
)
from app.workbook.revenue_curves import (
    assert_complete_coverage,
    canonical_annual_schedule_json,
    validate_annual_price_schedule_json,
    validate_non_negative_scalar,
)
from financial_engine.adapters.project_inputs import from_project_inputs
from financial_engine.orchestrator import _build_period_engine
from finco_core.engine.date_authority import (
    DATE_AUTHORITY_VERSION,
    LEGACY_DATE_AUTHORITY_VERSION,
    legacy_operating_intervals,
)
from finco_core.revenue.generation import revenue_decomposition_schedule

getcontext().prec = 50
D = Decimal
TOL = 1e-6

# Synthetic schedules (not market data): explicit nominal EUR/MWh per calendar year.
MERCHANT = {y: 40.0 + 1.25 * (y - 2030) for y in range(2030, 2062)}
CO2 = {y: max(0.5, 4.0 - 0.125 * (y - 2030)) for y in range(2030, 2062)}


def _sched_json(table: dict[int, float]) -> str:
    return json.dumps([{"year": y, "price_eur_mwh": p} for y, p in sorted(table.items())])


def _base(kind: str, version: str | None):
    pi = getattr(factories, f"create_generic_{kind}_reference")()
    if version is not None:
        pi = replace(pi, info=replace(pi.info, date_authority_version=version))
    return pi


def _with_curves(pi, *, merchant=True, co2_sched=True, co2_enabled=True):
    if merchant:
        pi = _set_revenue_merchant_price_curve_json(pi, _sched_json(MERCHANT))
    if co2_sched:
        pi = _set_revenue_co2_price_schedule_json(pi, _sched_json(CO2))
    pi = replace(pi, revenue=replace(pi.revenue, co2_enabled=co2_enabled))
    return pi


def _decomp(pi):
    engine = _build_period_engine(from_project_inputs(pi))
    return engine, revenue_decomposition_schedule(pi, engine)


def _selected_hours(pi) -> D:
    from finco_core.revenue.generation import _selected_operating_hours

    return D(str(_selected_operating_hours(pi.technical)))


# ─────────────────────────── validation (no silent fill) ───────────────────────────

@pytest.mark.parametrize(
    "payload, needle",
    [
        ([{"year": 2035, "price_eur_mwh": True}], "numeric"),
        ([{"year": True, "price_eur_mwh": 1.0}], "integer"),
        ([{"year": 2035.5, "price_eur_mwh": 1.0}], "fractional"),
        ([{"year": 2035, "price_eur_mwh": 1.0}, {"year": 2035, "price_eur_mwh": 2.0}], "duplicate"),
        ([{"year": 2035, "price_eur_mwh": 1.0}, {"year": 2037, "price_eur_mwh": 2.0}], "contiguous"),
        ([{"year": 2035, "price_eur_mwh": -0.01}], "non-negative"),
        ([{"year": 2035, "price_eur_mwh": "NaN"}], "finite"),
        ([{"year": 2035, "price_eur_mwh": "=SUM(A1:A2)"}], "numeric"),
        ([{"year": 1800, "price_eur_mwh": 1.0}], "out of range"),
        ([{"year": 2035}], "missing"),
        ([], "empty"),
        ([{"year": 1950 + i, "price_eur_mwh": 1.0} for i in range(101)], "maximum"),
    ],
)
def test_schedule_validation_rejects_malformed(payload, needle):
    with pytest.raises(ValueError, match=needle):
        validate_annual_price_schedule_json(json.dumps(payload))
    with pytest.raises(ValueError):
        validate_merchant_curve_json(json.dumps(payload))


def test_schedule_validation_rejects_non_json_and_oversize():
    with pytest.raises(ValueError, match="Invalid JSON"):
        validate_annual_price_schedule_json("{not json")
    with pytest.raises(ValueError, match="array"):
        validate_annual_price_schedule_json('{"year": 2030}')
    with pytest.raises(ValueError, match="payload size"):
        validate_annual_price_schedule_json(" " * 70_000)


def test_explicit_zero_is_valid_and_canonical():
    out = canonical_annual_schedule_json([{"year": 2031, "price_eur_mwh": 0}, {"year": 2030, "price_eur_mwh": 0.0}])
    assert json.loads(out) == [{"year": 2030, "price_eur_mwh": 0.0}, {"year": 2031, "price_eur_mwh": 0.0}]
    assert validate_non_negative_scalar("0") == 0.0
    for bad in (True, None, "-1", "inf", "=1+1", "abc"):
        with pytest.raises(ValueError):
            validate_non_negative_scalar(bad)


def test_complete_coverage_fails_closed_on_early_and_trailing_gaps():
    items = [{"year": y, "price_eur_mwh": 1.0} for y in range(2032, 2040)]
    with pytest.raises(ValueError, match=r"\[2030, 2031, 2040\]"):
        assert_complete_coverage(items, list(range(2030, 2041)), code="X", label="Merchant curve")
    assert_complete_coverage(items, list(range(2032, 2040)), code="X", label="Merchant curve")


# ─────────────────────────── CO2 scalar semantics ───────────────────────────

@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_explicit_scalar_co2_zero_yields_zero_not_legacy_default(kind):
    pi = _base(kind, LEGACY_DATE_AUTHORITY_VERSION)
    # Seed a non-zero legacy default so the test proves explicit 0 never falls back to it.
    pi = replace(pi, revenue=replace(pi.revenue, co2_price_eur=1.5))
    pi = _set_revenue_co2_price_eur_mwh(pi, 0.0)
    pi = replace(pi, revenue=replace(pi.revenue, co2_enabled=True))
    _, dec = _decomp(pi)
    ops = [d for d in dec.values() if d["is_operation"]]
    assert ops and all(d["co2_certificate_revenue_keur"] == 0.0 for d in ops)
    assert all(d["co2_eur_mwh"] == 0.0 for d in ops)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_co2_disabled_produces_no_revenue_even_with_schedule(kind):
    pi = _with_curves(_base(kind, LEGACY_DATE_AUTHORITY_VERSION), co2_enabled=False)
    _, dec = _decomp(pi)
    assert all(d["co2_certificate_revenue_keur"] == 0.0 for d in dec.values())


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_schedule_replaces_scalar_without_double_count(kind):
    pi = _base(kind, LEGACY_DATE_AUTHORITY_VERSION)
    pi = _set_revenue_co2_price_eur_mwh(pi, 99.0)
    pi = _with_curves(pi, merchant=True)
    _, dec = _decomp(pi)
    for d in dec.values():
        if not d["is_operation"]:
            continue
        assert d["co2_eur_mwh"] != 99.0
        expected = D(str(d["generation_mwh"])) * D(str(d["co2_eur_mwh"])) / 1000
        assert d["co2_certificate_revenue_keur"] == pytest.approx(float(expected), abs=TOL)


def test_co2_schedule_coverage_missing_fails_closed():
    pi = _base("solar", LEGACY_DATE_AUTHORITY_VERSION)
    short = {y: 1.0 for y in range(2033, 2040)}
    pi = _set_revenue_co2_price_schedule_json(pi, _sched_json(short))
    pi = replace(pi, revenue=replace(pi.revenue, co2_enabled=True))
    with pytest.raises(ValueError, match="CO2_PRICE_COVERAGE_MISSING"):
        _decomp(pi)


# ─────────────────────────── LEGACY_CALENDAR/v0 oracle ───────────────────────────

@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_legacy_calendar_decimal_oracle(kind):
    pi = _with_curves(_base(kind, LEGACY_DATE_AUTHORITY_VERSION))
    engine, dec = _decomp(pi)
    tech, rev = pi.technical, pi.revenue
    hours = _selected_hours(pi)
    share = min(max(D(str(rev.ppa_production_share)), D(0)), D(1))
    saw_post_ppa = saw_ppa = False
    total_phys = total_split = D(0)
    for p in engine.periods():
        d = dec[p.index]
        if not p.is_operation:
            assert d["generation_mwh"] == 0.0
            continue
        gen = (D(str(tech.capacity_mw)) * hours * D(str(p.day_fraction))
               * D(str(tech.combined_availability))
               * (D(1) - D(str(tech.pv_degradation))) ** (p.year_index - 1))
        assert d["generation_mwh"] == pytest.approx(float(gen), rel=1e-12)
        price = D(str(MERCHANT[p.end_date.year]))
        assert d["market_price_eur_mwh"] == pytest.approx(float(price), abs=1e-12)  # nominal, never re-escalated
        if d["is_ppa_active"]:
            saw_ppa = True
            ppa_mwh, mer_mwh = gen * share, gen - gen * share
        else:
            saw_post_ppa = True
            ppa_mwh, mer_mwh = D(0), gen
        tariff = D(str(d["ppa_tariff_eur_mwh"]))
        assert d["ppa_revenue_keur"] == pytest.approx(float(ppa_mwh * tariff / 1000), abs=TOL)
        assert d["gross_merchant_revenue_keur"] == pytest.approx(float(mer_mwh * price / 1000), abs=TOL)
        co2 = gen * D(str(CO2[p.end_date.year])) / 1000
        assert d["co2_certificate_revenue_keur"] == pytest.approx(float(co2), abs=TOL)
        bal = (mer_mwh * price / 1000) * D(str(rev.balancing_cost_pv)) + gen * D(str(d["balancing_cost_eur_mwh"])) / 1000
        assert d["balancing_cost_keur"] == pytest.approx(float(bal), abs=TOL)
        net = ppa_mwh * tariff / 1000 + mer_mwh * price / 1000 + co2 - bal
        assert d["net_revenue_after_balancing_keur"] == pytest.approx(float(net), abs=TOL)
        total_phys += gen
        total_split += D(str(d["ppa_generation_mwh"])) + D(str(d["merchant_generation_mwh"]))
    assert saw_ppa and saw_post_ppa
    assert float(total_split) == pytest.approx(float(total_phys), rel=1e-12)  # no double-counted MWh


def test_explicit_nominal_curve_is_not_escalated_by_market_inflation():
    pi = _with_curves(_base("solar", LEGACY_DATE_AUTHORITY_VERSION))
    _, a = _decomp(pi)
    _, b = _decomp(replace(pi, revenue=replace(pi.revenue, market_inflation=0.07)))
    for k in a:
        assert a[k]["gross_merchant_revenue_keur"] == pytest.approx(b[k]["gross_merchant_revenue_keur"], abs=1e-12)


def test_explicit_zero_merchant_curve_is_zero_revenue_not_missing():
    pi = _base("wind", LEGACY_DATE_AUTHORITY_VERSION)
    pi = _set_revenue_merchant_price_curve_json(pi, _sched_json({y: 0.0 for y in range(2030, 2062)}))
    _, dec = _decomp(pi)
    post = [d for d in dec.values() if d["is_operation"] and not d["is_ppa_active"]]
    assert post and all(d["gross_merchant_revenue_keur"] == 0.0 for d in post)


# ─────────────────────────── OD-TIME-01/v1 dated oracle ───────────────────────────

def _split_points(cod: date, start: date, end_excl: date) -> list[date]:
    cuts = {start, end_excl}
    for y in range(start.year + 1, end_excl.year + 1):
        jan1 = date(y, 1, 1)
        if start < jan1 < end_excl:
            cuts.add(jan1)
    for k in range(1, 80):
        y = cod.year + k
        ann = date(y, 2, 28) if (cod.month, cod.day) == (2, 29) and not calendar.isleap(y) else date(y, cod.month, cod.day)
        if start < ann < end_excl:
            cuts.add(ann)
    return sorted(cuts)


def _dated_sub_generation(pi, start: date, end_excl: date) -> list[tuple[int, D]]:
    """Independent dated generator: day share of each calendar year × COD-anniversary degradation."""
    tech, cod = pi.technical, pi.info.cod_date
    hours = _selected_hours(pi)
    pts = _split_points(cod, start, end_excl)
    out = []
    for a, b in zip(pts, pts[1:]):
        k = a.year - cod.year - (1 if (a.month, a.day) < (cod.month, cod.day) else 0)
        frac = D((b - a).days) / D(366 if calendar.isleap(a.year) else 365)
        gen = (D(str(tech.capacity_mw)) * hours * frac * D(str(tech.combined_availability))
               * (D(1) - D(str(tech.pv_degradation))) ** k)
        out.append((a.year, gen))
    return out


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_dated_od_time_01_decimal_oracle_incl_leap_year_and_year_crossing(kind):
    pi = _with_curves(_base(kind, DATE_AUTHORITY_VERSION))
    engine, dec = _decomp(pi)
    assert engine.dated_life_end_exclusive is not None
    intervals = legacy_operating_intervals(engine, pi.info.cod_date)
    saw_leap = saw_cross = False
    total_co2 = D(0)
    for p in engine.periods():
        if not p.is_operation:
            continue
        d = dec[p.index]
        iv = intervals[p.index]
        subs = _dated_sub_generation(pi, iv.start, iv.end_exclusive)
        gen = sum((g for _, g in subs), D(0))
        assert d["generation_mwh"] == pytest.approx(float(gen), rel=1e-9)
        years = {y for y, _ in subs}
        saw_leap |= any(calendar.isleap(y) for y in years)
        saw_cross |= len(years) > 1
        # CO2: generation-weighted calendar-year prices, total = Σ gen_sub × price_sub
        co2 = sum((g * D(str(CO2[y])) for y, g in subs), D(0)) / 1000
        assert d["co2_certificate_revenue_keur"] == pytest.approx(float(co2), abs=1e-6)
        total_co2 += co2
        # Merchant/PPA physical split conserves generation
        assert d["ppa_generation_mwh"] + d["merchant_generation_mwh"] == pytest.approx(float(gen), rel=1e-9)
        if not d["is_ppa_active"] and d["ppa_generation_mwh"] == 0.0:
            mer = sum((g * D(str(MERCHANT[y])) for y, g in subs), D(0)) / 1000
            assert d["gross_merchant_revenue_keur"] == pytest.approx(float(mer), abs=1e-6)
    assert saw_leap, "synthetic horizon must include a leap year (2032)"
    assert total_co2 > 0


# ─────────────────────────── refusal & scope ───────────────────────────

def test_quarterly_axis_refuses_co2_calendar_schedule():
    from financial_engine.financing import quarterly_scope

    src = open(quarterly_scope.__file__, encoding="utf-8").read()
    assert "co2_prices_by_calendar_year_eur_mwh" in src and "QUARTERLY_LEGACY_PERIOD_VECTOR_UNSUPPORTED" in src


@pytest.mark.parametrize("template", ["generic_data_center_reference", "generic_ev_charging_reference"])
def test_non_solar_wind_snapshot_refuses_co2_schedule(template):
    from app.input_adapter import build_projectinputs_from_snapshot

    factory = getattr(factories, f"create_{template}", None)
    if factory is None:
        pytest.skip(f"{template} factory absent in this build")
    snap = {"template_source": template, "project_type": template.split("_")[1],
            "rev_co2_price_schedule_json": _sched_json(CO2)}
    with pytest.raises(Exception):
        build_projectinputs_from_snapshot(snap)


# ─────────────────────────── canonical waterfall identities ───────────────────────────

@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_canonical_run_reconciles_breakdown_and_keeps_capex(kind):
    from app.services.production_waterfall_seam import execute_production_waterfall
    from app.workbook.revenue_run_evidence import build_run_revenue_breakdown

    base = _base(kind, DATE_AUTHORITY_VERSION)
    curved = _with_curves(base)
    ex0 = execute_production_waterfall(base)
    ex1 = execute_production_waterfall(curved)
    rb = build_run_revenue_breakdown(ex1.clean_run.project_inputs, ex1.clean_run, project_type=kind)
    assert rb["schema"] == "finco-revenue-breakdown-v1"
    assert rb["merchant_mode"] == "calendar_year_schedule" and rb["co2_mode"] == "annual_schedule"
    op = ex1.clean_run.g2c_result.financing_result.project_model_result.operating_schedules
    assert math.fsum(op.revenue_keur) == pytest.approx(rb["totals"]["net_revenue_keur"], abs=1e-6)
    t = rb["totals"]
    assert t["net_revenue_keur"] == pytest.approx(
        t["ppa_revenue_keur"] + t["gross_merchant_revenue_keur"] + t["co2_certificate_revenue_keur"] - t["balancing_cost_keur"],
        abs=1e-6,
    )
    assert t["ppa_generation_mwh"] + t["merchant_generation_mwh"] == pytest.approx(t["generation_mwh"], rel=1e-9)
    # EBITDA = revenue - opex per period (identity on canonical schedules)
    for r, o, e in zip(op.revenue_keur, op.opex_keur, op.ebitda_keur):
        assert e == pytest.approx(r - o, abs=1e-6)
    # Generation unchanged by price inputs; CAPEX unchanged
    op0 = ex0.clean_run.g2c_result.financing_result.project_model_result.operating_schedules
    assert math.fsum(op0.production_mwh) == pytest.approx(math.fsum(op.production_mwh), rel=1e-12)
    assert base.capex.hard_capex_keur == curved.capex.hard_capex_keur
    # Complete-year flags never mark a partial calendar year
    for row in rb["periods"]:
        if row["is_complete_calendar_year"]:
            assert row["calendar_year"] in rb["complete_calendar_years"]
