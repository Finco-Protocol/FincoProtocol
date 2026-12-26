"""One whole piece of work in the new workspace, in real Chromium on the full app: every kind of input, one Save, one Run, results,
a scenario, the file for Excel, and another project in between."""
from __future__ import annotations

import json
from io import BytesIO

import pytest
from docx import Document
from openpyxl import load_workbook

from tests.model_react_mvp_acceptance import api, runs
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_costs_revenue_browser import paste_contracts, streams
from tests.test_workspace_frame_browser import HOURS, axe_violations, cell, frame, go, opened, set_field, status, stored  # noqa: F401
from tests.test_workspace_funding_browser import funding, term
from tests.test_workspace_one_save_browser import fill_every_page, nothing_left, writes
from tests.test_workspace_results_browser import fact, statements
from tests.test_workspace_scenarios_browser import cell as scenario_cell, new_scenario


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_from_the_first_input_to_the_file(opened, live_server, kind):  # noqa: F811
    from app.services.reference_seed_service import create_reference_seeded_project
    context, page, record = opened(kind, at="inputs/project")
    page.set_default_timeout(20000)
    other = create_reference_seeded_project(user_id=record.user_id, template_source=f"generic_{kind}_reference", requested_name="The other one", capacity_mw=16)
    untouched, seen = stored(other), writes(page)

    # Every page, one Save, no Run.
    fill_every_page(page)
    if kind == "wind":                                                         # above the hours of a poor year
        go(page, "production")
        set_field(page, HOURS, "3100")
    go(page, "revenue")
    start = cell(page, 0, "starts").input_value()
    y, rest = int(start[:4]), start[4:]
    life = int(float(stored(record)["horizon_years"]))
    term_years = 12 if kind == "solar" else life
    paste_contracts(page, ("ppa", "PPA", start, f"{y + term_years}{rest}", "60", "61", "1"), ("Second", "PPA", start, f"{y + term_years}{rest}", "40", "54", "0"))
    funding(page)
    term(page, "annual_coupon_pct").fill("7.25")
    term(page, "share_premium_keur").fill("250")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet", 60000)
    nothing_left(page)
    assert [url for url, _ in seen] == ["workbook/save-all"] and runs(context, live_server, record) == []
    saved = streams(context, live_server, record)
    assert [(s["volume_share"], s["price_eur_mwh"], s["indexation_rate"]) for s in saved] == [(0.6, 61, 0.01), (0.4, 54, 0)]
    owners = json.loads(stored(record)["equity_shl_config_json"])
    assert owners["shl"]["annual_coupon_pct"] == 7.25 and owners["share_premium_keur"] == 250

    # Another project in between: nothing of this one goes there.
    page.goto(f"{live_server}/v2/model-react/{other.project_code}#inputs/project")
    page.wait_for_selector("[data-frame-header]")
    nothing_left(page)
    page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/project")
    page.wait_for_selector("[data-frame-header]")

    page.locator("[data-frame-run]").click()
    if kind == "solar":                                                        # the contracts end before the loan: refused, and the reason says so
        page.wait_for_function("() => document.querySelector('.wsf-notes')?.innerText.includes('sales continue until the loan is repaid')")
        assert runs(context, live_server, record) == [] and "DSRA_" not in page.locator(".wsf-notes").evaluate("e => e.querySelector('p, span, strong').innerText")
        go(page, "revenue")
        for row in (0, 1):
            cell(page, row, "ends").fill(f"{y + life}{rest}")
            cell(page, row, "ends").press("Tab")
        page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", 60000)
    first = runs(context, live_server, record)
    assert len(first) == 1 and stored(other) == untouched and runs(context, live_server, other) == []
    go(page, "results")
    page.wait_for_selector("[data-results-facts]")
    body = statements(context, live_server, record)
    # Senior loan, shareholder loan, share capital and premium pay for the project together.
    assert body["integrity"]["status"] == "PASS" and fact(page, "Checks") not in ("", "Not complete")
    assert page.locator("[data-run-insights]").get_attribute("data-run-insights") == first[0]["history_id"]
    for page_id in ("results", "statements", "debt", "history"):
        go(page, page_id)
        page.wait_for_load_state("networkidle")
        assert axe_violations(page) == [], page_id

    # A scenario changes only its own result; the first Run stays as it was.
    go(page, "scenarios")
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "No certificates")
    scenario_cell(page, "No certificates", "co2").fill("0")
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    nothing_left(page)
    assert [r["history_id"] for r in runs(context, live_server, record)] == [first[0]["history_id"]]

    # The file of that Run opens and holds the same loan.
    answer = context.request.get(f"{live_server}/v2/workbook/run-history/export?project={record.project_code}&history_id={first[0]['history_id']}")
    assert answer.status == 200, answer.text()[:300]
    book = load_workbook(BytesIO(answer.body()), read_only=True, data_only=True)
    numbers = [v for s in book.worksheets for row in s.iter_rows(values_only=True) for v in row if isinstance(v, (int, float))]
    credit = api(context, live_server, f"/v2/model-react/analysis/credit-decision?project={record.project_code}")["data"]["runs"][0]
    assert any(abs(v - credit["structure"]["commitment"]["v"]) < 0.01 for v in numbers)

    # So does the Word report of that Run, taken from the page.
    go(page, "history")
    link = page.locator(f"[data-committee-report='{first[0]['history_id']}']")
    with page.expect_download() as got:
        link.click()
    assert got.value.suggested_filename.endswith(".docx")
    report = Document(got.value.path())
    cells = [c.text for t in report.tables for row in t.rows for c in row.cells]
    assert f"{credit['structure']['commitment']['v']:,.0f}" in cells and first[0]["history_id"] in cells
