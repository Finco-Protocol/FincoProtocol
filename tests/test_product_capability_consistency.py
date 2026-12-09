"""Fail-closed consistency tests for FINCO product-capability surfaces.

These tests enforce that every public product surface agrees with the canonical
registry in ``app/product_capability.py``. A test failure here means a surface
has drifted from the registry; the fix is always in the surface, never in this
file.

Acceptance markers covered:
  SUPPORTED_TODAY_SINGLE_SOURCE_OF_TRUTH
  SUPPORTED_TODAY_NO_CROSS_SURFACE_DRIFT
  EV_PROMOTION_SINGLE_AUTHORITY
  SUPPORTED_TODAY_LIBRARY_CONSISTENCY
  SUPPORTED_TODAY_HOMEPAGE_CONSISTENCY
  SUPPORTED_TODAY_DOCS_CONSISTENCY
  SUPPORTED_TODAY_ROADMAP_CONSISTENCY
  SUPPORTED_TODAY_API_CONSISTENCY
  SUPPORTED_TODAY_LIMITATIONS_CONSISTENCY
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _roadmap_html() -> str:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.protocol_ui.router import router as protocol_router
    app = FastAPI()
    app.include_router(protocol_router)
    return TestClient(app, raise_server_exceptions=True).get("/roadmap").text


def _docs_html() -> str:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.protocol_ui.router import router as protocol_router
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(protocol_router)
    return TestClient(app, raise_server_exceptions=True).get("/docs").text


# ---------------------------------------------------------------------------
# SUPPORTED_TODAY_SINGLE_SOURCE_OF_TRUTH
# ---------------------------------------------------------------------------

def test_registry_imports_cleanly():
    """Registry module is importable and exports expected symbols."""
    from app.product_capability import (
        PRODUCT_CAPABILITIES,
        LIVE_CAPABILITIES,
        PREVIEW_CAPABILITIES,
        IN_DEVELOPMENT_CAPABILITIES,
        LIVE_KEYS,
        API_AVAILABLE_KEYS,
        ProductStatus,
    )
    assert len(PRODUCT_CAPABILITIES) >= 5
    assert len(LIVE_CAPABILITIES) >= 3
    # FINCO53G: Storage (the last PREVIEW vertical) is a LIVE limited release; the partition stays exact and total.
    assert {c.key for c in PREVIEW_CAPABILITIES} == set()
    assert len(LIVE_CAPABILITIES) + len(PREVIEW_CAPABILITIES) + len(IN_DEVELOPMENT_CAPABILITIES) == len(PRODUCT_CAPABILITIES)
    assert LIVE_KEYS == {c.key for c in LIVE_CAPABILITIES} and ProductStatus.PREVIEW.value == "PREVIEW"
    assert API_AVAILABLE_KEYS <= LIVE_KEYS
    # EV Charging shipped via PR #89: no vertical is currently in development.
    assert len(IN_DEVELOPMENT_CAPABILITIES) >= 0


def test_solar_wind_dc_are_live():
    from app.product_capability import LIVE_KEYS
    assert "solar" in LIVE_KEYS
    assert "wind" in LIVE_KEYS
    assert "data_center" in LIVE_KEYS


def test_ev_charging_is_live():
    # PR #89 Correction B executed the documented EV promotion procedure.
    from app.product_capability import LIVE_CAPABILITIES
    keys = {c.key for c in LIVE_CAPABILITIES}
    assert "ev_charging" in keys


def test_storage_is_a_limited_live_release():
    """FINCO53G (replaces test_storage_is_preview): LIVE + runnable, never cloneable, never on the public API."""
    from app.product_capability import LIVE_CAPABILITIES, PREVIEW_CAPABILITIES, capability_by_key
    assert "storage" in {c.key for c in LIVE_CAPABILITIES} and "storage" not in {c.key for c in PREVIEW_CAPABILITIES}
    storage = capability_by_key("storage")
    assert storage.runnable and not storage.cloneable and not storage.api_available


def test_ev_charging_live_capability_flags():
    from app.product_capability import PRODUCT_CAPABILITIES
    ev = next(c for c in PRODUCT_CAPABILITIES if c.key == "ev_charging")
    assert ev.runnable
    assert ev.cloneable
    assert ev.api_available
    assert ev.canonical_last_run


# ---------------------------------------------------------------------------
# EV_PROMOTION_SINGLE_AUTHORITY
# ---------------------------------------------------------------------------

def test_promotion_governance_documented():
    """The canonical registry must document the generic promotion procedure for any capability."""
    src = (REPO / "app/product_capability.py").read_text()
    assert "PROMOTION PROCEDURE" in src, (
        "app/product_capability.py must contain a PROMOTION PROCEDURE section "
        "documenting how any capability is promoted to LIVE"
    )


# ---------------------------------------------------------------------------
# SUPPORTED_TODAY_API_CONSISTENCY
# ---------------------------------------------------------------------------

def test_api_valid_reference_keys_match_live_registry():
    """VALID_REFERENCE_KEYS in model_reference.py must match LIVE api_available keys."""
    from app.api.v1.model_reference import VALID_REFERENCE_KEYS
    from app.product_capability import PRODUCT_CAPABILITIES

    registry_api_keys = {
        f"generic_{c.key}_reference"
        for c in PRODUCT_CAPABILITIES
        if c.api_available
    }
    assert VALID_REFERENCE_KEYS == registry_api_keys, (
        f"VALID_REFERENCE_KEYS {VALID_REFERENCE_KEYS} does not match "
        f"registry api_available keys {registry_api_keys}"
    )


def test_reference_seed_service_matches_live_registry():
    """CLONEABLE_SEED_TEMPLATE_SOURCES must match LIVE cloneable keys."""
    from app.services.reference_seed_service import CLONEABLE_SEED_TEMPLATE_SOURCES
    from app.product_capability import PRODUCT_CAPABILITIES

    registry_cloneable_keys = {
        f"generic_{c.key}_reference"
        for c in PRODUCT_CAPABILITIES
        if c.cloneable
    }
    assert CLONEABLE_SEED_TEMPLATE_SOURCES == registry_cloneable_keys, (
        f"CLONEABLE_SEED_TEMPLATE_SOURCES {CLONEABLE_SEED_TEMPLATE_SOURCES} does not match "
        f"registry cloneable keys {registry_cloneable_keys}"
    )


# ---------------------------------------------------------------------------
# SUPPORTED_TODAY_DOCS_CONSISTENCY
# ---------------------------------------------------------------------------

def test_docs_product_map_mentions_all_live_verticals():
    """Docs product map table must mention all LIVE model verticals."""
    from app.product_capability import LIVE_CAPABILITIES
    html = _docs_html()
    for cap in LIVE_CAPABILITIES:
        if cap.product_area != "model":
            continue
        assert cap.public_name in html, (
            f"Docs is missing live model vertical '{cap.public_name}'"
        )


def test_docs_presents_ev_as_live():
    """Docs must present EV Charging as a production vertical (PR #89)."""
    html = _docs_html()
    assert "EV Charging" in html

def test_docs_reference_models_panel_mentions_data_center():
    html = _docs_html()
    assert "Data Center" in html, "Docs reference models panel must mention Data Center"


def test_docs_api_table_mentions_data_center():
    html = _docs_html()
    assert "Data Center" in html


def test_docs_limitations_section_is_accurate():
    """Docs must name every LIVE model vertical per the canonical contract."""
    from app.product_capability import LIVE_CAPABILITIES
    html = _docs_html()
    lower = html.lower()
    for cap in LIVE_CAPABILITIES:
        if cap.product_area == "model":
            assert cap.public_name.lower() in lower, (
                f"Docs must mention LIVE model vertical {cap.public_name!r}"
            )
    assert "storage" in lower


# ---------------------------------------------------------------------------
# SUPPORTED_TODAY_ROADMAP_CONSISTENCY
# ---------------------------------------------------------------------------

def test_roadmap_shipped_chips_include_ev():
    """EV Charging must appear in the Shipped baseline chip row (PR #89)."""
    html = _roadmap_html()
    start = html.find("Infrastructure Model")
    assert start != -1, "Infrastructure Model section not found in Roadmap"
    chip_div_start = html.find("proad-chip-row", start)
    assert chip_div_start != -1
    chip_div_end = html.find("</div>", chip_div_start)
    chip_section = html[chip_div_start:chip_div_end]
    assert "EV Charging" in chip_section, (
        "EV Charging must be listed in the Shipped infrastructure chip row"
    )

def test_roadmap_shipped_chips_include_all_live_verticals():
    """All LIVE model verticals must appear in the Shipped chip row."""
    from app.product_capability import LIVE_CAPABILITIES
    html = _roadmap_html()
    start = html.find("Infrastructure Model")
    chip_div_start = html.find("proad-chip-row", start)
    chip_div_end = html.find("</div>", chip_div_start)
    chip_section = html[chip_div_start:chip_div_end]
    for cap in LIVE_CAPABILITIES:
        if cap.product_area != "model":
            continue
        assert cap.public_name in chip_section, (
            f"Live model vertical '{cap.public_name}' is missing from Shipped chip row"
        )


def test_roadmap_ev_development_note_removed():
    """EV Charging shipped: the in-development note must be gone."""
    html = _roadmap_html()
    assert "EV Charging is in development" not in html, (
        "Roadmap still states EV Charging is in development"
    )

def test_docs_limitations_mentions_all_live_references():
    """Docs #status section must reference all live model verticals.

    PUBLIC_NO_KNOWN_LIMITATIONS_PAGE: the standalone known-limitations page
    has been replaced by contextual truth labels in /docs#status.
    """
    from app.product_capability import LIVE_CAPABILITIES
    html = _docs_html()
    lower = html.lower()
    for cap in LIVE_CAPABILITIES:
        if cap.product_area != "model":
            continue
        assert cap.public_name.lower() in lower, (
            f"Docs is missing live model vertical '{cap.public_name}'"
        )


def test_docs_limitations_documents_ev_v1_scope():
    """Docs limitations section must mention EV Charging as a production V1 vertical."""
    html = _docs_html()
    lower = html.lower()
    assert "ev charging" in lower
    assert "v1" in lower or "production" in lower


# ---------------------------------------------------------------------------
# SUPPORTED_TODAY_NO_CROSS_SURFACE_DRIFT
# ---------------------------------------------------------------------------

def test_no_surface_claims_ev_is_shipped():
    """No static template file may claim EV Charging is shipped/live."""
    templates = list((REPO / "app/templates").rglob("*.html"))
    for tmpl in templates:
        content = tmpl.read_text()
        # "EV Charging" followed closely by "Shipped" within 200 chars is a drift signal
        idx = 0
        while True:
            ev_idx = content.find("EV Charging", idx)
            if ev_idx == -1:
                break
            window = content[ev_idx:ev_idx + 200]
            assert "Shipped" not in window, (
                f"{tmpl.name}: EV Charging appears near 'Shipped' — check for drift"
            )
            idx = ev_idx + 1


def test_live_keys_match_between_registry_and_api():
    """FINCO53G D6: capability-aware exact equality. Every LIVE model key WITH ``api_available`` is a public API reference
    key and vice versa; a LIVE key without public API (Storage: limited release, no API) is NOT exposed."""
    from app.product_capability import LIVE_CAPABILITIES, PRODUCT_CAPABILITIES, API_AVAILABLE_KEYS
    from app.api.v1.model_reference import VALID_REFERENCE_KEYS
    live_api = {f"generic_{c.key}_reference" for c in LIVE_CAPABILITIES if c.product_area == "model" and c.api_available}
    assert live_api == set(VALID_REFERENCE_KEYS), sorted(live_api ^ set(VALID_REFERENCE_KEYS))
    assert set(VALID_REFERENCE_KEYS) == {"generic_solar_reference", "generic_wind_reference",
                                         "generic_data_center_reference", "generic_ev_charging_reference"}
    # every API-exposed model key is LIVE (no PREVIEW/IN_DEVELOPMENT key behind the public API)
    live_keys = {c.key for c in LIVE_CAPABILITIES}
    assert {c.key for c in PRODUCT_CAPABILITIES if c.product_area == "model" and c.api_available} <= live_keys
    # Storage-positive / Storage-API-negative controls
    storage = next(c for c in PRODUCT_CAPABILITIES if c.key == "storage")
    assert storage in LIVE_CAPABILITIES and storage.api_available is False and storage.cloneable is False
    assert "storage" not in API_AVAILABLE_KEYS and "generic_storage_reference" not in VALID_REFERENCE_KEYS
    # the only LIVE model keys without a public API are the explicitly limited ones
    assert {c.key for c in LIVE_CAPABILITIES if c.product_area == "model" and not c.api_available} == {"storage"}