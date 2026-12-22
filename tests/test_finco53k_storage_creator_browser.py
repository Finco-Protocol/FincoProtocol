"""FINCO53K - real Chromium proof that the released Storage creator is discoverable and the preview is truthful.

Literal accepted flags (no monkeypatch) and the operator rollback (tests.bess_rollback.close_storage) are both exercised.
Nothing here runs a model. Screenshots: $FINCO53K_SCREENSHOT_DIR (outside Git).
"""
import os
from pathlib import Path
import re
import socket
import threading
import time

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import sync_playwright, expect

USER = "finco53k-owner"
SHOTS = os.environ.get("FINCO53K_SCREENSHOT_DIR", "")
WIZARD = "/v2/model-react/#new-project/new"


def shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"finco53k-{name}.png"), full_page=True)


def _serve(tmp_path, monkeypatch):
    from app.persistence import db
    import uvicorn
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "b53k.db"))
    db.init_db()
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    from app.v2.react_poc_router import router as poc_router
    from app.v2.react_workspace_router import router as workspace_router
    from app.v2.router import router as v2_router
    app = FastAPI()
    app.include_router(v2_router, prefix="/v2")
    app.include_router(workspace_router, prefix="/v2")
    app.include_router(poc_router, prefix="/v2")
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
    return server, worker, sock


def _live(mode, tmp_path, monkeypatch):
    from app.workbook import bess_config
    if mode == "rollback":
        from tests.bess_rollback import close_storage
        close_storage(monkeypatch)
        assert bess_config.ACTIVATION_ENABLED is False
    else:
        assert bess_config.ACTIVATION_ENABLED is True                   # the literal accepted switch, unpatched
    server, worker, sock = _serve(tmp_path, monkeypatch)
    try:
        yield mode, f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        worker.join(15)
        sock.close()


@pytest.fixture(params=["literal", "rollback"])
def live(request, tmp_path, monkeypatch):
    yield from _live(request.param, tmp_path, monkeypatch)


@pytest.fixture
def literal_live(tmp_path, monkeypatch):
    yield from _live("literal", tmp_path, monkeypatch)


def session(browser, base, width):
    from app.auth import COOKIE_NAME, create_session_token
    context = browser.new_context(viewport={"width": width, "height": 900})
    context.add_cookies([{"name": COOKIE_NAME, "value": create_session_token(user_id=USER, username=USER), "url": base}])
    page = context.new_page()
    log = {"errors": [], "writes": []}
    page.on("pageerror", lambda e: log["errors"].append(str(e)))
    page.on("console", lambda m: log["errors"].append(m.text) if m.type == "error" else None)
    page.on("request", lambda r: log["writes"].append(r.url) if r.method not in ("GET", "HEAD") else None)
    return context, page, log


def _projects():
    from app.persistence.projects_repository import list_project_records
    return [r.project_code for r in list_project_records(user_id=USER, include_archived=True)]


@pytest.mark.parametrize("width", [390, 768, 1440])
def test_wizard_storage_state_is_truthful_and_the_creator_is_reachable(live, width):
    mode, base = live
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, base, width)
        page.goto(base + WIZARD)                                         # direct load
        setup = page.locator("[data-bess-setup]")
        expect(setup).to_have_attribute("data-storage-release", re.compile("released|closed"), timeout=30000)
        card = page.locator('[data-tech-card="storage"]')
        next_button = page.locator("[data-wizard-next]")
        if mode == "literal":
            expect(setup).to_have_attribute("data-storage-release", "released")
            expect(setup).not_to_contain_text("NOT RELEASED")
            expect(setup).not_to_contain_text("financial lifecycle unavailable")
            expect(setup.locator("[data-preview-badge]")).to_have_text("INPUT CHECK ONLY")
            expect(setup.locator("dl.bess-capabilities")).to_contain_text("Preview creates a project")
            shot(page, f"{width}-released-before-choose")
            choose = page.get_by_role("button", name="Choose Storage")
            expect(choose).to_be_visible()
            choose.focus()
            page.keyboard.press("Enter")                                 # keyboard path
            expect(card).to_have_attribute("aria-checked", "true")
            expect(card).to_be_focused()
            # LIVE for its present scope: no preview box or tick; the limits stay readable under Details (S-04)
            expect(card.locator("[data-tier]")).to_have_text("LIVE")
            expect(page.locator("[data-preview-limitations], [data-preview-ack]")).to_have_count(0)
            assert "PREVIEW" not in card.inner_text() and "PREVIEW" not in setup.inner_text()
            limits = page.locator("[data-scope-limits]")
            limits.locator("summary").click()
            expect(limits).to_contain_text("Standalone grid-merchant battery only")
            shot(page, f"{width}-released-storage-selected")
            next_button.click()
            expect(page.locator("[data-wizard-panel='details']")).to_be_visible()
            expect(page.locator("#rcm-capacity")).to_have_value(re.compile(r"\d"))
        else:
            expect(setup.locator("[data-storage-creator='closed']")).to_have_text("NOT RELEASED")
            expect(page.get_by_role("button", name="Choose Storage")).to_have_count(0)
            expect(card).to_be_disabled()
            expect(next_button).to_be_disabled()
            shot(page, f"{width}-rollback")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert log["writes"] == [] and _projects() == []                 # nothing created, saved or run
        assert not log["errors"], log["errors"]
        context.close()
        browser.close()


def test_choose_storage_from_the_start_screen_and_create_with_literal_flags(literal_live):
    _mode, base = literal_live
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, base, 390)
        page.goto(base + "/v2/model-react/#new-project")                # start screen: no path chosen yet
        page.get_by_role("button", name="Choose Storage").click()
        expect(page.locator("[data-wizard-panel='technology']")).to_have_attribute("data-wizard-path", "new")
        expect(page.locator('[data-tech-card="storage"]')).to_have_attribute("aria-checked", "true")
        page.locator("[data-wizard-next]").click()
        page.fill("#rcm-name", "FINCO53K synthetic battery")
        page.fill("#rcm-capacity", "10")
        page.locator("[data-wizard-next]").click()
        expect(page.locator("[data-review='technology']")).to_contain_text("Storage")
        assert _projects() == []
        page.locator("[data-wizard-create]").click()
        page.wait_for_url(re.compile(rf"{re.escape(base)}/v2/model-react/(?!#)[^/#?]+"), timeout=30000)
        assert len(_projects()) == 1
        assert [u for u in log["writes"] if not u.endswith("/new-project/create")] == []   # one keyed create, no run
        assert not log["errors"], log["errors"]
        context.close()
        browser.close()


@pytest.mark.parametrize("tamper", ["options_disagree", "projection_missing", "projection_closed_card_creatable"])
def test_inconsistent_or_missing_options_fail_closed_in_the_ui(literal_live, tamper):
    _mode, base = literal_live
    import json
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, base, 390)

        def rewrite(route):
            response = route.fetch()
            body = response.json()
            if tamper == "options_disagree" and route.request.url.endswith("/new-project/options"):
                for t in body["technologies"]:
                    if t["key"] == "storage":
                        t["creatable"], t["reason"] = False, "synthetic disagreement"
            if tamper == "projection_missing" and route.request.url.endswith("/bess-options"):
                body["capability"].pop("storage_creator")
            if tamper == "projection_closed_card_creatable" and route.request.url.endswith("/bess-options"):
                body["capability"]["storage_creator"].update(public_release="NOT_RELEASED", creator_available=False,
                                                             creator_path=None)
            route.fulfill(response=response, body=json.dumps(body))

        page.route(re.compile(r".*/new-project/(options|bess-options)$"), rewrite)
        page.goto(base + WIZARD)
        setup = page.locator("[data-bess-setup]")
        expect(setup).to_have_attribute("data-storage-release", "unconfirmed", timeout=30000)
        expect(page.get_by_role("button", name="Choose Storage")).to_have_count(0)
        expect(setup).to_contain_text("STATUS UNAVAILABLE")
        assert log["writes"] == [] and _projects() == []
        context.close()
        browser.close()


def test_blank_setup_draft_does_not_offer_storage(live):
    mode, base = live
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _ = session(browser, base, 390)
        page.goto(base + "/v2/model-react/?setup=blank#new-project")
        expect(page.locator("[data-blank-storage]")).to_contain_text("not available as a blank setup draft")
        values = page.locator("select[aria-label='Technology'] option").evaluate_all("o => o.map(x => x.value)")
        assert "storage" not in values
        assert _projects() == []
        context.close()
        browser.close()


def test_axe_core_has_no_violations_on_the_released_storage_step(literal_live):
    path = os.environ.get("FINCO_AXE_CORE_PATH", "")
    if not path or not Path(path).exists():
        pytest.skip("axe-core not available: set FINCO_AXE_CORE_PATH")   # CI strict-skips turns this into a failure
    _mode, base = literal_live
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _ = session(browser, base, 390)
        page.goto(base + WIZARD)
        expect(page.locator("[data-bess-setup]")).to_have_attribute("data-storage-release", "released", timeout=30000)
        page.get_by_role("button", name="Choose Storage").click()
        page.add_script_tag(content=Path(path).read_text(encoding="utf-8"))
        result = page.evaluate("async () => (await axe.run(document.querySelector('[data-new-project-wizard]'), "
                               "{runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => v.id + ':' + v.nodes.length)")
        assert result == [], result
        context.close()
        browser.close()
