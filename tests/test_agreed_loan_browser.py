"""The agreed-loan panel in real Chromium: absent while closed; when opened it shows the server's figures and the same Excel file."""
from __future__ import annotations

import os
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.workbook import calculation_methods as methods
from tests.model_react_rcm_analysis_acceptance import an_session, no_page_overflow, open_tool, shot  # noqa: F401
from tests.model_react_wf1_browser_acceptance import run_canonical
from tests.test_model_workspace_consolidation_browser import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

PANEL = "[data-agreed-loan-panel='true']"


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "AGREED_LOAN_STRESS_ACTIVATION_ENABLED", True)


def test_the_panel_is_absent_while_the_analysis_is_closed(live_server, an_session, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "AGREED_LOAN_STRESS_ACTIVATION_ENABLED", False)
    _context, page, record, errors = an_session("agreed-closed")
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "agreed-loan" in r.url else None)
    open_tool(page, live_server, record.project_code, "sensitivity")
    page.wait_for_load_state("networkidle")
    assert page.locator(PANEL).count() == 0 and asked == [] and errors == []


@pytest.mark.parametrize("kind,width", [("solar", 1440), ("wind", 390)])
def test_the_panel_shows_the_figures_of_the_server_and_the_file_has_the_same(live_server, an_session, opened, kind, width, tmp_path):  # noqa: F811
    context, page, record, errors = an_session(f"agreed-{kind}", kind=kind, width=width)
    run_canonical(context, live_server, record.project_code)
    open_tool(page, live_server, record.project_code, "sensitivity")
    panel = page.locator(PANEL)
    panel.wait_for(timeout=30000)
    assert "The loan stays as agreed." in panel.locator("[data-agreed-loan-basis='true']").inner_text()
    panel.locator("[data-agreed-loan-levels='true']").fill("0, -15, -40")
    with page.expect_response(lambda r: "/analysis/agreed-loan?" in r.url, timeout=120000) as info:
        panel.locator("[data-agreed-loan-calculate='true']").click()
    body = info.value.json()
    assert body["ok"], body
    panel.locator("[data-agreed-loan-table='true']").wait_for()
    view = body["view"]
    for row in view["rows"]:
        assert panel.locator(f"[data-agreed-loan-row='{row['key']}'] td").all_inner_texts() == row["values"]
    assert "Failed case: bank loan paid late or not fully." in panel.locator("[data-agreed-loan-outcome='2']").inner_text()
    assert "Failed case." not in panel.locator("[data-agreed-loan-outcome='0']").inner_text()
    assert panel.locator("[data-agreed-loan-periods='true'] tbody tr").count() == len(view["periods"][2])
    assert "AGREED_LOAN_STRESS_V1" in panel.inner_text()
    with page.expect_download() as download:
        panel.locator("[data-agreed-loan-excel='true']").click()
    target = tmp_path / download.value.suggested_filename
    download.value.save_as(target)
    summary = {r[0]: r[1:] for r in load_workbook(BytesIO(Path(target).read_bytes()))["Summary"].iter_rows(values_only=True) if r[0]}
    assert summary["This result (SHA-256)"][0] == body["result_digest"]
    assert summary["Highest overdue (kEUR)"][2] == pytest.approx(body["result"]["cases"][2]["summary"]["highest_overdue_keur"])
    panel.scroll_into_view_if_needed()
    shot(page, f"agreed-loan-{kind}-{width}")
    no_page_overflow(page)
    axe = os.environ.get("FINCO_AXE_CORE_PATH")
    assert axe, "FINCO_AXE_CORE_PATH must point at the pinned axe-core build (model_ci.yml installs it)"
    page.add_script_tag(path=axe)
    found = page.evaluate("async () => (await axe.run(document.querySelector(\"[data-agreed-loan-panel='true']\"), {runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => v.id + ': ' + v.nodes[0].html)")
    assert found == []
    assert errors == []


def test_a_refusal_is_said_in_words(live_server, an_session, opened):  # noqa: F811
    context, page, record, _errors = an_session("agreed-refused")
    run_canonical(context, live_server, record.project_code)
    open_tool(page, live_server, record.project_code, "sensitivity")
    panel = page.locator(PANEL)
    panel.wait_for(timeout=30000)
    panel.locator("[data-agreed-loan-levels='true']").fill("-95")
    panel.locator("[data-agreed-loan-calculate='true']").click()
    panel.locator("[data-agreed-loan-error='true']").wait_for()
    assert "at most 90 %" in panel.locator("[data-agreed-loan-error='true']").inner_text()
