"""Independent arithmetic for the agreed-loan tests: exact fractions for the order of payments, and a dated replay of a whole project.

Nothing here calls ``financial_engine.agreed_loan``. The rules are written again from the owner-approved text, in another shape: one
list of claims per period, paid from named pots, with every balance checked by addition.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction as Q


@dataclass(frozen=True)
class Loan:
    name: str
    principal: tuple
    rate: tuple
    rank: int = 1

    @property
    def amount(self):
        return sum(self.principal)

    def interest(self):
        out, balance = [], self.amount
        for p, r in zip(self.principal, self.rate):
            out.append(balance * r)
            balance -= p
        return tuple(out)


def exact(loans, cash, reserve0=Q(0), targets=None, limit=None):
    """``cash`` is CFADS per period (Fraction, may be negative). Returns one dict of balances per period."""
    n = len(cash)
    targets = targets or [Q(0)] * n
    interest = {k.name: k.interest() for k in loans}
    arrears = {(k.name, kind): Q(0) for k in loans for kind in "ip"}
    last = max((t for k in loans for t in range(n) if k.principal[t] or interest[k.name][t]), default=-1)
    reserve, held, shortfall, rows = reserve0, Q(0), Q(0), []
    for t in range(n):
        opening = (reserve, held)
        pots = {"cash": max(Q(0), cash[t]) + held, "reserve": reserve}
        shortfall += max(Q(0), -cash[t])
        operating = min(pots["cash"], shortfall)
        pots["cash"] -= operating
        shortfall -= operating

        def settle(claims, allowed):
            total = sum(claims.values())
            got = Q(0)
            for pot in allowed:
                take = min(pots[pot], total - got)
                pots[pot] -= take
                got += take
            return {k: (v * got / total if total else Q(0)) for k, v in claims.items()}

        now_paid, late_paid, new_arrears = Q(0), Q(0), {}
        for rank in sorted({k.rank for k in loans}):
            group = [k for k in loans if k.rank == rank]
            allowed = ("cash", "reserve") if rank == 1 else ("cash",)
            for kind in "ip":
                due = {k.name: (interest[k.name] if kind == "i" else k.principal)[t] for k in group}
                paid = settle(due, allowed)
                now_paid += sum(paid.values())
                new_arrears.update({(name, kind): due[name] - paid[name] for name in due})
            for kind in "ip":
                old = {k.name: arrears[k.name, kind] for k in group}
                paid = settle(old, allowed)
                late_paid += sum(paid.values())
                for name in old:
                    arrears[name, kind] -= paid[name]
        for key, value in new_arrears.items():
            arrears[key] += value
        senior = sum(v for (name, _), v in arrears.items() if next(k for k in loans if k.name == name).rank == 1)
        used = reserve - pots["reserve"]
        released = max(Q(0), pots["reserve"] - targets[t]) if not senior else Q(0)
        pots["reserve"] -= released
        pots["cash"] += released
        for rank in sorted({k.rank for k in loans if k.rank > 1}):           # released money first settles the later ranks
            for kind in "ip":
                claims = {k.name: arrears[k.name, kind] for k in loans if k.rank == rank}
                paid = settle(claims, ("cash",))
                for name, value in paid.items():
                    arrears[name, kind] -= value
                    fresh = min(value, new_arrears.get((name, kind), Q(0)))
                    now_paid += fresh
                    late_paid += value - fresh
        filled = min(pots["cash"], max(Q(0), targets[t] - pots["reserve"]))
        pots["cash"] -= filled
        reserve = pots["reserve"] + filled
        due_all = sum(interest[k.name][t] + k.principal[t] for k in loans)
        due_senior = sum(interest[k.name][t] + k.principal[t] for k in loans if k.rank == 1)
        cover = cash[t] / due_senior if due_senior else None
        owed = sum(arrears.values())
        running = t <= last
        stop = bool(owed or shortfall or (running and reserve < targets[t]) or (running and limit is not None and cover is not None and cover < limit))
        out, held = (Q(0), pots["cash"]) if stop else (pots["cash"], Q(0))
        assert max(Q(0), cash[t]) + sum(opening) == operating + now_paid + late_paid + reserve + held + out
        rows.append(dict(due=due_all, paid=now_paid, late=late_paid, owed=owed, cover=cover, used=used, released=released, filled=filled,
                         reserve=reserve, shortfall=shortfall, held=held, owners=out))
    return rows


# ── Dated replay of one project with a cash-sweep shareholder loan or none ────

def corporate_tax(profit_by_year, pay_period, rate, years):
    """Yearly tax with losses carried forward for ``years`` years; paid in the last period of the year."""
    paid, losses = {}, []
    for year in sorted(profit_by_year):
        profit = profit_by_year[year]
        losses = [[y, left] for y, left in losses if year - y <= years and left > 0]
        if profit < 0:
            losses.append([year, -profit])
            continue
        for item in losses:
            used = min(item[1], profit)
            item[1] -= used
            profit -= used
        if year in pay_period:
            paid[pay_period[year]] = rate * profit
    return paid


def year_shares(start, end):
    """Tax is per calendar year: a period belongs to each year by its days, from its first day up to (not including) its last day."""
    days = (end - start).days
    return {y: ((min(end, date(y + 1, 1, 1)) - max(start, date(y, 1, 1))).days) / days
            for y in range(start.year, end.year + 1) if min(end, date(y + 1, 1, 1)) > max(start, date(y, 1, 1))}


def replay(run, inputs, change_by_period, bullet=None, last_date=None):
    """The project's cash after ``change_by_period`` (kEUR of EBITDA), on the same loan, without the product's method.

    ``bullet``: period of the only repayment of the owner loan. ``last_date``: period after which nothing accrues on a late owner loan.
    Taken from the Run: operating profit, taxable profit per year, loan schedule, reserve targets and owner-loan terms.
    """
    fin = run.financing_result
    model = fin.project_model_result
    op = [p for p in model.periods if p.is_operation]
    axis = [p.period_index for p in op]
    pos = {i: n for n, i in enumerate(axis)}
    senior, loan, tax = model.senior_debt, model.shareholder_loan, model.tax_and_cfads
    due = [0.0] * len(op)
    for i, v in zip(senior.period_indices, senior.senior_debt_service_keur):
        due[pos[i]] = v
    old_interest, opening = [0.0] * len(op), 0.0
    if loan is not None:
        gross = dict(zip(loan.period_indices, loan.shl_gross_interest_keur))
        old_interest = [gross[i] for i in axis]
        opening = dict(zip(loan.period_indices, loan.shl_opening_keur))[axis[0]]
    starts = [d for d in [p.period_start for p in op]]
    rate = inputs.financing.shl_rate if loan is not None else 0.0
    fraction = [p.day_fraction for p in op]
    if loan is not None:                                   # the Run's own yearly fraction, read where the loan still has a balance
        balances = dict(zip(loan.period_indices, loan.shl_opening_keur))
        fraction = [gross[i] / balances[i] / rate if balances[i] > 1e-6 else f for i, f in zip(axis, fraction)]
    first_principal = inputs.financing.shl_principal_eligibility_start_period
    years = [p.period_end.year for p in op]
    pay = {y: max(n for n, v in enumerate(years) if v == y) for y in set(years)}
    base_profit = {a.tax_year: a.taxable_income_before_lcf_keur for a in tax.annual_results}
    targets = [0.0] * len(op)
    reserve0 = 0.0
    if model.cash_dsra is not None:
        for r in model.cash_dsra.period_results:
            if r.period_index in pos:
                targets[pos[r.period_index]] = r.required_balance_keur
        reserve0 = next(r.opening_balance_keur for r in model.cash_dsra.period_results if r.period_index == axis[0])
    last = max((n for n, v in enumerate(due) if v > 0), default=-1)
    limit = inputs.financing.lockup_dscr
    interest = list(old_interest)
    for _ in range(200):
        profit = dict(base_profit)
        for n, p in enumerate(op):
            for y, share in year_shares(p.period_start, p.period_end).items():
                profit[y] += share * (change_by_period.get(axis[n], 0.0) - (interest[n] - old_interest[n]))
        paid_tax = corporate_tax(profit, pay, inputs.tax.corporate_rate, inputs.tax.loss_carryforward_years)
        balance, reserve, owed, held, shortfall, fresh, rows = opening, reserve0, 0.0, 0.0, 0.0, [], []
        for n, p in enumerate(op):
            cfads = p.ebitda_keur + change_by_period.get(axis[n], 0.0) - paid_tax.get(n, 0.0)
            pool = max(0.0, cfads) + held
            shortfall += max(0.0, -cfads)
            covered = min(pool, shortfall)
            pool, shortfall = pool - covered, shortfall - covered
            wanted = due[n] + owed
            missing = max(0.0, wanted - pool)
            used = min(reserve, missing)
            reserve -= used
            pool = max(0.0, pool - wanted)
            owed = missing - used
            if owed < 1e-9:
                owed = 0.0
                pool += max(0.0, reserve - targets[n])
                reserve = min(reserve, targets[n])
            fill = min(pool, max(0.0, targets[n] - reserve))
            reserve, pool = reserve + fill, pool - fill
            low = due[n] > 0 and cfads / due[n] < limit
            stop = owed > 0 or shortfall > 0 or (n <= last and (reserve < targets[n] - 1e-9 or low))
            held, pool = (pool, 0.0) if stop else (0.0, pool)
            accrued = balance * rate * fraction[n] if axis[n] <= (bullet or last_date or axis[-1]) else 0.0      # nothing accrues on the late part
            to_interest = min(pool, accrued)
            may_repay = axis[n] >= bullet if bullet is not None else first_principal is not None and axis[n] >= first_principal
            to_principal = min(pool - to_interest, balance + accrued - to_interest) if may_repay else 0.0
            balance += accrued - to_interest - to_principal
            fresh.append(accrued)
            rows.append(dict(cfads=cfads, owed=owed, reserve=reserve, used=used, held=held, loan=balance,
                             owners=to_interest + to_principal, equity=pool - to_interest - to_principal, start=starts[n]))
        if max(abs(a - b) for a, b in zip(fresh, interest)) < 1e-10:
            return rows
        interest = fresh
    raise AssertionError("the replay did not settle")
