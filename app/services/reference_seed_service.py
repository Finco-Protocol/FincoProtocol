"""Reference-driven project creation and capacity seed authority.

This module is the only application-layer authority that translates a
canonical Solar/Wind reference into an editable working-copy seed.  It does
not invent market averages and it never calls the economic engine.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any

from app.persistence.db import get_cursor
from app.persistence.capex_sub_lines import CAPEX_CATEGORY_TO_FIELD, create_sub_line as create_capex_line
from app.persistence.opex_sub_lines import create_sub_line as create_opex_line
from app.persistence.projects_repository import get_reference_by_template_source, update_project_record
from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
from app.services import project_library_service as _pls
from app.services.project_library_service import create_working_copy, ensure_reference_models
from app.reference_detail_catalog import (
    PUBLIC_GENERIC_DETAIL_V1,
    OPEX_PARENT_BY_CANONICAL_KEY,
    allocate_parent_amount,
    capex_children,
    opex_children,
)
from app.data_center_authority import (
    GENERIC_DATA_CENTER_REFERENCE_DRIVERS,
    annual_power_cost_keur,
)

# Canonical cloneable template sources.  Data Center is fully cloneable like
# Solar/Wind; Storage remains canonical-but-not-cloneable.
CLONEABLE_SEED_TEMPLATE_SOURCES = frozenset({
    "generic_solar_reference",
    "generic_wind_reference",
    "generic_data_center_reference",
    "generic_ev_charging_reference",
})

_TECHNOLOGY_BY_TEMPLATE_SOURCE = {
    "generic_solar_reference": "solar",
    "generic_wind_reference": "wind",
    "generic_data_center_reference": "data_center",
    "generic_ev_charging_reference": "ev_charging",
}

# The Data Center B.08 power expense is a DERIVED authority (recomputed from
# the Data Center drivers at runtime); it is never seeded or scaled PER_MW.
_DC_DERIVED_OPEX_ITEM_NAME = "Power Expenses"


def _ev_b08_from_snapshot(snapshot: dict, capacity_mw: float) -> float:
    """Return EV B.08 Y1 electricity expense using CURRENT persisted drivers.

    Reads ev_* snapshot keys via the single EV driver authority so that user
    edits to charging efficiency or electricity price flow through; falls back
    to GENERIC_EV_CHARGING_REFERENCE_DRIVERS for missing keys.
    """
    from app.ev_charging_economics import (
        drivers_from_snapshot,
        driver_electricity_expense_keur,
    )
    return driver_electricity_expense_keur(drivers_from_snapshot(snapshot), capacity_mw, 1)


class ScalingMode(str, Enum):
    PER_MW = "PER_MW"
    FIXED = "FIXED"
    PERCENTAGE = "PERCENTAGE"
    RATE = "RATE"
    RATIO = "RATIO"
    DURATION = "DURATION"
    REFERENCE_LOCKED = "REFERENCE_LOCKED"
    DERIVED = "DERIVED"


@dataclass(frozen=True)
class SeedLine:
    code: str
    label: str
    amount_keur: float
    unit_rate_keur_per_mw: float
    scaling_mode: ScalingMode = ScalingMode.PER_MW


# EV Charging (V1) canonical OPEX parents extend the name map additively.
# "Electricity Procurement" (B.08) is deliberately absent: it is a DERIVED
# factory item (energy × price with the utilisation-ramp steps), never a
# seeded sub-line — it scales exactly with capacity inside the adapter.
_OPEX_GROUP_BY_REFERENCE_NAME = {
    **OPEX_PARENT_BY_CANONICAL_KEY,
    "Security / HSE": "B.05",
    "Audit & Accounting & Legal": "B.10",
    "Bank Fees": "B.11",
}


def _primary_capex_category_by_field() -> dict[str, str]:
    """Return the deterministic owner category for each canonical CAPEX field.

    ``CAPEX_CATEGORY_TO_FIELD`` intentionally contains aliases (C.08/C.11).
    The first mapping is the established UI owner; aliases never create a
    second reference-seed row or a second contribution to the summary total.
    """
    owners: dict[str, str] = {}
    for category_code, field_name in CAPEX_CATEGORY_TO_FIELD.items():
        owners.setdefault(field_name, category_code)
    return owners


def _canonical_capex_items(pi: Any, *, include_zero: bool = False) -> dict[str, dict[str, Any]]:
    """Return canonical CAPEX economic items, optionally including zero taxonomy.

    The default is deliberately positive-only: it is the public A3 economic
    reference contract.  Workspace seeding opts into zero rows explicitly so
    a complete public-generic editing taxonomy never changes that API.
    """
    reference_capacity = float(pi.technical.capacity_mw)
    owners = _primary_capex_category_by_field()
    items: dict[str, dict[str, Any]] = {}
    for field_name, category_code in owners.items():
        item = getattr(pi.capex, field_name)
        amount = float(item.amount_keur)
        if amount == 0 and not include_zero:
            continue
        items[field_name] = {
            "canonical_field": field_name,
            "owner_category_code": category_code,
            "canonical_label": item.name,
            "reference_amount_keur": amount,
            "unit_rate_keur_per_mw": amount / reference_capacity,
            "scaling_mode": ScalingMode.PER_MW.value,
        }
    return items


def _canonical_opex_items(pi: Any) -> dict[str, dict[str, Any]]:
    reference_capacity = float(pi.technical.capacity_mw)
    items: dict[str, dict[str, Any]] = {}
    for item in pi.opex:
        if float(getattr(item, "percentage_of_opex", 0) or 0):
            continue
        if str(item.name) == _DC_DERIVED_OPEX_ITEM_NAME:
            # Data Center B.08 power expenses are DERIVED from IT MW x
            # occupancy x PUE x 8,760 x electricity price -- never a PER_MW
            # seeded line.
            continue
        canonical_key = str(item.name)
        amount = float(item.y1_amount_keur)
        items[canonical_key] = {
            "canonical_key": canonical_key,
            "canonical_label": str(item.name),
            "reference_amount_keur": amount,
            "unit_rate_keur_per_mw": amount / reference_capacity,
            "annual_inflation": float(item.annual_inflation),
            "scaling_mode": ScalingMode.PER_MW.value,
        }
    return items


def _reference_inputs(template_source: str):
    from app.project_factories import (
        create_generic_solar_reference,
        create_generic_wind_reference,
        create_generic_data_center_reference,
        create_generic_ev_charging_reference,
    )

    if template_source == "generic_solar_reference":
        return create_generic_solar_reference()
    if template_source == "generic_wind_reference":
        return create_generic_wind_reference()
    if template_source == "generic_data_center_reference":
        return create_generic_data_center_reference()
    if template_source == "generic_ev_charging_reference":
        return create_generic_ev_charging_reference()
    raise ValueError("Only canonical cloneable references may seed a project.")


def _scaled(value: Any, ratio: float) -> str:
    return f"{float(value or 0) * ratio:.12g}"


def _seed_profile(template_source: str, reference: Any, capacity_mw: float, pi: Any) -> dict[str, Any]:
    reference_capacity = float(pi.technical.capacity_mw)
    capex_items = _canonical_capex_items(pi, include_zero=True)
    opex_items = _canonical_opex_items(pi)
    return {
        "version": 3,
        "detail_catalog_authority": PUBLIC_GENERIC_DETAIL_V1,
        "reference_project_id": reference.project_id,
        "reference_template_source": template_source,
        "reference_capacity_mw": reference_capacity,
        "seed_capacity_mw": capacity_mw,
        "scaling_modes": [mode.value for mode in ScalingMode],
        "reference_total_capex_keur": float(pi.capex.total_capex),
        "reference_opex_y1_keur": sum(float(x.y1_amount_keur) for x in pi.opex),
        "data_center": _data_center_driver_block(pi) if template_source == "generic_data_center_reference" else None,
        "technical_inputs": {
            "operating_hours_p50": float(pi.technical.operating_hours_p50),
            "operating_hours_p90_10y": (
                float(pi.technical.operating_hours_p90_10y)
                if pi.technical.operating_hours_p90_10y is not None else None
            ),
            "operating_hours_p99_1y": (
                float(pi.technical.operating_hours_p99_1y)
                if pi.technical.operating_hours_p99_1y is not None else None
            ),
        },
        "capex_items": capex_items,
        "opex_items": opex_items,
        "financing_inputs": {
            "gearing_ratio": float(pi.financing.gearing_ratio),
            "base_rate": float(pi.financing.base_rate),
            "margin_bps": float(pi.financing.margin_bps),
            "senior_tenor_years": int(pi.financing.senior_tenor_years),
            "target_dscr": float(pi.financing.target_dscr),
            "lockup_dscr": float(pi.financing.lockup_dscr),
            "min_llcr": float(pi.financing.min_llcr),
            "modes": {
                "gearing_ratio": ScalingMode.RATIO.value,
                "base_rate": ScalingMode.RATE.value,
                "margin_bps": ScalingMode.RATE.value,
                "senior_tenor_years": ScalingMode.DURATION.value,
                "target_dscr": ScalingMode.RATIO.value,
                "lockup_dscr": ScalingMode.RATIO.value,
                "min_llcr": ScalingMode.RATIO.value,
            },
        },
    }


def _data_center_driver_block(pi) -> dict:
    """Return the typed Data Center driver authority for the seed profile."""
    from app.data_center_authority import GENERIC_DATA_CENTER_REFERENCE_DRIVERS as dc
    return {
        "capacity_basis": dc.capacity_basis,
        "service_price_eur_kw_month": dc.service_price_eur_kw_month,
        "revenue_escalation": dc.revenue_escalation,
        "occupancy_y1": dc.occupancy_y1,
        "occupancy_y2": dc.occupancy_y2,
        "stabilized_occupancy": dc.stabilized_occupancy,
        "pue": dc.pue,
        "electricity_price_eur_mwh": dc.electricity_price_eur_mwh,
        "electricity_price_escalation": dc.electricity_price_escalation,
        "availability": dc.availability,
        "contract_term_years": dc.contract_term_years,
        "reference_capacity_mw": float(pi.technical.capacity_mw),
    }


def create_seeded_working_copy(user_id: str, source_reference_id: str,
                               requested_name: str | None = None):
    """Library "create working copy" through the SAME seeding authority as the
    New Project form.

    A bare ``create_working_copy`` copies only the reference snapshot: no
    detailed CAPEX/OPEX line items and (Data Center / EV) no seeded driver keys,
    so such a copy is a different product from a form-created project. For a
    cloneable canonical reference this delegates to
    :func:`create_reference_seeded_project` at the reference's own capacity
    (scale ratio 1.0). Anything else (non-canonical source, Storage preview,
    unknown id) keeps the original ``create_working_copy`` behaviour and its
    typed errors unchanged.
    """
    from app.persistence.projects_repository import get_project_by_id
    from app.services.project_library_service import _is_canonical_reference

    source = get_project_by_id(source_reference_id)
    if (source is not None and _is_canonical_reference(source)
            and getattr(source, "template_source", None) in CLONEABLE_SEED_TEMPLATE_SOURCES):
        template_source = source.template_source
        reference = get_reference_by_template_source(template_source)
        if reference is not None and reference.project_id == source.project_id:
            name = (requested_name or "").strip()
            if not name:
                name = source.project_name.replace(" Reference", " Working Copy")
                if "Working Copy" not in name:
                    name = f"{source.project_name} Working Copy"
            capacity = float(_reference_inputs(template_source).technical.capacity_mw)
            return create_reference_seeded_project(
                user_id=user_id, template_source=template_source,
                requested_name=name, capacity_mw=capacity)
    return _pls.create_working_copy(
        user_id=user_id, source_reference_id=source_reference_id,
        requested_name=requested_name)


def create_reference_seeded_project(
    *, user_id: str, template_source: str, requested_name: str, capacity_mw: float,
    country_market: str | None = None,
):
    """Clone and scale a canonical cloneable reference (see ``_create_reference_seeded_project``)."""
    return _create_reference_seeded_project(
        user_id=user_id, template_source=template_source, requested_name=requested_name, capacity_mw=capacity_mw,
        country_market=country_market)[0]


def create_reference_seeded_project_once(
    *, user_id: str, template_source: str, requested_name: str, capacity_mw: float,
    country_market: str | None = None, create_request_id: str, purpose: str = "",
):
    """Idempotent create keyed on ``(user_id, create_request_id)``; returns ``(record, outcome)``.

    The request identity is committed by the same INSERT that creates the project row and is unique per user in the database, so
    one request id creates at most one project across any number of workers.  ``outcome``: ``created`` | ``replayed`` (finished
    earlier) | ``in_progress`` (another worker is creating it, or it was interrupted less than the lease ago — nothing is written)
    | ``abandoned`` (an interrupted create was archived; the id stays consumed).  A different set of inputs under one id raises
    :class:`app.services.project_library_service.CreateRequestConflict`.  The project becomes ``COMPLETE`` only inside the transaction
    that writes its CAPEX/OPEX seed lines, so a finished request is never a partially seeded project.
    """
    import hashlib

    digest = hashlib.sha256(json.dumps(
        [template_source, requested_name.strip(), float(capacity_mw), (country_market or "").strip().upper()],
        separators=(",", ":")).encode("utf-8")).hexdigest()[:32]
    return _create_reference_seeded_project(
        user_id=user_id, template_source=template_source, requested_name=requested_name, capacity_mw=capacity_mw,
        country_market=country_market,
        create_request={"request_id": create_request_id, "params_digest": digest, "purpose": purpose})


def _create_reference_seeded_project(
    *, user_id: str, template_source: str, requested_name: str, capacity_mw: float,
    country_market: str | None = None, create_request: dict | None = None,
):
    """Clone and scale a canonical cloneable reference into a working copy.

    ``country_market`` is real project-location metadata selected from the
    canonical country catalogue.  It is normalised to the canonical code and
    persisted in the working-copy snapshot together with the single
    Generic-Tax-Template provenance label — country-specific tax rules do
    not exist; tax authority is unchanged by country selection.
    """
    if template_source not in CLONEABLE_SEED_TEMPLATE_SOURCES:
        raise ValueError(
            "Reference-driven creation supports Solar, Wind, Data Center and EV Charging only."
        )
    if not requested_name.strip():
        raise ValueError("Project name is required.")
    if capacity_mw <= 0:
        raise ValueError("Capacity must be greater than zero MW.")

    ensure_reference_models()
    reference = get_reference_by_template_source(template_source)
    if reference is None:
        raise RuntimeError(f"Canonical reference {template_source!r} is unavailable.")
    pi = _reference_inputs(template_source)
    reference_capacity = float(pi.technical.capacity_mw)
    ratio = float(capacity_mw) / reference_capacity
    if create_request is None:
        # An unkeyed caller (library clone, legacy /projects/create) still gets the atomic lifecycle: a server-generated request
        # identity makes the project CREATING until its seed lines and the COMPLETE flag commit together, so an interrupted seed
        # can never leave a live, partially seeded working copy.  A fresh id per call is NOT cross-request idempotency: an
        # ambiguous HTTP retry of an unkeyed form can still create a second (complete) project.
        import uuid

        create_request = {"request_id": "server-" + uuid.uuid4().hex, "params_digest": "", "purpose": "unkeyed-server-generated"}
        server_generated = True
    else:
        server_generated = False
    record, outcome = _pls._create_working_copy(user_id, reference.project_id, requested_name.strip(), create_request)
    if outcome != "created":
        return record, outcome
    ws = get_workspace_state(user_id, record.project_id)
    if ws is None:
        raise RuntimeError("Working-copy workspace was not initialized.")

    snapshot = dict(ws.draft_snapshot)
    snapshot.update({
        "capacity_mw": f"{float(capacity_mw):.12g}",
        "operating_hours_p90_10y": pi.technical.operating_hours_p90_10y,
        "operating_hours_p99_1y": pi.technical.operating_hours_p99_1y,
        "rev_co2_enabled": bool(pi.revenue.co2_enabled),
        "rev_co2_price_eur_mwh": float(pi.revenue.co2_certificate_price_eur_per_mwh),
        "total_capex_keur": _scaled(pi.capex.total_capex, ratio),
        "opex_y1_keur": _scaled(sum(float(x.y1_amount_keur) for x in pi.opex), ratio),
        "_reference_seed_profile": _seed_profile(template_source, reference, capacity_mw, pi),
    })
    # Country = project-location metadata only.  Every country resolves to
    # the SAME Generic Tax Template (provenance persisted alongside); no
    # tariff, merchant curve, inflation, power price or tax rate changes.
    if country_market is not None and str(country_market).strip():
        from app.workbook.country_options import (
            GENERIC_TAX_TEMPLATE_LABEL, normalize_country_code,
        )
        snapshot["country_market"] = normalize_country_code(str(country_market))
        snapshot["tax_template"] = GENERIC_TAX_TEMPLATE_LABEL
    if template_source == "generic_data_center_reference":
        # Data Center drivers are part of the seeded working-copy authority:
        # the runtime adapter derives revenue, the occupancy ramp and the
        # B.08 power expenses from these keys at every model resolution.
        from app.data_center_authority import dc_driver_snapshot_values
        snapshot.update(dc_driver_snapshot_values(GENERIC_DATA_CENTER_REFERENCE_DRIVERS))
        snapshot["opex_power_expenses_y1_keur"] = f"{float(pi.opex[-1].y1_amount_keur) * ratio:.12g}"
    if template_source == "generic_ev_charging_reference":
        # EV Charging drivers are part of the seeded working-copy authority:
        # the runtime adapter derives the charging-revenue calendar schedule
        # and the derived B.08 electricity OpexItem from these keys at every
        # model resolution.
        from app.ev_charging_economics import (
            GENERIC_EV_CHARGING_REFERENCE_DRIVERS,
            ev_driver_snapshot_values,
        )
        snapshot.update(ev_driver_snapshot_values(GENERIC_EV_CHARGING_REFERENCE_DRIVERS))
    # FINCO45B (B1): a NEW ordinary Solar/Wind project is created under OD-TIME-01/v1 (explicit, persisted version).
    from app.services.new_project_calendar import stamp_new_project_date_authority
    snapshot = stamp_new_project_date_authority(snapshot, template_source=template_source,
                                                names=(requested_name, record.project_code, record.project_name))
    update_project_record(
        user_id=user_id,
        project_code=record.project_code,
        baseline_snapshot=snapshot,
    )
    save_workspace_state(
        user_id=user_id,
        project_id=record.project_id,
        project_code=record.project_code,
        draft_snapshot=snapshot,
        saved_snapshot=snapshot,
        dirty=False,
        governance_state=record.governance_state,
        replay_metadata={"reference_seed_version": 3, "reference_project_id": reference.project_id,
                         "detail_catalog_authority": PUBLIC_GENERIC_DETAIL_V1},
    )

    profile = snapshot["_reference_seed_profile"]
    with get_cursor() as cur:
        if create_request is not None:
            cur.execute("BEGIN IMMEDIATE")      # seed lines + the COMPLETE flag land together or not at all
        technology = _TECHNOLOGY_BY_TEMPLATE_SOURCE.get(template_source)
        if technology is None:
            raise ValueError(f"Unsupported seed technology for {template_source!r}.")
        for field_name, seed in profile["capex_items"].items():
            amount = float(seed["reference_amount_keur"])
            children = capex_children(technology, seed["owner_category_code"])
            for child_index, (child, child_amount) in enumerate(allocate_parent_amount(amount, children)):
                create_capex_line(
                    cur,
                    project_id=record.project_id,
                    parent_category_code=seed["owner_category_code"],
                    business_code=child.code,
                    label=child.label,
                    amount_keur=child_amount * ratio,
                    source="reference_seed",
                    comments="Public generic detail; edit to override.",
                    replay_metadata={
                        "reference_seed": True,
                        # Retain the historical canonical_field contract for the
                        # owning first child; subsequent children have their own
                        # stable identity and carry canonical_parent_field.
                        "canonical_field": field_name if child_index == 0 else f"{field_name}:{child.code}",
                        "canonical_parent_field": field_name,
                        "canonical_key": f"{field_name}:{child.code}",
                        "owner_category_code": seed["owner_category_code"],
                        "canonical_label": seed["canonical_label"],
                        "reference_amount_keur": child_amount,
                        "reference_capacity_mw": reference_capacity,
                        "unit_rate_keur_per_mw": child_amount / reference_capacity,
                        "scaling_mode": ScalingMode.PER_MW.value,
                        "detail_catalog_authority": PUBLIC_GENERIC_DETAIL_V1,
                        "detail_code": child.code,
                        "allocation_weight": float(child.weight),
                    },
                )
        for canonical_key, seed in profile["opex_items"].items():
            group = _OPEX_GROUP_BY_REFERENCE_NAME.get(canonical_key)
            if group is None:
                continue
            amount = float(seed["reference_amount_keur"])
            for child, child_amount in allocate_parent_amount(amount, opex_children(group, technology)):
                create_opex_line(
                    cur,
                    project_id=record.project_id,
                    parent_group_code=group,
                    business_code=child.code,
                    label=child.label,
                    amount_keur=child_amount * ratio,
                    inflation_pct=float(seed["annual_inflation"]) * 100,
                    source="reference_seed",
                    comments="Public generic detail; edit to override.",
                    replay_metadata={
                        "reference_seed": True,
                        # Parent identity remains stable across every child so
                        # the materializer removes the canonical OPEX parent
                        # exactly once.  The child identity is separate and
                        # immutable; an editable label is never either key.
                        "canonical_key": canonical_key,
                        "canonical_parent_key": canonical_key,
                        "detail_canonical_key": f"{canonical_key}:{child.code}",
                        "canonical_label": seed["canonical_label"],
                        "reference_amount_keur": child_amount,
                        "reference_capacity_mw": reference_capacity,
                        "unit_rate_keur_per_mw": child_amount / reference_capacity,
                        "annual_inflation": seed["annual_inflation"],
                        "scaling_mode": ScalingMode.PER_MW.value,
                        "detail_catalog_authority": PUBLIC_GENERIC_DETAIL_V1,
                        "detail_code": child.code,
                        "allocation_weight": float(child.weight),
                    },
                )
        if create_request is not None:
            # A caller-keyed request stays on the row as COMPLETE (its id is the replay key). A server-generated request (unkeyed callers) has no
            # replay meaning: the same statement that commits the seed lines removes the whole marker, so a finished unkeyed project is
            # byte-for-byte what the legacy unkeyed path produced (no create_request metadata), while an interrupted one stays CREATING (hidden).
            finish = ("json_remove(replay_metadata_json, '$.create_request')" if server_generated
                      else "json_set(replay_metadata_json, '$.create_request.state', 'COMPLETE')")
            cur.execute(
                f"UPDATE projects SET replay_metadata_json={finish} "
                "WHERE project_id=? AND json_extract(replay_metadata_json, '$.create_request.state')='CREATING'",
                (record.project_id,))
            if cur.rowcount != 1:       # abandoned meanwhile: roll the seed lines back rather than complete an archived project
                raise RuntimeError("The create request is no longer in progress; the seed was rolled back.")
            cur.execute("COMMIT")
    if create_request is not None:
        from app.persistence.projects_repository import find_project_by_create_request, get_project_by_id

        record = ((get_project_by_id(record.project_id) if server_generated
                   else find_project_by_create_request(user_id, create_request["request_id"])) or record)
    return record, "created"


STORAGE_TEMPLATE_SOURCE = "generic_storage_reference"


def _storage_reference_capacity() -> float:
    """Discharge MW of the canonical Storage reference (the PER_MW scaling base)."""
    from app.project_factories import create_generic_storage_reference

    return float(create_generic_storage_reference().technical.capacity_mw)


def create_storage_project_once(
    *, user_id: str, requested_name: str, capacity_mw: float, country_market: str, create_request_id: str, purpose: str = "",
):
    """Idempotent create of a NEW user-owned standalone Storage project (same lifecycle as ``..._seeded_project_once``).

    Released only while the literal ``bess_config.ACTIVATION_ENABLED`` switch is True; otherwise a typed refusal before any
    write. The protected reference is only the factory source of the generic starting snapshot: it is never run, mutated or
    returned. ``capacity_mw`` is the declared discharge power: the generic reference CAPEX/OPEX totals are scaled PER_MW exactly as for
    the other verticals (visible, editable starting figures). No battery, dispatch or price value is chosen here: the native contract
    does not exist until the owner explicitly Saves it, and Run stays refused until then. Returns ``(record, outcome)`` like the siblings.
    """
    import hashlib

    from app.workbook import bess_config

    if not bess_config.ACTIVATION_ENABLED:
        raise ValueError("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED")
    if not requested_name.strip():
        raise ValueError("Project name is required.")
    if not (isinstance(capacity_mw, (int, float)) and math.isfinite(capacity_mw) and capacity_mw > 0):
        raise ValueError("Capacity must be greater than zero MW.")
    ensure_reference_models()
    reference = get_reference_by_template_source(STORAGE_TEMPLATE_SOURCE)
    if reference is None:
        raise RuntimeError(f"Canonical reference {STORAGE_TEMPLATE_SOURCE!r} is unavailable.")
    digest = hashlib.sha256(json.dumps(
        [STORAGE_TEMPLATE_SOURCE, requested_name.strip(), float(capacity_mw), (country_market or "").strip().upper()],
        separators=(",", ":")).encode("utf-8")).hexdigest()[:32]
    record, outcome = _pls._create_working_copy(
        user_id, reference.project_id, requested_name.strip(),
        {"request_id": create_request_id, "params_digest": digest, "purpose": purpose})
    if outcome != "created":
        return record, outcome
    ws = get_workspace_state(user_id, record.project_id)
    if ws is None:
        raise RuntimeError("Working-copy workspace was not initialized.")
    snapshot = dict(ws.draft_snapshot)
    reference_capacity = float(_storage_reference_capacity())
    ratio = float(capacity_mw) / reference_capacity
    snapshot["capacity_mw"] = f"{float(capacity_mw):.12g}"
    for key in ("total_capex_keur", "opex_y1_keur"):
        if snapshot.get(key) not in (None, ""):
            snapshot[key] = _scaled(snapshot[key], ratio)
    from app.workbook.country_options import GENERIC_TAX_TEMPLATE_LABEL, normalize_country_code
    snapshot["country_market"] = normalize_country_code(str(country_market))
    snapshot["tax_template"] = GENERIC_TAX_TEMPLATE_LABEL
    update_project_record(user_id=user_id, project_code=record.project_code, baseline_snapshot=snapshot)
    save_workspace_state(user_id=user_id, project_id=record.project_id, project_code=record.project_code,
                         draft_snapshot=snapshot, saved_snapshot=snapshot, dirty=False,
                         governance_state=record.governance_state,
                         replay_metadata={"storage_creator_version": 1, "reference_project_id": reference.project_id})
    with get_cursor() as cur:
        cur.execute("BEGIN IMMEDIATE")
        cur.execute("UPDATE projects SET replay_metadata_json=json_set(replay_metadata_json, '$.create_request.state', 'COMPLETE') "
                    "WHERE project_id=? AND json_extract(replay_metadata_json, '$.create_request.state')='CREATING'",
                    (record.project_id,))
        if cur.rowcount != 1:
            raise RuntimeError("The create request is no longer in progress.")
        cur.execute("COMMIT")
    from app.persistence.projects_repository import find_project_by_create_request
    return find_project_by_create_request(user_id, create_request_id) or record, "created"


def restore_reference_seed_technical_authority(inputs: Any, snapshot: dict[str, Any]) -> Any:
    """Restore typed P90/P99 values after the generic snapshot resolver.

    The generic resolver derives P90/P99 whenever capacity or P50 is present.
    Reference-driven working copies instead carry those values from the
    canonical reference.  Explicit later snapshot edits still win.
    """
    profile = _resolve_seed_profile(snapshot)
    if profile is None:
        return inputs
    technical_seed = profile.get("technical_inputs")
    if not isinstance(technical_seed, dict):
        return inputs
    from dataclasses import replace

    p90 = snapshot.get(
        "operating_hours_p90_10y", technical_seed.get("operating_hours_p90_10y")
    )
    p99 = snapshot.get(
        "operating_hours_p99_1y", technical_seed.get("operating_hours_p99_1y")
    )
    return replace(
        inputs,
        technical=replace(
            inputs.technical,
            operating_hours_p90_10y=float(p90) if p90 not in (None, "") else None,
            operating_hours_p99_1y=float(p99) if p99 not in (None, "") else None,
        ),
    )


def _resolve_seed_profile(snapshot: dict) -> "dict | None":
    """Return the ``_reference_seed_profile`` from a workspace snapshot as a dict.

    Handles two storage forms:
    - dict: stored before any CAS update (initial seed)
    - JSON string: stored after a CAS round-trip through ProjectInputSet
      (from_snapshot serialises dict values with json.dumps so they
      survive the snapshot_origin str-normalisation pass intact)
    """
    profile = snapshot.get("_reference_seed_profile")
    if isinstance(profile, dict):
        return profile
    if isinstance(profile, str) and profile:
        try:
            parsed = json.loads(profile)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, KeyError):
            pass
    return None


class NonFiniteDerivedAmountError(ValueError):
    """A capacity rescale would produce a non-finite derived amount (overflow to Infinity / NaN).

    Raised before anything is committed.  It is a numerical-representability refusal, not an
    economic limit: no maximum capacity is defined or implied.
    """


def _require_finite(value: float, what: str) -> float:
    if not math.isfinite(value):
        raise NonFiniteDerivedAmountError(
            f"Capacity cannot be applied: the derived {what} would exceed the representable numeric range. "
            "Nothing was changed."
        )
    return value


def _apply_capacity_rescale(cur, *, record, snapshot: dict, profile: dict, capacity_mw: float):
    """Rewrite the untouched PER_MW seed sub-lines through ``cur`` and return the reconciled totals.

    Transaction control belongs to the caller: this function never begins, commits or rolls back.  Every
    derived amount is checked for finiteness here, so any caller (the standalone transaction, the dry run and
    the capacity Save's single transaction) enforces the same rule on the state it is actually writing.
    Returns ``(reconciled_capex_total, reconciled_opex_total, power_y1)``; ``snapshot`` is the draft read inside
    the caller's transaction (EV / Data Center drivers are resolved from it, never from an earlier copy).
    """
    opex_items = profile.get("opex_items", {})
    power_y1 = None
    cur.execute(
        "SELECT sub_line_id, replay_metadata_json FROM capex_sub_lines "
        "WHERE project_id=? AND is_active=1 AND source='reference_seed'",
        (record.project_id,),
    )
    for row in cur.fetchall():
        metadata = json.loads(row["replay_metadata_json"] or "{}")
        rate = metadata.get("unit_rate_keur_per_mw")
        if rate is not None and metadata.get("scaling_mode") == ScalingMode.PER_MW.value:
            amount = _require_finite(float(rate) * capacity_mw, "CAPEX line amount")
            cur.execute(
                "UPDATE capex_sub_lines SET amount_keur=?, updated_at=datetime('now') "
                "WHERE project_id=? AND sub_line_id=?",
                (amount, record.project_id, row["sub_line_id"]),
            )
    cur.execute(
        "SELECT sub_line_id, replay_metadata_json FROM opex_sub_lines "
        "WHERE project_id=? AND is_active=1 AND source='reference_seed'",
        (record.project_id,),
    )
    for row in cur.fetchall():
        metadata = json.loads(row["replay_metadata_json"] or "{}")
        canonical_key = metadata.get("canonical_key")
        seed = opex_items.get(canonical_key, {})
        rate = metadata.get("unit_rate_keur_per_mw", seed.get("unit_rate_keur_per_mw"))
        if rate is not None and metadata.get("scaling_mode") == ScalingMode.PER_MW.value:
            amount = _require_finite(float(rate) * capacity_mw, "OPEX line amount")
            cur.execute(
                "UPDATE opex_sub_lines SET amount_keur=?, updated_at=datetime('now') "
                "WHERE project_id=? AND sub_line_id=?",
                (amount, record.project_id, row["sub_line_id"]),
            )
    cur.execute(
        "SELECT COALESCE(SUM(amount_keur), 0) AS total FROM capex_sub_lines "
        "WHERE project_id=? AND is_active=1",
        (record.project_id,),
    )
    reconciled_capex_total = _require_finite(float(cur.fetchone()["total"]), "total CAPEX")
    cur.execute(
        "SELECT COALESCE(SUM(amount_keur), 0) AS total FROM opex_sub_lines "
        "WHERE project_id=? AND is_active=1",
        (record.project_id,),
    )
    reconciled_opex_total = _require_finite(float(cur.fetchone()["total"]), "total OPEX")
    # EV Charging: the derived B.08 electricity line is a factory item
    # (never a seeded sub-line) that scales exactly with capacity; add its
    # driver-derived Y1 amount so the reconciled snapshot total includes it.
    # Current persisted EV drivers are the authority — user edits to
    # charging efficiency or electricity price survive the capacity change.
    if record.template_source == "generic_ev_charging_reference":
        reconciled_opex_total += _require_finite(
            _ev_b08_from_snapshot(dict(snapshot), float(capacity_mw)), "EV electricity OPEX")
        _require_finite(reconciled_opex_total, "total OPEX")
    if record.template_source == "generic_data_center_reference":
        # B.08 power expenses are DERIVED, not PER_MW: recompute the Y1
        # power amount and the OPEX total from the Data Center authority.
        # Correction A: the CURRENT persisted drivers are the authority —
        # resolve them from the existing draft snapshot so user edits to
        # occupancy/PUE/electricity price survive the capacity change.
        # Driver snapshot keys are never overwritten here.
        from app.data_center_authority import drivers_from_snapshot
        drivers = drivers_from_snapshot(dict(snapshot))
        power_y1 = _require_finite(annual_power_cost_keur(
            capacity_mw=capacity_mw,
            occupancy=drivers.occupancy_y1,
            pue=drivers.pue,
            electricity_price_eur_mwh=drivers.electricity_price_eur_mwh,
        ), "Data Center power OPEX")
        _require_finite(reconciled_opex_total + power_y1, "total OPEX")
    _require_finite(float(f"{capacity_mw:.12g}"), "capacity")
    _require_finite(float(f"{reconciled_capex_total:.12g}"), "total CAPEX")
    _require_finite(float(f"{reconciled_opex_total + (power_y1 or 0.0):.12g}"), "total OPEX")
    return reconciled_capex_total, reconciled_opex_total, power_y1


def _reconciled_capacity_snapshot(snapshot: dict, profile: dict, record, capacity_mw: float,
                                  capex_total: float, opex_total: float, power_y1) -> dict:
    """Pure: the draft snapshot after a capacity rescale (capacity, reconciled totals, seed profile)."""
    out = dict(snapshot)
    out["capacity_mw"] = f"{capacity_mw:.12g}"
    out["total_capex_keur"] = f"{capex_total:.12g}"
    if record.template_source == "generic_data_center_reference":
        out["opex_power_expenses_y1_keur"] = f"{power_y1:.12g}"
        out["opex_y1_keur"] = f"{opex_total + power_y1:.12g}"
    else:
        out["opex_y1_keur"] = f"{opex_total:.12g}"
    profile = dict(profile)
    profile["seed_capacity_mw"] = capacity_mw
    if profile.get("data_center") is not None:
        profile["data_center"] = dict(profile["data_center"])
        profile["data_center"]["seed_capacity_mw"] = capacity_mw
    out["_reference_seed_profile"] = profile
    return out


def rescale_snapshot_in_transaction(cur, *, project_record, snapshot: dict, capacity_mw: float) -> dict:
    """Capacity rescale inside the CALLER's open transaction (the single-transaction capacity Save).

    Uses the caller's cursor/connection only (no new connection: the caller holds the exclusive lock), never
    begins/commits/rolls back, and builds the reconciled snapshot from ``snapshot`` — the draft read inside that
    same transaction.  Raises ``NonFiniteDerivedAmountError`` so the caller rolls the WHOLE Save back.  A project
    that is not a cloneable reference seed (or carries no seed profile) is returned unchanged, exactly as the
    standalone rescale returns without writing.
    """
    if project_record is None or project_record.template_source not in CLONEABLE_SEED_TEMPLATE_SOURCES:
        return snapshot
    profile = _resolve_seed_profile(snapshot)
    if profile is None:
        return snapshot
    _require_finite(float(capacity_mw), "capacity")
    capex_total, opex_total, power_y1 = _apply_capacity_rescale(
        cur, record=project_record, snapshot=snapshot, profile=profile, capacity_mw=capacity_mw)
    return _reconciled_capacity_snapshot(snapshot, profile, project_record, capacity_mw, capex_total, opex_total, power_y1)


def rescale_reference_seeded_project(*, user_id: str, project_code: str, capacity_mw: float,
                                     _dry_run: bool = False) -> None:
    """Rescale only untouched PER_MW seed lines after a capacity edit (standalone transaction).

    Rows whose ``source`` changed to ``user_override`` are intentionally left
    alone.  The reference unit rates in the stored seed metadata remain the
    authority; no new formula or market assumption is introduced here.

    The user-visible capacity Save does NOT use this function for its writes: it uses
    ``rescale_snapshot_in_transaction`` inside ``v2_atomic_draft_update`` so the capacity, the sub-lines and the
    reconciled snapshot commit or roll back as ONE unit.  This standalone form remains for other callers and as
    the rolled-back dry run (``_dry_run``) behind ``preflight_capacity_rescale``.
    """
    from app.persistence.projects_repository import get_project_by_code

    record = get_project_by_code(user_id, project_code)
    if record is None or record.template_source not in CLONEABLE_SEED_TEMPLATE_SOURCES:
        return
    ws = get_workspace_state(user_id, record.project_id)
    if ws is None:
        return
    profile = _resolve_seed_profile(ws.draft_snapshot)
    if profile is None:
        return
    _require_finite(float(capacity_mw), "capacity")
    # The shared connection is autocommit (isolation_level=None): without an explicit transaction every
    # UPDATE would commit on its own and an exception could not undo it.  BEGIN IMMEDIATE makes the line
    # updates and both reconciling sums one atomic unit; a failed finiteness check (or a dry run) ROLLBACKs.
    from app.persistence.db import get_connection
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("BEGIN IMMEDIATE")
        totals = _apply_capacity_rescale(
            cur, record=record, snapshot=dict(ws.draft_snapshot), profile=profile, capacity_mw=capacity_mw)
        cur.execute("ROLLBACK" if _dry_run else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        cur.close()
        conn.close()
    if _dry_run:
        return
    snapshot = _reconciled_capacity_snapshot(dict(ws.draft_snapshot), profile, record, capacity_mw, *totals)
    save_workspace_state(
        user_id=user_id,
        project_id=record.project_id,
        project_code=record.project_code,
        draft_snapshot=snapshot,
        saved_snapshot=ws.saved_snapshot,
        dirty=True,
        governance_state=ws.governance_state,
        replay_metadata=ws.replay_metadata,
    )


def preflight_capacity_rescale(*, user_id: str, project_code: str, capacity_mw: float) -> None:
    """Dry-run of the capacity rescale: raises ``NonFiniteDerivedAmountError`` or returns, never writes."""
    rescale_reference_seeded_project(
        user_id=user_id, project_code=project_code, capacity_mw=capacity_mw, _dry_run=True)


# ── Public read-only helpers (A3 Model Reference API) ─────────────────────────
# These expose pure canonical helpers for external read-only callers.

def get_reference_inputs(template_source: str):
    """Return canonical ProjectInputs for a reference template (read-only, no DB)."""
    return _reference_inputs(template_source)


def canonical_capex_reference_items(pi) -> dict:
    """Return canonical CAPEX items dict for a reference ProjectInputs (read-only)."""
    return _canonical_capex_items(pi)


def canonical_opex_reference_items(pi) -> dict:
    """Return enriched OPEX items with group_code for a reference ProjectInputs (read-only)."""
    raw = _canonical_opex_items(pi)
    enriched = {}
    for key, item in raw.items():
        e = dict(item)
        e["group_code"] = _OPEX_GROUP_BY_REFERENCE_NAME.get(key)
        e["label"] = e.get("canonical_label", key)
        e["annual_inflation_rate"] = e.pop("annual_inflation", None)
        enriched[key] = e
    return enriched


def build_reference_scaling_preview(template_source: str, capacity_mw: float) -> dict:
    """Return pure deterministic scaling preview for a canonical reference at requested capacity.

    Uses the same PER_MW unit-rate authority as create_reference_seeded_project().
    Pure function: no DB calls, no engine execution, no state mutation.
    """
    pi = _reference_inputs(template_source)
    reference_capacity = float(pi.technical.capacity_mw)
    ratio = capacity_mw / reference_capacity

    capex_raw = _canonical_capex_items(pi)
    opex_raw = canonical_opex_reference_items(pi)

    capex_items = []
    for item in capex_raw.values():
        rate = float(item["unit_rate_keur_per_mw"])
        capex_items.append({
            "canonical_field": item["canonical_field"],
            "owner_category_code": item["owner_category_code"],
            "canonical_label": item["canonical_label"],
            "scaling_mode": item["scaling_mode"],
            "reference_amount_keur": float(item["reference_amount_keur"]),
            "unit_rate_keur_per_mw": rate,
            "scaled_amount_keur": rate * capacity_mw,
        })

    opex_items = []
    for item in opex_raw.values():
        rate = float(item["unit_rate_keur_per_mw"])
        opex_items.append({
            "canonical_key": item["canonical_key"],
            "group_code": item.get("group_code"),
            "label": item["label"],
            "scaling_mode": item["scaling_mode"],
            "annual_inflation_rate": item.get("annual_inflation_rate"),
            "reference_amount_keur": float(item["reference_amount_keur"]),
            "unit_rate_keur_per_mw": rate,
            "scaled_amount_keur": rate * capacity_mw,
        })

    reference_total_capex = float(pi.capex.total_capex)
    scaled_total_capex = reference_total_capex * ratio
    reference_seedable_capex = sum(it["reference_amount_keur"] for it in capex_items)
    scaled_seedable_capex = sum(it["scaled_amount_keur"] for it in capex_items)

    reference_opex_y1 = sum(float(x.y1_amount_keur) for x in pi.opex)
    scaled_opex_y1 = reference_opex_y1 * ratio
    reference_seedable_opex = sum(it["reference_amount_keur"] for it in opex_items)
    scaled_seedable_opex = sum(it["scaled_amount_keur"] for it in opex_items)

    if template_source == "generic_data_center_reference":
        # Correction A: the Data Center OPEX Y1 summary is non-power PER_MW
        # plus the DERIVED B.08 power amount at the requested capacity (B.08
        # is never PER_MW-scaled).  Expose the derived item explicitly so the
        # A4 preview and the A5 run share the same Y1 OPEX semantics.
        from app.data_center_authority import (
            GENERIC_DATA_CENTER_REFERENCE_DRIVERS as _dc_drivers,
            annual_power_cost_keur,
        )
        _ref_power_y1 = annual_power_cost_keur(
            capacity_mw=reference_capacity,
            occupancy=_dc_drivers.occupancy_y1,
            pue=_dc_drivers.pue,
            electricity_price_eur_mwh=_dc_drivers.electricity_price_eur_mwh,
        )
        _scaled_power_y1 = annual_power_cost_keur(
            capacity_mw=capacity_mw,
            occupancy=_dc_drivers.occupancy_y1,
            pue=_dc_drivers.pue,
            electricity_price_eur_mwh=_dc_drivers.electricity_price_eur_mwh,
        )
        scaled_opex_y1 = scaled_seedable_opex + _scaled_power_y1
        opex_items.append({
            "canonical_key": "Power Expenses",
            "group_code": "B.08",
            "label": "Power Expenses (derived from IT MW × occupancy × PUE × 8,760 × EUR/MWh)",
            "scaling_mode": "DERIVED",
            "annual_inflation_rate": 0.0,
            "reference_amount_keur": _ref_power_y1,
            "unit_rate_keur_per_mw": None,
            "scaled_amount_keur": _scaled_power_y1,
        })

    return {
        "reference_capacity_mw": reference_capacity,
        "requested_capacity_mw": capacity_mw,
        "ratio": ratio,
        "reference_total_capex_keur": reference_total_capex,
        "scaled_total_capex_keur": scaled_total_capex,
        "reference_seedable_capex_keur": reference_seedable_capex,
        "scaled_seedable_capex_keur": scaled_seedable_capex,
        "capex_items": capex_items,
        "reference_opex_y1_keur": reference_opex_y1,
        "scaled_opex_y1_keur": scaled_opex_y1,
        "reference_seedable_opex_y1_keur": reference_seedable_opex,
        "scaled_seedable_opex_y1_keur": scaled_seedable_opex,
        "opex_items": opex_items,
    }


def reset_reference_seeded_lines(*, user_id: str, project_code: str) -> None:
    """Restore all overridden seed rows to their canonical per-MW values."""
    from app.persistence.projects_repository import get_project_by_code

    record = get_project_by_code(user_id, project_code)
    if record is None:
        raise ValueError("Project not found.")
    ws = get_workspace_state(user_id, record.project_id)
    profile = _resolve_seed_profile(ws.draft_snapshot) if ws else None
    if not isinstance(profile, dict):
        raise ValueError("Project has no reference seed profile.")
    capacity = float(ws.draft_snapshot["capacity_mw"])
    opex_items = profile.get("opex_items", {})
    reconciled_capex_total = None
    reconciled_opex_total = None
    with get_cursor() as cur:
        cur.execute(
            "SELECT sub_line_id, replay_metadata_json FROM capex_sub_lines "
            "WHERE project_id=? AND is_active=1 AND source='user_override'",
            (record.project_id,),
        )
        for row in cur.fetchall():
            metadata = json.loads(row["replay_metadata_json"] or "{}")
            rate = metadata.get("unit_rate_keur_per_mw")
            if metadata.get("reference_seed") is True and rate is not None:
                cur.execute(
                    "UPDATE capex_sub_lines SET amount_keur=?, source='reference_seed', updated_at=datetime('now') "
                    "WHERE sub_line_id=?",
                    (float(rate) * capacity, row["sub_line_id"]),
                )
        cur.execute(
            "SELECT sub_line_id, replay_metadata_json FROM opex_sub_lines "
            "WHERE project_id=? AND is_active=1 AND source='user_override'",
            (record.project_id,),
        )
        for row in cur.fetchall():
            metadata = json.loads(row["replay_metadata_json"] or "{}")
            canonical_key = metadata.get("canonical_key")
            seed = opex_items.get(canonical_key, {})
            rate = metadata.get("unit_rate_keur_per_mw", seed.get("unit_rate_keur_per_mw"))
            if rate is not None:
                cur.execute(
                    "UPDATE opex_sub_lines SET amount_keur=?, inflation_pct=?, "
                    "source='reference_seed', updated_at=datetime('now') "
                    "WHERE sub_line_id=?",
                    (
                        float(rate) * capacity,
                        float(metadata.get("annual_inflation", seed.get("annual_inflation", 0))) * 100,
                        row["sub_line_id"],
                    ),
                )
        cur.execute(
            "SELECT COALESCE(SUM(amount_keur), 0) AS total FROM capex_sub_lines "
            "WHERE project_id=? AND is_active=1",
            (record.project_id,),
        )
        reconciled_capex_total = float(cur.fetchone()["total"])
        cur.execute(
            "SELECT COALESCE(SUM(amount_keur), 0) AS total FROM opex_sub_lines "
            "WHERE project_id=? AND is_active=1",
            (record.project_id,),
        )
        reconciled_opex_total = float(cur.fetchone()["total"])
        # EV Charging: the derived B.08 electricity line is a factory item
        # (never a seeded sub-line) that scales exactly with capacity; add its
        # driver-derived Y1 amount so the reconciled snapshot total includes it.
        # Current persisted EV drivers are the authority — user edits to
        # charging efficiency or electricity price survive the reset.
        if record.template_source == "generic_ev_charging_reference":
            reconciled_opex_total += _ev_b08_from_snapshot(dict(ws.draft_snapshot), float(capacity))
    refreshed_snapshot = dict(ws.draft_snapshot)
    refreshed_snapshot["total_capex_keur"] = f"{reconciled_capex_total:.12g}"
    if record.template_source == "generic_data_center_reference":
        # Correction A: B.08 is DERIVED with no persisted sub-line; the reset
        # must not drop it from the OPEX summary.  Recompute it from the
        # CURRENT capacity + CURRENT persisted driver authority (user driver
        # edits are preserved; only seed OPEX lines are reset).
        from app.data_center_authority import drivers_from_snapshot
        _dc_drivers = drivers_from_snapshot(dict(ws.draft_snapshot))
        _power_y1 = annual_power_cost_keur(
            capacity_mw=float(ws.draft_snapshot["capacity_mw"]),
            occupancy=_dc_drivers.occupancy_y1,
            pue=_dc_drivers.pue,
            electricity_price_eur_mwh=_dc_drivers.electricity_price_eur_mwh,
        )
        refreshed_snapshot["opex_power_expenses_y1_keur"] = f"{_power_y1:.12g}"
        refreshed_snapshot["opex_y1_keur"] = f"{reconciled_opex_total + _power_y1:.12g}"
    else:
        refreshed_snapshot["opex_y1_keur"] = f"{reconciled_opex_total:.12g}"
    save_workspace_state(
        user_id=user_id,
        project_id=record.project_id,
        project_code=record.project_code,
        draft_snapshot=refreshed_snapshot,
        saved_snapshot=ws.saved_snapshot,
        dirty=True,
        governance_state=ws.governance_state,
        replay_metadata=ws.replay_metadata,
    )
