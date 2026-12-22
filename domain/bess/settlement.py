"""Dimensional handoff proposals, never netted revenue or a second finance engine."""
import hashlib
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, DecimalException, getcontext, localcontext

from domain.bess.contracts import (
    SETTLE_BEFORE_PERIOD_END_DAY, SETTLE_THROUGH_PERIOD_END_DAY, BessConfiguration, BessInputError, operating_end,
)
from domain.bess.dispatch import BatteryResult, stream_hours


@dataclass(frozen=True)
class FinancialPeriodProposal:
    period_index: int
    cash_date: str
    hours: int
    canonical_accrual_days: int
    grid_import_mwh: Decimal
    grid_export_mwh: Decimal
    gross_sale_revenue_keur: Decimal
    charging_purchase_cost_keur: Decimal
    auxiliary_purchase_cost_keur: Decimal
    import_charges_keur: Decimal
    export_charges_keur: Decimal
    net_merchant_contribution_keur: Decimal
    lifecycle_capex_keur: Decimal
    maximum_energy_residual_mwh: Decimal


def _window(period, previous, settlement_policy):
    """[first hour, end) of one operating period, UTC. The axis gives a period the start date of the one before it ended on.

    With the last day included a period keeps its own end day, so the next one starts on the day after.
    """
    start, end = datetime.combine(period.start_date, time(), timezone.utc), operating_end(period.end_date, settlement_policy)
    if previous is not None and settlement_policy == SETTLE_THROUGH_PERIOD_END_DAY:
        start += timedelta(days=1)
    return start, end


def operating_windows(operating, settlement_policy) -> tuple:
    """[first hour, end) of every operating period, in order."""
    return tuple(_window(p, q, settlement_policy) for p, q in zip(operating, (None, *operating)))


def aggregate_to_financial_periods(result: BatteryResult, periods, *,
                                   settlement_policy: str = SETTLE_BEFORE_PERIOD_END_DAY) -> tuple[FinancialPeriodProposal, ...]:
    """Require the FULL authoritative operating axis, not integer year indices.

    Explicit settlement policy is canonical financial period end. These are
    proposed classified receipts/expenses/CAPEX, not posted statements/CFADS.
    """
    with localcontext() as context:
        context.prec = 40
        return _aggregate(result, periods, settlement_policy)


def _aggregate(result, periods, settlement_policy=SETTLE_BEFORE_PERIOD_END_DAY):
    from finco_core.engine.period_engine import validate_canonical_period_axis
    periods = tuple(periods)
    try:
        validate_canonical_period_axis(periods)
    except ValueError as exc:
        raise BessInputError("BESS_FINANCE_AXIS: " + str(exc)) from exc
    operating = tuple(p for p in periods if p.is_operation)
    if not operating or len({p.index for p in operating}) != len(operating):
        raise BessInputError("BESS_FINANCE_AXIS: unique canonical operating periods required")
    utc = lambda day: datetime.combine(day, time(), timezone.utc)
    if result.hours[0].start != utc(operating[0].start_date) or result.hours[-1].end != operating_end(operating[-1].end_date, settlement_policy):
        raise BessInputError("BESS_FINANCE_AXIS: complete dispatch must exactly cover canonical operating horizon")
    position, previous_end, proposals = 0, None, []
    names = ("grid_import_mwh", "grid_export_mwh", "gross_sale_revenue_keur", "charging_purchase_cost_keur",
             "auxiliary_purchase_cost_keur", "grid_import_charge_keur", "grid_export_charge_keur",
             "net_merchant_contribution_keur", "lifecycle_capex_keur")
    previous = None
    for period in operating:
        a, b = _window(period, previous, settlement_policy)
        if a >= b or (previous_end is not None and a != previous_end):
            raise BessInputError("BESS_FINANCE_AXIS: positive contiguous canonical intervals required")
        first = position
        while position < len(result.hours) and result.hours[position].start < b:
            point = result.hours[position]
            if point.start < a or point.end > b:
                raise BessInputError("BESS_FINANCE_AXIS: hourly interval straddles a finance boundary")
            position += 1
        selected = result.hours[first:position]
        if len(selected) != int((b - a).total_seconds() / 3600) or selected[0].start != a or selected[-1].end != b:
            raise BessInputError("BESS_FINANCE_AXIS: missing dispatch hours")
        values = [sum((getattr(row, field) for row in selected), Decimal(0)) for field in names]
        proposals.append(FinancialPeriodProposal(period.index, period.end_date.isoformat(), len(selected), period.days_in_period, *values,
            max(abs(row.energy_conservation_residual_mwh) for row in selected)))
        previous_end, previous = b, period
    if position != len(result.hours):
        raise BessInputError("BESS_FINANCE_AXIS: unassigned merchant intervals")
    for field, total in (("grid_import_mwh", result.purchased_import_mwh), ("grid_export_mwh", result.delivered_export_mwh),
                         ("gross_sale_revenue_keur", result.gross_sale_revenue_keur), ("lifecycle_capex_keur", result.lifecycle_capex_keur)):
        if sum((getattr(row, field) for row in proposals), Decimal(0)) != total:
            raise BessInputError("BESS_SETTLEMENT: financial aggregation does not reconcile")
    return tuple(proposals)


# ── Bounded-state settlement (production finance path) ───────────────────────
#
# The same kernel and the same folds as ``evaluate`` + ``aggregate_to_financial_periods`` + the period slices in
# ``financial_engine/bess.py``, but no lifetime hour tuple and no period slice is ever built: each hour is folded into
# the current period and the lifetime reconciliation totals and then dropped.
#
# Identity with the full-history path is kept, not approximated, for every caller Decimal context:
#   * period / lifetime sums are left folds from Decimal(0) in hour order in a prec-40 copy of the caller context,
#     exactly the context and order ``evaluate`` and ``aggregate_to_financial_periods`` fold in. ALL eleven lifetime
#     totals ``evaluate`` builds are folded (not only the four the reconciliation reads), so a fold that traps under
#     the caller's traps / Emax still fails exactly where it historically did;
#   * the period DC throughput was historically folded in the CALLER's context (not prec 40); it is folded in a
#     private copy of that context, and its signal flags (or a trapped exception) are handed back to the caller's
#     context at the same point the historical fold ran (``PeriodOperatingSettlement.dc_throughput_mwh_in``);
#   * a trapped signal inside a fold is recorded, never raised mid-dispatch, and raised in the historical order:
#     every dispatch error (terminal inventory included) first; then the first trapping lifetime total in
#     ``BatteryResult`` field order; then, period by period, that period's axis checks (planned from timestamps
#     before the dispatch) followed by its first trapping sum in ``FinancialPeriodProposal`` field order; then the
#     post-loop axis check; then the settlement reconciliation.
_RECONCILED = ("grid_import_mwh", "grid_export_mwh", "gross_sale_revenue_keur", "lifecycle_capex_keur")
_LIFETIME_FIELDS = ("grid_import_mwh", "grid_export_mwh", "gross_sale_revenue_keur", "charging_purchase_cost_keur",
                    "auxiliary_purchase_cost_keur", "grid_import_charge_keur", "grid_export_charge_keur",
                    "net_merchant_contribution_keur", "lifecycle_capex_keur", "dc_throughput_mwh",
                    "equivalent_full_cycles")      # BatteryResult total order (evaluate's ``total(...)`` calls)
_PERIOD_FIELDS = ("grid_import_mwh", "grid_export_mwh", "gross_sale_revenue_keur", "charging_purchase_cost_keur",
                  "auxiliary_purchase_cost_keur", "grid_import_charge_keur", "grid_export_charge_keur",
                  "net_merchant_contribution_keur", "lifecycle_capex_keur")


@dataclass(frozen=True)
class PeriodOperatingSettlement:
    proposal: FinancialPeriodProposal
    opening_energy_mwh: Decimal
    closing_energy_mwh: Decimal
    closing_soh: Decimal
    cumulative_efc: Decimal
    _dc_throughput_mwh: Decimal | None
    _dc_throughput_flags: tuple
    _dc_throughput_error: Exception | None

    def dc_throughput_mwh_in(self, context) -> Decimal:
        """The period DC throughput folded in ``context``'s arithmetic, with that fold's flags/trap applied to it now."""
        for signal in self._dc_throughput_flags:
            context.flags[signal] = True
        if self._dc_throughput_error is not None:
            raise self._dc_throughput_error
        return self._dc_throughput_mwh


@dataclass(frozen=True)
class StreamedSettlement:
    input_fingerprint: str
    periods: tuple[PeriodOperatingSettlement, ...]


def settle_operating_periods(configuration: BessConfiguration, periods) -> StreamedSettlement:
    """Hourly dispatch settled into the canonical operating periods with bounded memory (one hour + accumulators)."""
    caller = getcontext()
    with localcontext() as context:
        context.prec = 40
        return _settle(configuration, periods, caller.copy())


def _plan(config, periods, plan):
    """``_aggregate``'s axis checks, in its order, on the kernel's hour grid: hour k is [start + k h, start + (k+1) h).

    Appends each period that passed its checks to ``plan`` (so on failure ``plan`` is the valid prefix whose sums the
    historical path folded before reaching the failing check). Datetime arithmetic is exact (integer microseconds), so
    stepping a running timestamp by one hour gives exactly the kernel's ``config.start + timedelta(hours=k)``.
    """
    from finco_core.engine.period_engine import validate_canonical_period_axis
    one = timedelta(hours=1)
    count = 0
    while config.start + timedelta(hours=count) < config.end:        # the kernel's own loop condition
        count += 1
    periods = tuple(periods)
    try:
        validate_canonical_period_axis(periods)
    except ValueError as exc:
        raise BessInputError("BESS_FINANCE_AXIS: " + str(exc)) from exc
    operating = tuple(p for p in periods if p.is_operation)
    if not operating or len({p.index for p in operating}) != len(operating):
        raise BessInputError("BESS_FINANCE_AXIS: unique canonical operating periods required")
    utc = lambda day: datetime.combine(day, time(), timezone.utc)
    last_end = config.start + timedelta(hours=count)
    if config.start != utc(operating[0].start_date) or last_end != operating_end(operating[-1].end_date, config.settlement_policy):
        raise BessInputError("BESS_FINANCE_AXIS: complete dispatch must exactly cover canonical operating horizon")
    position, at, previous_end = 0, config.start, None
    previous = None
    for period in operating:
        a, b = _window(period, previous, config.settlement_policy)
        if a >= b or (previous_end is not None and a != previous_end):
            raise BessInputError("BESS_FINANCE_AXIS: positive contiguous canonical intervals required")
        first, first_at = position, at
        while position < count and at < b:
            if at < a or at + one > b:
                raise BessInputError("BESS_FINANCE_AXIS: hourly interval straddles a finance boundary")
            position, at = position + 1, at + one
        selected = position - first
        # ``at`` is now the end of the last selected hour (selected > 0 whenever the count check passes).
        if selected != int((b - a).total_seconds() / 3600) or first_at != a or at != b:
            raise BessInputError("BESS_FINANCE_AXIS: missing dispatch hours")
        plan.append((period.index, period.end_date.isoformat(), selected, period.days_in_period))
        previous_end, previous = b, period
    if position != count:
        raise BessInputError("BESS_FINANCE_AXIS: unassigned merchant intervals")


class _Accumulator:
    """One period in flight plus the lifetime totals; never a list of hours. Never raises: traps are recorded."""

    def __init__(self, plan, throughput_context):
        self.plan, self.throughput_context = plan, throughput_context
        self.lifetime = [Decimal(0)] * len(_LIFETIME_FIELDS)
        self.lifetime_errors = [None] * len(_LIFETIME_FIELDS)
        self.closed, self.period_errors, self.index = [], [], 0
        self._open()

    def _open(self):
        self.remaining = self.plan[self.index][2] if self.index < len(self.plan) else 0
        self.sums = [Decimal(0)] * len(_PERIOD_FIELDS)
        self.sum_errors = [None] * len(_PERIOD_FIELDS)
        self.residual = self.opening = self.last = None
        self.throughput, self.throughput_error = Decimal(0), None
        self.throughput_context.clear_flags()

    @staticmethod
    def _fold(values, errors, hour, fields):
        for i, field in enumerate(fields):
            if errors[i] is None:
                try:
                    values[i] = values[i] + getattr(hour, field)
                except DecimalException as exc:     # this fold stops here, exactly as the historical sum() did
                    errors[i] = exc

    def __call__(self, hour):
        self._fold(self.lifetime, self.lifetime_errors, hour, _LIFETIME_FIELDS)
        if self.index >= len(self.plan):
            return                                  # beyond the valid axis prefix: only the lifetime totals fold
        self._fold(self.sums, self.sum_errors, hour, _PERIOD_FIELDS)
        residual = abs(hour.energy_conservation_residual_mwh)
        if self.residual is None or residual > self.residual:   # builtin max(): first maximum wins
            self.residual = residual
        if self.throughput_error is None:
            try:
                self.throughput = self.throughput_context.add(self.throughput, hour.dc_throughput_mwh)
            except DecimalException as exc:
                self.throughput_error = exc
        if self.opening is None:
            self.opening = hour.opening_energy_mwh
        self.last = hour
        self.remaining -= 1
        if self.remaining == 0:
            self._close()

    def _close(self):
        index, cash_date, hours, days = self.plan[self.index]
        flags = tuple(signal for signal, raised in self.throughput_context.flags.items() if raised)
        last = self.last
        self.period_errors.append(next((e for e in self.sum_errors if e is not None), None))
        self.closed.append(PeriodOperatingSettlement(
            FinancialPeriodProposal(index, cash_date, hours, days, *self.sums, self.residual),
            self.opening, last.closing_energy_mwh, last.soh_closing, last.cumulative_equivalent_full_cycles,
            self.throughput if self.throughput_error is None else None, flags, self.throughput_error))
        self.index += 1
        self._open()


def _settle(config, periods, throughput_context):
    plan, deferred = [], None
    try:
        _plan(config, periods, plan)
    except Exception as exc:                        # raised only after the dispatch, as the full-history path does
        deferred = exc
    sink = _Accumulator(tuple(plan), throughput_context)
    stream_hours(config, sink)
    for error in sink.lifetime_errors:              # evaluate()'s totals, in BatteryResult order
        if error is not None:
            raise error
    for error in sink.period_errors:                # aggregate: each planned period's sums ran before the next check
        if error is not None:
            raise error
    if deferred is not None:
        raise deferred
    rows = tuple(period.proposal for period in sink.closed)
    totals = dict(zip(_LIFETIME_FIELDS, sink.lifetime))
    for field in _RECONCILED:
        if sum((getattr(row, field) for row in rows), Decimal(0)) != totals[field]:
            raise BessInputError("BESS_SETTLEMENT: financial aggregation does not reconcile")
    return StreamedSettlement(hashlib.sha256(config.canonical_json.encode()).hexdigest(), tuple(sink.closed))
