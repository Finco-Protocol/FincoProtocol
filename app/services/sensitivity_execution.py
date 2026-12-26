"""Worker-side sensitivity execution (module-level so it can run in a spawned process).

One request = ONE admitted execution. The grid runs sequentially inside a single worker, in the
order given, so result ordering is deterministic and one request can never fan out into
uncontrolled concurrent model runs. This module changes where the runs execute, not what they
compute: every point is the same ``run_project`` call the inline path made.
"""
from __future__ import annotations

from typing import Any, Sequence

# Explicit ceiling on model evaluations per sensitivity request (shocks x levels + base). The V2 workbook
# grid is 5 points; the legacy default grid is 8 shocks x 6 levels + 1 base = 49. Anything larger fails closed.
MAX_SENSITIVITY_EVALUATIONS = 49
SENSITIVITY_TOO_LARGE_CODE = "SENSITIVITY_GRID_TOO_LARGE"


def sensitivity_grid_size_error(evaluations: int) -> str | None:
    """Typed validation error for an oversized request, else None."""
    if evaluations > MAX_SENSITIVITY_EVALUATIONS:
        return (f"{SENSITIVITY_TOO_LARGE_CODE}: {evaluations} evaluations requested; "
                f"the maximum is {MAX_SENSITIVITY_EVALUATIONS}.")
    return None


# Repayment until the last date looks for its cover with 9 or 10 calculations of the project, so one point takes 10 to 18 seconds. The
# web server in front of the product ends a request after one minute (``deploy/nginx/app.conf``): three points finish before it, while
# seven inputs down and up, or the search for a price, would be cut off and show nothing.
MAX_FULL_TERM_EVALUATIONS = 3
FULL_TERM_TOO_LONG_CODE = "ANALYSIS_TOO_LONG_FOR_REPAYMENT"
FULL_TERM_TOO_LONG = ("This project repays the loan until its last date, so each case takes much longer to calculate. "
                      "Use Sensitivity with one input and three levels, zero among them: for example -10, 0, 10. Nothing was calculated.")
#: The earlier sensitivity page calculates the base besides every level, so there two levels make three calculations.
FULL_TERM_TOO_LONG_EARLIER_PAGE = FULL_TERM_TOO_LONG.replace("three levels, zero among them: for example -10, 0, 10", "two levels: for example -10, 10")
FULL_TERM_NO_GOAL_SEEK = ("This project repays the loan until its last date, so a search for the price would take several minutes. "
                          "Change the price yourself and run the model, or test two other prices in Sensitivity. Nothing was calculated.")


def too_long_for_full_term(project_inputs: Sequence[Any]) -> bool:
    """Whether these points cannot finish in one admitted execution because of the repayment the project chose."""
    from financial_engine.financing.full_term_repayment import requests_full_term
    return len(project_inputs) > MAX_FULL_TERM_EVALUATIONS and any(requests_full_term(pi) for pi in project_inputs)


def run_sensitivity_points(project_type: str, project_inputs: Sequence[Any]) -> list[dict]:
    """Run each ProjectInputs through the production engine, in order. Never raises per point."""
    from app.api.project_runner import run_project
    from app.services.case_debt import with_debt

    outputs: list[dict] = []
    for pi in project_inputs:
        try:
            result = run_project(project_type, "Base", project_inputs_override=pi)
            point = with_debt({"kpis": dict(result.get("kpis", {}))}, result)
            regime = result.get("financing_evidence", {}).get("financial_core_v1", {}).get("goal_seek_regime")
            if regime is not None:
                point["regime"] = regime
            outputs.append(point)
        except Exception as exc:  # noqa: BLE001 - one failed point must not abort the grid
            outputs.append({"error": str(exc)[:120]})
    return outputs
