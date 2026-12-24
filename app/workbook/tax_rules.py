"""Tax rules by year: how a project keeps them and who may use them.

One saved JSON document holds the rows the user typed. FINCO supplies no country's rules and confirms none; every row names its own source.
While ``TAX_RULES_BY_YEAR_ACTIVATION_ENABLED`` is ``False`` the rules are neither offered nor accepted, and a project that carries them is not
run. This module calculates no money.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from finco_core.inputs.tax_rules import TaxRules, TaxRulesError, tax_rules_from_dict

FIELD_ID = "tax.assumptions.rules_by_year"
SNAPSHOT_KEY = "tax_rules_json"
CLOSED = "TAX_RULES_CLOSED"
CLOSED_MESSAGE = "Tax rules by year are not available now. Remove them on the Tax page, save, and run again."
_TYPES = frozenset({"solar", "wind", "data center", "ev charging", "generic solar reference", "generic wind reference"})


def available(project_type: Any) -> bool:
    from app.workbook import calculation_methods
    return calculation_methods.TAX_RULES_BY_YEAR_ACTIVATION_ENABLED is True and covers(project_type)


def covers(project_type: Any) -> bool:
    return str(project_type or "").strip().lower().replace("_", " ") in _TYPES


def _once(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise TaxRulesError("TAX_RULES_INVALID", "a field is written twice")
    return out


def _no_constant(name: str) -> float:
    raise TaxRulesError("TAX_RULES_INVALID", f"{name} is not a number")


def parse(text: Any) -> TaxRules | None:
    """``None`` for a project without rules of its own: the single rate and limits it always had."""
    value = str(text or "").strip()
    if not value:
        return None
    try:
        document = json.loads(value, object_pairs_hook=_once, parse_constant=_no_constant)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise TaxRulesError("TAX_RULES_INVALID", "the saved tax rules could not be read") from exc
    return tax_rules_from_dict(document)


def apply(project_inputs: Any, snapshot: Mapping[str, Any], *, project_type: Any) -> Any:
    import dataclasses
    rules = parse(snapshot.get(SNAPSHOT_KEY))
    if rules is None:
        return project_inputs
    if not covers(project_type):
        raise TaxRulesError("TAX_RULES_TECHNOLOGY", "tax rules by year are not available for a battery project")
    return dataclasses.replace(project_inputs, tax_rules=rules)


__all__ = ["CLOSED", "CLOSED_MESSAGE", "FIELD_ID", "SNAPSHOT_KEY", "apply", "available", "covers", "parse"]
