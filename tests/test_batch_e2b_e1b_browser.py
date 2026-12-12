"""Batch E follow-up — real Chromium: OPEX B.13 split (Solar / Wind) and CAPEX duration disclosure; 5 widths, keyboard, axe, Save != Run."""
from __future__ import annotations

import os

import pytest

from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def _axe_path():
    path = os.environ.get("FINCO_AXE_CORE_PATH")
    if not path or not os.path.isfile(path):
        pytest.fail("FINCO_AXE_CORE_PATH must point at the pinned axe-core build (model_ci.yml installs it)")
    return path


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_opex_b13_split_in_the_calculated_preview(live_server, browser, rcm_react_flag, kind):
    from tests.model_react_e2b_e1b_acceptance import check_opex_b13_split
    check_opex_b13_split(browser, live_server, kind, _axe_path())


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_capex_duration_disclosure(live_server, browser, rcm_react_flag, kind):
    from tests.model_react_e2b_e1b_acceptance import check_capex_duration_disclosure
    check_capex_duration_disclosure(browser, live_server, kind, _axe_path())
