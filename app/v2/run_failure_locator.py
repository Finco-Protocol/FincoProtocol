"""Batch A / PR A: allow-listed Run-failure reason codes and safe input locators (presentation only).

A refused Run already carries the engine's TYPED reason inside the worker envelope (``reason_code`` / ``detail``). This module turns
that evidence into ONE code from a closed allow-list, and - for the reasons whose cause is a specific input line - into a bounded
locator that names the line(s) and the existing editor where the user fixes them.

It never changes a decision: the engine still refuses, nothing is retried, nothing is spread, defaulted or normalised, and no Run
is recorded. It never echoes exception text: the only strings it returns are the reviewed constants below and the user's own
CAPEX line / category labels (bounded, control characters removed). Unknown evidence yields no code (the caller stays generic).

Ordering matters: a precise typed CAUSE (for example ``BESS_SOH`` raised by the hourly kernel) wins over a prefix that the clean
production authority adds from the input SHAPE (``DEBT_TENOR_EXCEEDS_HORIZON`` is prefixed whenever horizon <= tenor, whatever the
actual failure was). Reporting the shape instead of the cause would send the user to the wrong input.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

# (evidence token, allow-listed reason code). First match wins; precise causes first.
_CAUSE_TOKENS: tuple[tuple[str, str], ...] = (
    ("PR9_CAPEX_WEIGHTS_SUM", "CAPEX_LINE_TIMING_REQUIRED"),
    ("CAPEX_PLACEHOLDER_EXPLICIT_TIMING_REQUIRED", "CAPEX_LINE_TIMING_REQUIRED"),
    ("BESS_SOH", "BESS_MINIMUM_SOH_BREACHED"),
    ("BESS_USEFUL_LIFE", "BESS_USEFUL_LIFE_EXCEEDED"),
    ("BESS_CLOSING_SOC", "BESS_DISPATCH_SOC_INFEASIBLE"),
    ("BESS_OPENING_SOC", "BESS_DISPATCH_SOC_INFEASIBLE"),
    ("BESS_TERMINAL_SOC", "BESS_TERMINAL_SOC_NOT_MET"),
)
# Codes the route's reviewed wording ALREADY publishes as "(Reference: CODE)" (``app.v2.router._engine_failure_message``); exposed
# as-is, never invented. Engine-internal tokens whose reviewed wording deliberately carries no reference (for example the
# shareholder-loan maturity refusals) are NOT listed and therefore never reach a JSON client.
_EXISTING_TOKENS: tuple[str, ...] = (
    "DUAL_BALANCING_COST_BASIS_FORBIDDEN", "UNKNOWN_YIELD_SCENARIO",
    "MERCHANT_PRICE_COVERAGE_MISSING", "R04_PHYSICAL_SHORTFALL_NO_SETTLEMENT_CONTRACT", "R04_GLOBAL_P50_CAP_EXCEEDED",
    "ZERO_SENIOR_GEARING_NOT_SUPPORTED", "INVALID_CAPEX_INPUT", "DEBT_TENOR_EXCEEDS_HORIZON",
    "G2A_FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES",
    "F3_PERIOD_OVERFUNDING", "F3_AGGREGATE_GEARING_CAP_EXCEEDED", "F3_CONTRACTUAL_SERVICE_CASH_SHORTFALL",
    "F3_MATURITY_NOT_ON_OPERATING_BOUNDARY", "F3_DRAW_OUTSIDE_CONSTRUCTION", "F3_GRACE_EXCEEDS_MATURITY",
)

#: Batch E (E1): a SAVED monthly CAPEX profile that can no longer be bound to the saved inputs (for example an explicit percentage list that
#: no longer matches a changed construction duration). The refusal is raised before any reservation, engine call or write.
CAPEX_PROFILE_NOT_BINDABLE = "CAPEX_PROFILE_NOT_BINDABLE"

#: The complete allow-list. A JSON client never receives a ``reason_code`` outside this set.
REASON_CODES: frozenset[str] = frozenset({code for _, code in _CAUSE_TOKENS} | set(_EXISTING_TOKENS) | {CAPEX_PROFILE_NOT_BINDABLE})

CAPEX_TIMING_EDITOR = {"href": "#inputs/capex/monthly", "label": "CAPEX · Monthly schedule"}
STORAGE_EDITOR = {"href": "#inputs/technical", "label": "Technical (Storage panel)"}
_MAX_LINES = 20
_MAX_LABEL = 80
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def evidence_text(exc: Optional[BaseException]) -> str:
    """The typed reason the worker/engine already produced (same reading as ``_engine_failure_message``)."""
    if exc is None:
        return ""
    return " ".join(str(part) for part in (
        getattr(exc, "reason_code", ""), getattr(exc, "detail", ""), getattr(exc, "message", ""), exc) if part)


def classify(exc_or_text: Any) -> Optional[str]:
    """One allow-listed reason code, or ``None`` for anything unrecognised (the caller then stays generic)."""
    text = exc_or_text if isinstance(exc_or_text, str) else evidence_text(exc_or_text)
    if not text:
        return None
    for token, code in _CAUSE_TOKENS:
        if token in text:
            return code
    for token in _EXISTING_TOKENS:
        if token in text:
            return token
    return None


_REFERENCE = re.compile(r"\(Reference: ([A-Z0-9_]{3,64})\)\s*$")


def reference_code(message: Optional[str]) -> Optional[str]:
    """The allow-listed code a reviewed message publishes as its trailing "(Reference: CODE)", else ``None``.

    Deriving the exposed code from the very sentence shown guarantees the two can never disagree."""
    match = _REFERENCE.search(message or "")
    return match.group(1) if match and match.group(1) in REASON_CODES else None


def _label(value: Any) -> str:
    text = _CONTROL.sub(" ", str(value or "")).strip()
    return text if len(text) <= _MAX_LABEL else text[: _MAX_LABEL - 1] + "…"


def capex_timing_locator(pi: Any, project_id: str, scenario_overrides: Optional[Mapping[str, Any]] = None) -> Optional[dict]:
    """Read-only: the CAPEX categories whose construction payment weights do not sum to 100 %, and the positive lines in them.

    Weights are read from what the engine validates: the explicit construction input when the Run carries one, otherwise the
    category timing ``derive_construction_financing`` turns into weights, over the SAME ``ProjectInputs`` the Run executed. The
    tolerance is the engine's own constant. Returns ``None`` when the cause cannot be located exactly (never a guess)."""
    try:
        from finco_core.inputs.construction_financing import _SCHEDULE_TOLERANCE
        construction = getattr(getattr(pi, "financing", None), "construction_financing", None)
        categories = []
        if construction is not None:
            for item in construction.capex_items:
                total = sum(item.payment_weights)
                if item.payment_weights and abs(total - 1.0) > _SCHEDULE_TOLERANCE:
                    categories.append((item.code, item.name, total))
        else:
            # The canonical ``derive_construction_financing`` cannot be called here: the typed input it builds validates the
            # weights and raises the very refusal being explained. Its weights for a positive category are ``y0_share`` at close
            # plus ``spending_profile`` per construction period, so their sum is read directly. Locating only: the engine has
            # already refused; this never decides, repairs or re-times anything.
            for code in pi.capex._CAPEX_ITEM_FIELDS:
                item = getattr(pi.capex, code)
                if float(item.amount_keur) <= 0.0:
                    continue
                total = float(item.y0_share) + sum(float(share) for share in item.spending_profile)
                if abs(total - 1.0) > _SCHEDULE_TOLERANCE:
                    categories.append((code, item.name, total))
        if not categories:
            return None
        lines = _positive_lines(project_id, {code for code, _, _ in categories}, scenario_overrides)
    except Exception:  # noqa: BLE001 - a locator is a convenience; never break the failure path or guess
        return None
    return {
        "kind": "CAPEX_LINES",
        "editor": dict(CAPEX_TIMING_EDITOR),
        "categories": [{"category": _label(name), "timing_total_pct": round(total * 100.0, 6),
                        "lines": [{"line_id": line["line_id"], "label": line["label"]}
                                  for line in lines if line["category_field"] == code][:_MAX_LINES]}
                       for code, name, total in categories][:_MAX_LINES],
    }


def _positive_lines(project_id: str, fields: set[str], scenario_overrides) -> list[dict]:
    if not project_id:
        return []
    from app.persistence.capex_sub_lines import CAPEX_CATEGORY_TO_FIELD, resolve_effective_sub_line_amount
    from app.services.capex_sub_lines_integration import _extract_sub_line_overrides, _load_active_sub_lines
    overrides = _extract_sub_line_overrides(scenario_overrides)
    out = []
    for sub in sorted(_load_active_sub_lines(project_id), key=lambda s: (s.parent_category_code, s.display_order, s.business_code)):
        field = CAPEX_CATEGORY_TO_FIELD.get(sub.parent_category_code)
        if not sub.is_active or field not in fields:
            continue
        if float(resolve_effective_sub_line_amount(sub.amount_keur, overrides.get(sub.sub_line_id))) <= 0.0:
            continue
        out.append({"line_id": _label(sub.sub_line_id), "label": _label(sub.label), "category_field": field})
    return out


def storage_locator() -> dict:
    return {"kind": "STORAGE_CONTRACT", "editor": dict(STORAGE_EDITOR)}


def locator_for(code: Optional[str], pi: Any, project_id: str, scenario_overrides: Optional[Mapping[str, Any]] = None) -> Optional[dict]:
    if code == "CAPEX_LINE_TIMING_REQUIRED":
        return capex_timing_locator(pi, project_id, scenario_overrides)
    if code is not None and code.startswith("BESS_"):
        return storage_locator()
    return None


# Reviewed, bounded explanations of WHY a stored profile cannot be bound (keyed by the typed code the binder raised). Never the exception text.
_PROFILE_REASONS: dict[str, str] = {
    "CAPEX_PROFILE_PERIOD_COUNT_MISMATCH": "an explicit monthly percentage list no longer has one entry per construction month",
    "CAPEX_PROFILE_MILESTONE_MONTH_INVALID": "a single-month milestone lies outside the construction months",
    "CAPEX_PROFILE_LEAF_UNKNOWN": "a profiled line no longer exists, is switched off or carries no amount",
    "CAPEX_PROFILE_LEAF_CATEGORY_MISMATCH": "a profiled line no longer belongs to its CAPEX group",
    "CAPEX_BINDING_FINANCING_STRUCTURE_UNSUPPORTED": "this financing structure owns its own construction timeline",
    "CAPEX_BINDING_EXPLICIT_CONSTRUCTION_UNSUPPORTED": "the project already carries an explicit construction schedule",
    "CAPEX_BINDING_MANUAL_FINANCING_COSTS_UNSUPPORTED": "manual financing costs are entered, so a monthly profile would count them twice",
}
_PROFILE_CODE = re.compile(r"^(CAPEX_PROFILE|CAPEX_BINDING)_[A-Z0-9_]{2,48}$")


def capex_profile_refusal(exc: BaseException) -> dict:
    """Typed pre-Run refusal body for a stored monthly CAPEX profile that cannot bind (never the exception text).

    The Run is refused exactly as before - nothing is approximated, rescaled, re-timed or defaulted, nothing is reserved or saved and the
    previous Last Run is unchanged - but a JSON client now receives the allow-listed code, a bounded reason and the existing profile editor
    instead of an opaque redirect to a legacy page."""
    code = str(getattr(exc, "code", "") or "")
    detail = code if _PROFILE_CODE.match(code) else ""
    reason = _PROFILE_REASONS.get(detail, "the saved timing, lines or financing structure no longer fit a monthly profile")
    from app.v2.router import _PRECISE_CAUSE_MESSAGES        # the reviewed wording lives with the other reviewed refusals
    message = _PRECISE_CAUSE_MESSAGES[CAPEX_PROFILE_NOT_BINDABLE]
    return {"ok": False, "outcome": "REFUSED", "error_code": CAPEX_PROFILE_NOT_BINDABLE, "reason_code": CAPEX_PROFILE_NOT_BINDABLE,
            "message": message,
            "locator": {"kind": "CAPEX_PROFILE", "editor": dict(CAPEX_TIMING_EDITOR), "label": _label(reason),
                        **({"detail_code": detail} if detail else {})}}
