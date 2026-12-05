"""FINCO53G test helper: rehearse the Storage V1 rollback in-process.

The release is open on the literal switch. A closure assertion written while Storage was closed is kept verbatim by driving
the closed state explicitly, exactly as the operator rollback commit does (decision packet §11.4): the switch, the registry
row and the pilot tier are closed together. Nothing else changes; data are not touched.
"""
from dataclasses import replace


def close_storage(monkeypatch):
    from app import product_capability as pc
    from app.v2 import react_workspace_router
    from app.workbook import bess_config
    rows = tuple(replace(c, status=pc.ProductStatus.PREVIEW, runnable=False, cloneable=False, working_copy_editable=False,
                         canonical_last_run=False, api_available=False, export_available=False,
                         status_note="Limited/reference workflow. Working-copy runtime not released.",
                         limitations=("Reference model is viewable but cannot be run or cloned.",
                                      "Runtime validation coverage is narrower than Solar/Wind/Data Center/EV Charging.",
                                      "Working-copy runtime not released."))
                 if c.key == "storage" else c for c in pc.PRODUCT_CAPABILITIES)
    monkeypatch.setattr(pc, "PRODUCT_CAPABILITIES", rows)
    monkeypatch.setattr(pc, "LIVE_CAPABILITIES", tuple(c for c in rows if c.status == pc.ProductStatus.LIVE))
    monkeypatch.setattr(pc, "PREVIEW_CAPABILITIES", tuple(c for c in rows if c.status == pc.ProductStatus.PREVIEW))
    monkeypatch.setattr(pc, "LIVE_KEYS", frozenset(c.key for c in rows if c.status == pc.ProductStatus.LIVE))
    monkeypatch.setattr(react_workspace_router, "_PILOT_TIER", {**react_workspace_router._PILOT_TIER, "storage": "RELEASE_CLOSED"})
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
