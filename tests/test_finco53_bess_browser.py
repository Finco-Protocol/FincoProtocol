"""FINCO53 - real Chromium lifecycle for standalone BESS (the production React UI only, no legacy HTMX form).

Wizard -> BESS inputs -> Save -> reload -> Run -> CURRENT -> edit+Save -> STALE -> re-run -> evidence; invalid input,
read-only/foreign access, console/network hygiene, 1440/768/390 layouts. Switch/registry opened only via monkeypatch.
Screenshots: $FINCO53_SCREENSHOT_DIR (outside Git).
"""
from dataclasses import replace
import os
from pathlib import Path
import re
import socket
import threading
import time

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import sync_playwright, expect

USER = "bess-owner"
SHOTS = os.environ.get("FINCO53_SCREENSHOT_DIR", "")


def shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"finco53-{name}.png"), full_page=True)


@pytest.fixture
def live(tmp_path, monkeypatch):
    from app.persistence import db
    from app import product_capability as pc
    from app.workbook import bess_config
    from app.runtime.model_execution import ModelExecutor, ModelExecutionConfig, reset_model_executor_for_tests
    import uvicorn
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "b53.db"))
    db.init_db()
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    rows = tuple(replace(c, runnable=True, cloneable=False, working_copy_editable=True, canonical_last_run=True,
                         api_available=False, export_available=False) if c.key == "storage" else c for c in pc.PRODUCT_CAPABILITIES)
    monkeypatch.setattr(pc, "PRODUCT_CAPABILITIES", rows)
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", True)
    executor = ModelExecutor(ModelExecutionConfig(mode="thread"))
    reset_model_executor_for_tests(executor)
    from app.v2.react_poc_router import router as poc_router
    from app.v2.react_workspace_router import router as workspace_router
    from app.v2.router import router as v2_router
    app = FastAPI()
    app.include_router(v2_router, prefix="/v2")
    app.include_router(workspace_router, prefix="/v2")
    app.include_router(poc_router, prefix="/v2")
    from app.v2.grid_router import router as grid_router      # canonical Save All, mounted as in main_web
    app.include_router(grid_router, prefix="/v2")
    app.mount("/static", StaticFiles(directory="static"), name="static")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    worker.start()
    deadline = time.monotonic() + 15
    while not server.started and worker.is_alive() and time.monotonic() < deadline:
        time.sleep(.05)
    assert server.started
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        worker.join(15)
        sock.close()
        assert executor.shutdown_and_join() == []
        reset_model_executor_for_tests()


def session(browser, live, user=USER, width=1440, height=1000, scheme="light"):
    from app.auth import COOKIE_NAME, create_session_token
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme)
    context.add_cookies([{"name": COOKIE_NAME, "value": create_session_token(user_id=user, username=user), "url": live}])
    page = context.new_page()
    log = {"errors": [], "failed": []}
    page.on("pageerror", lambda e: log["errors"].append(str(e)))
    page.on("console", lambda m: log["errors"].append(m.text) if m.type == "error" else None)
    page.on("response", lambda r: log["failed"].append((r.status, r.url)) if r.status >= 500 else None)
    return context, page, log


def create_through_wizard(page, live, name="Battery Browser", capacity="10"):
    page.goto(f"{live}/v2/model-react/#new-project/new")
    page.wait_for_selector("[data-new-project-wizard='true']")
    page.locator("[data-tech-card='storage']").click()
    if page.locator("[data-preview-ack]").count():
        page.locator("[data-preview-ack]").check()
    page.locator("[data-wizard-next]").click()
    page.wait_for_selector("[data-wizard-panel='details']")
    page.fill("#rcm-name", name)
    page.fill("#rcm-capacity", capacity)
    page.locator("[data-wizard-next]").click()
    page.wait_for_selector("[data-wizard-panel='review']")
    page.locator("[data-wizard-create]").click()
    page.wait_for_url(re.compile(rf"{re.escape(live)}/v2/model-react/(?!#)[^/#?]+"), timeout=30000)
    page.wait_for_load_state("networkidle")     # no request may be in flight when the test then edits the project timeline


def shorten_horizon(code, cit="25"):
    """Compact 2-year horizon (same setup as the M7 suite) so the real Run stays fast; the Run itself is unmodified.

    D2-M (FINCO53G): a Storage Run needs an explicitly entered CIT rate. ``cit=None`` leaves it blank so a browser test can
    enter it through the Tax field."""
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    record = get_project_by_code(USER, code)
    ws = get_workspace_state(USER, record.project_id)
    snapshot = dict(ws.draft_snapshot)
    snapshot.update(cod_date="2028-01-01", construction_months="12", horizon_years="2", tariff_eur_mwh="0",
                    ppa_term_years="0", p50_hours="0", total_capex_keur="1000", opex_y1_keur="1",
                    gearing_pct="50", interest_rate_pct="5.5", tenor_years="2", target_dscr="1.2")
    if cit is not None:
        snapshot["tax_corporate_rate_pct"] = cit
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code,
                         draft_snapshot=snapshot, saved_snapshot=snapshot, last_runtime_snapshot={},
                         last_runtime_summary={}, governance_state={})
    return record


def project_code_from(page):
    return re.search(r"/v2/model-react/([^/#?]+)", page.url).group(1)


def freshness(page):
    return page.locator("[data-workflow-bar='true']").get_attribute("data-bar-freshness")


def wait_fresh(page, state, timeout=120000):
    page.wait_for_function("(s) => document.querySelector(\"[data-workflow-bar='true']\")?.getAttribute('data-bar-freshness') === s",
                           arg=state, timeout=timeout)


def open_inputs(page, live, code):
    page.goto("about:blank")                    # a hash-only change would keep a stale SPA state: force a real load
    page.goto(f"{live}/v2/model-react/{code}#inputs/technical")
    page.wait_for_selector("[data-bess-panel='true']", timeout=30000)


def test_full_browser_lifecycle(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        create_through_wizard(page, live)
        code = project_code_from(page)
        shorten_horizon(code)
        open_inputs(page, live, code)
        panel = page.locator("[data-bess-panel='true']")
        expect(panel.locator("[data-bess-starting='true']")).to_be_visible()
        assert freshness(page) in ("NOT_RUN", "NO_RUN")
        shot(page, "01-bess-inputs-starting-values")
        expect(page.locator("[data-bess-field='discharge_power_mw']")).to_have_value("10")
        # Illustrative starting values cannot be saved without an explicit acknowledgement.
        expect(page.locator("[data-bess-save]")).to_be_disabled()
        page.locator("[data-bess-ack]").check()
        expect(page.locator("[data-bess-save]")).to_be_enabled()
        # Invalid input: client message, nothing saved.
        page.locator("[data-bess-cell='20:sell_price_eur_mwh']").fill("abc")
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='error']")).to_contain_text("Sell price")
        # Negative price: server refusal with actionable wording, nothing saved.
        page.locator("[data-bess-cell='20:sell_price_eur_mwh']").fill("-5")
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='error']")).to_contain_text("negative")
        shot(page, "02-bess-refused-negative-price")
        page.locator("[data-bess-cell='20:sell_price_eur_mwh']").fill("100")
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        page.reload()
        page.wait_for_selector("[data-bess-panel='true']")
        expect(page.locator("[data-bess-starting='true']")).to_have_count(0)
        expect(page.locator("[data-bess-cell='20:sell_price_eur_mwh']")).to_have_value("100")
        assert freshness(page) in ("NOT_RUN", "NO_RUN")
        # Save != Run: still no evidence.
        expect(page.locator("[data-bess-evidence='absent']")).to_be_visible()
        # FINCO53C: the panel shows the financing structure and tax the Run uses; nothing is confirmed yet.
        expect(page.locator("[data-bess-run-inputs='true']")).to_contain_text("Senior debt + sponsor equity")
        expect(page.locator("[data-bess-confirmation-saved='false']")).to_be_visible()
        # The first Run is refused (typed, nothing written) until the exact effective costs and tax are confirmed.
        page.locator("[data-wf-run='true']").click()
        confirm = page.locator("[data-bess-run-confirmation]")
        expect(confirm).to_be_visible(timeout=60000)
        expect(confirm.locator("[data-bess-run-confirmation-values='true']")).to_contain_text("Corporate income tax rate")
        expect(confirm.locator("[data-bess-run-confirmation-values='true']")).to_contain_text("Hard CAPEX")
        expect(confirm.locator("[data-bess-run-confirmation-values='true']")).to_contain_text("Variable O&M")
        assert freshness(page) in ("NOT_RUN", "NO_RUN")
        shot(page, "03a-bess-run-confirmation-required")
        expect(page.locator("[data-bess-run-confirm-save='true']")).to_be_disabled()
        page.locator("[data-bess-run-confirm-check='true']").check()
        page.locator("[data-bess-run-confirm-save='true']").click()
        expect(page.locator("[data-bess-run-confirmation]")).to_have_count(0, timeout=30000)
        expect(page.locator("[data-bess-run-confirm-note='error']")).to_have_count(0)
        assert freshness(page) in ("NOT_RUN", "NO_RUN")            # Save != Run
        open_inputs(page, live, code)
        expect(page.locator("[data-bess-confirmation-saved='true']")).to_be_visible(timeout=30000)   # persisted (reload)
        page.locator("[data-wf-run='true']").click()
        wait_fresh(page, "CURRENT")
        open_inputs(page, live, code)
        page.wait_for_selector("[data-bess-evidence='present']", timeout=30000)
        expect(page.locator("[data-bess-stale='true']")).to_have_count(0)
        assert page.locator("[data-bess-evidence-table='true'] tbody tr").count() == 4
        evidence = page.get_by_role("region", name="Storage dispatch evidence by period")
        expect(evidence).to_have_attribute("tabindex", "0")
        shot(page, "03-bess-run-current-evidence")
        # Edit + Save -> STALE, evidence marked stale, old numbers unchanged.
        before = page.locator("[data-bess-evidence-table='true'] tbody").inner_text()
        page.locator("[data-bess-cell='20:sell_price_eur_mwh']").fill("120")
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        wait_fresh(page, "STALE", timeout=30000)
        expect(page.locator("[data-bess-stale='true']")).to_be_visible()
        assert page.locator("[data-bess-evidence-table='true'] tbody").inner_text() == before
        shot(page, "04-bess-stale")
        page.locator("[data-wf-run='true']").click()
        wait_fresh(page, "CURRENT")
        open_inputs(page, live, code)
        page.wait_for_selector("[data-bess-evidence='present']")
        expect(page.locator("[data-bess-stale='true']")).to_have_count(0)
        assert page.locator("[data-bess-evidence-table='true'] tbody").inner_text() != before
        assert not [e for e in log["errors"] if "status of 409" not in e and "status of 4" not in e], log["errors"]
        assert not log["failed"], log["failed"]
        context.close()
        browser.close()


@pytest.mark.parametrize("width,height", [(1440, 1000), (1280, 900), (768, 1024), (390, 844)])
def test_layout_overlap_keyboard_and_axe(live, width, height):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live, width=width, height=height)
        create_through_wizard(page, live, name=f"Battery {width}")
        code = project_code_from(page)
        shorten_horizon(code)
        open_inputs(page, live, code)
        shot(page, f"layout-{width}")
        # No page-level horizontal scroll (tables scroll inside their own container).
        assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
        # No overlapping controls inside the battery form.
        boxes = page.locator("[data-bess-field]").evaluate_all("els => els.map(e => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })")
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert a[0] + a[2] <= b[0] + 1 or b[0] + b[2] <= a[0] + 1 or a[1] + a[3] <= b[1] + 1 or b[1] + b[3] <= a[1] + 1, (a, b)
        # Keyboard: tab through the first row of dispatch cells and edit with the keyboard only.
        cell = page.locator("[data-bess-cell='0:charge_mw']")
        cell.focus()
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.getAttribute('data-bess-cell')") == "0:discharge_mw"
        page.keyboard.press("Control+A")
        page.keyboard.type("0")
        expect(page.locator("[data-bess-cell='0:discharge_mw']")).to_have_value("0")
        # Every input in the panel has an accessible name.
        unnamed = page.locator("[data-bess-panel='true'] input").evaluate_all(
            "els => els.filter(e => !(e.getAttribute('aria-label') || (e.labels && e.labels.length))).length")
        assert unnamed == 0
        assert not [e for e in log["errors"] if "status of 4" not in e], (log["errors"], log["failed"])
        context.close()
        browser.close()


def test_axe_core_has_no_violations_in_the_panel(live):
    path = os.environ.get("FINCO_AXE_CORE_PATH", "")
    if not path or not Path(path).exists():
        pytest.skip("axe-core not available: set FINCO_AXE_CORE_PATH")   # CI strict-skips turns this into a failure
    axe = Path(path)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _ = session(browser, live)
        create_through_wizard(page, live, name="Battery axe")
        code = project_code_from(page)
        shorten_horizon(code)
        open_inputs(page, live, code)
        page.add_script_tag(content=axe.read_text(encoding="utf-8"))
        result = page.evaluate("async () => (await axe.run(document.querySelector('[data-bess-panel]'), {runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => v.id + ':' + v.nodes.length)")
        assert result == [], result
        context.close()
        browser.close()


def test_access_boundaries_and_no_preview_side_effects(live):
    from app.persistence.projects_repository import list_project_records
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _ = session(browser, live)
        create_through_wizard(page, live, name="Owner battery")
        code = project_code_from(page)
        mine_before = [r.project_code for r in list_project_records(user_id=USER, include_archived=True)]
        # Another signed-in user cannot read or write this project's Storage inputs.
        other_ctx, other, _ = session(browser, live, user="bess-stranger")
        other.goto(f"{live}/v2/model-react/")
        status = other.evaluate("async (c) => (await fetch('/v2/model-react/bess?project='+c)).status", code)
        assert status == 404
        # Anonymous: refused.
        anon = browser.new_context()
        anon_page = anon.new_page()
        resp = anon_page.request.get(f"{live}/v2/model-react/bess?project={code}")
        assert resp.status == 401
        # Opening the wizard preview (no Create) writes nothing.
        page.goto(f"{live}/v2/model-react/#new-project/new")
        page.wait_for_selector("[data-new-project-wizard='true']")
        page.locator("[data-tech-card='storage']").click()
        assert [r.project_code for r in list_project_records(user_id=USER, include_archived=True)] == mine_before
        for c in (context, other_ctx, anon):
            c.close()
        browser.close()


def test_d2m_run_without_an_entered_tax_rate_points_at_tax_and_runs_once_the_rate_is_saved(live):
    """FINCO53G D2-M: a blank (template-default) corporate income tax rate refuses the Run with a typed notice that links to
    Tax and offers NO confirmation; entering the rate in the canonical Tax grid (one Save review) then lets the same Run
    proceed through the normal confirmation to CURRENT. Nothing is written by the refusal."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        create_through_wizard(page, live, name="Battery D2-M")
        code = project_code_from(page)
        shorten_horizon(code, cit=None)
        open_inputs(page, live, code)
        expect(page.locator("[data-bess-cit='template']")).to_contain_text("not entered")
        page.locator("[data-bess-ack]").check()
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        page.locator("[data-wf-run='true']").click()
        notice = page.locator("[data-run-failure='true']")
        expect(notice).to_be_visible(timeout=60000)
        expect(notice).to_have_attribute("data-run-failure-kind", "INPUTS")
        expect(notice.locator("a[href='#inputs/tax']")).to_be_visible()
        expect(page.locator("[data-bess-run-confirmation]")).to_have_count(0)
        assert freshness(page) in ("NOT_RUN", "NO_RUN")
        runs = page.evaluate("async (c) => (await (await fetch('/v2/model-react/runs?project='+c)).json()).runs", code)
        assert runs == [], runs
        shot(page, "d2m-01-cit-not-entered-refused")
        # Enter 0 % (valid) through the canonical Tax grid and the single Save review.
        notice.locator("a[href='#inputs/tax']").click()
        page.wait_for_selector("[data-input-grid='canonical']", timeout=30000)
        field = page.evaluate("""async (c) => {
            const g = await (await fetch('/v2/model-react/inputs?project=' + c)).json();
            for (const s of g.grid.sections) for (const cat of s.categories) for (const r of cat.rows) {
              const k = (r.field_id || r.code || '');
              if (/cit_rate|corporate_rate|tax_corporate/i.test(k)) return k; }
            return null; }""", code)
        assert field, "corporate income tax row not found in the canonical grid"
        cell = page.locator(f"[data-input-grid='canonical'] [data-field-id='{field}']")
        cell.fill("0")
        from tests.finco61_support import save_via_review
        save_via_review(page)
        assert freshness(page) in ("NOT_RUN", "NO_RUN")             # Save != Run
        open_inputs(page, live, code)
        expect(page.locator("[data-bess-cit='0'], [data-bess-cit='0.0'], [data-bess-cit^='0']")).to_contain_text("entered")
        page.locator("[data-wf-run='true']").click()
        confirm = page.locator("[data-bess-run-confirmation]")
        expect(confirm).to_be_visible(timeout=60000)
        expect(confirm.locator("[data-bess-confirm-cit-source='ENTERED_BY_USER']")).to_be_visible()
        page.locator("[data-bess-run-confirm-check='true']").check()
        page.locator("[data-bess-run-confirm-save='true']").click()
        expect(page.locator("[data-bess-run-confirmation]")).to_have_count(0, timeout=30000)
        open_inputs(page, live, code)
        page.locator("[data-wf-run='true']").click()
        wait_fresh(page, "CURRENT")
        shot(page, "d2m-02-entered-zero-current")
        assert not log["failed"], log["failed"]
        context.close()
        browser.close()
