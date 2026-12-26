"""Saved choices the earlier Run routes do not know: they are refused there before anything is written, selected or calculated.

``/run``, ``/save-run``, ``/compare`` and the Run of the scenario table build their inputs from single form values and may leave a
saved funding document out. A project that states "no senior loan" would then be calculated with a bank loan, and the owners' limit
would never be checked. The Run of the workbook knows these choices; the earlier routes point to it. The saved choice counts, whether
or not its method is open now, and it is never inferred from a loan share of zero.
"""
from __future__ import annotations

import json
from typing import Any, Iterator, Mapping

CODE = "LEGACY_RUN_FUNDING_UNSUPPORTED"


def _document(snapshot: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    raw = snapshot.get(key)
    try:
        found = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    return found if isinstance(found, Mapping) else {}


def _choice(snapshot: Mapping[str, Any]) -> str | None:
    """The first saved choice these routes would lose or not check, in the words of the page on which it is made."""
    from app.workbook import bankability_config, equity_shl_config, no_senior, payment_days, return_method, tax_rules
    if no_senior.chosen(_document(snapshot, equity_shl_config.SNAPSHOT_KEY)):
        return "has no senior loan"
    bank = _document(snapshot, bankability_config.SNAPSHOT_KEY)
    for key, words in (("repayment", "repays its loan with the same cover until the last date"), ("bank_prices", "has bank prices of its own"),
                       ("cover_by_income", "has one cover for contract income and another for market income")):
        if bank.get(key):
            return words
    if str(snapshot.get(payment_days.SNAPSHOT_KEY) or "").strip() not in ("", "0/0"):
        return "has days until revenue is collected and costs are paid"
    if str(snapshot.get(return_method.SNAPSHOT_KEY) or "").strip():
        return "keeps cash for later payments and puts its returns on payment dates"
    if str(snapshot.get(tax_rules.SNAPSHOT_KEY) or "").strip():
        return "has tax rules by year"
    return None


def _saved(user_id: str, project: Any, workspace: Any, scenario_id: str | None, table_run: bool) -> Iterator[Mapping[str, Any]]:
    """Every saved state one of these routes can start from, with the changes of the chosen scenario on top."""
    from app.persistence.scenarios_repository import get_scenario, resolve_active_scenario_runtime_snapshot
    changes: Mapping[str, Any] = {}
    scenario = get_scenario(scenario_id, user_id) if scenario_id else None
    if scenario is not None and scenario.project_id == project.project_id and (table_run or not scenario.archived):
        changes = scenario.overrides or {}
        if table_run:
            # That Run builds on these three, an empty entry never hiding an earlier one, and takes an archived scenario too.
            own: dict[str, Any] = {}
            for layer in (scenario.base_input_set, scenario.snapshot, changes):
                own.update({k: v for k, v in (layer or {}).items() if v is not None and str(v).strip()})
            yield own
        else:                                         # the other routes leave an archived scenario out, also one that is still selected
            yield {**(scenario.snapshot or {}), **changes}
            yield resolve_active_scenario_runtime_snapshot(user_id, project.project_id, scenario_id)[1] or {}
    for state in (getattr(workspace, "draft_snapshot", None), getattr(workspace, "saved_snapshot", None),
                  getattr(project, "baseline_snapshot", None)):
        if isinstance(state, Mapping):
            yield {**state, **changes}


def refusal(user_id: str, project: Any, workspace: Any, scenario_id: str | None = None, *, table_run: bool = False) -> str | None:
    """The sentence with which an earlier Run route refuses this project; ``None`` for every project without such a choice. Reads only.
    ``table_run`` is the Run of one scenario of the scenario table."""
    from app.workbook import exact_dates
    for snapshot in _saved(user_id, project, workspace, scenario_id or getattr(workspace, "active_scenario_id", None), table_run):
        choice = _choice(snapshot) or (table_run and exact_dates.uses(snapshot) and "uses exact operating dates")
        if choice:
            return (f"{CODE}: this project {choice}. Run it from the workbook (Run model); this earlier Run does not support it. "
                    "Nothing was run or saved.")
    return None


class FundingUnsupported(ValueError):
    """A page of the earlier reports was asked about a project whose funding it cannot state. The text is shown to the user."""


def require_senior_loan(resolved: tuple[Any, str]) -> tuple[Any, str]:
    """The project as resolved for an earlier lender or report page. Those pages state loan ratios and do not check the owners' limit."""
    from app.workbook import no_senior
    if no_senior.used(resolved[0]):
        raise FundingUnsupported(f"{CODE}: this project has no senior loan. This page does not support it; read the results of its Run "
                                 "in the workbook.")
    return resolved


__all__ = ["CODE", "FundingUnsupported", "refusal", "require_senior_loan"]
