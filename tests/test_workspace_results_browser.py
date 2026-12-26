"""B1e: results in the new workspace, in real Chromium on the full app."""
from __future__ import annotations

import csv
import os
import re

import pytest

from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import api, runs


def run_it(page):
    page.set_default_timeout(20000)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    go(page, "results")
    page.wait_for_selector("[data-results-facts]")


def statements(context, base, record):
    return api(context, base, f"/v2/model-react/statements?project={record.project_code}")


def fact(page, name):
    return page.locator(f"[data-fact='{name}'] dd").inner_text()


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_results_are_the_saved_runs_and_a_dividend_with_negative_earnings_is_named(opened, live_server, kind):  # noqa: F811
    context, page, record = opened(kind)
    go(page, "results")
    assert page.locator("[data-financial-state='NOT_RUN']").count() == 1 and page.locator("[data-metric-label]").count() == 0    # no run: no number at all
    run_it(page)
    body = statements(context, live_server, record)
    notes, metrics = body["results"]["notes"], {m["label"]: m["display"] for m in body["results"]["metrics"]}
    shown = page.locator(".wsf-returns strong").all_inner_texts()
    assert shown == [metrics["Project IRR"], metrics["Pure Equity IRR"], metrics["Total Sponsor IRR"]]
    assert float(fact(page, "To fund").split()[0].replace(",", "")) == pytest.approx(notes["to_fund_keur"], abs=0.51)
    assert float(fact(page, "Senior loan").split()[0].replace(",", "")) == pytest.approx(body["results"]["senior_debt"]["value_keur"], abs=0.51)
    assert fact(page, "Checks") == "All passed" and page.locator("[data-results-failed]").count() == 0
    assert page.locator("[data-building-dates='2'] a").get_attribute("href") == "#inputs/capex/monthly"
    # The warning names the first date of the run's own rows; the dividends of the run are what they were.
    pnl = body["snapshot"]["sheets"][0]
    warning = page.locator("[data-negative-retained]").inner_text()
    amount = f"{abs(notes['negative_retained_earnings']['retained_earnings_keur']):,.2f}"
    assert amount in warning and "Check with your adviser" in warning
    assert page.locator("[data-negative-retained]").get_attribute("data-negative-retained") == notes["negative_retained_earnings"]["date"]
    assert any(notes["negative_retained_earnings"]["retained_earnings_keur"] == v for r in pnl["rows"] + body["snapshot"]["sheets"][1]["rows"]
               if "retained" in r["id"] for v in r["model_v"])
    assert axe_violations(page) == []
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/results-{kind}.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.set_viewport_size({"width": 1440, "height": 900})

    go(page, "production")                                                       # changed inputs: the same numbers, named as older
    page.locator("[data-field-id='project_setup.technical.plant_availability_pct']").fill("90")
    page.locator("[data-frame-save]").click()
    status(page, "Results are out of date")
    go(page, "results")
    page.wait_for_selector("[data-stale-banner]")
    assert page.locator(".wsf-returns strong").all_inner_texts() == shown


def test_a_failed_check_comes_first_and_an_old_run_shows_no_invented_value(opened, live_server):  # noqa: F811
    context, page, record = opened()
    run_it(page)
    body = statements(context, live_server, record)
    failed = {**body, "integrity": {**body["integrity"], "status": "FAIL", "failures": [{"id": "cash", "title": "No unfunded cash", "reason": None}],
                                    "first_unfunded_cash": {"period_index": 53, "period_end": "2055-12-31", "amount_keur": 311.4, "periods": 1}}}
    old = {**body, "results": {k: v for k, v in body["results"].items() if k not in ("notes", "senior_debt")}, "integrity": None}
    reply = {"body": failed}
    page.route("**/v2/model-react/statements?*", lambda route: route.fulfill(json=reply["body"]))
    page.reload()
    box = page.locator("[data-results-failed]")
    box.wait_for()
    text = box.inner_text()
    assert "311.40 k€" in text and "31 Dec 2055" in text and "Do not use these results for a decision" in text
    assert "Failed: No unfunded cash." in text                                     # the missing cash does not hide which check failed
    assert box.locator("a").first.get_attribute("href") == "#financing"
    assert page.evaluate("document.querySelector('.wsf-results').firstElementChild.dataset.resultsFailed") == "true" and fact(page, "Checks") == "1 failed"
    reply["body"] = old
    page.reload()
    page.wait_for_selector("[data-results-facts]")
    assert fact(page, "To fund") == fact(page, "Senior loan") == "Not in this run" and fact(page, "Checks") == "Not complete"
    assert page.locator("[data-negative-retained], [data-building-dates], [data-results-failed]").count() == 0


def test_one_click_compares_seven_inputs_and_an_old_comparison_says_so(opened, live_server):  # noqa: F811
    context, page, record = opened()
    run_it(page)
    history = runs(context, live_server, record)
    page.locator("[data-tornado-run]").click()
    page.wait_for_selector("[data-tornado-result='project_irr']", timeout=90000)
    assert page.locator("[data-tornado-driver]").count() == 7 and "15 model runs" in page.locator("[data-tornado-footer]").inner_text()
    assert "same inputs as the last run" in page.locator("[data-tornado-footer]").inner_text()
    assert page.locator("[data-tornado-base] strong").inner_text() == page.locator(".wsf-returns strong").first.inner_text()
    assert page.locator("[data-tornado-case='tariff:10']").inner_text().endswith(" pp")
    first = page.locator("[data-tornado-driver]").first.get_attribute("data-tornado-driver")
    page.locator("[data-tornado-metric]").select_option("min_dscr")
    page.wait_for_selector("[data-tornado-result='min_dscr']")
    assert page.locator("[data-tornado-case='tariff:10']").inner_text().endswith("x") and first
    page.locator("[data-tornado-metric]").select_option("project_irr")
    assert axe_violations(page) == []
    if os.environ.get("FINCO_SHOTS"):
        page.locator("[data-tornado]").screenshot(path=f"{os.environ['FINCO_SHOTS']}/tornado.png")
    page.locator("[data-tornado] summary").click()
    with page.expect_download() as got:
        page.locator("[data-tornado-csv]").click()
    table = list(csv.reader(open(got.value.path(), encoding="utf-8")))
    assert len(table) == 16 and {len(r) for r in table} == {len(table[0])} and table[1][0] == "Base"
    assert {"Senior loan", "Last repayment", "Loan treatment", "Saved version"} <= set(table[0]) and all(r[table[0].index("Loan treatment")] for r in table[1:])
    assert runs(context, live_server, record) == history

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    if os.environ.get("FINCO_SHOTS"):
        page.locator("[data-tornado]").screenshot(path=f"{os.environ['FINCO_SHOTS']}/tornado-phone.png")
    page.set_viewport_size({"width": 1440, "height": 900})
    go(page, "production")
    page.locator("[data-field-id='project_setup.technical.plant_availability_pct']").fill("90")
    page.locator("[data-frame-save]").click()
    status(page, "Results are out of date")
    go(page, "results")
    page.locator("[data-tornado-run]").wait_for()

    held = []                                                                    # cancel: the button is free again, nothing is shown as a result
    page.route("**/sensitivity/tornado?*", lambda route: held.append(route))
    page.locator("[data-tornado-run]").click()
    page.locator("[data-tornado-cancel]").click()
    page.wait_for_selector("[data-tornado-error='CANCELLED']")
    assert page.locator("[data-tornado-run]").is_enabled() and page.locator("[data-tornado-result]").count() == 0


def review(context, base, record, run=""):
    return api(context, base, f"/v2/model-react/analysis/credit-decision?project={record.project_code}{f'&run={run}' if run else ''}")["data"]


def test_the_lenders_view_is_the_stored_review_of_the_run_on_the_page(opened, live_server):  # noqa: F811
    """Results and Debt show what the present layout's credit panel shows, for the same saved run; an earlier run keeps its own."""
    from app.persistence.run_history_repository import get_run_history
    context, page, record = opened("solar")
    go(page, "results")
    assert page.locator("[data-run-insights]").count() == 0                       # nothing before a run
    run_it(page)
    first = review(context, live_server, record)["runs"][0]
    page.wait_for_selector("[data-run-insights]")
    card = lambda key: page.locator(f"[data-insight='{key}'] dd").inner_text()   # noqa: E731
    assert page.locator("[data-run-insights]").get_attribute("data-run-insights") == first["identity"]["history_id"]
    assert first["capacity"]["binding_constraint"]["v"] == "GEARING" and card("set-by") == "The limit on the loan's share of the project"
    assert card("weakest").startswith(first["capacity"]["tightest"][0]["dscr"]["d"])
    findings = api(context, live_server, f"/v2/model-react/analysis/credit-decision?project={record.project_code}")["data"]["findings"]
    assert any(f["classification"] == "UNSUPPORTED_EVIDENCE_MISSING" for f in findings)
    assert re.fullmatch(r"None failed, [1-9]\d* could not be checked", card("checks"))
    tenor = first["structure"]["tenor"]
    assert tenor["last_debt_service_date"]["v"] < tenor["contractual_maturity_date"]["v"] and "The contract ends on 31 Dec" in card("repaid")

    go(page, "debt")
    page.wait_for_selector(f"[data-lender-review='{first['identity']['history_id']}']")
    row = lambda key, n=1: page.locator(f"[data-lender-row='{key}'] > *").nth(n).inner_text()   # noqa: E731
    number = lambda text: float(text.split()[0].replace(",", ""))                              # noqa: E731
    assert number(row("amount")) == pytest.approx(first["structure"]["commitment"]["v"], abs=0.51)
    assert number(row("by-cover")) == pytest.approx(first["capacity"]["dscr_debt_capacity"]["v"], abs=0.51)
    assert number(row("by-share")) == pytest.approx(first["capacity"]["gearing_debt_capacity"]["v"], abs=0.51)
    assert row("cover") == first["capacity"]["min_dscr"]["d"] and first["capacity"]["target_dscr"]["d"] in row("cover", 2)
    assert row("llcr") == "Not in this run" and "Repaid before the end of the contract: 31 Dec" in row("repaid", 2)      # missing is not zero
    assert number(row("left")) == 0 and page.locator("[data-lender-tightest] tbody tr").count() == len(first["capacity"]["tightest"])
    assert page.locator("[data-lender-clear]").count() == 1 and page.locator("[data-lender-findings]").count() == 0
    unknown = page.locator("[data-lender-review] details", has_text="What this run cannot tell")
    unknown.locator("summary").click()
    assert "Cover over the loan's life (LLCR)" in unknown.inner_text() and "not passed and not failed" in unknown.inner_text()
    # Limits a lender might ask for are compared with this run only; nothing is stored or run.
    before = len(get_run_history(record.user_id, record.project_id))
    page.locator("[data-lender-limits] > summary").click()
    page.locator("[data-headroom-input='min_dscr']").fill("1.30")
    page.locator("[data-headroom-evaluate]").click()
    page.wait_for_selector("[data-headroom-metric='min_dscr']")
    assert page.locator("[data-headroom-run]").get_attribute("data-headroom-run") == first["identity"]["history_id"]
    assert len(get_run_history(record.user_id, record.project_id)) == before
    assert axe_violations(page) == [], axe_violations(page)
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/lender-solar.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.set_viewport_size({"width": 1440, "height": 900})

    # A second run with a target cover that sets the amount: the first run, chosen again, still says what it said.
    go(page, "funding")
    page.evaluate("document.querySelectorAll('.wsf-page details').forEach((d) => { d.open = true })")
    page.locator("[data-field-id='debt.senior.target_dscr']").fill("2.4")
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", 90000)
    go(page, "debt")
    second = review(context, live_server, record)["runs"][0]
    assert second["capacity"]["binding_constraint"]["v"] == "DSCR"
    page.wait_for_selector(f"[data-lender-review='{second['identity']['history_id']}']")
    assert "The cover the lender asks for" in row("amount", 2)
    page.locator("[data-dm-picker]").select_option(first["identity"]["history_id"])
    page.wait_for_selector(f"[data-lender-review='{first['identity']['history_id']}']")
    assert "share of the project" in row("amount", 2) and number(row("amount")) == pytest.approx(first["structure"]["commitment"]["v"], abs=0.51)

    # Results speaks about the last run: its links open that run on Debt, whichever run was looked at there before, without reading the page anew.
    page.evaluate("window.samePage = true")
    for link in ("[data-insight='checks'] a", "[data-run-insights] > p a"):
        page.locator("[data-dm-picker]").select_option(first["identity"]["history_id"])
        page.wait_for_selector(f"[data-lender-review='{first['identity']['history_id']}']")
        go(page, "results")
        assert page.locator("[data-run-insights]").get_attribute("data-run-insights") == second["identity"]["history_id"]
        page.locator(link).click()
        page.wait_for_selector(f"[data-lender-review='{second['identity']['history_id']}']")
        assert page.locator("[data-dm-picker]").input_value() == second["identity"]["history_id"]
        page.go_back()
        page.wait_for_selector("[data-run-insights]")
        go(page, "debt")
        page.wait_for_selector(f"[data-lender-review='{second['identity']['history_id']}']")
    assert page.evaluate("window.samePage") is True
    page.locator("[data-dm-picker]").select_option(first["identity"]["history_id"])      # the same in a new tab, and this page stays as it is
    page.wait_for_selector(f"[data-lender-review='{first['identity']['history_id']}']")
    go(page, "results")
    for link in ("[data-insight='checks'] a", "[data-run-insights] > p a"):
        with context.expect_page() as other:
            page.locator(link).click(modifiers=["Control"])
        other.value.wait_for_selector(f"[data-lender-review='{second['identity']['history_id']}']", timeout=30000)
        other.value.close()
    go(page, "debt")
    page.wait_for_selector(f"[data-lender-review='{first['identity']['history_id']}']")

    # A limit that has to stay below, one that has to stay above, and one this run says nothing about.
    share = first["structure"]["gearing"]["v"] if first["structure"].get("gearing") else 0.7
    page.locator("[data-lender-limits] > summary").click()
    for name, value in {"max_gearing": f"{share / 2:.4f}", "min_dscr": "0.01", "min_llcr": "1.10", "min_equity_keur": "999999"}.items():
        page.locator(f"[data-headroom-input='{name}']").fill(value)
    page.locator("[data-headroom-evaluate]").click()
    page.wait_for_selector("[data-headroom-metric='max_gearing']")
    first_breach = {name: page.locator(f"[data-headroom-metric='{name}'] [data-headroom-first-breach]").inner_text() for name in ("max_gearing", "min_dscr", "min_llcr", "min_equity_keur")}
    assert first_breach == {"max_gearing": "Not dated", "min_dscr": "None", "min_llcr": "Not known", "min_equity_keur": "Not dated"}
    page.locator("[data-headroom-input='min_dscr']").fill("99")
    page.locator("[data-headroom-evaluate]").click()
    page.wait_for_function("() => /^\\d{4}-/.test(document.querySelector(\"[data-headroom-metric='min_dscr'] [data-headroom-first-breach]\").innerText)")
    assert page.locator("[data-credit-section='headroom'] th", has_text="First breach").count() == 1


def test_the_lenders_view_names_what_failed_and_stays_with_its_run_when_the_inputs_move_on(opened, live_server):  # noqa: F811
    context, page, record = opened()
    run_it(page)
    body = api(context, live_server, f"/v2/model-react/analysis/credit-decision?project={record.project_code}")
    run = body["data"]["runs"][0]["identity"]["history_id"]
    shortfall = {**body["data"]["findings"][0], "id": f"{run}:CD-SHORTFALL", "title": "Shortfall", "status": "FAIL", "classification": "CALCULATED",
                 "actual": {"v": 0.81, "d": "0.81x"}, "threshold": {"v": 1.0, "d": "1.00x"}, "period": "2035-12-31"}
    late = {**shortfall, "id": f"{run}:CD-MATURITY", "status": "OBSERVED", "actual": None, "threshold": None, "period": None}
    failed = {**body, "data": {**body["data"], "findings": [*body["data"]["findings"], shortfall, late]}}
    page.route("**/analysis/credit-decision?*", lambda route: route.fulfill(json=failed))
    page.reload()
    page.wait_for_selector("[data-run-insights]")
    assert page.locator("[data-insight='checks'] dd").inner_text() == "2 to look at"
    # Next to the figures of the run, before the long tables and with the run's figure beside its limit.
    named = page.locator("[data-insight-findings='2']")
    assert "This run: 0.81x. Limit: 1.00x." in named.locator("[data-finding='CD-SHORTFALL']").inner_text()
    assert page.evaluate("document.querySelector('[data-run-insights]').previousElementSibling.matches('[data-results-facts], .wsf-results > p, .wsf-note')")
    assert page.evaluate("""() => !!(document.querySelector('[data-run-insights]').compareDocumentPosition(document.querySelector('.wsf-chart')) & Node.DOCUMENT_POSITION_FOLLOWING)""")
    go(page, "debt")
    text = page.locator("[data-finding='CD-SHORTFALL']").inner_text()
    assert "does not cover the loan payment" in text and "0.81x" in text and "1.00x" in text and "31 Dec 2035" in text
    assert "not fully repaid" in page.locator("[data-finding='CD-MATURITY']").inner_text() and page.locator("[data-lender-clear]").count() == 0
    page.unroute("**/analysis/credit-decision?*")

    # A default level that the lowest cover stays above has passed; a run whose own checks cannot be read has not.
    met = {**shortfall, "id": f"{run}:CD-EOD", "status": "NOT_TRIGGERED_UNDER_THIS_FLOOR", "classification": "CONTRACTUAL_COVENANT", "period": None}
    unread = [{**r, "identity": {**r["identity"], "integrity": "UNAVAILABLE"}} for r in body["data"]["runs"]]
    page.route("**/analysis/credit-decision?*", lambda route: route.fulfill(json={**body, "data": {**body["data"], "runs": unread, "findings": [met]}}))
    page.reload()
    assert "main checks of this run could not be read" in page.locator("[data-lender-clear]").inner_text()
    go(page, "results")
    page.wait_for_selector("[data-run-insights]")
    assert page.locator("[data-insight='checks'] dd").inner_text() == "None failed, 1 could not be checked"
    page.unroute("**/analysis/credit-decision?*")
    # The inputs move on without a run: the page says so, and the review is still the one of the run.
    go(page, "funding")
    page.evaluate("document.querySelectorAll('.wsf-page details').forEach((d) => { d.open = true })")
    page.locator("[data-field-id='debt.senior.target_dscr']").fill("1.9")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Results are out of date")
    go(page, "debt")
    page.wait_for_selector(f"[data-lender-review='{run}']")
    page.locator("[data-lender-clear]").wait_for()
