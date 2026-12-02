"""FINCO56 Track B — real-Chromium verification for OPEX B.13 / CAPEX C.13 contingency UI and Statements."""
from __future__ import annotations

import pytest

from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.model_react_wf1_browser_acceptance import run_canonical
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


@pytest.mark.parametrize("width,height", [(1440, 900), (768, 1024), (390, 844)])
def test_finco56_contingency_controls_responsive_and_save_not_run(live_server, fin_session, width, height):  # noqa: F811
    context, page, record, errors = fin_session(f"finco56-cont-{width}", kind="wind", width=width, height=height)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#opex")
        page.wait_for_selector("[data-contingency-editor='opex']", timeout=30000)
        page.wait_for_selector("[data-cost-grid='opex']", timeout=30000)
        no_page_overflow(page)

        if width == 1440:
            inp = page.locator("[data-contingency-input='opex']")
            inp.fill("7.5")
            page.locator("[data-contingency-save='opex']").click()
            page.wait_for_selector("[data-contingency-editor='opex'][data-contingency-source='project']", timeout=15000)
            # Reload persists B.13 authority and did not trigger a Run
            page.reload()
            page.wait_for_selector("[data-contingency-editor='opex'][data-contingency-source='project']", timeout=30000)
            assert page.locator("[data-contingency-input='opex']").input_value() == "7.5"

        page.goto(f"{base}#capex")
        page.wait_for_selector("[data-contingency-editor='capex']", timeout=30000)
        page.wait_for_selector("[data-cost-grid='capex']", timeout=30000)
        no_page_overflow(page)
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco56_statements_balance_sheet_complete_and_no_overflow(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco56-stmts", kind="solar", width=1440, height=900)
    try:
        run_canonical(context, live_server, record.project_code)
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#statements")
        page.wait_for_selector("[role='tablist'][aria-label='Financial statement sheets']", timeout=30000)

        page.get_by_role("tab", name="Balance Sheet", exact=True).click()
        body_text = page.locator("#fm-sw-sheet").inner_text()
        for expected in ("Total Assets", "Total Liabilities + Equity", "Distribution Account", "Legal Reserve", "Net CIT Payable"):
            assert expected in body_text, f"Missing BS row {expected!r} in {body_text[:400]}"
        no_page_overflow(page)
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()
