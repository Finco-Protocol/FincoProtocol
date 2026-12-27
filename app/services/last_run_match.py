"""Two earlier files (the runtime summary CSV and the institutional workbook) calculate the last Run again with the program as it is now.
They may carry the name of that Run only when everything they calculate is what the Run stored. This module compares; it calculates nothing.

Refused in words, never exported with a doubt:
* LAST_RUN_FIGURES_DIFFER  - a figure is not the stored one;
* LAST_RUN_NOT_VERIFIED    - the Run is from before that figure was stored, so nobody can say whether it is the same.
Inputs in the workbook are read from the stored inputs of the Run, and sums of a column follow from the compared periods."""
from __future__ import annotations

import json
import math
from typing import Any, Iterator, Mapping

#: Every figure of the CSV. The workbook shows them too.
HEADLINE = ("project_irr", "equity_irr", "total_revenue_keur", "total_ebitda_keur", "total_opex_keur", "avg_dscr", "min_dscr",
            "total_distributions_keur", "total_shl_service_keur")
#: The stored tables by period, as the Run writes them.
TABLES = ("financial_statements", "debt_schedule", "tax_schedule", "distribution_schedule", "sponsor_schedule")
_ELSEWHERE = "Nothing was exported. Download the stored run from Run History, or run the project again."


class LastRunMismatch(ValueError):
    """The file would not be the stored Run, or that cannot be shown."""


def _differ(where: str) -> LastRunMismatch:
    return LastRunMismatch(f"LAST_RUN_FIGURES_DIFFER: this file is calculated again, and the program now gives other figures than your last run stored "
                           f"({where}). {_ELSEWHERE}")


def _unknown(where: str) -> LastRunMismatch:
    return LastRunMismatch(f"LAST_RUN_NOT_VERIFIED: this file is calculated again, and your last run did not store enough to show that the figures are the "
                           f"same ({where}). {_ELSEWHERE}")


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None
    return found if math.isfinite(found) else None


def _same(now: Any, then: Any) -> bool:
    a, b = _number(now), _number(then)
    if a is not None and b is not None:
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(now, (int, float)) and not isinstance(now, bool) and a is None:
        now = None                                       # not a number: stored as missing
    return now == then


def _compare(now: Any, then: Any, where: str) -> Iterator[tuple[str, str]]:
    """What is calculated now against what is stored. A key that only the Run holds is not in the file, so it is not a difference."""
    if isinstance(now, Mapping):
        if not isinstance(then, Mapping):
            yield "missing" if then is None else "differs", where
            return
        for key, value in now.items():
            if key in then:
                yield from _compare(value, then[key], f"{where}: {key}")
            elif value is not None:
                yield "missing", f"{where}: {key}"
    elif isinstance(now, list):
        if not isinstance(then, list):
            yield "missing" if then is None else "differs", where
            return
        if len(now) != len(then):
            yield "differs", f"{where}: number of lines"
            return
        for i, (a, b) in enumerate(zip(now, then), 1):
            yield from _compare(a, b, f"{where}, line {i}")
    elif not _same(now, then):
        yield "differs", where


def _require(now: Mapping[str, Any], then: Mapping[str, Any]) -> None:
    found = [pair for key, value in now.items() for pair in (_compare(value, then[key], key) if key in then else [("missing", key)])]
    for kind, fail in (("differs", _differ), ("missing", _unknown)):
        first = next((where for k, where in found if k == kind), None)
        if first is not None:
            raise fail(first)


def require_headline(rows: list[dict[str, str]], stored_summary: Mapping[str, Any] | None) -> None:
    """The nine figures of the CSV, each against the stored one."""
    now = {row["metric"]: row["value"] for row in rows}
    _require({key: _number(now.get(key)) for key in HEADLINE}, stored_summary or {})


def calculated_tables(result: Any, clean_run: Any) -> dict[str, Any]:
    """The tables of this calculation, written by the same functions that write them for a Run."""
    from app.api import project_runner as runner
    from app.services.clean_presentation_adapter import build_clean_sponsor_schedule

    statements = getattr(result, "financial_statements_result", None)
    found = {
        "financial_statements": None if statements is None else runner._serialize_financial_statements(statements, clean_run=clean_run),
        "debt_schedule": runner._serialize_debt_schedule(result, clean_run=clean_run),
        "tax_schedule": runner._serialize_tax_schedule(result),
        "distribution_schedule": runner._serialize_distribution_schedule(result),
        "sponsor_schedule": build_clean_sponsor_schedule(clean_run),
    }
    return json.loads(json.dumps(found, default=str))    # the shape in which a Run keeps them


def require_workbook(bundle: Any, stored_summary: Mapping[str, Any] | None, stored_tables: Mapping[str, Any] | None) -> None:
    """All that the workbook calculates: the headline figures, the loan and the sources, the sold products and each period of each table."""
    summary = stored_summary or {}
    require_headline(bundle.runtime_rows, summary)
    result, money = bundle.runtime_result, bundle.sources_uses_authority or {}
    now = {"senior_debt_keur": bundle.senior_debt_keur_authority, "total_project_uses_keur": money.get("total_uses_keur"),
           "derived_shl_cash_keur": money.get("derived_shl_cash_keur"), "sponsor_equity_sources_keur": money.get("sponsor_equity_keur"),
           "total_senior_ds_keur": getattr(result, "total_senior_ds_keur", None), "total_sponsor_xirr": bundle.clean_run.g2c_result.total_sponsor_xirr}
    sold = (bundle.authority_metadata or {}).get("revenue_breakdown")
    if sold is not None:
        now["revenue_breakdown"] = json.loads(json.dumps(sold, default=str))
    _require(now, summary)
    _require(calculated_tables(result, bundle.clean_run), {k: v for k, v in (stored_tables or {}).items() if v})
