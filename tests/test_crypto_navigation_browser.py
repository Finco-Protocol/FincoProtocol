"""Browser regression for FINCO primary-product navigation."""
from __future__ import annotations

import os
import socket
import threading
import time

import pytest

pytest.importorskip("playwright")
pytest.importorskip("uvicorn")

from playwright.sync_api import sync_playwright  # noqa: E402

_CHROMIUM_EXEC = os.getenv("FINCO_TEST_CHROMIUM_PATH")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def live_url(tmp_path_factory):
    os.environ["FINCO_DB_PATH"] = str(tmp_path_factory.mktemp("crypto-nav") / "finco.db")
    import main_web
    import uvicorn

    port = _free_port()
    config = uvicorn.Config(main_web.app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(5)


@pytest.fixture(scope="module")
def browser():
    launch_kwargs = {"args": ["--no-sandbox", "--disable-setuid-sandbox"]}
    if _CHROMIUM_EXEC:
        launch_kwargs["executable_path"] = _CHROMIUM_EXEC
    with sync_playwright() as pw:
        instance = pw.chromium.launch(**launch_kwargs)
        yield instance
        instance.close()


def test_home_architecture_and_shared_nav_are_consistent(live_url, browser):
    for width in (1280, 390):
        page = browser.new_page(viewport={"width": width, "height": 800})
        for path in ("/", "/api", "/docs", "/roadmap"):
            assert page.goto(f"{live_url}{path}").status == 200
            nav = page.locator(".proto-nav")
            for label, href in (("Model", "/v2/model-react" if path == "/" else "/library"), ("API", "/api"), ("Docs", "/docs")):
                link = nav.locator(f'[data-testid="proto-nav-primary"] a[href="{href}"]')
                assert link.count() == 1, (width, path, label)
                assert label in link.inner_text()
            nav.locator("summary").click()
            assert nav.locator('a[href="/roadmap"]').count() == 1
            assert nav.locator('a[href="/protocol/finco"]').count() == 1
            assert page.locator('a[href^="/radar"], a[href^="/crypto"], a[href^="/yield"]').count() == 0
            assert page.reload().status == 200
        page.goto(f"{live_url}/")
        assert "project finance" in page.inner_text("body").lower()
        assert page.get_by_role("link", name="Open FINCO Model").get_attribute("href") == "/v2/model-react"
        assert page.locator('a[href="/verify"]').count() == 1
        page.close()


def test_radar_pages_share_one_hierarchy_with_radar_globally_active(live_url, browser):
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    for path, domain_testid in (("/radar/r-live", "nav-rlive"), ("/radar/tokenized-markets", "nav-tokenized")):
        page.goto(f"{live_url}{path}")
        page.wait_for_load_state("domcontentloaded")
        radar = page.locator('.proto-nav [data-testid="proto-nav-primary"] a[href="/radar"]')
        assert "proto-nav__link--active" in (radar.get_attribute("class") or ""), path
        assert page.locator('[data-testid="proto-nav-primary"] a[href="/radar/r-live"]').count() == 0
        active = page.locator('[data-testid="radar-domain-nav"] a.is-active')
        assert active.count() == 1 and active.get_attribute("data-testid") == domain_testid, path
        assert page.locator('[data-testid="crypto-domain-nav"]').count() == 0, path
    page.close()


def test_crypto_page_marks_shared_crypto_nav_active(live_url, browser):
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.goto(f"{live_url}/crypto")
    page.wait_for_load_state("domcontentloaded")
    crypto = page.locator('.proto-nav a[href="/crypto"]')
    assert crypto.count() == 1
    assert "proto-nav__link--active" in (crypto.get_attribute("class") or "")
    assert crypto.get_attribute("aria-current") == "page"
    page.close()
