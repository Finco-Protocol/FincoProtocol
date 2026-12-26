"""B1a: the new workspace frame behind its display switch, in real Chromium on the full app.

One header, one row of pages, one ordered Save. Both layouts must store the same bytes; a refused, lost or partly stored save must
never run the model or lose a typed value.
"""
from __future__ import annotations

import json
import time
import os
from pathlib import Path
import re

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect

from tests.model_react_mvp_acceptance import api, runs, session
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

SAVE_ALL = "**/v2/workbook/save-all"
TAX_SAVE = "**/v2/model-react/tax/interest"
PAGES = {"overview": "Overview", "inputs/project": "Project", "inputs/technical": "Production", "inputs/revenue": "Revenue", "inputs/capex": "Costs",
         "financing": "Funding", "inputs/tax": "Tax", "results": "Results", "statements": "Statements", "debt-metrics": "Debt", "scenarios": "Scenarios",
         "history": "History"}
HOURS = "project_setup.technical.p50_hours"


@pytest.fixture
def frame(monkeypatch):
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    monkeypatch.setenv("FINCO_WORKSPACE_B1", "1")
    return monkeypatch


def without_joint_save(route):
    """A server from before the one request for all documents: the page saves them one after the other, in its fixed order."""
    reply = route.fetch()
    body = reply.json()
    (body.get("save_all") or {}).pop("workspace_documents", None)
    route.fulfill(response=reply, body=json.dumps(body))


@pytest.fixture
def opened(browser, live_server, frame, request):  # noqa: F811
    """A new project in the new workspace; the test ends with no page error."""
    made = []

    def make(kind="solar", at="overview", name="", older_server=False):
        uid = f"b1a-{request.node.name}{name}"[:60]
        context, page, record, errors = session(browser, live_server, uid, kind)
        made.append((context, errors))
        if older_server:
            page.route("**/v2/model-react/workspace?*", without_joint_save)
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#{at}")
        page.wait_for_selector("[data-frame-header]", timeout=30000)
        return context, page, record

    yield make
    for context, errors in made:
        for page in context.pages:
            page.unroute_all(behavior="ignoreErrors")          # a read that is still under way when the test ends
        context.close()
        # Refused and cut requests are part of these tests; a script error never is.
        assert not [e for e in errors if "Failed to load resource" not in e], errors


def go(page, page_id):
    page.locator(f"[data-page-link='{page_id}']").click()
    page.wait_for_selector(f"[data-frame-page='{page_id}']")


def status(page, text, timeout=30000):
    page.wait_for_function("t => document.querySelector('[data-frame-status]')?.textContent.includes(t)", arg=text, timeout=timeout)


def field(page, field_id):
    return page.locator(f"[data-field-id='{field_id}']:visible")


def set_field(page, field_id, value):
    box = field(page, field_id)
    box.wait_for()
    box.fill(value)


def saved_text(context, base, record, field_id=HOURS):
    rows = api(context, base, f"/v2/model-react/fields/project_setup?project={record.project_code}")["fields"]
    return f"{float(next(r['value'] for r in rows if r['field_id'] == field_id)):g}"


def stored(record):
    from app.persistence.db import get_connection
    with get_connection() as conn:
        row = conn.execute("SELECT draft_snapshot_json FROM workspace_states WHERE project_id = ?", (record.project_id,)).fetchone()
    return json.loads(row[0])


def content_hash(context, base, record):
    return api(context, base, f"/v2/model-react/workspace?project={record.project_code}")["workbook"]["composite_hash"]


def stage_tax_limit(page):
    go(page, "tax")
    box = page.locator("[data-tax-interest='limit']")
    box.wait_for()
    box.click()
    page.locator("[data-tax-interest='ebitda']").fill("30")
    page.locator("[data-tax-interest='threshold']").fill("3000")


def add_contract(page, name="ppa", share="100", price="55"):
    go(page, "revenue")
    page.get_by_role("button", name="Add contract").click()
    table = page.locator("[data-edit-table='contract']")
    table.wait_for()
    cell(page, 0, "amount").fill(share)
    cell(page, 0, "price").fill(price)
    return table


def cell(page, row, column):
    return page.locator("[data-edit-table='contract'] tbody tr").nth(row).locator(f"[data-cell='{column}']")


def paste(page, row, column, text):
    cell(page, row, column).evaluate("""(el, text) => { el.focus(); const data = new DataTransfer(); data.setData('text/plain', text);
        el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true })); }""", text)


def axe_violations(page):
    source = os.environ.get("FINCO_AXE_CORE_PATH")
    if not source:
        pytest.skip("FINCO_AXE_CORE_PATH is required for the axe check")
    if not page.evaluate("Boolean(window.axe)"):
        page.evaluate(Path(source).read_text())
    found = page.evaluate("async () => (await window.axe.run(document)).violations")
    return [(v["id"], v["nodes"][0]["html"][:160]) for v in found]


# ── switch, addresses and pages ─────────────────────────────────────────────

def test_the_switch_is_off_by_default_and_then_the_page_is_unchanged(browser, live_server, monkeypatch):  # noqa: F811
    from app.v2.react_poc_router import _render_host
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    monkeypatch.delenv("FINCO_WORKSPACE_B1", raising=False)
    off = _render_host("x").body
    monkeypatch.setenv("FINCO_WORKSPACE_B1", "yes")
    assert _render_host("x").body == off
    monkeypatch.setenv("FINCO_WORKSPACE_B1", "1")
    assert _render_host("x").body.replace(b' data-workspace-frame="true"', b"") == off
    monkeypatch.delenv("FINCO_WORKSPACE_B1")
    context, page, record, _ = session(browser, live_server, "b1a-off", "solar")
    try:
        page.goto(f"{live_server}/v2/model-react/{record.project_code}")
        page.wait_for_selector("[data-workflow-bar='true']")
        assert page.locator(".wsf").count() == 0
    finally:
        context.close()


def test_every_old_address_opens_its_page_and_back_returns(opened, live_server):  # noqa: F811
    _, page, record = opened()
    for address, title in {**PAGES, "inputs": "Project", "inputs/capex/monthly": "Costs", "inputs/opex": "Costs", "inputs/opex/years": "Costs", "analysis": "Scenarios",
                           "diagnostics": "History", "trust": "History"}.items():
        page.evaluate("a => { window.location.hash = a; }", address)
        page.wait_for_function("t => document.querySelector('.wsf-title h1')?.textContent === t", arg=title)
        assert page.locator("h1").count() == 1
        assert page.locator("[data-page-link][aria-current='page']").inner_text() == title
    page.go_back()
    page.wait_for_function("() => window.location.hash === '#diagnostics'")
    assert page.locator(".wsf-parts [aria-current='page']").inner_text() == "Model checks"


@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_every_input_is_on_exactly_one_page(opened, live_server, kind):  # noqa: F811
    context, page, record = opened(kind)
    code = record.project_code
    editable = set()
    for sheet in ("project_setup", "revenue"):
        rows = api(context, live_server, f"/v2/model-react/fields/{sheet}?project={code}")["fields"]
        editable |= {r["field_id"] for r in rows if r["binding_label"] == "bound"}
    grid = api(context, live_server, f"/v2/model-react/inputs?project={code}")["grid"]["sections"]
    grid_rows = [r for s in grid for c in s["categories"] for r in c["rows"]]
    editable |= {r["field_id"] for r in grid_rows if r.get("editable") and r.get("field_id")}
    seen: dict[str, list[str]] = {}
    for page_id in ("project", "production", "revenue", "costs", "funding", "tax"):
        go(page, page_id)
        page.wait_for_load_state("networkidle")
        page.wait_for_function("() => ![...document.querySelectorAll('[role=status]')].some(e => /^Loading/.test(e.textContent))")
        for fid in page.eval_on_selector_all("[data-field-id]", "els => els.filter(e => e.offsetParent !== null && !e.matches('output')).map(e => e.dataset.fieldId)"):
            seen.setdefault(fid, []).append(page_id)
    assert not {f: p for f, p in seen.items() if len(p) > 1}, "a value has more than one control"
    ledger = kind in ("solar", "wind")
    elsewhere = {f for f in editable if f.startswith(("debt.", "capex.", "opex."))} | {"revenue.multistream.contracts", "revenue.merchant.price_curve_json",
                 "revenue.balancing.co2_price_curve_json", "project_setup.technical.cod_date", "project_setup.technical.construction_months"}
    if ledger:
        elsewhere |= {"revenue.balancing.co2_price_eur_mwh", "revenue.balancing.co2_enabled"}
    assert editable - elsewhere <= set(seen), sorted(editable - elsewhere - set(seen))
    go(page, "project")
    assert page.locator("[data-timing-use]").is_visible()


# ── one Save ────────────────────────────────────────────────────────────────

def test_old_and_new_workspace_store_the_same_bytes_and_give_the_same_results(browser, live_server, opened, frame):  # noqa: F811
    from tests.model_react_mvp_acceptance import explicit_run
    documents, results = [], []
    for framed in (True, False):
        if framed:
            context, page, record = opened()
            go(page, "production")
            set_field(page, HOURS, "1525")
            set_field(page, "project_setup.technical.plant_availability_pct", "98.5")
            go(page, "tax")
            set_field(page, "tax.assumptions.cit_rate_pct", "22")
            status(page, "3 changes not saved")
            page.locator("[data-frame-save-run]").click()
            status(page, "Results are up to date", 180000)
        else:
            frame.delenv("FINCO_WORKSPACE_B1")
            context, page, record, _ = session(browser, live_server, "b1a-same-old", "solar")
            page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs")
            set_field(page, HOURS, "1525")
            set_field(page, "project_setup.technical.plant_availability_pct", "98.5")
            set_field(page, "tax.assumptions.cit_rate_pct", "22")
            from tests.finco61_support import save_via_review
            save_via_review(page)
            page.wait_for_function("() => document.querySelector('[data-workflow-bar]')?.dataset.barFreshness === 'NOT_RUN'")
            explicit_run(page)
        documents.append(stored(record))
        run = runs(context, live_server, record)[0]
        found = api(context, live_server, f"/v2/model-react/insights?project={record.project_code}&run={run['history_id']}")["runs"][0]
        results.append([(m["key"], m.get("raw", m.get("value"))) for m in found["metrics"]])
        if not framed:
            context.close()
    assert documents[0] == documents[1]
    assert results[0] == results[1] and results[0]


def test_a_refused_save_keeps_the_change_runs_nothing_and_links_to_the_value(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical")
    before = content_hash(context, live_server, record)
    set_field(page, HOURS, "1525")
    page.route(SAVE_ALL, lambda r: r.fulfill(status=422, content_type="application/json", body=json.dumps(
        {"ok": False, "code": "CELL_REJECTED", "message": "Hours are not possible.", "section": "cells", "field_id": HOURS})))
    go(page, "results")
    page.locator("[data-frame-save-run]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert "Hours are not possible." in page.locator("[data-save-reason]").inner_text()
    page.unroute(SAVE_ALL)
    page.locator("[data-save-link='production']").click()
    assert field(page, HOURS).input_value() == "1525"
    status(page, "1 change not saved")
    assert content_hash(context, live_server, record) == before and runs(context, live_server, record) == []
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    assert saved_text(context, live_server, record) == "1525"


@pytest.mark.parametrize("stored_first", [True, False], ids=["stored", "not-stored"])
def test_a_lost_reply_blocks_save_and_run_until_checked(opened, live_server, stored_first):  # noqa: F811
    context, page, record = opened(at="inputs/technical")
    before = content_hash(context, live_server, record)
    set_field(page, HOURS, "1525")
    sent = []

    def lose(route):
        sent.append(1)
        if stored_first:
            route.fetch()
        route.abort()
    page.route(SAVE_ALL, lose)
    page.route("**/v2/model-react/workspace?*", lambda r: r.abort())
    page.route("**/v2/model-react/inputs?*", lambda r: r.abort())
    page.locator("[data-frame-save-run]").click()
    page.wait_for_selector("[data-check-now]")
    status(page, "could not confirm")
    for button in ("save", "run", "save-run"):
        assert page.locator(f"[data-frame-{button}]").is_disabled(), button
    page.keyboard.press("Control+s")
    assert sent == [1]
    page.unroute(SAVE_ALL)
    page.unroute("**/v2/model-react/workspace?*")
    page.unroute("**/v2/model-react/inputs?*")
    page.locator("[data-check-now]").click()
    status(page, "Saved" if stored_first else "1 change not saved")
    assert (content_hash(context, live_server, record) != before) is stored_first
    assert saved_text(context, live_server, record) == ("1525" if stored_first else saved_text(context, live_server, record))
    assert runs(context, live_server, record) == []
    if not stored_first:
        assert field(page, HOURS).input_value() == "1525"


def test_a_double_click_saves_and_runs_once(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical")
    set_field(page, HOURS, "1525")
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    status(page, "1 change not saved")
    page.locator("[data-frame-save-run]").evaluate("b => { b.click(); b.click(); b.click(); }")
    status(page, "Results are up to date", 180000)
    assert len([u for u in posts if "/save-all" in u]) == 1
    assert len([u for u in posts if re.search(r"/v2/workbook/run(\?|$)", u)]) == 1
    assert len(runs(context, live_server, record)) == 1


def test_a_second_writer_that_fails_is_reported_as_partly_saved(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical", older_server=True)
    set_field(page, HOURS, "1525")
    stage_tax_limit(page)
    page.route(TAX_SAVE, lambda r: r.fulfill(status=422, content_type="application/json", body='{"detail": "The limit is not possible."}')
               if r.request.method == "POST" else r.fallback())
    page.locator("[data-save-plan]").wait_for()                       # an older server: the steps are announced before the Save
    page.locator("[data-frame-save-run]").click()
    report = page.locator("[data-save-report='refused']")
    report.wait_for()
    assert report.get_attribute("data-saved") == "Production" and report.get_attribute("data-not-saved") == "Tax"
    status(page, "Partly saved")
    assert saved_text(context, live_server, record) == "1525"
    assert page.locator("[data-tax-interest='limit']").is_checked()
    assert page.locator("[data-frame-header]").get_attribute("data-unsaved") != "0"
    assert runs(context, live_server, record) == []
    page.unroute(TAX_SAVE)
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", 180000)
    assert len(runs(context, live_server, record)) == 1


def test_a_second_writer_without_a_reply_blocks_run_until_checked(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical", older_server=True)
    set_field(page, HOURS, "1525")
    stage_tax_limit(page)

    lost = []

    def lose(route):
        if route.request.method == "POST":
            lost.append(1)
            route.fetch()
        if lost:
            route.abort()
        else:
            route.fallback()
    page.route("**/v2/model-react/tax/interest*", lose)
    page.locator("[data-save-plan]").wait_for()                       # an older server: the steps are announced before the Save
    page.locator("[data-frame-save-run]").click()
    report = page.locator("[data-save-report='unknown']")
    report.wait_for()
    assert report.get_attribute("data-saved") == "Production" and report.get_attribute("data-not-saved") == "Tax"
    assert page.locator("[data-frame-run]").is_disabled() and page.locator("[data-frame-save-run]").is_disabled()
    page.unroute("**/v2/model-react/tax/interest*")
    page.locator("[data-check-now]").click()
    status(page, "Saved. Not run yet")
    assert runs(context, live_server, record) == []
    expect(page.locator("[data-frame-run]")).to_be_enabled()          # as soon as the saved project was read again


def test_changes_survive_every_page_and_undo_brings_values_back(opened, live_server):  # noqa: F811
    _, page, _ = opened(at="inputs/technical")
    field(page, HOURS).wait_for()
    first = field(page, HOURS).input_value()
    set_field(page, HOURS, "1525")
    stage_tax_limit(page)
    for page_id in ("costs", "funding", "scenarios", "history", "statements", "production"):
        go(page, page_id)
    status(page, "2 changes not saved")
    assert field(page, HOURS).input_value() == "1525"
    page.locator("h1").click()
    page.keyboard.press("Control+z")
    page.wait_for_function("([id, v]) => [...document.querySelectorAll(`[data-field-id='${id}']`)].some(e => e.value === v)", arg=[HOURS, first])
    page.locator("[data-frame-redo]").click()
    status(page, "2 changes not saved")


# ── contracts as a table ────────────────────────────────────────────────────

def test_contracts_are_typed_pasted_checked_undone_and_saved_as_a_table(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/revenue")
    add_contract(page, share="40,5", price="55.25")
    assert cell(page, 0, "amount").input_value() == "40.5"
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    book = json.loads(stored(record)["revenue_streams_json"]) if "revenue_streams_json" in stored(record) else None
    page.wait_for_function("() => document.querySelector(\"[data-edit-table='contract'] tbody tr:not([data-new])\") !== null")

    # Local dates and decimal commas are read; one wrong cell keeps every row out.
    rows = "Contract\tType\tStarts\tEnds\tShare\tPrice\nppa\tPPA\t31.12.2032\t31.12.2042\t30\t{}\nSolar two\tPPA\t2033-01-01\t2043-01-01\t20\t61,5"
    page.locator("[data-paste-open]").click()
    page.locator("[data-paste-text]").fill(rows.format("abc"))
    assert "Price" in page.locator("[data-paste-problem]").inner_text() and page.locator("[data-paste-apply]").is_disabled()
    page.locator("[data-paste-text]").fill(rows.format("1.234"))
    page.wait_for_selector("[data-paste-mark='ask']")
    assert page.locator("[data-paste-apply]").is_disabled()
    page.locator("[data-paste-mark] input").first.check()
    page.locator("[data-paste-apply]").click()
    page.wait_for_selector("[data-edit-table='contract'] tbody tr:nth-child(2)")
    assert cell(page, 0, "price").input_value() == "1234" and cell(page, 0, "starts").input_value() == "2032-12-31"
    assert cell(page, 1, "price").input_value() == "61.5"

    # The whole paste is one step back.
    page.locator("[data-frame-undo]").click()
    page.wait_for_function("() => document.querySelectorAll(\"[data-edit-table='contract'] tbody tr\").length === 1")
    assert cell(page, 0, "price").input_value() == "55.25"
    page.locator("[data-frame-redo]").click()
    page.wait_for_selector("[data-edit-table='contract'] tbody tr:nth-child(2)")

    # A block pasted on cells fills them; a bad one changes nothing.
    paste(page, 0, "price", "60\n6x")
    page.wait_for_selector("[data-paste-problem]")
    page.keyboard.press("Escape")
    assert cell(page, 0, "price").input_value() == "1234"
    paste(page, 0, "price", "60\n62")
    page.locator("[data-paste-apply]").click()
    assert [cell(page, r, "price").input_value() for r in (0, 1)] == ["60", "62"]

    # Enter goes down, Tab goes on, Ctrl+S saves and never runs.
    cell(page, 0, "price").click()
    page.keyboard.press("Enter")
    assert cell(page, 1, "price").evaluate("e => e === document.activeElement")
    page.keyboard.press("Tab")
    assert cell(page, 1, "rise").evaluate("e => e === document.activeElement")
    cell(page, 1, "rise").fill("2")
    page.keyboard.press("Control+s")
    status(page, "Saved. Not run yet")
    assert runs(context, live_server, record) == []
    revenue = api(context, live_server, f"/v2/model-react/revenue?project={record.project_code}")
    streams = json.loads(revenue["contracts"]["raw"])["streams"]
    assert [(s["id"], s["price_eur_mwh"], s["volume_share"], s["indexation_rate"]) for s in streams] == [("ppa", 60, 0.3, 0), ("Solar two", 62, 0.2, 0.02)]
    assert book is None or book["streams"][0]["volume_share"] == 0.405


def test_a_missing_value_is_named_and_nothing_is_sent(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/revenue")
    add_contract(page)
    before = content_hash(context, live_server, record)
    cell(page, 0, "price").fill("")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused'], [data-save-report='faulty']")
    assert cell(page, 0, "price").get_attribute("aria-invalid") == "true"
    assert content_hash(context, live_server, record) == before


def test_several_contracts_change_together_and_a_delete_asks_first(opened, live_server):  # noqa: F811
    _, page, _ = opened(at="inputs/revenue")
    add_contract(page, share="40")
    page.locator("[data-open-row]").first.click()
    page.locator("[data-table-details]").get_by_role("button", name="Copy").click()
    page.wait_for_selector("[data-edit-table='contract'] tbody tr:nth-child(2)")
    page.get_by_label("Choose every contract").check()
    bulk = page.locator("[data-bulk='2']")
    bulk.locator("select").first.select_option("price")
    bulk.locator("input").fill("70")
    page.locator("[data-bulk-apply]").click()
    assert [cell(page, r, "price").input_value() for r in (0, 1)] == ["70", "70"]
    page.locator("[data-bulk-delete]").click()
    assert "last contract" in page.locator("[data-table-message='error']").inner_text()
    page.get_by_label("Choose ppa", exact=True).uncheck()
    page.locator("[data-bulk-delete]").click()
    dialog = page.get_by_role("alertdialog").or_(page.get_by_role("dialog"))
    dialog.get_by_role("button", name="Delete").click()
    page.wait_for_function("() => document.querySelectorAll(\"[data-edit-table='contract'] tbody tr\").length === 1")


# ── sizes, access, example ──────────────────────────────────────────────────

@pytest.mark.parametrize("width", [1440, 1024, 390])
def test_pages_fit_and_have_no_access_problem(opened, live_server, width):  # noqa: F811
    _, page, _ = opened("wind", at="inputs/revenue")
    page.set_viewport_size({"width": width, "height": 900})
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="Add contract").click()
    page.locator("[data-open-row]").first.click()
    page.wait_for_selector("[data-table-details]")
    for address in PAGES:
        page.evaluate("a => { window.location.hash = a; }", address)
        page.wait_for_function("t => document.querySelector('.wsf-title h1')?.textContent === t", arg=PAGES[address])
        page.wait_for_load_state("networkidle")
        page.wait_for_function("() => !document.querySelector('.wsf-page').innerText.includes('Loading')")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), address
        assert axe_violations(page) == [], address
    if width == 390:
        page.locator("[data-page-select]").select_option("revenue")
        page.wait_for_selector("[data-frame-page='revenue']")
        assert page.locator("[data-edit-table='contract'] table").count() == 0
        page.add_style_tag(content="* { font-family: 'DejaVu Sans' !important }")      # a wide font, as on some computers
        for address in PAGES:
            page.evaluate("a => { window.location.hash = a; }", address)
            page.wait_for_function("t => document.querySelector('.wsf-title h1')?.textContent === t", arg=PAGES[address])
            page.wait_for_load_state("networkidle")
            page.wait_for_function("() => !document.querySelector('.wsf-page').innerText.includes('Loading')")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), address


def test_the_keyboard_alone_changes_saves_and_moves_between_pages(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical")
    field(page, HOURS).wait_for()
    field(page, HOURS).focus()
    page.keyboard.press("Control+a")
    page.keyboard.type("1525")
    page.keyboard.press("Control+s")
    status(page, "Saved. Not run yet")
    assert saved_text(context, live_server, record) == "1525" and runs(context, live_server, record) == []
    page.locator("[data-page-link='tax']").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("[data-frame-page='tax']")
    page.locator(".wsf-more summary").focus()
    page.keyboard.press("Enter")
    assert page.get_by_role("link", name="My projects").is_visible()
    page.keyboard.press("Escape")
    assert page.locator(".wsf-more summary").evaluate("e => e === document.activeElement")


def test_only_an_example_project_is_read_only(browser, live_server, frame):  # noqa: F811
    from app.persistence.db import get_connection
    context, page, record, _ = session(browser, live_server, "b1a-example", "solar")
    try:
        with get_connection() as connection:
            connection.execute("UPDATE projects SET project_role='reference', is_protected=1, project_origin='factory_template' WHERE project_id=?",
                               (record.project_id,))
            connection.commit()
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/technical")
        page.wait_for_selector("[data-frame-header]")
        status(page, "Example project. Read only")
        assert page.locator("[data-frame-save], [data-frame-run], [data-frame-save-run]").count() == 0
        page.wait_for_selector("[data-production-page]")
        assert page.locator("input[data-field-id]:visible").count() > 3
        assert page.locator("input[data-field-id]:not([disabled]):visible").count() == 0
    finally:
        context.close()


def test_a_user_project_never_says_read_only(opened):
    _, page, _ = opened()
    for page_id in ("project", "production", "revenue", "costs", "funding", "tax"):
        go(page, page_id)
        page.wait_for_load_state("networkidle")
        assert "read-only" not in page.locator(".wsf-title").inner_text().lower() and "Example project" not in page.locator(".wsf-head").inner_text()


# ── search ──────────────────────────────────────────────────────────────────

def search(page, text):
    page.keyboard.press("Control+k")
    page.keyboard.type(text)


def test_search_goes_to_the_value_and_keeps_unsaved_changes(opened, live_server):  # noqa: F811
    _, page, _ = opened(at="inputs/technical")
    set_field(page, HOURS, "1525")
    go(page, "revenue")
    page.get_by_role("button", name="Add contract").click()
    cell(page, 0, "name").fill("North field")
    for text, page_id, focused in (("CIT", "tax", "tax.assumptions.cit_rate_pct"), ("p50 oper", "production", HOURS), ("installed", "project", "project_setup.technical.capacity_mw")):
        search(page, text)
        page.locator("[data-found]").first.wait_for()
        page.keyboard.press("Enter")
        page.wait_for_selector(f"[data-frame-page='{page_id}']")
        page.wait_for_function("id => document.activeElement?.dataset.fieldId === id", arg=focused)
    assert field(page, "project_setup.technical.capacity_mw").is_visible()
    # A contract, a cost line and a form control without a stored field id.
    search(page, "north fi")
    page.locator("[data-found='contract:North field']").click()
    page.wait_for_function("() => document.activeElement?.dataset.cell === 'name' && document.activeElement.value === 'North field'")
    search(page, "Balance of plant")
    page.locator("[data-found^='line:']").first.click()
    page.wait_for_selector("[data-frame-page='costs']")
    page.wait_for_function("() => document.activeElement?.closest('[data-line]') !== null")
    search(page, "annual interest limit")
    page.locator("[data-found^='mark:']").first.click()
    page.wait_for_function("() => document.activeElement?.type === 'checkbox'")
    status(page, "changes not saved")
    go(page, "production")
    assert field(page, HOURS).input_value() == "1525"


def test_search_says_when_nothing_is_found_and_never_lists_a_locked_value(opened, live_server):  # noqa: F811
    _, page, _ = opened()
    search(page, "zzzz")
    page.wait_for_selector("[data-found-none]")
    page.keyboard.press("Escape")
    assert page.locator(".wsf-found").count() == 0
    search(page, "project type")                                      # fixed when the project was made
    page.wait_for_timeout(1500)
    assert page.locator("[data-found='field:project_setup.identity.project_type']").count() == 0
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 390, "height": 800})
    page.locator("[data-frame-search]").click()
    page.keyboard.type("dscr")
    page.locator("[data-found]").first.click()
    page.wait_for_selector("[data-frame-page='funding'], [data-frame-page='debt']")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


# ── nothing typed is lost, nothing unseen is saved ──────────────────────────

def test_undo_across_two_pages_saves_the_contract_that_is_shown(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/revenue")
    add_contract(page, price="55")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    cell(page, 0, "price").fill("60")
    set_and_leave(page, "production", HOURS, "1525")
    go(page, "revenue")
    cell(page, 0, "price").fill("70")
    page.locator("[data-frame-undo]").click()
    page.wait_for_function("() => document.querySelector(\"[data-edit-table='contract'] [data-cell='price']\").value === '60'")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    raw = api(context, live_server, f"/v2/model-react/revenue?project={record.project_code}")["contracts"]["raw"]
    assert json.loads(raw)["streams"][0]["price_eur_mwh"] == 60
    assert saved_text(context, live_server, record) == "1525"


def set_and_leave(page, page_id, field_id, value):
    go(page, page_id)
    set_field(page, field_id, value)
    page.locator("h1").click()


def test_the_page_waits_while_a_save_is_open_and_the_cursor_comes_back(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical")
    set_field(page, HOURS, "1525")
    held = []
    page.route(SAVE_ALL, lambda r: held.append(r))
    page.keyboard.press("Control+s")
    page.wait_for_selector("[data-held]")
    page.keyboard.type("9")
    page.keyboard.press("Control+z")
    assert field(page, HOURS).input_value() == "1525"
    page.wait_for_timeout(300)
    held[0].continue_()
    status(page, "Saved")
    page.wait_for_function("id => document.activeElement?.dataset.fieldId === id", arg=HOURS)
    assert saved_text(context, live_server, record) == "1525" and page.locator("[data-held]").count() == 0


def co2_on(page, price):
    if not page.locator("[data-co2-enabled-select]").is_visible():
        page.locator("[data-co2-toggle]").click()
    page.locator("[data-co2-enabled-select]").select_option(index=1)
    page.locator("[data-co2-scalar-input]").fill(price)


@pytest.mark.parametrize("reply", ["refused", "cut"])
def test_a_price_saved_by_someone_else_never_replaces_the_typed_one(opened, live_server, reply):  # noqa: F811
    context, page, record = opened(at="inputs/revenue")
    co2_on(page, "7")
    other = context.new_page()
    other.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/revenue")
    other.wait_for_selector("[data-co2-toggle]")
    co2_on(other, "5")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    if reply == "cut":
        page.route("**/v2/model-react/revenue/curves*", lambda r: r.abort() if r.request.method == "POST" else r.fallback())
    page.locator("[data-frame-save]").click()
    page.wait_for_selector(f"[data-save-report='{'refused' if reply == 'refused' else 'unknown'}']")
    if reply == "cut":
        page.unroute("**/v2/model-react/revenue/curves*")
        page.locator("[data-check-now]").click()
        page.wait_for_selector("[data-frame-note='error']")
        assert "was not saved" in page.locator("[data-frame-note]").inner_text()
    assert page.locator("[data-co2-scalar-input]").input_value() == "7"
    status(page, "not saved")
    page.wait_for_selector("[data-curves-unresolved-lock]")
    page.locator("[data-frame-save]").click()                         # the other price has to be seen first
    page.wait_for_function("() => document.querySelector('[data-save-reason]')?.textContent.includes('saved prices changed')")
    page.locator("[data-curves-ack-unlock]").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    curves = api(context, live_server, f"/v2/model-react/revenue/curves?project={record.project_code}")["curves"]
    assert float(curves["co2"]["scalar_eur_mwh"]) == 7


def test_tax_terms_continue_after_someone_else_saved_something_else(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/tax")
    stage_tax_limit(page)
    other = context.new_page()
    other.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/technical")
    set_field(other, HOURS, "1525")
    other.locator("[data-frame-save]").click()
    status(other, "Saved")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert "Save again" in page.locator("[data-save-reason]").inner_text()
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    assert page.locator("[data-tax-interest='ebitda']").input_value() == "30"
    assert saved_text(context, live_server, record) == "1525"


def test_the_starting_plan_of_a_battery_is_saved_after_it_was_reviewed(opened, live_server, monkeypatch):  # noqa: F811
    import app.services.reference_seed_service as seeds
    monkeypatch.setattr(seeds, "create_reference_seeded_project", lambda user_id, requested_name, **_: seeds.create_storage_project_once(
        user_id=user_id, requested_name=requested_name, capacity_mw=20.0, country_market="HR", create_request_id="0b1c2d3e-0000-4000-8000-000000000001")[0])
    _, page, _ = opened("storage", at="inputs/technical")
    page.locator("[data-bess-ack]").wait_for()
    assert page.locator("[data-frame-save]").is_disabled()
    page.locator("[data-bess-ack]").check()
    status(page, "1 change not saved")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    assert page.locator("[data-bess-ack]").count() == 0


def test_search_does_not_list_a_control_of_a_locked_form(opened, live_server):  # noqa: F811
    def lock(route):
        reply = route.fetch()
        route.fulfill(response=reply, body=json.dumps({**reply.json(), "editable": False}))
    _, page, _ = opened()
    page.route("**/v2/model-react/tax/interest?*", lock)
    search(page, "limit the interest")
    page.wait_for_timeout(2500)
    assert not [t for t in page.locator("[data-found]").all_inner_texts() if "Limit the interest" in t]


def elsewhere(context, base, record, at):
    """The same project in a second window: someone else."""
    other = context.new_page()
    other.goto(f"{base}/v2/model-react/{record.project_code}#{at}")
    other.wait_for_selector("[data-frame-header]")
    return other


def save_hours(page, value):
    go(page, "production")
    set_field(page, HOURS, value)
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")


def test_a_contract_is_saved_after_another_page_was(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/revenue")
    add_contract(page, price="55")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    save_hours(page, "1525")
    go(page, "revenue")
    cell(page, 0, "price").fill("60")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    # Someone else saves another page while a contract is open here: the contract goes on.
    cell(page, 0, "price").fill("65")
    save_hours(elsewhere(context, live_server, record, "inputs/technical"), "1600")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    page.wait_for_timeout(1500)                                       # the contracts are read again beside the refusal
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    raw = api(context, live_server, f"/v2/model-react/revenue?project={record.project_code}")["contracts"]["raw"]
    assert json.loads(raw)["streams"][0]["price_eur_mwh"] == 65 and saved_text(context, live_server, record) == "1600"


def test_the_same_field_saved_by_someone_else_is_shown_before_it_is_replaced(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical")
    set_field(page, HOURS, "1525")
    save_hours(elsewhere(context, live_server, record, "inputs/technical"), "1777")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    page.locator("[data-frame-save]").click()                         # at once: the refusal ends only when the difference is known
    page.wait_for_selector("[data-save-report='faulty'] [data-keep-mine]")
    assert "1777" in page.locator("[data-save-report='faulty']").inner_text() and field(page, HOURS).input_value() == "1525"
    assert saved_text(context, live_server, record) == "1777"
    page.locator("[data-keep-mine]").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    assert saved_text(context, live_server, record) == "1525"


def contingency(page):
    go(page, "costs")
    box = page.locator("[data-contingency-panel] input, [data-contingency-input]").first
    box.wait_for()
    return box


def test_a_contingency_survives_a_failed_read_and_someone_elses_save(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/capex")
    box = contingency(page)
    box.fill("7")
    save_hours(elsewhere(context, live_server, record, "inputs/technical"), "1600")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert "Save again" in page.locator("[data-save-reason]").inner_text() and box.input_value() == "7"
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    # Stored, but the read after it fails: the check settles it once the network is back.
    box.fill("8")
    lost = []

    def after_post(route):
        if route.request.method == "POST":
            lost.append(1)
        route.abort() if lost and route.request.method == "GET" else route.fallback()
    page.route(re.compile("cost|contingency"), after_post)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]", timeout=30000)
    page.unroute(re.compile("cost|contingency"))
    page.locator("[data-check-now]").click()
    status(page, "Saved. Not run yet")
    assert box.input_value() == "8" and page.locator("[data-held]").count() == 0


def test_a_failed_read_keeps_the_page_and_what_is_not_saved(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/technical")
    set_field(page, HOURS, "1525")
    stage_tax_limit(page)
    posted = []
    page.on("request", lambda r: posted.append(1) if "/save-all" in r.url else None)
    page.route("**/v2/model-react/workspace?*", lambda r: r.fulfill(status=502, body="") if posted else r.fallback())
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-read-failed]")
    page.unroute("**/v2/model-react/workspace?*")
    page.locator("[data-read-failed] button").click()
    page.wait_for_selector("[data-read-failed]", state="detached")
    page.wait_for_function("() => !document.querySelector('[data-held]')", timeout=30000)
    if page.locator("[data-frame-save]").is_enabled():
        page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    assert page.locator("[data-tax-interest='ebitda']").input_value() == "30" and saved_text(context, live_server, record) == "1525"


def test_a_lost_tax_reply_never_hides_what_someone_else_saved(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/tax")
    stage_tax_limit(page)
    other = elsewhere(context, live_server, record, "inputs/tax")
    stage_tax_limit(other)
    other.locator("[data-tax-interest='ebitda']").fill("20")
    other.locator("[data-frame-save]").click()
    status(other, "Saved")
    page.route(TAX_SAVE, lambda r: r.abort() if r.request.method == "POST" else r.fallback())
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    page.unroute(TAX_SAVE)
    page.locator("[data-check-now]").click()
    page.wait_for_selector("[data-frame-note='error']")
    assert "20 %" in page.locator("[data-frame-note]").inner_text()
    page.locator("[data-tax-keep]").click()
    page.wait_for_selector("[data-tax-keep]", state="detached")
    assert page.locator("[data-tax-interest='ebitda']").input_value() == "30"
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")


def test_co_investor_terms_typed_here_survive_terms_saved_by_someone_else(opened, live_server):  # noqa: F811
    from tests.model_react_rcm_investors_acceptance import add_contribution, add_holder

    def fill(p, name):
        p.wait_for_selector("[data-investors-panel='true']", state="attached")
        p.evaluate("() => { for (let e = document.querySelector('[data-investors-panel]'); e; e = e.parentElement) if (e.tagName === 'DETAILS') e.open = true; "
                   "document.querySelectorAll('[data-investors-panel] details').forEach((d) => { d.open = true; }); }")
        p.fill("[data-inv='agreement_id']", name)
        if p.locator("[data-inv-holder='0']").count() == 0:
            add_holder(p, 0, "HOLDER-1", "100", "1000")
            add_contribution(p, 0, "HOLDER-1", "2029-01-31", "1000")

    context, page, record = opened(at="financing")
    fill(page, "AGR-MINE")
    other = elsewhere(context, live_server, record, "financing")
    fill(other, "AGR-OTHER")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    for _ in range(3):                                                  # refused, then the other terms are named, then saved
        page.locator("[data-frame-save]").click()
        page.wait_for_function("() => document.querySelector('[data-frame-save]') && !document.querySelector('[data-held]')")
        if page.locator("[data-frame-header]").get_attribute("data-unsaved") == "0":
            break
        page.wait_for_selector("[data-save-report='refused']")
        assert page.locator("[data-inv='agreement_id']").input_value() == "AGR-MINE"
        seen = page.locator("[data-save-reason]").inner_text()
    assert "AGR-OTHER" in seen, seen
    status(page, "Saved. Not run yet")
    assert page.locator("[data-inv='agreement_id']").input_value() == "AGR-MINE"


# ── fields the combined save does not take, and values outside the assumption table ──────────

NAME, CAPACITY, GEARING = "project_setup.identity.project_name", "project_setup.technical.capacity_mw", "debt.senior.gearing_pct"


def sheet_value(context, base, record, field_id):
    rows = api(context, base, f"/v2/model-react/fields/{field_id.split('.')[0]}?project={record.project_code}")["fields"]
    return next(r for r in rows if r["field_id"] == field_id)["value"]


def ready(page, page_id):
    """The page has read its values and takes changes. Without this a slow server lets the test below pass over the fields of a page."""
    if page_id == "production":
        page.wait_for_selector("[data-production-page]", timeout=30000)
    page.wait_for_function("() => document.querySelector('[data-frame-page] input:not(:disabled), [data-frame-page] select:not(:disabled)')", timeout=30000)


def takes_changes(page, field_id):
    """A field is closed for a moment after the save before it; one that stays closed is not for the user to change."""
    from playwright.sync_api import TimeoutError as TooLong
    try:
        page.wait_for_function("id => [...document.querySelectorAll(`[data-field-id='${id}']`)].some(e => e.offsetParent && !e.matches(':disabled'))", arg=field_id, timeout=5000)
        return True
    except TooLong:
        return False


@pytest.mark.parametrize("sheet", ["project_setup", "revenue"])
def test_every_field_of_a_form_can_be_saved(opened, live_server, sheet):  # noqa: F811
    """Each bound field outside the assumption table, one at a time, with another value of its own kind."""
    context, page, record = opened(at="inputs/project")
    code = record.project_code
    grid = {r["field_id"] for s in api(context, live_server, f"/v2/model-react/inputs?project={code}")["grid"]["sections"] for c in s["categories"] for r in c["rows"]
            if r.get("editable")}
    rows = [r for r in api(context, live_server, f"/v2/model-react/fields/{sheet}?project={code}")["fields"] if r["binding_label"] == "bound" and r["field_id"] not in grid]
    refused, tried = {}, []
    for page_id in ("project", "production", "revenue"):
        go(page, page_id)
        ready(page, page_id)
        for row in rows:
            fid, box = row["field_id"], field(page, row["field_id"])
            if fid in tried or box.count() == 0 or box.evaluate("e => e.tagName") == "OUTPUT":
                continue
            choice = box.get_attribute("type") == "radio"
            if not takes_changes(page, fid):
                continue
            old = str(row["value"] if row["value"] is not None else "")
            if choice:                                                            # one of several answers: take one that is not chosen
                page.locator("[data-yield-basis]:not(:checked):visible").last.check()
            elif box.evaluate("e => e.tagName") == "SELECT":
                other = [o for o in box.locator("option").evaluate_all("os => os.map(o => o.value)") if o and o != old]
                if not other:
                    continue
                value = other[0]
                box.select_option(value)
            else:
                value = "2031-01-01" if row["field_type"] == "date" else "Another name" if row["field_type"] in ("text", "str", None) else str(float(old or 1) + 1)
                box.fill(value)
            tried.append(fid)
            page.locator("[data-frame-save]").click()
            page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0' || document.querySelector('[data-save-report]')")
            if page.locator("[data-save-report]").count():
                refused[fid] = page.locator("[data-save-report]").inner_text()
                page.locator("[data-frame-undo]").click()
                continue
            status(page, "Saved")
    assert not refused and tried, refused
    if sheet == "project_setup":
        assert {NAME, CAPACITY, "project_setup.technical.yield_loss_basis"} <= set(tried)


def test_name_and_capacity_are_saved_with_every_other_change(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/project", older_server=True)
    set_field(page, NAME, "Renamed here")
    set_field(page, CAPACITY, "61")
    go(page, "production")
    set_field(page, HOURS, "1533")
    assert page.locator("[data-frame-header]").get_attribute("data-unsaved") == "3"
    # The first answer about the capacity is lost: what was saved before it stays saved, and Run waits.
    page.route("**/v2/workbook/update", lambda r: (r.fetch(), r.abort()) if CAPACITY in (r.request.post_data or "") else r.fallback())
    page.locator("[data-save-plan]").wait_for()                       # an older server: the steps are announced before the Save
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]", timeout=30000)
    page.unroute("**/v2/workbook/update")
    assert saved_text(context, live_server, record) == "1533" and sheet_value(context, live_server, record, NAME) == "Renamed here"
    assert page.locator("[data-frame-save]").is_disabled()
    page.locator("[data-check-now]").click()
    status(page, "Saved. Not run yet")
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")
    assert float(sheet_value(context, live_server, record, CAPACITY)) == 61


def rename_there(context, base, record, value):
    other = elsewhere(context, base, record, "inputs/project")
    set_field(other, NAME, value)
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    other.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")


def test_a_name_made_of_digits_is_not_read_as_a_number(opened, live_server):  # noqa: F811
    """"001" and "1" are two names. A lost answer is confirmed only by the name that was sent."""
    context, page, record = opened(at="inputs/project")
    set_field(page, NAME, "  001 ")
    page.route("**/v2/workbook/update", lambda r: r.abort())              # never arrives
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]", timeout=30000)
    page.unroute("**/v2/workbook/update")
    rename_there(context, live_server, record, "1")
    page.locator("[data-check-now]").click()
    page.wait_for_function("() => !document.querySelector('[data-check-now]')")
    assert page.locator("[data-frame-header]").get_attribute("data-unsaved") == "1" and field(page, NAME).input_value() == "  001 "
    assert sheet_value(context, live_server, record, NAME) == "1"
    for _ in range(3):
        if page.locator("[data-keep-mine]").count():
            page.locator("[data-keep-mine]").click()
        page.locator("[data-frame-save]").click()
        page.wait_for_function("() => !document.querySelector('[data-frame-save]').disabled || document.querySelector('[data-frame-header]').dataset.unsaved === '0'")
        page.wait_for_load_state("networkidle")
        if page.locator("[data-frame-header]").get_attribute("data-unsaved") == "0":
            break
    assert sheet_value(context, live_server, record, NAME) == "001"       # stored without the spaces at both ends, and read as saved
    set_field(page, NAME, "1")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    assert sheet_value(context, live_server, record, NAME) == "1"


@pytest.mark.parametrize("read", ["slow", "failed"])
@pytest.mark.parametrize("field_id,page_id,address,mine,theirs", [
    (GEARING, "funding", "financing", "61", "52"), (CAPACITY, "project", "inputs/project", "61", "52"), (NAME, "project", "inputs/project", "Mine", "Theirs"),
    (NAME, "project", "inputs/project", "Mine", "ORIGINAL IN CAPITALS"),
], ids=["gearing", "capacity", "name", "name-in-capitals"])
def test_a_field_outside_the_table_is_never_replaced_unseen(opened, live_server, read, field_id, page_id, address, mine, theirs):  # noqa: F811
    context, page, record = opened(at=address)
    if theirs == "ORIGINAL IN CAPITALS":                                  # another name, though only the letters' size differs
        theirs = str(sheet_value(context, live_server, record, field_id)).upper()
    set_field(page, field_id, mine)
    other = elsewhere(context, live_server, record, address)
    set_field(other, field_id, theirs)
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    other.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")
    stored_there = str(sheet_value(context, live_server, record, field_id))
    lists = f"**/fields/{field_id.split('.')[0]}?*"
    page.route(lists, lambda r: r.fulfill(status=502, body="") if read == "failed" else (time.sleep(2), r.fallback()))
    for _ in range(2):
        page.locator("[data-frame-save]").click()
        page.wait_for_selector("[data-save-report]", timeout=30000)
        page.wait_for_function("() => !document.querySelector('[data-frame-save]').disabled", timeout=30000)
        assert str(sheet_value(context, live_server, record, field_id)) == stored_there
    page.unroute(lists)
    for _ in range(2):                                                  # readable again: a Save reads the values, the next one shows both
        if not page.locator("[data-keep-mine]").count():
            page.locator("[data-frame-save]").click()
            page.wait_for_function("() => !document.querySelector('[data-frame-save]').disabled && document.querySelector('[data-save-report]')")
            assert str(sheet_value(context, live_server, record, field_id)) == stored_there
    page.wait_for_selector("[data-save-report='faulty'] [data-keep-mine]", timeout=30000)
    assert theirs in page.locator("[data-save-report='faulty']").inner_text() and field(page, field_id).input_value() == mine
    page.locator("[data-keep-mine]").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    now = str(sheet_value(context, live_server, record, field_id))
    assert now == mine or float(now) == float(mine)


@pytest.mark.parametrize("theirs", [None, "9"], ids=["another-page", "same-contingency"])
def test_a_contingency_that_did_not_arrive_goes_on_after_someone_elses_save(opened, live_server, theirs):  # noqa: F811
    context, page, record = opened(at="inputs/capex")
    box = contingency(page)
    box.fill("7")
    calls = re.compile("contingency")
    page.route(calls, lambda r: r.abort() if r.request.method == "POST" else r.fallback())
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    page.unroute(calls)
    if theirs is None:
        save_hours(elsewhere(context, live_server, record, "inputs/technical"), "1600")
    else:
        other = elsewhere(context, live_server, record, "inputs/capex")
        contingency(other).fill(theirs)
        other.locator("[data-frame-save]").click()
        status(other, "Saved. Not run yet")
        go(page, "production")                                          # the answer is read on another page than Costs
    page.locator("[data-check-now]").click()
    note = page.locator("[data-frame-note]")
    note.wait_for()
    assert ("Saved now: 9 %" in note.inner_text()) is (theirs is not None), note.inner_text()
    go(page, "costs")
    assert box.input_value() == "7" and box.is_enabled()
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    assert box.input_value() == "7" and (theirs is not None or saved_text(context, live_server, record) == "1600")
