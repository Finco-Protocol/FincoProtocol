"""The tax of each calendar year from the user's own rules (``TAX_RULES_BY_YEAR_V1``), used by the loan and by every result.

``bridge`` is the whole method: from income to taxable profit to tax, year by year, in this order.

1. EBITDA less tax depreciation, bank interest and interest of the owners' loan.
2. Interest of the owners' loan above the highest rate allowed is added back.
3. Of what is left, the share that belongs to a loan above so many times the paid-in capital is added back.
4. Of all interest still counted, what is above the limit is added back. It may count later, within the years allowed, where there is room.
   Each step looks only at interest the steps before it have left, so nothing is added back twice.
5. A loss is used against later profits, the oldest first, and lapses after its years.
6. The rate applies to the whole profit (one rate, or the rate of the year's revenue) or to each slice of it (rates by profit).

The engine keeps its own calculation of tax and is not changed. It is given, for each year, the amount that makes its tax equal to the tax
of these rules; loan, instalments and interest move a little with it, so the run is repeated until both agree to 1e-6 kEUR. The lender's case
has less income and so its own tax by the same rules; its cash enters the cover of each instalment. The readable tax lines of the result are
those of the bridge.
"""
from __future__ import annotations

import dataclasses as dc
import math
from datetime import date, timedelta
from typing import Any, Callable, Iterable, Mapping, Sequence

from financial_engine.fewer_repeats import Proposals
from finco_core.inputs.tax_rules import TAX_RULES_METHOD_ID, TaxRules, TaxRulesError, YearRules

_AGREES_KEUR = 1e-6
_MAX_RUNS = 30
_LOWEST_COVER = 1.0 + 1e-9
_COVER_WEIGHT = 1000.0                # a cover is near one, an amount is in thousands of kEUR


@dc.dataclass(frozen=True)
class YearFacts:
    year: int
    revenue_keur: float
    ebitda_keur: float
    depreciation_keur: float
    bank_interest_keur: float
    owner_interest_keur: float
    owner_rate_pct: float
    owner_loan_keur: float            # average over the days of the year
    paid_in_keur: float


@dc.dataclass(frozen=True)
class YearTax:
    year: int
    rules_from: int
    source: str
    revenue_keur: float
    ebitda_keur: float
    depreciation_keur: float
    bank_interest_keur: float
    owner_interest_keur: float
    above_rate_keur: float
    above_ratio_keur: float
    interest_limit_keur: float | None
    above_limit_keur: float
    earlier_interest_used_keur: float
    earlier_interest_lapsed_keur: float
    earlier_interest_left_keur: float
    profit_before_losses_keur: float
    loss_opening_keur: float
    loss_used_keur: float
    loss_lapsed_keur: float
    loss_closing_keur: float
    taxable_profit_keur: float
    tax_keur: float


@dc.dataclass(frozen=True)
class TaxRulesResult:
    years: tuple[YearTax, ...]
    not_written_off_keur: float       # tax value left after the last day of operation
    at_the_end: str
    runs: int
    method_id: str = TAX_RULES_METHOD_ID


def tax_of(rules: YearRules, revenue: float, profit: float) -> float:
    if profit <= 0.0:
        return 0.0
    if rules.rate_kind == "single":
        return profit * rules.bands[0].pct / 100
    if rules.rate_kind == "by_revenue":
        band = next(b for b in rules.bands if b.up_to_keur is None or revenue <= b.up_to_keur)
        return profit * band.pct / 100
    total, below = 0.0, 0.0
    for band in rules.bands:
        top = profit if band.up_to_keur is None else min(profit, band.up_to_keur)
        total += max(0.0, top - below) * band.pct / 100
        below = max(below, top)
    return total


def _use(store: list[list[float]], amount: float) -> float:
    """Takes ``amount`` from the oldest entries first; returns what was taken."""
    used = 0.0
    for entry in store:
        part = min(entry[1], amount - used)
        entry[1] -= part
        used += part
    return used


def _lapse(store: list[list[float]], year: int) -> float:
    gone = sum(e[1] for e in store if e[2] < year)
    store[:] = [e for e in store if e[2] >= year and e[1] > 0.0]
    return gone


def bridge(facts: Iterable[YearFacts], rules: TaxRules, opening_losses: Sequence[tuple[int, float]] = ()) -> tuple[YearTax, ...]:
    """``opening_losses``: (year of origin, amount). An entry keeps the years allowed by the rules of the year in which it arose."""
    out: list[YearTax] = []
    interest: list[list[float]] = []                       # [year, amount, last year]
    rows = sorted(facts, key=lambda f: f.year)
    losses = [[y, a, y + (rules.of_year(rows[0].year) if y < rules.rows[0].from_year else rules.of_year(y)).loss_years]
              for y, a in sorted(opening_losses)] if rows else []
    for f in rows:
        r = rules.of_year(f.year)
        owner = f.owner_interest_keur
        above_rate = 0.0
        if r.owner_rate_cap_pct is not None and f.owner_rate_pct > r.owner_rate_cap_pct:
            above_rate = owner * (1 - r.owner_rate_cap_pct / f.owner_rate_pct)
        above_ratio = 0.0
        if r.owner_loan_ratio is not None and f.owner_loan_keur > 0.0:
            allowed = r.owner_loan_ratio * max(0.0, f.paid_in_keur)
            above_ratio = (owner - above_rate) * max(0.0, 1 - allowed / f.owner_loan_keur)
        counted = f.bank_interest_keur + owner - above_rate - above_ratio
        lapsed, limit, above, earlier = _lapse(interest, f.year), None, 0.0, 0.0
        if r.interest_limit is None:
            # Without a limit there is room for all of it: what an earlier year set aside, and may still be used, counts now.
            earlier = _use(interest, math.inf)
        else:
            limit = max(r.interest_limit.floor_keur, max(0.0, f.ebitda_keur) * r.interest_limit.ebitda_pct / 100)
            above = max(0.0, counted - limit)
            earlier = _use(interest, max(0.0, limit - counted))
            if above > 0.0 and r.interest_limit.carry_years:
                interest.append([f.year, above, f.year + r.interest_limit.carry_years])
            elif above > 0.0:
                lapsed += above
        profit = f.ebitda_keur - f.depreciation_keur - (counted - above) - earlier
        opening = sum(e[1] for e in losses)
        loss_lapsed = _lapse(losses, f.year)
        used = _use(losses, max(0.0, profit))
        if profit < 0.0 and r.loss_years:
            losses.append([f.year, -profit, f.year + r.loss_years])
        elif profit < 0.0:
            loss_lapsed += -profit
        taxable = max(0.0, profit) - used
        out.append(YearTax(
            f.year, r.from_year, r.source, f.revenue_keur, f.ebitda_keur, f.depreciation_keur, f.bank_interest_keur, owner,
            above_rate, above_ratio, limit, above, earlier, lapsed, sum(e[1] for e in interest), profit, opening, used, loss_lapsed,
            sum(e[1] for e in losses), taxable, tax_of(r, f.revenue_keur, taxable)))
    return tuple(out)


# ── from periods to calendar years ──────────────────────────────────────────

def shares_of_years(start: date, end: date) -> dict[int, float]:
    """The part of a period in each calendar year, by days from ``start`` up to ``end``; the split the engine's tax uses."""
    days = {y: (min(end, date(y + 1, 1, 1)) - max(start, date(y, 1, 1))).days for y in range(start.year, end.year + 1)}
    total = sum(days.values())
    return {y: d / total for y, d in days.items() if d > 0}


def _by_year(periods: Sequence[Any], values: Mapping[int, float]) -> dict[int, float]:
    out: dict[int, float] = {}
    for p in periods:
        for year, part in shares_of_years(p.period_start, p.period_end).items():
            out[year] = out.get(year, 0.0) + values.get(p.period_index, 0.0) * part
    return out


def written_off(items: Sequence[tuple[str, float]], rules: TaxRules, first: date, last: date) -> tuple[dict[int, float], float]:
    """Tax depreciation of each year and what is left after ``last``: a yearly share of cost, by days, from the first day of operation."""
    share = dict(rules.write_off_pct)
    missing = sorted({name for name, amount in items if amount and name not in share})
    if missing:
        raise TaxRulesError("TAX_RULES_ASSET_CLASS_MISSING", "enter how fast these are written off for tax, 0 if they are not: " + ", ".join(missing))
    out: dict[int, float] = {}
    left_over = 0.0
    for name, amount in items:
        left = amount
        for year in range(first.year, last.year + 1):
            begin, end = max(first, date(year, 1, 1)), min(last, date(year, 12, 31))
            part = ((end - begin).days + 1) / ((date(year + 1, 1, 1) - date(year, 1, 1)).days)
            used = min(left, amount * share[name] / 100 * part) if amount > 0 else amount * share[name] / 100 * part
            out[year] = out.get(year, 0.0) + used
            left -= used
        left_over += left if share[name] else 0.0          # a class that is never written off (land) has no value to lose here
    if rules.at_the_end == "write_off":
        out[last.year] = out.get(last.year, 0.0) + left_over
    return out, left_over


def _items(project_inputs: Any) -> list[tuple[str, float]]:
    from financial_engine.adapters.project_inputs import from_project_inputs
    return [(str(i.asset_class_code), float(i.amount_keur)) for i in from_project_inputs(project_inputs).depreciation.tax_capex_items_for_depreciation]


def _depreciation(project_inputs: Any, periods: Sequence[Any], tax_depreciation: Mapping[int, float]) -> tuple[dict[int, float], float]:
    rules = project_inputs.tax_rules
    operating = [p for p in periods if p.is_operation]
    first = max(operating[0].period_start, project_inputs.info.cod_date)
    if rules.write_off_pct:
        return written_off(_items(project_inputs), rules, first, operating[-1].period_end)
    years = _by_year(periods, tax_depreciation)
    left = sum(a for _, a in _items(project_inputs)) - sum(years.values())
    left = left if abs(left) > 1e-6 else 0.0
    if rules.at_the_end == "write_off":
        last = max(shares_of_years(operating[-1].period_start, operating[-1].period_end))
        years[last] = years.get(last, 0.0) + left
    return years, left


def _facts(project_inputs: Any, periods: Sequence[Any], depreciation: Mapping[int, float], *, revenue: Mapping[int, float], ebitda: Mapping[int, float],
           bank: Mapping[int, float], owner: Mapping[int, float], loan: Mapping[int, float], paid_in: float) -> list[YearFacts]:
    """Years from the first day of operation; interest of the building years that the engine expenses counts in its own year."""
    first = project_inputs.info.cod_date.year
    r, e, b, o = (_by_year(periods, v) for v in (revenue, ebitda, bank, owner))
    balance: dict[int, float] = {}
    days: dict[int, int] = {}
    for p in periods:
        if not p.is_operation:                             # the average loan of the days on which its interest is counted
            continue
        for year in shares_of_years(p.period_start, p.period_end):
            n = (min(p.period_end, date(year + 1, 1, 1)) - max(p.period_start, date(year, 1, 1))).days
            balance[year] = balance.get(year, 0.0) + loan.get(p.period_index, 0.0) * n
            days[year] = days.get(year, 0) + n
    years = [y for y in sorted(set(r) | set(depreciation)) if y >= first or abs(b.get(y, 0.0)) + abs(o.get(y, 0.0)) > 0.0]
    rate = float(project_inputs.financing.shl_rate or 0.0) * 100
    return [YearFacts(y, r.get(y, 0.0), e.get(y, 0.0), depreciation.get(y, 0.0), b.get(y, 0.0), o.get(y, 0.0), rate,
                      balance.get(y, 0.0) / days[y] if days.get(y) else 0.0, paid_in) for y in years]


# ── the engine is told the tax of the rules ─────────────────────────────────

def _opening(project_inputs: Any) -> tuple[tuple[int, float], ...]:
    if project_inputs.tax_rules.found is not None:
        return project_inputs.tax_rules.earlier_losses
    return tuple((v.origin_tax_year, float(v.opening_amount_keur)) for v in project_inputs.tax.opening_tax_loss_vintages)


def _payment_periods(periods: Sequence[Any]) -> dict[int, int]:
    """The last period that ends in a year: where the engine pays the year's tax, and where its amount is entered."""
    out: dict[int, int] = {}
    for p in periods:
        out[(p.period_end - timedelta(days=1)).year] = p.period_index
    return out


def _spread(target: Mapping[int, float], periods: Sequence[Any]) -> tuple[tuple[int, float], ...]:
    """Amounts by period whose split over calendar years gives ``target``; a period may have one day in the year before."""
    where, shares = _payment_periods(periods), {p.period_index: shares_of_years(p.period_start, p.period_end) for p in periods}
    amounts = {y: 0.0 for y in where}
    for year in sorted(where, reverse=True):               # a later period can reach back, never forward beyond its own end
        later = sum(amounts[y] * shares[where[y]].get(year, 0.0) for y in amounts if y > year)
        own = shares[where[year]].get(year, 0.0)
        amounts[year] = (target.get(year, 0.0) - later) / own
    lost = sorted(y for y, v in target.items() if y not in where and abs(v) > _AGREES_KEUR)
    if lost:
        raise TaxRulesError("TAX_RULES_DATES", f"the tax of {lost[0]} has no period in which it is paid")
    return tuple((where[y], amounts[y]) for y in sorted(where))


def _engine_rate(project_inputs: Any) -> float:
    rate = float(project_inputs.tax.corporate_rate)
    if not 0.0 < rate <= 1.0:
        raise TaxRulesError("TAX_RULES_PROJECT_RATE", "the project's own tax rate must be above 0 % while tax follows rules by year")
    return rate


def adjustments(project_inputs: Any, *, unlevered: bool) -> tuple:
    """What the engine adds to taxable profit. Without any loan the tax is known at once; with loans it is found by repeating the run."""
    rules = project_inputs.tax_rules
    if rules is None:
        return ()
    if rules.found is None:
        raise TaxRulesError("TAX_RULES_NOT_RESOLVED", "only the calculation that also finds the loan with these rules may use them")
    from financial_engine.inputs import PeriodTaxAdjustmentInput
    amounts = _without_loans(project_inputs) if unlevered else rules.found
    return tuple(PeriodTaxAdjustmentInput(period_index=i, other_fiscal_reintegration_keur=v) for i, v in amounts if v)


def _without_loans(project_inputs: Any) -> tuple[tuple[int, float], ...]:
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model
    periods = run_operating_model(from_project_inputs(project_inputs)).periods
    tax_dep = {p.period_index: p.tax_depreciation_keur for p in periods}
    depreciation, _left = _depreciation(project_inputs, periods, tax_dep)
    ebitda = {p.period_index: p.ebitda_keur for p in periods}
    years = bridge(_facts(project_inputs, periods, depreciation, revenue={p.period_index: p.revenue_keur for p in periods}, ebitda=ebitda,
                          bank={}, owner={}, loan={}, paid_in=0.0), project_inputs.tax_rules, _opening(project_inputs))
    rate = _engine_rate(project_inputs)
    e, d = _by_year(periods, ebitda), _by_year(periods, tax_dep)
    return _spread({y.year: y.tax_keur / rate - (e.get(y.year, 0.0) - d.get(y.year, 0.0)) for y in years}, periods)


def require_supported(project_inputs: Any, *, kept_cash: bool = False) -> None:
    """Refuses, before anything is calculated, what these rules were not designed with. Needs the inputs as the user chose them."""
    if project_inputs.tax_rules is None:
        return
    from finco_core.inputs._models import ShlInterestDeductibilityMode
    from financial_engine.financing.full_term_repayment import requests_full_term
    fin, tax = project_inputs.financing, project_inputs.tax
    accounting = getattr(project_inputs, "distribution_accounting_policy", None)
    others = {
        "cash kept for coming payments": kept_cash,
        "days of collection and payment": project_inputs.payment_days is not None,
        "the same cover until the last date of the loan": requests_full_term(project_inputs),
        "one cover for each kind of income": fin.senior_sculpting_config.cover_by_income is not None,
        "interest on cash": getattr(project_inputs, "cash_reserve_interest_policy", None) is not None,
        "a limit on dividends by profit": bool(getattr(accounting, "enabled", False)),
        "four periods a year": getattr(project_inputs.info, "operating_calendar_policy", None) is not None,
        "a share of the owners' loan interest that lowers the tax":
            getattr(tax.shl_interest_deductibility, "value", tax.shl_interest_deductibility) != ShlInterestDeductibilityMode.FULLY_DEDUCTIBLE.value,
        "interest rules typed on the project": tax.interest_limitation_policy is not None or tax.atad_enabled or tax.thin_cap_enabled,
    }
    named = [name for name, used in others.items() if used]
    if named:
        raise TaxRulesError("TAX_RULES_WITH_OTHER_METHOD", "tax rules by year are not yet used together with " + " and ".join(named))


def with_tax_rules(run: Callable[[Any], Any], *, kept_cash: bool = False) -> Callable[[Any], Any]:
    """One run of the engine whose loan and results carry the tax of the user's rules."""
    kept: dict[str, Any] = {}                               # where the last run of this calculation ended, and what it learned

    def ruled(project_inputs: Any) -> Any:
        if project_inputs.tax_rules is None:
            return run(project_inputs)
        require_supported(project_inputs, kept_cash=kept_cash)
        from finco_core.inputs import DebtSizingMode
        rate = _engine_rate(project_inputs)
        fin = project_inputs.financing
        config, count = fin.senior_sculpting_config, fin.senior_tenor_years * 2
        sculpted = fin.debt_sizing_mode is DebtSizingMode.FLAT_DSCR_SCULPTED
        asked = [float(c) for c in config.target_dscr_schedule[:count] or (fin.target_dscr,) * count] if sculpted else []
        shares = config.debt_service_availability_schedule[:count] or (1.0,) * count
        engine_tax = dc.replace(project_inputs.tax, opening_tax_loss_vintages=())      # losses are counted by the rules, once
        places = [i for i, _ in _without_loans(project_inputs)]
        size = len(places)
        state = kept.get("state") or [0.0] * size + asked      # the first run is the project with its own tax rate
        proposals = kept.setdefault("proposals", Proposals([1.0] * size + [_COVER_WEIGHT] * len(asked)))
        proposals.again()
        for attempt in range(1, _MAX_RUNS + 1):
            covers = tuple(state[size:])
            applied = dc.replace(
                project_inputs, tax=engine_tax, tax_rules=dc.replace(project_inputs.tax_rules, found=tuple(zip(places, state[:size])),
                                                                          earlier_losses=_opening(project_inputs)),
                financing=fin if not sculpted else dc.replace(fin, senior_sculpting_config=dc.replace(config, target_dscr_schedule=covers)))
            result = run(applied)
            read = _read(project_inputs, result)
            model = result.financing_result.project_model_result
            engine = {a.tax_year: a.taxable_income_before_lcf_keur for a in model.tax_and_cfads.annual_results}
            charged = {a.tax_year: a.current_tax_liability_keur for a in model.tax_and_cfads.annual_results}
            missing = {y: read["tax"].get(y, 0.0) / rate - engine.get(y, 0.0) for y in set(engine) | set(read["tax"])}
            step = dict(_spread(missing, model.periods))
            answer = [v + step[i] for i, v in zip(places, state)]
            off = max((abs(read["tax"].get(y, 0.0) - charged.get(y, 0.0)) for y in missing), default=0.0)
            coming = _bank_tax_change(read["bank_less"], engine, missing, rate)
            pays = {i: y for y, i in _payment_periods(model.periods).items()}
            for i, used, want, part in zip(read["order"], covers, asked, shares):
                bank, right = read["bank_found"][i], read["bank_cash"][i]
                answer.append(_cover(bank - coming.get(pays.get(i), 0.0), right, want))
                off = max(off, abs(max(0.0, bank) / used - max(0.0, right) / want) * part)
            answer += asked[len(answer) - size:]
            if off <= _AGREES_KEUR:
                kept["state"] = state
                return _finished(result, read, attempt)
            state = proposals.next(state, answer)
            state[size:] = [max(_LOWEST_COVER, c) for c in state[size:]]
        if sculpted and min(state[size:]) <= _LOWEST_COVER:
            raise TaxRulesError("TAX_RULES_LENDER_TAX", "in one period the tax of the lender's case is so much lower than the project's own that the "
                                "loan calculation cannot follow it; use losses or limits that change less from one year to the next")
        raise TaxRulesError("TAX_RULES_NOT_FOUND", f"loan and tax did not agree within {_MAX_RUNS} calculations")

    return ruled


def _bank_tax_change(bank_less: Mapping[int, float], engine: Mapping[int, float], missing: Mapping[int, float], rate: float) -> dict[int, float]:
    """How much the engine's tax of the lender's case will move once the missing amounts are entered; a guess, checked by the next run."""
    return {y: rate * (max(0.0, engine.get(y, 0.0) + more - bank_less.get(y, 0.0)) - max(0.0, engine.get(y, 0.0) - bank_less.get(y, 0.0)))
            for y, more in missing.items()}


def _cover(engine: float, right: float, asked: float) -> float:
    """The cover that makes the engine's instalment equal to the instalment of the rules' cash at the cover the user asked for.

    The engine takes no cover of 1 or less. Where that would be needed the two never agree and the run ends with a named refusal.
    """
    return asked if engine <= 0.0 or right <= 0.0 else max(_LOWEST_COVER, asked * engine / right)


def _read(project_inputs: Any, result: Any) -> dict[str, Any]:
    fin = result.financing_result
    model = fin.project_model_result
    tax, periods = model.tax_and_cfads, model.periods
    axis = tax.period_indices
    owner = dict(zip(axis, tax.shl_gross_interest_audit_keur))
    counted = dict(zip(axis, tax.shl_deductible_interest_audit_keur))
    loan = {w.period_index: w.shl_opening_balance_keur for w in result.waterfall_periods if not w.is_construction}
    paid_in = fin.share_capital_keur + fin.share_premium_keur + fin.other_equity_funding_before_shl_keur + fin.additional_equity_keur
    tax_dep = {p.period_index: p.tax_depreciation_keur for p in periods}
    depreciation, left = _depreciation(project_inputs, periods, tax_dep)
    bank = {a.tax_year: a.total_interest_keur for a in tax.annual_results}
    for year, amount in _by_year(periods, counted).items():
        bank[year] = bank.get(year, 0.0) - amount
    common = dict(owner=owner, loan=loan, paid_in=paid_in, bank={})

    def years(revenue: Mapping[int, float], ebitda: Mapping[int, float]) -> tuple[YearTax, ...]:
        facts = _facts(project_inputs, periods, depreciation, revenue=revenue, ebitda=ebitda, **common)
        known = {f.year for f in facts}
        facts += [YearFacts(y, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, paid_in) for y, v in bank.items() if y not in known and abs(v) > 1e-9]
        return bridge([dc.replace(f, bank_interest_keur=bank.get(f.year, 0.0)) for f in facts], project_inputs.tax_rules, _opening(project_inputs))

    own = years({p.period_index: p.revenue_keur for p in periods}, {p.period_index: p.ebitda_keur for p in periods})
    sizing = model.debt_sizing
    order = [p.period_index for p in periods if p.is_operation]
    bank_cash, bank_found, bank_less = {}, {}, {}
    if sizing is not None and sizing.bank_ebitda_keur:
        ebitda = dict(zip(sizing.period_indices, sizing.bank_ebitda_keur))
        lender = {y.year: y.tax_keur for y in years(dict(zip(sizing.period_indices, sizing.bank_revenue_keur)), ebitda)}
        bank_less = _by_year(periods, {p.period_index: p.ebitda_keur - ebitda.get(p.period_index, 0.0) for p in periods})
        pays = {i: lender.get(y, 0.0) for y, i in _payment_periods(periods).items()}
        bank_found = dict(zip(sizing.period_indices, sizing.bank_cfads_keur))
        bank_cash = {i: ebitda[i] - pays.get(i, 0.0) for i in ebitda}
    return {"own": own, "tax": {y.year: y.tax_keur for y in own}, "left": left, "at_the_end": project_inputs.tax_rules.at_the_end, "order": order,
            "bank_cash": bank_cash, "bank_found": bank_found, "bank_less": bank_less}


def _finished(result: Any, read: dict[str, Any], runs: int) -> Any:
    """The result with the tax lines of the bridge in place of the amounts the engine was given."""
    fin = result.financing_result
    model = fin.project_model_result
    tax, years = model.tax_and_cfads, {y.year: y for y in read["own"]}
    annual = []
    for a in tax.annual_results:
        y = years.get(a.tax_year)
        if y is None:
            annual.append(a)
            continue
        added = y.above_rate_keur + y.above_ratio_keur + y.above_limit_keur - y.earlier_interest_used_keur
        annual.append(dc.replace(
            a, deductible_interest_keur=y.bank_interest_keur + y.owner_interest_keur - added, disallowed_interest_keur=added,
            atad_binding_rule="tax_rules_by_year", deduction_capacity_keur=float("inf") if y.interest_limit_keur is None else y.interest_limit_keur,
            total_interest_keur=y.bank_interest_keur + y.owner_interest_keur, tax_depreciation_keur=y.depreciation_keur, other_fiscal_reintegration_keur=0.0,
            taxable_income_before_lcf_keur=y.profit_before_losses_keur, taxable_income_after_lcf_keur=y.taxable_profit_keur,
            loss_opening_keur=y.loss_opening_keur, loss_expired_keur=y.loss_lapsed_keur, loss_used_keur=y.loss_used_keur,
            loss_generated_keur=max(0.0, -y.profit_before_losses_keur), loss_closing_keur=y.loss_closing_keur))
    where = _payment_periods(model.periods)
    first = {}
    for p in model.periods:
        for year in shares_of_years(p.period_start, p.period_end):
            first.setdefault(year, p.period_index)
    paid_in_period = {i: y for y, i in where.items()}

    def at(places: Mapping[int, int], field: str) -> tuple[float, ...]:
        return tuple(getattr(years[places[i]], field) if places.get(i) in years else 0.0 for i in tax.period_indices)

    opened = {i: y for y, i in reversed(sorted(first.items()))}
    before, after, dep = at(paid_in_period, "profit_before_losses_keur"), at(paid_in_period, "taxable_profit_keur"), at(paid_in_period, "depreciation_keur")
    added = tuple(sum(getattr(years[paid_in_period[i]], f) for f in ("above_rate_keur", "above_ratio_keur", "above_limit_keur"))
                  - years[paid_in_period[i]].earlier_interest_used_keur if paid_in_period.get(i) in years else 0.0 for i in tax.period_indices)
    lines = dc.replace(
        tax, annual_results=tuple(annual), taxable_profit_keur=before, taxable_income_before_losses_audit_keur=before,
        taxable_profit_after_losses_audit_keur=after, tax_loss_opening_audit_keur=at(opened, "loss_opening_keur"),
        tax_loss_closing_audit_keur=at(opened, "loss_closing_keur"), tax_loss_used_audit_keur=at(opened, "loss_used_keur"),
        fiscal_reintegration_audit_keur=added, tax_depreciation_audit_keur=dep)
    sizing = model.debt_sizing
    if read["bank_cash"]:
        due = dict(zip(model.senior_debt.period_indices, model.senior_debt.senior_debt_service_keur))
        cash = tuple(read["bank_cash"].get(i, v) for i, v in zip(sizing.period_indices, sizing.bank_cfads_keur))
        sizing = dc.replace(
            sizing, bank_cfads_keur=cash, bank_cash_tax_keur=tuple(e - c for e, c in zip(sizing.bank_ebitda_keur, cash)),
            bank_sizing_dscr=tuple(old if old is None else c / due[i] if due.get(i) else old
                                   for i, c, old in zip(sizing.period_indices, cash, sizing.bank_sizing_dscr)))
    from financial_engine.shareholder_waterfall.contracts import TaxRulesWaterfallResult
    values = {f.name: getattr(result, f.name) for f in dc.fields(result)}
    values["financing_result"] = dc.replace(fin, project_model_result=dc.replace(model, tax_and_cfads=lines, debt_sizing=sizing))
    out = TaxRulesWaterfallResult(**values, tax_rules=TaxRulesResult(read["own"], read["left"], read["at_the_end"], runs))
    for name, value in vars(result).items():               # evidence the engine attaches beside the declared fields
        if name not in values:
            object.__setattr__(out, name, value)
    return out


__all__ = ["TAX_RULES_METHOD_ID", "TaxRulesError", "TaxRulesResult", "YearFacts", "YearTax", "adjustments", "bridge", "require_supported", "tax_of", "with_tax_rules", "written_off"]
