"""B1b: costs, revenue and production in the new workspace, in real Chromium on the full app. Every saved value is read back from the server."""
from __future__ import annotations

import json
import os

import pytest

from tests.test_workspace_frame_browser import (  # noqa: F401
    add_contract, axe_violations, cell, field, frame, go, opened, set_field, status, stored,
)
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import api, runs

YEARS_SAVE = "**/v2/model-react/opex-projection/annual-exceptions"


def cost_years(page):
    page.evaluate("location.hash = 'inputs/opex/years'")
    page.wait_for_selector("[data-cost-years='ready']")
    return page.locator("[data-cost-line]").first


def year_cell(row, year):
    return row.locator("[data-cost-cell]").nth(year - 1)


def doc(record):
    raw = stored(record).get("opex_annual_exceptions_json") or ""
    return json.loads(raw) if raw else None


def test_a_cost_gets_a_first_and_a_last_year_and_the_typed_amounts_come_back(opened, live_server):  # noqa: F811
    context, page, record = opened()
    row = cost_years(page)
    line = row.get_attribute("data-cost-line")
    rise = [year_cell(row, y).locator("input").get_attribute("placeholder") for y in (1, 2, 3, 4, 5)]
    year_cell(row, 2).locator("input").fill("0")
    year_cell(row, 6).locator("input").fill("12,5")
    status(page, "2 changes not saved")
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    hand = [{"amount_keur": 0.0, "line_key": line, "year": 2}, {"amount_keur": 12.5, "line_key": line, "year": 6}]
    assert doc(record) == {"overrides": hand, "schema_version": "opex-annual-exceptions-v1"}
    before = stored(record)["opex_annual_exceptions_json"]

    row.locator("[data-cost-year-box^='f|']").fill("3")
    row.locator("[data-cost-year-box^='l|']").fill("5")
    assert year_cell(row, 6).get_attribute("data-cost-state") == "off" and year_cell(row, 6).inner_text().strip() == "0*"
    assert "year" in page.locator(f"[data-cost-aside='{line}']").inner_text() and "12.5" in page.locator(f"[data-cost-aside='{line}']").inner_text()
    page.locator("[data-frame-save]").click()      # nothing is left out of use without an answer
    page.wait_for_selector("[data-save-report='refused']")
    assert stored(record)["opex_annual_exceptions_json"] == before
    page.locator(f"[data-cost-aside-agree='{line}']").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    assert doc(record)["overrides"] == hand and doc(record)["active_years"] == [{"first_year": 3, "last_year": 5, "line_key": line}]
    assert not runs(context, live_server, record)

    page.reload()
    row = cost_years(page)
    assert [year_cell(row, y).get_attribute("data-cost-state") for y in (1, 2, 3, 5, 6)] == ["off", "off", "rise", "rise", "off"]
    assert year_cell(row, 4).locator("input").get_attribute("placeholder") == rise[3]
    row.locator("[data-cost-every-year]").click()
    assert year_cell(row, 6).locator("input").input_value() == "12.5" and year_cell(row, 2).locator("input").input_value() == "0"
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    assert stored(record)["opex_annual_exceptions_json"] == before


def test_running_costs_by_year_survive_other_pages_a_lost_reply_and_another_user(opened, live_server):  # noqa: F811
    context, page, record = opened()
    row = cost_years(page)
    line = row.get_attribute("data-cost-line")
    year_cell(row, 3).locator("input").fill("abc")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert "not a number" in page.locator(".wsf-notes").inner_text() and doc(record) is None
    year_cell(row, 3).locator("input").fill("31")
    go(page, "tax")
    go(page, "project")
    row = cost_years(page)
    assert year_cell(row, 3).locator("input").input_value() == "31"

    # the reply is lost after the server stored it; a decimal comma and a first year of 1 are stored in another form but are the same values
    year_cell(row, 4).locator("input").fill("12,5")
    row.locator("[data-cost-year-box^='f|']").fill("1")
    def lost(route):
        route.fetch()
        route.abort()
    page.route(YEARS_SAVE, lost)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    page.unroute(YEARS_SAVE)
    page.locator("[data-check-now]").click()
    status(page, "Saved.")
    assert [r["amount_keur"] for r in doc(record)["overrides"]] == [31.0, 12.5]

    # someone else stores another amount for the same year: both are shown and the user chooses
    year_cell(row, 3).locator("input").fill("40")
    meta = api(context, live_server, f"/v2/model-react/opex-projection/annual-exceptions/editor?project={record.project_code}")
    r = context.request.post(f"{live_server}{meta['endpoint']}", data={"project": record.project_code, **{
        k: meta[k] for k in ("csrf_token", "workbook_version", "content_hash", "scenario_id", "base_token")}, "overrides": [{"line_key": line, "year": 3, "amount_keur": 35}]})
    assert r.ok, r.text()
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-cost-years-clash]")
    text = page.locator("[data-cost-years-clash]").inner_text()
    assert "35" in text and "40" in text and doc(record)["overrides"][0]["amount_keur"] == 35.0
    page.locator("[data-cost-years-keep]").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    assert doc(record)["overrides"][0]["amount_keur"] == 40.0
    assert axe_violations(page) == []


def test_running_costs_show_the_years_of_operation_and_name_an_amount_after_the_end(opened, live_server):  # noqa: F811
    context, page, record = opened()
    horizon = int(float(stored(record)["horizon_years"]))
    row = cost_years(page)
    line = row.get_attribute("data-cost-line")
    assert horizon < 30 and row.locator("[data-cost-cell]").count() == horizon

    # The project was longer when this amount was entered.
    from app.persistence.db import get_connection
    snapshot = {**stored(record), "opex_annual_exceptions_json": json.dumps({"schema_version": "opex-annual-exceptions-v1",
                                                                             "overrides": [{"line_key": line, "year": horizon + 2, "amount_keur": 7}]})}
    with get_connection() as conn:
        conn.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps(snapshot), record.project_id)); conn.commit()
    page.reload()
    row = cost_years(page)
    late = page.locator(f"[data-cost-cell='{line}:{horizon + 2}'] input")
    assert late.input_value() == "7" and row.locator("[data-cost-cell]").count() == horizon + 1
    year_cell(row, 2).locator("input").fill("9")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    said = page.locator("[data-save-report]").inner_text()
    assert f"year {horizon + 2}" in said and f"runs for {horizon} years" in said and doc(record)["overrides"][0]["amount_keur"] == 7
    late.fill("")
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    assert [(r["year"], r["amount_keur"]) for r in doc(record)["overrides"]] == [(2, 9.0)]

    # The line is switched off on another page: its amounts are named and leave with one click.
    with get_connection() as conn:
        conn.execute("UPDATE opex_sub_lines SET is_active=0 WHERE project_id=? AND business_code=?", (record.project_id, line)); conn.commit()
    page.reload()
    cost_years(page)
    assert line in page.locator("[data-cost-years-unused='1']").inner_text()
    page.locator("[data-cost-years-remove]").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    assert doc(record) is None and page.locator("[data-cost-years-unused]").count() == 0


def test_running_costs_by_year_open_while_another_scenario_is_in_use(opened, live_server):  # noqa: F811
    context, page, record = opened(at="scenarios")
    page.wait_for_selector("[data-scenario-grid='ready']")
    page.locator("#wf-new-scenario").fill("Low")
    page.locator("button[aria-label='Create scenario']").click()
    page.wait_for_selector("[data-scenario-column='Low']")
    if page.locator("button[aria-label='Use scenario Low']").count():
        page.locator("button[aria-label='Use scenario Low']").click()
    page.wait_for_function("() => document.querySelector(\"[data-scenario-column='Low']\")?.textContent.includes('in use')")
    row = cost_years(page)
    year_cell(row, 2).locator("input").fill("9")
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    assert year_cell(row, 2).locator("input").input_value() == "9"


def curves(context, base, record):
    return api(context, base, f"/v2/model-react/revenue/curves?project={record.project_code}")


def test_market_prices_are_pasted_checked_converted_and_saved(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/revenue")
    page.locator("[data-merchant-toggle]").click()
    years = [int(y) for y in page.locator("[data-merchant-curve-table] tbody tr").evaluate_all("rows => rows.filter(r => r.querySelector('input')).map(r => r.dataset.curveYear)")]
    page.locator("[data-merchant-paste-toggle]").click()
    box = page.locator("[data-price-text]")
    box.fill(f"Year\tMarket price\n{years[0]}\t50\n{years[0]}\t51")
    assert "twice" in page.locator("[data-price-problem]").inner_text() and page.locator("[data-price-apply]").is_disabled()
    box.fill("\n".join(f"{y}\t50,5" for y in years))
    page.locator("[data-price-real]").check()
    page.locator("[data-price-base-year]").fill(str(years[0]))
    page.locator("[data-price-rise]").fill("2")
    shown = page.locator("[data-price-used]").all_inner_texts()
    expected = [50.5 * 1.02 ** (y - years[0]) for y in years]
    assert [float(v) for v in shown] == pytest.approx(expected, abs=1e-6) and shown[0] == "50.5"
    assert axe_violations(page) == []
    before = stored(record)
    page.locator("[data-price-apply]").click()
    assert stored(record) == before      # the draft only
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")
    rows = {r["year"]: r for r in curves(context, live_server, record)["curves"]["rows"]}
    assert [rows[y]["merchant_saved_eur_mwh"] for y in years] == pytest.approx([float(v) for v in shown], abs=1e-12)
    assert not runs(context, live_server, record)


def streams(context, base, record):
    return json.loads(api(context, base, f"/v2/model-react/revenue?project={record.project_code}")["contracts"]["raw"])["streams"]


def paste_contracts(page, *rows):
    page.locator("[data-paste-open]").click()
    page.locator("[data-paste-text]").fill("Contract\tType\tStarts\tEnds\tShare\tPrice\tRise\n" + "\n".join("\t".join(r) for r in rows))
    page.locator("[data-paste-apply]").click()


def coverage(page):
    page.locator(".wf-coverage-table summary").click()
    return page.locator("[data-coverage-start]").evaluate_all("rows => rows.map(r => [r.dataset.coverageStart, r.children[2].textContent])")


def test_contracts_of_five_five_and_ten_years_cover_every_day_and_an_overlap_is_refused_with_its_date(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/revenue")
    add_contract(page)
    start = cell(page, 0, "starts").input_value()
    y, rest = int(start[:4]), start[4:]
    at = [f"{y + n}{rest}" for n in (0, 5, 10, 20)]
    names = ["ppa", "Second", "Third"]
    paste_contracts(page, *[(n, "PPA", a, b, "100", p, r) for n, a, b, p, r in zip(names, at, at[1:], ("55", "50", "45"), ("0", "2", "0"))])
    shown = coverage(page)
    assert [s for s, _ in shown][:3] == at[:3] and all(t.startswith("0%") for s, t in shown if s < at[3]), shown
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", timeout=60000)
    saved = streams(context, live_server, record)
    assert [(s["start_date"], s["end_date"], s["volume_share"], s["price_eur_mwh"], s["indexation_rate"]) for s in saved] == [
        (at[0], at[1], 1, 55, 0), (at[1], at[2], 1, 50, 0.02), (at[2], at[3], 1, 45, 0)]

    # one day too long: two buyers for the same production
    page.locator("[data-page-link='revenue']").click()
    day = f"{at[1][:8]}{int(at[1][8:]) + 1:02d}"
    cell(page, 0, "ends").fill(day)
    cell(page, 0, "ends").press("Tab")
    assert at[1] in page.locator("[data-coverage-overlap]").inner_text()
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report]")
    text = page.locator(".wsf-notes").inner_text()
    assert at[1] in text and "Not saved" in text, text
    assert streams(context, live_server, record) == saved and len(runs(context, live_server, record)) == 1

    # a gap is allowed and shown; nothing is sold in it
    cell(page, 0, "ends").fill(f"{y + 4}{rest}")
    cell(page, 0, "ends").press("Tab")
    gap = dict(coverage(page) if not page.locator("[data-coverage-start]").count() else page.locator("[data-coverage-start]").evaluate_all(
        "rows => rows.map(r => [r.dataset.coverageStart, r.children[2].textContent])"))
    assert gap[f"{y + 4}{rest}"].startswith("100%")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Results are out of date")


def test_the_cost_total_counts_every_line_once_and_the_rise_is_visible(opened, live_server):  # noqa: F811
    context, page, record = opened()
    page.set_default_timeout(20000)
    number = lambda text: float(text.replace(",", "").split()[0])  # noqa: E731
    exact = lambda name: float(page.locator(f"[data-cost-total='{name}'] [data-exact]").get_attribute("data-exact"))  # noqa: E731
    for sheet in ("capex", "opex"):
        page.evaluate("s => { location.hash = `inputs/${s}` }", sheet)
        page.wait_for_selector(f"[data-cost-grid='{sheet}'] [data-cost-total='all']")
        if sheet == "opex":                                                         # the page says what a run does with an empty reserve
            assert "Not entered. The run adds no reserve." in page.locator("[data-contingency-editor='opex']").inner_text() and exact("reserve") == 0
        page.locator(f"[data-contingency-input='{sheet}']").fill("10")
        page.wait_for_selector("[data-cost-total='typed']")
        assert page.locator("[data-cost-total='all']").count() == 0                 # no old total beside a typed change
        page.locator("[data-frame-save]").click()
        status(page, "Saved.")
        page.wait_for_selector("[data-cost-total='all']")
        info = api(context, live_server, f"/v2/model-react/costlines?sheet={sheet}&project={record.project_code}")
        groups = [number(t) for t in page.locator("[data-group-saved-total]").all_inner_texts()]
        lines = sum(float(l["amount_keur"]) for l in info["lines"] if l["active"])
        assert sum(groups) == pytest.approx(lines, abs=len(groups))                 # groups repeat their lines, so they are not added again
        assert exact("reserve") == pytest.approx(exact("lines") * 0.10) and exact("all") == pytest.approx(exact("lines") * 1.10)
        others = sum(float(b["value"] or 0) for b in info["projection"].get("bases", []) if b["used_by_run"])
        assert exact("lines") == pytest.approx(lines + others)                      # everything in the total can be found on the page
        if os.environ.get("FINCO_SHOTS"):
            page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/costs-{sheet}.png", full_page=True)
    assert page.get_by_role("columnheader", name="Rise, % a year").is_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_function("innerWidth === 390")
    assert page.get_by_role("columnheader", name="Rise, % a year").count() == 1
    assert axe_violations(page) == []
