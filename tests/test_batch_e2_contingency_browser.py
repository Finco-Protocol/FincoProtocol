"""Batch E2 — real-Chromium: derived CAPEX contingency amount (Save != Run, no overflow, axe)."""
from __future__ import annotations

import os

from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def test_capex_contingency_derived_amount_and_layout_and_axe(live_server, browser, rcm_react_flag):
    from tests.model_react_e2_contingency_acceptance import check_capex_contingency_derived_amount

    axe = os.environ.get("FINCO_AXE_CORE_PATH")
    import pytest
    if not axe:
        pytest.skip("set FINCO_AXE_CORE_PATH to a local axe-core build to run the accessibility audit")
    check_capex_contingency_derived_amount(browser, live_server, axe)
