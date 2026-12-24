"""Terms and dated draws of the shareholder loan of a completed Run.

The binding is the one of ``shareholder_waterfall/model.py``. That file is pinned byte for byte, so the binding is repeated here;
``require_run_reproduced`` compares every ledger with the Run and refuses the analysis if the two ever differ.
"""
from __future__ import annotations

import dataclasses
from typing import Any



def owner_loan_of_run(project_inputs: Any, model_result: Any, financing: Any, senior_last_period_index: int | None) -> Any:
    """The terms and dated draws that the cash waterfall of the Run settled; ``None`` when there are none."""
    from financial_engine.adapters.project_inputs import _build_shareholder_loan_model_input_from_project_inputs

    dynamic_limitation = getattr(
        project_inputs.tax, "interest_limitation_policy", None
    )
    shl_model_input = (
        financing.shareholder_loan_model_input
        if dynamic_limitation is not None and dynamic_limitation.enabled
        else None
    )
    if shl_model_input is None:
        shl_model_input = _build_shareholder_loan_model_input_from_project_inputs(
            project_inputs,
            model_result.periods,
            senior_debt_maturity_period_index=senior_last_period_index,
        )
        _fin_shl_in = getattr(financing, "shareholder_loan_model_input", None)
        if (shl_model_input is not None and _fin_shl_in is not None
                and getattr(_fin_shl_in, "construction_periods_override", None) is not None):
            # D-6 OD-1 B: one dated SHL construction contract. The financing authority's model input carries
            # the draw schedule of its LAST SOLVER ITERATE; after convergence the authority rebuilds the
            # final dated draws from the converged SHL principal and books them as the per-period sponsor
            # SHL cash contributions of its construction funding (verbatim pass-through), from which it
            # also accrues its construction PIK. Bind the waterfall to those FINAL draws (same periods,
            # day-count fractions and end dates), so the SHL schedule, the construction funding / balance
            # sheet and the dated PIK share one principal - no solver residual, no rescaling, no plug.
            _override = tuple(_fin_shl_in.construction_periods_override)
            _post = _fin_shl_in.post_construction_principal_contribution_keur
            _funding_rows = tuple(getattr(getattr(financing, "construction_funding", None), "periods", ()) or ())
            _tail = _override[len(_funding_rows):]
            if len(_funding_rows) > len(_override) or any(row.draw_keur != 0.0 for row in _tail):
                # Never fall back silently to the solver-iterate draws.
                raise ValueError(
                    "WATERFALL_SHL_FINAL_DRAWS_UNBINDABLE: construction funding has "
                    f"{len(_funding_rows)} period(s) for {len(_override)} SHL construction period(s)")
            # Final draws: the funding contributions, then the authority's explicit zero tail (PR9 typed
            # periods beyond the funded construction rows carry 0.0 draws).
            _final_draws = tuple(float(r.sponsor_shl_cash_contribution_keur) for r in _funding_rows) + tuple(
                0.0 for _ in _tail)
            _override = tuple(dataclasses.replace(row, draw_keur=draw)
                              for row, draw in zip(_override, _final_draws))
            from finco_core.inputs._models import SponsorFundingTimingPolicy as _TimingPolicy
            if (_fin_shl_in.construction_period_end_dates_override is not None
                    and getattr(project_inputs.financing, "sponsor_funding_timing_policy", None)
                    == _TimingPolicy.PRO_RATA_CONSTRUCTION):
                # Typed PRO_RATA: the authority's final post-construction principal, same expression over
                # the same final draws (whatever its last iterate held).
                _post = max(0.0, financing.derived_shl_cash_principal_keur - sum(_final_draws))
            else:
                _post = 0.0          # every other path: the authority's final post-construction principal
            shl_model_input = dataclasses.replace(
                shl_model_input,
                construction_periods_override=_override,
                construction_period_end_dates_override=_fin_shl_in.construction_period_end_dates_override,
                post_construction_principal_contribution_keur=_post,
            )
    if shl_model_input is not None:
        if abs(shl_model_input.initial_principal_keur - financing.derived_shl_cash_principal_keur) > 1e-4:
            shl_model_input = dataclasses.replace(
                shl_model_input,
                initial_principal_keur=financing.derived_shl_cash_principal_keur,
            )
    return shl_model_input


def repay_late_balance(schedule: Any, owner_loan: Any, available_by_period: dict[int, float]) -> Any:
    """A shareholder loan that is short on its last date: later cash repays the rest before anything goes to equity.

    One rule for every form of repayment: the late part carries no interest, like the late amounts of the bank loan. The engine's schedule
    either stops at that date (one repayment date) or goes on with interest (repaid from surplus cash); both are replaced after it.
    """
    opening, principal = list(schedule.shl_opening_keur), list(schedule.shl_principal_keur)
    service, closing = list(schedule.shl_debt_service_keur), list(schedule.shl_closing_keur)
    gross, cash, added = (list(getattr(schedule, f"shl_{name}_interest_keur")) for name in ("gross", "cash", "pik"))
    late = None
    for n, period in enumerate(schedule.period_indices):
        if late is not None:
            opening[n] = late
            gross[n] = cash[n] = added[n] = 0.0
            principal[n] = service[n] = min(late, available_by_period.get(period, 0.0))
            late = closing[n] = late - principal[n]
        elif period == owner_loan.maturity_period_index and closing[n] > 0.0:
            late = closing[n]
    if late is None:
        return schedule
    return dataclasses.replace(schedule, shl_opening_keur=tuple(opening), shl_principal_keur=tuple(principal),
                               shl_debt_service_keur=tuple(service), shl_closing_keur=tuple(closing), shl_gross_interest_keur=tuple(gross),
                               shl_cash_interest_keur=tuple(cash), shl_pik_interest_keur=tuple(added))


__all__ = ["owner_loan_of_run", "repay_late_balance"]
