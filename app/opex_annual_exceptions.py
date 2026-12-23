"""FINCO38 — Canonical Annual OPEX Exceptions authority.

Policy contract (authorized FINCO38 scope):
- An annual exception is an explicit nominal annual total in kEUR overriding that
  same existing canonical OPEX line and 1-based effective operating year, NOT adding
  to base or re-applying inflation.
- Absent year inherits the otherwise applicable escalated base.
- Explicit ``0.0`` is distinct from missing and valid (non-negative cost contract).
- Deletion / omission of an entry restores inheritance.
- A line may have a first and a last year. It costs nothing in the other years, also when the project life is made longer
  later. The years are kept apart from the hand-entered amounts: those are never rewritten, are not used outside the
  chosen years, and count again as soon as the years are removed. Such a document has its own version, so that a reader
  that does not know it refuses it instead of charging the cost in every year.
- Never writes to derived contingency (B.13), driver-owned DC/EV electricity (B.08),
  or scalar groups shadowed by active sub-lines (#479/#480 guard preserved).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
from typing import Any, Iterable, Sequence

SNAPSHOT_KEY = "opex_annual_exceptions_json"
SCHEMA_VERSION = "opex-annual-exceptions-v1"
SCHEMA_VERSION_ACTIVE_YEARS = "opex-annual-exceptions-v2"
_SCHEMAS = (SCHEMA_VERSION, SCHEMA_VERSION_ACTIVE_YEARS)
MAX_OVERRIDES = 2000


class OpexAnnualExceptionError(ValueError):
    """Typed fail-closed validation error for annual OPEX exceptions."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def document_token(raw_json: str | None) -> str:
    """Stable SHA-256 CAS token for an annual OPEX exceptions document."""
    text = (raw_json or "").strip()
    if not text:
        return hashlib.sha256(b"opex-annual-exceptions-empty-v1").hexdigest()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def effective_raw(draft_snapshot: dict | None, scenario: Any = None) -> str:
    """Resolve effective raw JSON with scenario inheritance (absent in scenario inherits Base)."""
    if scenario is not None and not getattr(scenario, "is_base_case", True):
        overrides = getattr(scenario, "overrides", None) or {}
        if SNAPSHOT_KEY in overrides:
            return str(overrides.get(SNAPSHOT_KEY) or "").strip()
    return str((draft_snapshot or {}).get(SNAPSHOT_KEY) or "").strip()


def parse_exceptions(raw_json: str | None) -> dict[str, dict[int, float]]:
    """Parse canonical JSON into ``{line_key: {year: amount_keur}}``."""
    text = (raw_json or "").strip()
    if not text:
        return {}
    try:
        doc = json.loads(text)
    except Exception as exc:
        raise OpexAnnualExceptionError("OPEX_ANNUAL_JSON_INVALID", f"Malformed JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise OpexAnnualExceptionError("OPEX_ANNUAL_SCHEMA_INVALID", "Document must be a JSON object")
    if doc.get("schema_version") not in _SCHEMAS:
        raise OpexAnnualExceptionError(
            "OPEX_ANNUAL_SCHEMA_UNSUPPORTED",
            f"Unsupported schema_version: {doc.get('schema_version')!r}",
        )
    rows = doc.get("overrides")
    if not isinstance(rows, list):
        raise OpexAnnualExceptionError("OPEX_ANNUAL_SCHEMA_INVALID", "'overrides' must be a list")
    if len(rows) > MAX_OVERRIDES:
        raise OpexAnnualExceptionError(
            "OPEX_ANNUAL_TOO_MANY_OVERRIDES",
            f"Exceeds maximum of {MAX_OVERRIDES} annual overrides",
        )
    out: dict[str, dict[int, float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise OpexAnnualExceptionError("OPEX_ANNUAL_ROW_INVALID", "Each override must be an object")
        line_key = str(row.get("line_key") or "").strip()
        if not line_key:
            raise OpexAnnualExceptionError("OPEX_ANNUAL_LINE_INVALID", "line_key is required")
        yr = row.get("year")
        if isinstance(yr, bool) or not isinstance(yr, int) or yr <= 0:
            raise OpexAnnualExceptionError("OPEX_ANNUAL_YEAR_INVALID", f"Invalid operating year: {yr!r}")
        amt = row.get("amount_keur")
        if isinstance(amt, bool) or not isinstance(amt, (int, float)):
            raise OpexAnnualExceptionError("OPEX_ANNUAL_AMOUNT_INVALID", f"Non-numeric amount: {amt!r}")
        amt_f = float(amt)
        if not math.isfinite(amt_f) or amt_f < 0.0:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_AMOUNT_INVALID",
                f"Amount must be finite and >= 0 kEUR, got {amt!r}",
            )
        line_map = out.setdefault(line_key, {})
        if yr in line_map:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_DUPLICATE_ENTRY",
                f"Duplicate override for line_key={line_key!r} year={yr}",
            )
        line_map[yr] = amt_f
    return out


def _active_years_rows(rows: Any) -> dict[str, tuple[int, int | None]]:
    if not isinstance(rows, list) or len(rows) > MAX_OVERRIDES:
        raise OpexAnnualExceptionError("OPEX_ANNUAL_SCHEMA_INVALID", "'active_years' must be a short list")
    out: dict[str, tuple[int, int | None]] = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"line_key", "first_year", "last_year"}:
            raise OpexAnnualExceptionError("OPEX_ANNUAL_ROW_INVALID", "Active years need a line, a first year and a last year")
        key, first, last = str(row.get("line_key") or "").strip(), row.get("first_year"), row.get("last_year")
        if not key:
            raise OpexAnnualExceptionError("OPEX_ANNUAL_LINE_INVALID", "line_key is required")
        if key in out:
            raise OpexAnnualExceptionError("OPEX_ANNUAL_DUPLICATE_ENTRY", f"Active years are given twice for line {key!r}")
        years = (first,) if last is None else (first, last)
        if any(isinstance(y, bool) or not isinstance(y, int) or y < 1 for y in years) or (last is not None and last < first):
            raise OpexAnnualExceptionError("OPEX_ANNUAL_ACTIVE_YEARS_INVALID", f"Line {key!r}: the last year cannot be before the first year")
        out[key] = (first, last)
    return out


def parse_active_years(raw_json: str | None) -> dict[str, tuple[int, int | None]]:
    """``{line_key: (first year, last year)}``; no last year means to the end of operation."""
    parse_exceptions(raw_json)
    text = (raw_json or "").strip()
    return _active_years_rows(json.loads(text).get("active_years", [])) if text else {}


def outside(years: tuple[int, int | None] | None, year: int) -> bool:
    """True when the line costs nothing in this year of operation."""
    return years is not None and (year < years[0] or (years[1] is not None and year > years[1]))


def keep_active_years(payload_json: str, stored_json: str | None, lines: Iterable[str] | None = None) -> str:
    """A page that does not know the first and last years sends none. That is not a request to remove them.

    Only years of ``lines`` that are still used are added back: a line switched off later must not block the save of another line."""
    used = None if lines is None else set(lines)
    kept = {k: v for k, v in parse_active_years(stored_json).items() if used is None or k in used}
    try:
        doc = json.loads(payload_json) if payload_json.strip() else {"overrides": []}
    except ValueError:
        return payload_json      # refused by the validator with its own message
    if not kept or not isinstance(doc, dict) or "active_years" in doc:
        return payload_json
    return json.dumps({**doc, "schema_version": SCHEMA_VERSION_ACTIVE_YEARS, "active_years": [
        {"line_key": k, "first_year": a, "last_year": b} for k, (a, b) in sorted(kept.items())]}, sort_keys=True)


def validate_and_canonicalize(
    payload: dict | str | None,
    *,
    horizon_years: int,
    allowed_line_keys: Iterable[str],
    replaced_canonical_keys: Iterable[str] = (),
    project_type: str = "",
) -> str:
    """Validate proposed annual OPEX exceptions against canonical line authority and horizon.

    Returns canonical sorted JSON string, or ``""`` when there are zero overrides (restoring inheritance).
    """
    if payload is None:
        return ""
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return ""
        try:
            doc = json.loads(text)
        except Exception as exc:
            raise OpexAnnualExceptionError("OPEX_ANNUAL_JSON_INVALID", f"Malformed JSON: {exc}") from exc
    elif isinstance(payload, dict):
        doc = payload
    else:
        raise OpexAnnualExceptionError("OPEX_ANNUAL_SCHEMA_INVALID", "Payload must be JSON object or string")

    if not isinstance(doc, dict):
        raise OpexAnnualExceptionError("OPEX_ANNUAL_SCHEMA_INVALID", "Payload must be a JSON object")
    schema_ver = doc.get("schema_version", SCHEMA_VERSION)
    if schema_ver not in _SCHEMAS:
        raise OpexAnnualExceptionError(
            "OPEX_ANNUAL_SCHEMA_UNSUPPORTED",
            f"Unsupported schema_version: {schema_ver!r}",
        )
    raw_rows = doc.get("overrides", [])
    if not isinstance(raw_rows, list):
        raise OpexAnnualExceptionError("OPEX_ANNUAL_SCHEMA_INVALID", "'overrides' must be a list")
    if len(raw_rows) > MAX_OVERRIDES:
        raise OpexAnnualExceptionError(
            "OPEX_ANNUAL_TOO_MANY_OVERRIDES",
            f"Exceeds maximum of {MAX_OVERRIDES} annual overrides",
        )

    allowed = {str(k).strip() for k in allowed_line_keys if str(k).strip()}
    replaced = {str(k).strip() for k in replaced_canonical_keys if str(k).strip()}
    tech_norm = (project_type or "").strip().lower()
    is_driver_b08_tech = tech_norm in ("data center", "data_center", "ev charging", "ev_charging")

    def check_line(line_key: str) -> None:
        if line_key == "B.13" or line_key.startswith("B.13.") or "contingenc" in line_key.lower():
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_DERIVED_LINE_UNSUPPORTED",
                f"Cannot override derived contingency line {line_key!r}",
            )
        if is_driver_b08_tech and (line_key == "B.08" or line_key.startswith("B.08.")):
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_DRIVER_LINE_UNSUPPORTED",
                f"Cannot override driver-owned electricity line {line_key!r} for {project_type}",
            )
        if line_key in replaced:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_SHADOWED_SCALAR_UNSUPPORTED",
                f"Line {line_key!r} is replaced by active OPEX sub-lines; edit the sub-line directly",
            )
        if line_key not in allowed:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_LINE_UNKNOWN",
                f"Unknown or inactive canonical OPEX line {line_key!r}",
            )

    active = _active_years_rows(doc.get("active_years", []))
    for line_key, (first, last) in active.items():
        check_line(line_key)
        if first > int(horizon_years) or (last is not None and last > int(horizon_years)):
            raise OpexAnnualExceptionError("OPEX_ANNUAL_YEAR_INVALID",
                                           f"Line {line_key!r}: use years of operation from 1 to {int(horizon_years)}")
    active = {k: v for k, v in active.items() if v != (1, None)}      # every year: nothing to store

    seen: set[tuple[str, int]] = set()
    canonical_rows: list[dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            raise OpexAnnualExceptionError("OPEX_ANNUAL_ROW_INVALID", "Each override must be an object")
        line_key = str(row.get("line_key") or "").strip()
        if not line_key:
            raise OpexAnnualExceptionError("OPEX_ANNUAL_LINE_INVALID", "line_key is required")
        check_line(line_key)

        yr = row.get("year")
        if isinstance(yr, bool) or not isinstance(yr, int) or yr < 1 or yr > int(horizon_years):
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_YEAR_INVALID",
                f"Operating year must be an integer in 1..{int(horizon_years)}, got {yr!r}",
            )

        amt = row.get("amount_keur")
        if isinstance(amt, bool) or not isinstance(amt, (int, float)):
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_AMOUNT_INVALID",
                f"amount_keur must be a finite number >= 0, got {amt!r}",
            )
        amt_f = float(amt)
        if not math.isfinite(amt_f) or amt_f < 0.0:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_AMOUNT_INVALID",
                f"amount_keur must be finite and >= 0 kEUR, got {amt!r}",
            )

        pair = (line_key, yr)
        if pair in seen:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_DUPLICATE_ENTRY",
                f"Duplicate override for line_key={line_key!r} year={yr}",
            )
        seen.add(pair)
        canonical_rows.append({"amount_keur": amt_f, "line_key": line_key, "year": yr})

    if not canonical_rows and not active:
        return ""
    canonical_rows.sort(key=lambda r: (r["line_key"], r["year"]))
    years = {"active_years": [{"line_key": k, "first_year": a, "last_year": b} for k, (a, b) in sorted(active.items())]} if active else {}
    return json.dumps(
        {"overrides": canonical_rows, "schema_version": SCHEMA_VERSION_ACTIVE_YEARS if active else SCHEMA_VERSION, **years},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def apply_annual_exceptions_to_opex(
    opex_items: Sequence[Any],
    raw_json: str | None,
    *,
    horizon_years: int | None = None,
) -> tuple[Any, ...]:
    """Attach canonical ``annual_overrides`` onto matching ``OpexItem``s.

    Returns the exact input tuple when ``raw_json`` is empty (bit-for-bit identity).
    Fails closed if an override targets a non-existent or derived percentage item,
    or a year beyond ``horizon_years``.
    """
    parsed, active = parse_exceptions(raw_json), parse_active_years(raw_json)
    if not parsed and not active:
        return tuple(opex_items)
    if active and horizon_years is None:
        raise OpexAnnualExceptionError("OPEX_ANNUAL_HORIZON_UNRESOLVED", "The years of operation are needed for a cost with a first and a last year")

    item_names = {item.name for item in opex_items}
    pct_names = {item.name for item in opex_items if getattr(item, "percentage_of_opex", 0.0) > 0.0}
    for line_key, yr_map in {**{k: {} for k in active}, **parsed}.items():
        if line_key in pct_names:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_DERIVED_LINE_UNSUPPORTED",
                f"Cannot override percentage-based OPEX item {line_key!r}",
            )
        if line_key not in item_names:
            raise OpexAnnualExceptionError(
                "OPEX_ANNUAL_LINE_UNKNOWN",
                f"Annual OPEX override references missing item {line_key!r}",
            )
        if horizon_years is not None:
            for yr in yr_map:
                if yr > int(horizon_years):
                    raise OpexAnnualExceptionError(
                        "OPEX_ANNUAL_YEAR_INVALID",
                        f"Override year {yr} exceeds horizon_years={int(horizon_years)}",
                    )

    result = []
    for item in opex_items:
        yr_map = dict(parsed.get(item.name) or {})
        if item.name in active:
            yr_map.update({y: 0.0 for y in range(1, int(horizon_years) + 1) if outside(active[item.name], y)})
        if yr_map:
            overrides_tuple = tuple(sorted(yr_map.items()))
            result.append(dataclasses.replace(item, annual_overrides=overrides_tuple))
        else:
            result.append(item)
    return tuple(result)
