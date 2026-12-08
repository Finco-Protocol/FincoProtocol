"""FINCO53H - bounded-memory financial settlement of the ONE hourly BESS kernel.

``financial_engine.bess.operating_evidence`` (the production finance handoff) no longer materialises the lifetime
``HourEvidence`` tuple or period hour slices: ``domain.bess.settlement.settle_operating_periods`` streams the same kernel
(``domain.bess.dispatch.stream_hours``, shared with ``evaluate``) into one-period + lifetime accumulators.

Proven here, without changing any number:
  * byte-identical period evidence vs the historical full-history composition (``evaluate`` +
    ``aggregate_to_financial_periods`` + per-period slices, reproduced verbatim below), across fixtures and caller Decimal
    contexts, including the caller-context flags and trapped signals;
  * error precedence: every dispatch failure (terminal inventory included) before any finance-axis failure, then the
    settlement reconciliation;
  * an independent exact-rational oracle (no domain/engine code);
  * the bounded-memory invariant (at most a couple of hours alive at any moment; the historical path holds every hour);
  * the full-history ``evaluate`` audit contract is retained, unchanged, for explicit diagnostic callers.
"""
from __future__ import annotations

import copy
import decimal
import gc
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest
from dateutil.relativedelta import relativedelta

import app.v2.react_workspace_router  # noqa: F401  (import order: the router package imports react_bess)
from app.v2.react_bess import _starting_contract
from domain.bess import dispatch
from domain.bess.contracts import BessInputError, parse_configuration
from domain.bess.dispatch import evaluate, stream_hours
from domain.bess.settlement import aggregate_to_financial_periods, settle_operating_periods
from finco_core.engine.period_engine import PeriodEngine
from financial_engine import bess as finance_bess
from financial_engine.bess import operating_evidence
from finco_core.inputs.bess_native import parse_native_contract


# ── the historical production composition, verbatim (FINCO53G head), as the reference ─────────────────────────────

def historical_operating_evidence(raw: str, periods: tuple):
    contract = parse_native_contract(raw)
    config = contract.configuration
    if config.events:
        raise ValueError("BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED: no augmentation financial posting")
    if config.battery.initial_energy_mwh or config.battery.terminal_energy_mwh:
        raise ValueError("BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED")
    result = evaluate(config)
    rows = aggregate_to_financial_periods(result, periods)
    evidence = []
    offset = 0
    for row in rows:
        hours = result.hours[offset:offset + row.hours]
        offset += row.hours
        throughput = sum((h.dc_throughput_mwh for h in hours), Decimal(0))
        variable = throughput * contract.variable_om_eur_per_dc_mwh / 1000
        evidence.append(json.dumps({
            "authority": "bess_native_hourly_v1", "input_fingerprint": result.input_fingerprint,
            "period_index": row.period_index, "cash_date": row.cash_date, "hours": row.hours,
            "canonical_accrual_days": row.canonical_accrual_days,
            "gross_sale_revenue_keur": str(row.gross_sale_revenue_keur),
            "charging_purchase_cost_keur": str(row.charging_purchase_cost_keur),
            "auxiliary_purchase_cost_keur": str(row.auxiliary_purchase_cost_keur),
            "grid_import_charge_keur": str(row.import_charges_keur),
            "grid_export_charge_keur": str(row.export_charges_keur),
            "net_merchant_contribution_keur": str(row.net_merchant_contribution_keur),
            "variable_om_keur": str(variable), "lifecycle_capex_keur": str(row.lifecycle_capex_keur),
            "net_after_variable_om_keur": str(row.net_merchant_contribution_keur - variable),
            "dc_throughput_mwh": str(throughput), "grid_import_mwh": str(row.grid_import_mwh),
            "grid_export_mwh": str(row.grid_export_mwh),
            "opening_energy_mwh": str(hours[0].opening_energy_mwh),
            "closing_energy_mwh": str(hours[-1].closing_energy_mwh),
            "closing_soh": str(hours[-1].soh_closing),
            "cumulative_efc": str(hours[-1].cumulative_equivalent_full_cycles),
            "max_energy_residual_mwh": str(row.maximum_energy_residual_mwh),
        }, sort_keys=True))
    return tuple(evidence)


# ── fixtures ───────────────────────────────────────────────────────────────────────────────────────────────────────

def axis(cod: date, years: int, months: int = 12):
    return tuple(PeriodEngine(cod - relativedelta(months=months), months, years, 0, cod_date=cod).periods())


def contract(cod="2028-01-01", years=1, capacity=10.0):
    return _starting_contract({"cod_date": cod, "construction_months": "12", "horizon_years": str(years),
                               "capacity_mw": capacity})


def _variant(name):
    doc = contract()
    cfg = doc["configuration"]
    rows = cfg["dispatch"]
    if name == "variable_om":
        doc["variable_om_eur_per_dc_mwh"] = 3.7
    elif name == "fees_zero":
        for r in rows:
            r["import_charge_eur_mwh"] = r["export_charge_eur_mwh"] = 0
    elif name == "adversarial_decimals":
        doc["variable_om_eur_per_dc_mwh"] = 0.123456789123456789
        b = cfg["battery"]
        b["charge_efficiency"], b["discharge_efficiency"], b["round_trip_efficiency"] = 0.8, 0.5, 0.4
        for i, r in enumerate(rows):
            r["buy_price_eur_mwh"] = 1 / 3 + i
            r["sell_price_eur_mwh"] = 987654321.123457 if i == 20 else 1e-20 * (i + 1)
            r["import_charge_eur_mwh"] = 2 / 7
            r["export_charge_eur_mwh"] = 1e15 if i == 20 else 0
        rows[2]["charge_mw"], rows[20]["discharge_mw"] = 10.0, 4.0
    elif name == "outages_and_unavailable":
        cfg["outages"] = [{"start": "2028-06-28T05:00:00Z", "end": "2028-07-03T17:00:00Z", "source_ref": "o1"}]
        rows[5]["available"] = False
    elif name == "soh_near_minimum":
        cfg["battery"]["calendar_loss_per_year"] = 0.35
    elif name == "exact_kernel":          # no degradation: the prec-40 kernel is exact; caller traps hit the throughput fold
        cfg["battery"]["calendar_loss_per_year"] = cfg["battery"]["cycle_loss_per_efc"] = 0
        rows[2]["charge_mw"], rows[20]["discharge_mw"] = 9.87654321, 9.87654321 * 0.81
        doc["variable_om_eur_per_dc_mwh"] = 1.5
    else:
        assert name == "base"
    return doc


VARIANTS = ("base", "variable_om", "fees_zero", "adversarial_decimals", "outages_and_unavailable", "soh_near_minimum",
            "exact_kernel")
CONTEXTS = {
    "default": lambda: decimal.Context(),
    "prec5_down": lambda: decimal.Context(prec=5, rounding=decimal.ROUND_DOWN),
    "prec60": lambda: decimal.Context(prec=60),
    "prec3_flags": lambda: decimal.Context(prec=3),
    "trap_inexact_prec4": lambda: decimal.Context(prec=4, traps=[decimal.Inexact]),
    "trap_rounded_prec3": lambda: decimal.Context(prec=3, traps=[decimal.Rounded]),
    # Overflow-limited contexts: the prec-40 folds trap at different points (independent review finding, FINCO53H)
    "emax3": lambda: decimal.Context(Emax=3),
    "emax4": lambda: decimal.Context(Emax=4),
    "emax5": lambda: decimal.Context(Emax=5),
}
ONE_YEAR = axis(date(2028, 1, 1), 1)
_OPERATING = [p for p in ONE_YEAR if p.is_operation]
ONE_YEAR_HOURS = (_OPERATING[-1].end_date - _OPERATING[0].start_date).days * 24     # end-exclusive canonical horizon


def outcome(fn, raw, periods, context):
    """(result-or-typed-error, caller-context flags afterwards)."""
    context.clear_flags()
    with decimal.localcontext(context) as active:
        try:
            value = ("ok", fn(raw, periods))
        except Exception as exc:  # the comparison is over the exact typed failure
            value = ("error", type(exc), str(exc), type(exc.__cause__) if exc.__cause__ else None)
        flags = frozenset(signal for signal, raised in active.flags.items() if raised)
    return value, flags


# ── 1. byte-identical evidence vs the historical composition ──────────────────────────────────────────────────────

@pytest.mark.parametrize("context_name", sorted(CONTEXTS))
@pytest.mark.parametrize("variant", VARIANTS)
def test_period_evidence_is_byte_identical_to_the_historical_path(variant, context_name):
    raw = json.dumps(_variant(variant))
    new = outcome(operating_evidence, raw, ONE_YEAR, CONTEXTS[context_name]())
    old = outcome(historical_operating_evidence, raw, ONE_YEAR, CONTEXTS[context_name]())
    assert new == old
    if context_name == "default":
        assert new[0][0] == "ok" and len(new[0][1]) == 2      # semi-annual axis, one operating year


# Golden outputs computed by the PRE-FINCO53H code (FINCO53G head fa0fcf24, its own evaluate/aggregate/slices) in a separate
# process from exactly these inputs: guards against the in-file historical reference sharing the refactored kernel.
PRE_FINCO53H_EVIDENCE_SHA256 = {
    "adversarial_decimals": "3feed6fc5cdff1a5ab4791c5c0f1f5019491b9edd4541fc10bcb5ef30a82d830",
    "base": "e451aa79ff9b668c695633723eef80820827836ef5e3af75e7df893596e94016",
    "exact_kernel": "b6c157ee8202b48a6553dbde75403372c1d662a0d2477eb9c5450f0d2836245d",
    "fees_zero": "545f9157da0b22386f8d9022e09c544d3cd72401311037a608eb1cba70838871",
    "midyear_2028-07-15_2y": "0a94cb3d2f18e51c5791a7dc4cc2efb119684f5afbb1a73baabfe7d76cc08cb2",
    "outages_and_unavailable": "e19a09040eb76748d3eaa422ffedbd54357ab6adaa3daeb9b3b0c5d8edcea555",
    "soh_near_minimum": "a43613439db76ad733fbb70a960a851e568b4f4a164cf1a94f08bfda9257b39b",
    "variable_om": "d7aeac153a3e8d2e977816818aadbd61d24574abb7042b8e7bccc7da06d269d2",
}


@pytest.mark.parametrize("name", sorted(PRE_FINCO53H_EVIDENCE_SHA256))
def test_evidence_matches_golden_outputs_of_the_pre_finco53h_code(name):
    import hashlib
    if name.startswith("midyear"):
        raw, periods = json.dumps(contract("2028-07-15", 2)), axis(date(2028, 7, 15), 2)
    else:
        raw, periods = json.dumps(_variant(name)), ONE_YEAR
    with decimal.localcontext(decimal.Context()):
        evidence = operating_evidence(raw, periods)
    assert hashlib.sha256(json.dumps(evidence).encode()).hexdigest() == PRE_FINCO53H_EVIDENCE_SHA256[name]


def test_the_caller_context_trap_is_reached_only_through_the_throughput_fold_and_identically():
    """exact_kernel under a low-precision Inexact trap: the prec-40 kernel is exact, the caller-context fold traps."""
    raw = json.dumps(_variant("exact_kernel"))
    new = outcome(operating_evidence, raw, ONE_YEAR, CONTEXTS["trap_inexact_prec4"]())
    assert new[0][:2] == ("error", decimal.Inexact) and decimal.Inexact in new[1]
    assert new == outcome(historical_operating_evidence, raw, ONE_YEAR, CONTEXTS["trap_inexact_prec4"]())


@pytest.mark.parametrize("capacity", [30.0, 60.0, 100.0, 200.0])
@pytest.mark.parametrize("fault", [None, "terminal", "missing_period", "reordered"])
@pytest.mark.parametrize("context_name", ["emax3", "emax4", "emax5", "default"])
def test_overflow_limited_caller_contexts_fail_or_succeed_exactly_as_before(capacity, fault, context_name):
    """Lifetime totals (all eleven), period sums and axis checks trap / raise in the historical order."""
    doc = contract(capacity=capacity)
    periods = ONE_YEAR
    if fault == "terminal":
        doc["configuration"]["outages"] = [{"start": "2028-12-30T20:00:00Z", "end": "2028-12-30T21:00:00Z", "source_ref": "o"}]
    elif fault in ("missing_period", "reordered"):
        periods = BAD_AXES[fault]
    raw = json.dumps(doc)
    new = outcome(operating_evidence, raw, periods, CONTEXTS[context_name]())
    assert new == outcome(historical_operating_evidence, raw, periods, CONTEXTS[context_name]())


@pytest.mark.parametrize("cod,years", [("2028-07-15", 2), ("2027-03-01", 2), ("2031-12-31", 1)])
def test_midyear_cod_stubs_and_leap_years_are_identical(cod, years):
    raw = json.dumps(contract(cod, years))
    periods = axis(date.fromisoformat(cod), years)
    new = outcome(operating_evidence, raw, periods, decimal.Context())
    assert new[0][0] == "ok"
    assert new == outcome(historical_operating_evidence, raw, periods, decimal.Context())
    hours = sum(json.loads(row)["hours"] for row in new[0][1])
    ops = [p for p in periods if p.is_operation]
    assert hours == (ops[-1].end_date - ops[0].start_date).days * 24      # complete contiguous end-exclusive assignment


def test_settlement_proposals_equal_the_full_history_aggregation_field_by_field():
    config = parse_configuration(json.dumps(_variant("adversarial_decimals")["configuration"]))
    streamed = settle_operating_periods(config, ONE_YEAR)
    full = evaluate(config)
    assert streamed.input_fingerprint == full.input_fingerprint
    proposals = aggregate_to_financial_periods(full, ONE_YEAR)
    assert tuple(p.proposal for p in streamed.periods) == proposals
    for a, b in zip(streamed.periods, proposals):
        assert [str(v) for v in vars(a.proposal).values()] == [str(v) for v in vars(b).values()]
    assert str(streamed.periods[-1].cumulative_efc) == str(full.hours[-1].cumulative_equivalent_full_cycles)
    assert str(streamed.periods[-1].closing_soh) == str(full.hours[-1].soh_closing)
    assert streamed.periods[-1].closing_energy_mwh == full.hours[-1].closing_energy_mwh == 0      # terminal inventory


# ── 2. failures and their precedence ──────────────────────────────────────────────────────────────────────────────

def _broken(kind):
    doc = contract()
    rows = doc["configuration"]["dispatch"]
    if kind == "power":
        rows[2]["charge_mw"] = 10.000001
    elif kind == "terminal":
        # the last day's discharge hour is a declared outage: the fixed plan is suspended there, so the year ends charged
        # (no SoC breach on the way) and only the explicit terminal inventory check can fail
        doc["configuration"]["outages"] = [{"start": "2028-12-30T20:00:00Z", "end": "2028-12-30T21:00:00Z", "source_ref": "o"}]
    elif kind == "simultaneous":
        rows[2]["discharge_mw"] = 1
    elif kind == "unavailable":
        rows[20]["available"] = False
    elif kind == "soh":
        doc["configuration"]["battery"]["calendar_loss_per_year"] = 0.6
    return json.dumps(doc)


FULL = axis(date(2028, 1, 1), 1)
OPS = [i for i, p in enumerate(FULL) if p.is_operation]
BAD_AXES = {
    "longer": axis(date(2028, 1, 1), 2),
    "shifted_cod": axis(date(2028, 1, 2), 1),
    "missing_period": tuple(p for p in FULL if p.index != FULL[OPS[1]].index),
    "duplicate": FULL + (FULL[-1],),
    "construction_only": tuple(p for p in FULL if not p.is_operation),
    "empty": (),
    "reordered": tuple(FULL[:OPS[0]]) + (FULL[OPS[1]], FULL[OPS[0]]),
}


@pytest.mark.parametrize("dispatch_fault", ["power", "terminal", "simultaneous", "unavailable", "soh", None])
@pytest.mark.parametrize("axis_fault", sorted(BAD_AXES) + [None])
def test_error_precedence_is_unchanged(dispatch_fault, axis_fault):
    raw = _broken(dispatch_fault) if dispatch_fault else json.dumps(contract())
    periods = BAD_AXES[axis_fault] if axis_fault else FULL
    new = outcome(operating_evidence, raw, periods, decimal.Context())
    assert new == outcome(historical_operating_evidence, raw, periods, decimal.Context())
    if dispatch_fault:
        assert new[0][1] is BessInputError and "FINANCE_AXIS" not in new[0][2]       # the dispatch failure wins
    elif axis_fault:
        assert new[0][1] is BessInputError and new[0][2].startswith("BESS_FINANCE_AXIS")


def test_closed_financial_boundaries_are_unchanged():
    for mutate, code in ((lambda d: d["configuration"]["battery"].update(initial_energy_mwh=1), "BESS_INVENTORY"),):
        doc = contract(); mutate(doc)
        with pytest.raises(ValueError, match=code):
            operating_evidence(json.dumps(doc), FULL)


def test_a_failure_is_never_cached_or_partially_returned():
    from financial_engine.run_scope import current_run_scope, engine_run_scope
    with engine_run_scope():
        with pytest.raises(BessInputError, match="BESS_TERMINAL_SOC"):
            operating_evidence(_broken("terminal"), FULL)
        assert not any(current_run_scope().values())
        good = operating_evidence(json.dumps(contract()), FULL)
        cached = [v for cache in current_run_scope().values() for v in cache.values()]
        assert cached == [(good,)] and all(isinstance(row, str) for row in good)   # bounded strings only


# ── 3. independent exact-rational oracle (no domain/engine code) ──────────────────────────────────────────────────

def oracle_periods(doc, periods):
    """Exact Fractions from the contract text and calendar dates; the no-degradation case only (capacity constant)."""
    cfg = doc["configuration"]
    battery = {k: Fraction(str(v)) for k, v in cfg["battery"].items() if k != "useful_life_years"}
    assert battery["calendar_loss_per_year"] == battery["cycle_loss_per_efc"] == 0
    rows = [{k: (Fraction(str(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else v) for k, v in r.items()}
            for r in cfg["dispatch"]]
    vom = Fraction(str(doc["variable_om_eur_per_dc_mwh"]))
    out, energy, efc = [], Fraction(0), Fraction(0)
    for p in (p for p in periods if p.is_operation):
        a = datetime.combine(p.start_date, datetime.min.time(), timezone.utc)
        b = datetime.combine(p.end_date, datetime.min.time(), timezone.utc)
        acc = dict.fromkeys(("imp", "exp", "sale", "buy", "aux", "ifee", "efee", "tp"), Fraction(0))
        opening, at = energy, a
        while at < b:
            r = rows[at.hour]
            charge, discharge, aux = r["charge_mw"], r["discharge_mw"], r["auxiliary_grid_mw"]
            cell_c, cell_d = charge * battery["charge_efficiency"], discharge / battery["discharge_efficiency"]
            energy += cell_c - cell_d
            efc += (cell_c + cell_d) / (2 * battery["usable_energy_mwh"])
            acc["imp"] += charge + aux; acc["exp"] += discharge; acc["tp"] += cell_c + cell_d
            acc["sale"] += discharge * r["sell_price_eur_mwh"] / 1000
            acc["buy"] += charge * r["buy_price_eur_mwh"] / 1000
            acc["aux"] += aux * r["buy_price_eur_mwh"] / 1000
            acc["ifee"] += (charge + aux) * r["import_charge_eur_mwh"] / 1000
            acc["efee"] += discharge * r["export_charge_eur_mwh"] / 1000
            at += timedelta(hours=1)
        net = acc["sale"] - acc["buy"] - acc["aux"] - acc["ifee"] - acc["efee"]
        out.append({"hours": int((b - a).total_seconds() // 3600), "grid_import_mwh": acc["imp"], "grid_export_mwh": acc["exp"],
                    "gross_sale_revenue_keur": acc["sale"], "charging_purchase_cost_keur": acc["buy"],
                    "auxiliary_purchase_cost_keur": acc["aux"], "grid_import_charge_keur": acc["ifee"],
                    "grid_export_charge_keur": acc["efee"], "net_merchant_contribution_keur": net,
                    "dc_throughput_mwh": acc["tp"], "variable_om_keur": acc["tp"] * vom / 1000,
                    "net_after_variable_om_keur": net - acc["tp"] * vom / 1000, "opening_energy_mwh": opening,
                    "closing_energy_mwh": energy, "cumulative_efc": efc, "closing_soh": Fraction(1)})
    return out


def test_independent_rational_oracle_matches_every_period_value():
    doc = _variant("exact_kernel")
    evidence = [json.loads(row) for row in operating_evidence(json.dumps(doc), ONE_YEAR)]
    expected = oracle_periods(doc, ONE_YEAR)
    assert len(evidence) == len(expected) == 2
    for got, want in zip(evidence, expected):
        for key, value in want.items():
            if key == "hours":
                assert got[key] == value
            elif key in ("cumulative_efc", "dc_throughput_mwh", "variable_om_keur", "net_after_variable_om_keur"):
                # non-terminating in general: prec-40 / caller-prec-28 rounding bound, never a silent clamp
                assert abs(Fraction(got[key]) - value) <= Fraction(1, 10 ** 20), key
            else:
                assert Fraction(got[key]) == value, key                     # terminating: exact
        assert Decimal(got["max_energy_residual_mwh"]) <= Decimal("1e-28")


# ── 4. bounded memory: the finance path never holds the lifetime hours ───────────────────────────────────────────

class _Census:
    alive = peak = created = 0


def _counting_hour_class(monkeypatch):
    base = dispatch.HourEvidence

    class Counted(base):
        def __init__(self, *args):
            super().__init__(*args)
            _Census.created += 1
            _Census.alive += 1
            _Census.peak = max(_Census.peak, _Census.alive)

        def __del__(self):
            _Census.alive -= 1

    _Census.alive = _Census.peak = _Census.created = 0
    monkeypatch.setattr(dispatch, "HourEvidence", Counted)


def test_finance_path_holds_a_bounded_number_of_hours(monkeypatch):
    """Red before FINCO53H: the historical path held every hour of the operating year at once."""
    _counting_hour_class(monkeypatch)
    gc.collect()
    gc.disable()      # reference counting alone must release each hour; no reliance on the cycle collector
    try:
        evidence = operating_evidence(json.dumps(contract()), ONE_YEAR)
    finally:
        gc.enable()
    assert _Census.created == ONE_YEAR_HOURS == sum(json.loads(r)["hours"] for r in evidence)
    assert _Census.peak <= 3, _Census.peak


def test_historical_composition_reference_still_holds_every_hour(monkeypatch):
    """The full-history audit contract (``evaluate``) is kept for explicit diagnostic callers, unchanged."""
    _counting_hour_class(monkeypatch)
    evidence = historical_operating_evidence(json.dumps(contract()), ONE_YEAR)
    assert _Census.peak == _Census.created == ONE_YEAR_HOURS
    assert evidence == operating_evidence(json.dumps(contract()), ONE_YEAR)


def test_finance_module_no_longer_imports_the_full_history_evaluator():
    assert not hasattr(finance_bess, "evaluate") and not hasattr(finance_bess, "aggregate_to_financial_periods")


# ── 5. one kernel: streaming and evaluate are the same hours; context never leaks ─────────────────────────────────

def test_stream_hours_yields_exactly_the_evaluate_hours_and_terminal_check():
    config = parse_configuration(json.dumps(_variant("adversarial_decimals")["configuration"]))
    seen = []
    stream_hours(config, seen.append)
    assert tuple(seen) == evaluate(config).hours
    with pytest.raises(BessInputError, match="BESS_TERMINAL_SOC"):
        stream_hours(parse_native_contract(_broken("terminal")).configuration, lambda _h: None)


def test_sink_runs_in_the_kernel_context_and_the_caller_context_is_restored_on_success_and_failure():
    config = parse_native_contract(json.dumps(contract())).configuration
    precisions = set()
    with decimal.localcontext(decimal.Context(prec=7, rounding=decimal.ROUND_FLOOR)) as caller:
        stream_hours(config, lambda _h: precisions.add(decimal.getcontext().prec))
        assert decimal.getcontext() is caller and caller.prec == 7 and caller.rounding == decimal.ROUND_FLOOR

        def explode(_hour):
            raise RuntimeError("sink failure")
        with pytest.raises(RuntimeError, match="sink failure"):
            stream_hours(config, explode)
        assert decimal.getcontext() is caller and caller.prec == 7
    assert precisions == {40}


def test_explicit_hourly_and_daily_plan_stream_identical_kernel_hours():
    """EXPLICIT_HOURLY admits at most the 2 MB input (< one canonical year), so the identity is proven at the kernel."""
    daily = _starting_contract({"cod_date": "2028-01-01", "construction_months": "12", "horizon_years": "1"})["configuration"]
    daily["end"] = "2028-01-04T00:00:00Z"
    explicit = copy.deepcopy(daily)
    start = datetime(2028, 1, 1, tzinfo=timezone.utc)
    explicit["dispatch_mode"], explicit["dispatch"] = "EXPLICIT_HOURLY", []
    for k in range(72):
        row = dict(daily["dispatch"][k % 24]); row.pop("utc_hour")
        row["timestamp"] = (start + timedelta(hours=k)).strftime("%Y-%m-%dT%H:%M:%SZ")
        explicit["dispatch"].append(row)
    a, b = [], []
    stream_hours(parse_configuration(json.dumps(daily)), a.append)
    stream_hours(parse_configuration(json.dumps(explicit)), b.append)
    assert len(a) == len(b) == 72 and a == b
    duplicate = copy.deepcopy(explicit); duplicate["dispatch"][5]["timestamp"] = duplicate["dispatch"][4]["timestamp"]
    with pytest.raises(BessInputError, match="BESS_CONTINUITY"):
        parse_configuration(json.dumps(duplicate))
