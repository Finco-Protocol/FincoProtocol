"""A disclosed, non-runnable Solar financing draft, versioned in the working-copy CAS.

This document does not create an effective financing collection. The released
Two-Senior mode and unreleased Junior authority remain separate. Only the
typed Save All body writes this document; the caller owns its exclusive
transaction, composite identity, document base comparison, and final hash.
"""
from __future__ import annotations

import json

from finco_core.inputs.solar_layered_preview import SolarReviewTerms

FIELD_ID = "debt.financing.solar_layered_draft"
SNAPSHOT_KEY = "solar_layered_financing_draft_json"
SCHEMA = "solar-fixed-financing-draft-v1"
MAX_BYTES = 8192
RUN_CODE = "SOLAR_FIXED_FINANCING_RUN_RELEASE_CLOSED"
RUN_MESSAGE = (
    "This Solar Base case has saved Senior, Mezzanine and shareholder-loan terms. "
    "They are not released for Run. Nothing was calculated or committed. "
    "To run the existing financing instead, stage removal in Financing and Save changes first."
)


class SolarDraftError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def stored_text(snapshot) -> str:
    raw = (snapshot or {}).get(SNAPSHOT_KEY)
    if raw is None:
        return ""
    return raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=True, sort_keys=True)


def is_separate_named_case(project_id: str, scenario) -> bool:
    """Only an authorized, open, non-Base case is separate from the Base draft."""
    return bool(scenario is not None and scenario.project_id == project_id
                and not scenario.archived and not scenario.is_base_case)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SolarDraftError("SOLAR_DRAFT_DUPLICATE_KEY", "A financing draft key appears more than once.")
        result[key] = value
    return result


def decode(raw: str) -> dict | None:
    if raw == "":
        return None
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_BYTES:
        raise SolarDraftError("SOLAR_DRAFT_DOCUMENT_INVALID", "The Solar financing draft is not a supported document.")
    try:
        doc = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, SolarDraftError):
            raise
        raise SolarDraftError("SOLAR_DRAFT_DOCUMENT_INVALID", "The Solar financing draft is not valid JSON.") from exc
    if not isinstance(doc, dict) or set(doc) != {"schema", "terms"} or doc["schema"] != SCHEMA:
        raise SolarDraftError("SOLAR_DRAFT_SCHEMA_INVALID", "Use the Financing editor to create a Solar financing draft.")
    validated = SolarReviewTerms.from_request(doc["terms"])
    if any(leg.repayment.maturity_date >= validated.sponsor_bullet.maturity_date
           for leg in validated.lenders.instruments):
        raise SolarDraftError("SOLAR_DRAFT_SHL_MATURITY_AFTER_LENDERS",
                              "The SHL bullet must be after the Senior and Mezzanine maturities.")
    if (any(d.draw_date >= leg.repayment.maturity_date for leg in validated.lenders.instruments for d in leg.drawdowns)
            or any(d.draw_date >= validated.sponsor_bullet.maturity_date for d in validated.sponsor_bullet.drawdowns)):
        raise SolarDraftError("SOLAR_DRAFT_DRAW_BEFORE_MATURITY", "Every draw must precede its facility’s maturity.")
    return doc


def canonical_text(raw: str) -> str:
    doc = decode(raw)
    return "" if doc is None else json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False)


def draft_view(snapshot) -> dict:
    raw = stored_text(snapshot)
    if not raw:
        return {"stored": "", "terms": None, "status": "NOT_SET"}
    # Read a damaged document without giving it any authority. Owners can
    # compare-and-clear an invalid bounded document from their working copy.
    try:
        doc = decode(raw)
    except ValueError:
        return {"stored": raw if len(raw.encode("utf-8")) <= MAX_BYTES else None,
                "terms": None, "status": "INVALID_DRAFT"}
    return {"stored": raw, "terms": doc["terms"], "status": "SAVED_DRAFT"}


def require_base_owner_in_tx(cur, *, owner: str, project_id: str, scenario_id: str | None) -> None:
    from app.persistence.records import ProjectRecord
    from app.ui.protected_reference_service import is_protected_reference

    row = cur.execute("SELECT * FROM projects WHERE project_id=? AND user_id=?", (project_id, owner)).fetchone()
    record = ProjectRecord.from_row(row) if row is not None else None
    if (record is None or record.archived or str(record.project_type or "").strip().lower() != "solar"
            or is_protected_reference(record)):
        raise SolarDraftError("SOLAR_DRAFT_SCOPE_CLOSED", "Use your unarchived Solar Base working copy.")
    if scenario_id:
        scenario = cur.execute(
            "SELECT is_base_case FROM scenarios WHERE scenario_id=? AND user_id=? AND project_id=? AND archived=0",
            (scenario_id, owner, project_id),
        ).fetchone()
        if not scenario or not scenario["is_base_case"]:
            raise SolarDraftError("SOLAR_DRAFT_SCOPE_CLOSED", "Solar financing terms can be changed only in the Base case.")


def apply_to_snapshot(snapshot: dict, canonical: str) -> None:
    """No mutation of existing lender, sponsor, accounts, or profile fields."""
    if not canonical:
        snapshot.pop(SNAPSHOT_KEY, None)
        return
    from app.workbook.bankability_config import SNAPSHOT_KEY as BANKABILITY, parse_config
    from app.workbook.multisenior_config import SNAPSHOT_KEY as F3, parse_state

    state = parse_state(snapshot.get(F3))["scopes"].get("base", {})
    policy = parse_config(snapshot.get(BANKABILITY))
    if state.get("activation") is not None or any(v is not None for k, v in policy.items() if k != "version"):
        raise SolarDraftError(
            "SOLAR_DRAFT_COMPETING_FINANCING",
            "Remove the competing structured lender configuration first; it will not be overwritten.",
        )
    snapshot[SNAPSHOT_KEY] = canonical
