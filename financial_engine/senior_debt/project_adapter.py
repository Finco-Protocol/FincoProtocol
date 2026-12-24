"""financial_engine.senior_debt.project_adapter — Generic ProjectInputs → SeniorDebt contract.

Maps a canonical ProjectInputs (from finco_core) plus the operating-model period results
to (SeniorDebtPolicy, SeniorDebtInputs) using only generic field access.

No project-name dispatch, no project-code references, no factory invocations.
The factory may encode project-specific DATA; this module encodes only the generic
field-mapping CONTRACT.

Availability source ownership decision (C3B3A):
    debt_source_ref ops_flag = 179/181 for the final debt period is NOT derivable from
    ``COD + relativedelta(years=senior_tenor_years)`` which always yields 1.0.
    The availability schedule is therefore classified EXPLICIT_INPUT and must be
    provided via SeniorSculptingConfig.debt_service_availability_schedule.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from finco_core.inputs import ProjectInputs
    from financial_engine.results import OperatingPeriodResult

from finco_core.inputs._models import GearingBasisMode, PeriodFrequency
from financial_engine.senior_debt.inputs import (
    PeriodDebtServiceAvailability,
    PeriodDscrTarget,
    PeriodRate,
    SeniorDebtInputs,
)
from financial_engine.senior_debt.policy import (
    DayCountConvention,
    GearingCapRepaymentMethod as EngineGearingCapRepaymentMethod,
    SeniorDebtPolicy,
    SeniorDebtSizingMode,
)


def _require_quarterly_senior_vectors(sculpting, rate_cfg) -> None:
    """RC-7B: refuse every per-period Senior vector that is authored on the 6/6 grid.

    A six-month vector has no quarterly meaning without explicit authority, so it
    is refused instead of being stretched, split or day-weighted.
    """
    for name in ("target_dscr_schedule", "debt_service_availability_schedule",
                 "explicit_debt_service_schedule", "explicit_principal_schedule",
                 "available_senior_cfads_schedule"):
        if getattr(sculpting, name, ()):
            raise ValueError(
                f"QUARTERLY_SENIOR_PERIOD_VECTOR_UNSUPPORTED: sculpting.{name} is authored "
                "per six-month period and cannot be re-gridded to quarters")
    from finco_core.inputs.senior_rate_schedule import SeniorRateMode
    schedule = rate_cfg.rate_schedule
    rates = tuple(schedule.explicit_all_in_rates or ())
    if schedule.mode != SeniorRateMode.EXPLICIT_ALL_IN_SCHEDULE or not rates or len(set(rates)) != 1:
        raise ValueError(
            "QUARTERLY_SENIOR_RATE_VECTOR_REGRID_UNSUPPORTED: only a single uniform annual "
            "all-in rate is admitted for the quarterly candidate")


def build_senior_debt_contract_from_project_inputs(
    project_inputs: "ProjectInputs",
    operating_periods: "tuple[OperatingPeriodResult, ...]",
) -> "tuple[SeniorDebtPolicy, SeniorDebtInputs]":
    """Map a canonical ProjectInputs + operating periods to a clean senior-debt contract.

    Parameters
    ----------
    project_inputs:
        Canonical project inputs (finco_core.inputs.ProjectInputs).
    operating_periods:
        All operating-period results from run_operating_model (includes construction).
        The function selects the first ``N`` operating periods where ``N`` equals
        the number of sculpting-schedule entries (or senior_tenor_years * periods_per_year).

    Returns
    -------
    (SeniorDebtPolicy, SeniorDebtInputs) — ready for solve_senior_debt().
    """
    from finco_core.inputs._models import (
        DebtSizingMode,
        GearingCapRepaymentMethod as ProjectGearingCapRepaymentMethod,
    )
    from finco_core.inputs.senior_rate_schedule import SeniorRateMode

    from finco_core.inputs.junior_debt import JuniorProjectInputs
    if isinstance(project_inputs, JuniorProjectInputs):
        from financial_engine.financing.junior_debt import build_senior_contract
        return build_senior_contract(project_inputs, operating_periods)
    from finco_core.inputs.multisenior import MultiSeniorProjectInputs
    if isinstance(project_inputs, MultiSeniorProjectInputs):
        from financial_engine.financing.multisenior import build_aggregate_contract
        return build_aggregate_contract(project_inputs, operating_periods)

    fin = project_inputs.financing
    sculpting = fin.senior_sculpting_config
    rate_cfg = fin.senior_debt_interest_config

    # --- Sizing mode mapping ---
    # When an explicit gearing basis is configured (TOTAL_PROJECT_USES), the solver
    # must apply COMBINED_MINIMUM so the gearing cap is enforced.  Without a gearing
    # basis the solver runs DSCR-only (useful for pure DSCR capacity diagnostics).
    raw_mode = fin.debt_sizing_mode
    gearing_basis = fin.gearing_basis_mode
    if raw_mode == DebtSizingMode.FLAT_DSCR_SCULPTED:
        if gearing_basis == GearingBasisMode.TOTAL_PROJECT_USES:
            sizing_mode = SeniorDebtSizingMode.COMBINED_MINIMUM
        elif gearing_basis is None:
            sizing_mode = SeniorDebtSizingMode.DSCR_SCULPTED
        else:
            raise ValueError(
                f"build_senior_debt_contract_from_project_inputs: unsupported "
                f"gearing_basis_mode={gearing_basis!r}. "
                f"Only TOTAL_PROJECT_USES and None are supported."
            )
    elif raw_mode == DebtSizingMode.GEARING_CAP:
        if gearing_basis != GearingBasisMode.TOTAL_PROJECT_USES:
            raise ValueError(
                "GEARING_CAP_REQUIRES_TOTAL_PROJECT_USES: "
                "DebtSizingMode.GEARING_CAP requires "
                "gearing_basis_mode=TOTAL_PROJECT_USES"
            )
        sizing_mode = SeniorDebtSizingMode.GEARING_CAP
    elif raw_mode == DebtSizingMode.NO_SENIOR_FACILITY:
        # FINCO53C: explicit all-equity structure. There is no facility to size: the existing explicit-schedule
        # forward roll is given a zero opening balance and no principal, so every senior row is exactly zero and
        # no sizing iteration runs. Zero gearing is required; anything else is a contradictory input.
        if fin.gearing_ratio != 0.0 or (fin.fixed_debt_keur or 0.0) != 0.0:
            raise ValueError("NO_SENIOR_FACILITY_REQUIRES_ZERO_GEARING")
        sizing_mode = SeniorDebtSizingMode.EXPLICIT_SCHEDULE
    else:
        raise ValueError(
            f"build_senior_debt_contract_from_project_inputs: unsupported "
            f"debt_sizing_mode={raw_mode!r}. "
            "Only FLAT_DSCR_SCULPTED and GEARING_CAP are supported via the "
            "clean solver path."
        )

    project_repayment = fin.gearing_cap_repayment_method
    if project_repayment == ProjectGearingCapRepaymentMethod.LEVEL_PRINCIPAL:
        engine_gearing_repayment = EngineGearingCapRepaymentMethod.LEVEL_PRINCIPAL
    elif project_repayment == ProjectGearingCapRepaymentMethod.DSCR_SCULPTED:
        if sizing_mode != SeniorDebtSizingMode.GEARING_CAP:
            raise ValueError(
                "GEARING_CAP_REPAYMENT_METHOD_REQUIRES_GEARING_CAP: "
                "DSCR_SCULPTED gearing-cap repayment requires GEARING_CAP sizing"
            )
        engine_gearing_repayment = EngineGearingCapRepaymentMethod.DSCR_SCULPTED
    else:
        raise ValueError(
            "GEARING_CAP_REPAYMENT_METHOD_INVALID: "
            f"unsupported project repayment policy {project_repayment!r}"
        )

    # --- Day-count convention ---
    from finco_core.inputs.senior_rate_schedule import SeniorDayCountConvention
    finco_dc = rate_cfg.day_count
    if finco_dc == SeniorDayCountConvention.ACT_360:
        day_count = DayCountConvention.ACT_360
    elif finco_dc == SeniorDayCountConvention.ACT_365:
        day_count = DayCountConvention.ACT_365
    else:
        raise ValueError(
            f"build_senior_debt_contract_from_project_inputs: unsupported day-count "
            f"convention {finco_dc!r}. Only ACT_360 and ACT_365 are supported. "
            f"FIXED_SEMIANNUAL and EXPLICIT_FRACTIONS are not yet supported."
        )

    # --- Period selection ---
    # Select operating-only periods; map to debt tenor (first N of those).
    op_only = [p for p in operating_periods if p.is_operation]
    frequency = project_inputs.info.period_frequency
    quarterly_policy = getattr(project_inputs.info, "operating_calendar_policy", None)
    if frequency == PeriodFrequency.SEMESTRIAL and quarterly_policy is None:
        periods_per_year = 2
    elif frequency == PeriodFrequency.QUARTERLY and quarterly_policy is not None:
        # Matched 3/3 candidate. v1 (D-10): maturity = end of row tenor * 4. v2 (RC-7C): maturity is the DATE on which the equivalent
        # six-month loan matures (end of six-month row tenor * 2), so a quarterly tenor never outlives its six-month equivalent.
        # Debt service shares the quarterly operating axis; no mixed grid.
        periods_per_year = quarterly_policy.periods_per_year
        _require_quarterly_senior_vectors(sculpting, rate_cfg)
    else:
        raise ValueError(
            f"build_senior_debt_contract_from_project_inputs: unsupported period "
            f"frequency {frequency!r}. Only SEMESTRIAL (2 periods/year) is supported "
            f"by the clean senior-debt source contract. ANNUAL and QUARTERLY require "
            f"end-to-end operating-period proof before enablement."
        )
    if sizing_mode == SeniorDebtSizingMode.EXPLICIT_SCHEDULE:
        # The existing forward roll and maturity integrity fence need a non-empty
        # canonical axis even with no facility. Use the first operating row as a
        # zero-only technical anchor, not a contractual tenor or maturity date.
        # The published terminal status remains NOT_APPLICABLE; no raw input is edited.
        if not op_only:
            raise ValueError("NO_SENIOR_FACILITY_REQUIRES_OPERATING_PERIOD")
        anchor = op_only[0].period_index
        return SeniorDebtPolicy(
            policy_id="clean-project-senior-debt-v1",
            policy_version="1.0.0",
            sizing_mode=sizing_mode,
            target_dscr=fin.target_dscr,
            maximum_gearing=None,
            annual_fixed_rate=0.0,
            periods_per_year=periods_per_year,
            day_count_convention=day_count,
            repayment_start_period_index=anchor,
            maturity_period_index=anchor,
            convergence_tolerance_keur=1e-4,
            convergence_relative_tolerance=1e-9,
            maximum_iterations=200,
            permit_terminal_balloon=False,
        ), SeniorDebtInputs(
            eligible_project_cost_keur=0.0,
            initial_debt_guess_keur=0.0,
            period_rates=(),
            explicit_principal_schedule=(),
            opening_debt_balance_keur=0.0,
        )
    tenor_periods = fin.senior_tenor_years * periods_per_year
    if quarterly_policy is not None and quarterly_policy.date_authoritative:
        from finco_core.engine.period_engine import semiannual_row_ends
        if not op_only:
            raise ValueError("Not enough operating periods for tenor: no operating periods")
        maturity_end = semiannual_row_ends(op_only[0].period_start, 2 * int(fin.senior_tenor_years))[-1]
        tenor_periods = sum(1 for p in op_only if p.period_end <= maturity_end)
        if not op_only[tenor_periods - 1].period_end == maturity_end:
            raise ValueError(
                f"QUARTERLY_MATURITY_DATE_NOT_ON_SERVICE_ROW: senior maturity {maturity_end.isoformat()} is not the end of an operating row")

    debt_periods = op_only[:tenor_periods]
    if len(debt_periods) < tenor_periods:
        raise ValueError(
            f"Not enough operating periods for tenor: need {tenor_periods}, "
            f"got {len(debt_periods)}"
        )

    first_idx = debt_periods[0].period_index
    last_idx = debt_periods[-1].period_index

    # --- Per-period rates ---
    if rate_cfg.rate_schedule.mode == SeniorRateMode.EXPLICIT_ALL_IN_SCHEDULE:
        explicit_rates = rate_cfg.rate_schedule.explicit_all_in_rates
        if periods_per_year == 4:
            # A uniform annual all-in rate is frequency independent; it is
            # applied to every quarterly service row with the contractual ACT
            # day count. Non-uniform vectors were refused above (never re-gridded).
            explicit_rates = (explicit_rates[0],) * tenor_periods
        if len(explicit_rates) < tenor_periods:
            raise ValueError(
                f"explicit_all_in_rates has {len(explicit_rates)} entries, "
                f"need {tenor_periods}"
            )
        period_rates = tuple(
            PeriodRate(period_index=p.period_index, annual_rate=explicit_rates[i])
            for i, p in enumerate(debt_periods)
        )
    else:
        raise ValueError(
            f"build_senior_debt_contract_from_project_inputs: unsupported "
            f"rate mode {rate_cfg.rate_schedule.mode!r}. "
            f"Only EXPLICIT_ALL_IN_SCHEDULE is supported."
        )

    # --- DSCR targets ---
    if sculpting.cover_by_income is not None:            # only the calculation that resolves it may size a loan with it
        raise ValueError("COVER_BY_INCOME_NOT_RESOLVED: the covers of contract and market income are not worked out per period")
    dscr_targets: tuple[PeriodDscrTarget, ...] = ()
    if sculpting.target_dscr_schedule:
        if len(sculpting.target_dscr_schedule) < tenor_periods:
            raise ValueError(
                f"target_dscr_schedule has {len(sculpting.target_dscr_schedule)} entries, "
                f"need {tenor_periods}"
            )
        dscr_targets = tuple(
            PeriodDscrTarget(
                period_index=p.period_index,
                target_dscr=sculpting.target_dscr_schedule[i],
            )
            for i, p in enumerate(debt_periods)
        )

    # --- Debt-service availability ---
    avail: tuple[PeriodDebtServiceAvailability, ...] = ()
    if sculpting.debt_service_availability_schedule:
        if len(sculpting.debt_service_availability_schedule) < tenor_periods:
            raise ValueError(
                f"debt_service_availability_schedule has "
                f"{len(sculpting.debt_service_availability_schedule)} entries, "
                f"need {tenor_periods}"
            )
        avail = tuple(
            PeriodDebtServiceAvailability(
                period_index=p.period_index,
                availability_fraction=sculpting.debt_service_availability_schedule[i],
            )
            for i, p in enumerate(debt_periods)
        )

    # --- Gearing contract ---
    # COMBINED_MINIMUM and GEARING_CAP both consume the SAME canonical Total
    # Project Uses gearing basis. They remain economically distinct: combined
    # sizing takes min(DSCR capacity, gearing cap); GEARING_CAP fixes debt at
    # eligible cost × maximum gearing and only its repayment policy may vary.
    if sizing_mode in (
        SeniorDebtSizingMode.COMBINED_MINIMUM,
        SeniorDebtSizingMode.GEARING_CAP,
    ):
        from financial_engine.financing.project_uses import compute_project_uses
        project_uses = compute_project_uses(project_inputs)
        eligible_cost = project_uses.total_project_uses_keur
        maximum_gearing = fin.gearing_ratio
        if eligible_cost <= 0.0:
            raise ValueError(
                "GEARING_BASIS_ELIGIBLE_COST_ZERO: "
                f"gearing_basis_mode={gearing_basis!r} but computed Total Project Uses "
                f"is {eligible_cost}. Cannot apply gearing cap with zero eligible basis."
            )
    else:
        eligible_cost = 0.0
        maximum_gearing = None

    policy = SeniorDebtPolicy(
        policy_id="clean-project-senior-debt-v1",
        policy_version="1.0.0",
        sizing_mode=sizing_mode,
        target_dscr=fin.target_dscr,
        maximum_gearing=maximum_gearing,
        annual_fixed_rate=None,
        periods_per_year=periods_per_year,
        day_count_convention=day_count,
        repayment_start_period_index=first_idx,
        maturity_period_index=last_idx,
        convergence_tolerance_keur=1e-4,
        convergence_relative_tolerance=1e-9,
        maximum_iterations=200,
        permit_terminal_balloon=True,
        damping_alpha=1.0,
        gearing_cap_repayment_method=engine_gearing_repayment,
    )

    # Solver seed only — has no effect on the converged authoritative result.
    # For Generic Solar/Wind (zero financing costs) capex_items() == hard_capex ==
    # eligible_project_cost_keur, so the two formulations are equivalent.
    # For projects with financing costs the seed underestimates eligible_cost but
    # convergence to the correct COMBINED_MINIMUM result is unaffected.
    inputs = SeniorDebtInputs(
        eligible_project_cost_keur=eligible_cost,
        initial_debt_guess_keur=(
            fin.fixed_debt_keur
            if fin.fixed_debt_keur is not None and fin.fixed_debt_keur > 0.0
            else fin.gearing_ratio * sum(
                item.amount_keur for item in project_inputs.capex.capex_items()
            )
        ),
        period_rates=period_rates,
        explicit_principal_schedule=None,
        opening_debt_balance_keur=0.0,
        period_dscr_targets=dscr_targets,
        period_debt_service_availability=avail,
    )

    return policy, inputs
