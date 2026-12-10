"""RADAR01 — real-Chromium check of Model navigation for FINCO_MOUNT_RADAR 0 and 1.

The React Model header and the server-rendered Model pages are inspected in the live DOM after hydration: no anchor
may point at Radar / Crypto / Yield (or a standalone Radar host), the Model / API / Docs entries must be present, and
the flag-0 process must answer 404 for the legacy pages while the flag-1 rollback process still serves them.
Each mode runs in its own uvicorn subprocess because the flag is read at import time.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from app.auth import COOKIE_NAME, create_session_token  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
MARKET_PREFIXES = ("/radar", "/crypto", "/yield")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module", params=["0", "1"], ids=["flag0", "flag1"])
def server(request):
    port = _free_port()
    env = os.environ.copy()
    env.update({"FINCO_MOUNT_RADAR": request.param, "FINCO_RLIVE_WARMING_ENABLED": "0", "PYTHONPATH": str(REPO)})
    with tempfile.TemporaryDirectory() as tmp:
        env["FINCO_DB_PATH"] = str(Path(tmp) / "browser.db")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main_web:app", "--host", "127.0.0.1", "--port", str(port),
             "--log-level", "error"],
            cwd=str(REPO), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.time() + 60
            while time.time() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn exited before becoming ready")
                try:
                    urllib.request.urlopen(base + "/", timeout=1)
                    break
                except Exception:
                    time.sleep(0.25)
            else:
                raise RuntimeError("uvicorn did not become ready")
            yield request.param, base
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


def _launch(pw):
    opts = {"args": ["--no-sandbox", "--disable-setuid-sandbox"]}
    if os.environ.get("FINCO_TEST_CHROMIUM_PATH"):
        opts["executable_path"] = os.environ["FINCO_TEST_CHROMIUM_PATH"]
    return pw.chromium.launch(**opts)


def _market_anchors(page) -> list[str]:
    hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href'))")
    bad = []
    for href in hrefs:
        parts = urlsplit(href)
        if parts.scheme in ("http", "https") and "radar" in (parts.hostname or "").lower():
            bad.append(href)
        elif parts.path.rstrip("/").startswith(MARKET_PREFIXES):
            bad.append(href)
    return bad


def test_model_navigation_in_live_dom_has_no_market_links_in_either_flag_mode(server):
    mode, base = server
    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            ctx = browser.new_context()
            ctx.add_cookies([{"name": COOKIE_NAME,
                              "value": create_session_token(user_id="radar01-u", username="radar01-u"), "url": base}])
            page = ctx.new_page()

            # Server-rendered Model surfaces: Model entry, API and Docs present; no market anchor anywhere.
            for path in ("/", "/docs", "/api", "/roadmap", "/protocol/finco"):
                page.goto(base + path, wait_until="load")
                assert _market_anchors(page) == [], (mode, path, _market_anchors(page))
                assert page.locator('.proto-nav a[href="/api"]').count() >= 1, (mode, path)
                assert page.locator('.proto-nav a[href="/docs"]').count() >= 1, (mode, path)
                assert page.locator('.proto-nav [data-testid="proto-nav-primary"] a').count() == 3, (mode, path)

            # React Model host (header, library): hydrated DOM, not the static shell.
            page.goto(base + "/v2/model-react/", wait_until="load")
            page.locator('[data-testid="react-library-footer"]').wait_for(timeout=30000)
            assert page.locator("header a, nav a").count() >= 1
            assert _market_anchors(page) == [], (mode, "react library", _market_anchors(page))
            texts = " ".join(t.strip().lower() for t in page.locator("header, nav").all_inner_texts())
            for word in ("radar", "yield", "crypto", "r-live", "tokenized"):
                assert word not in texts, (mode, word)
        finally:
            browser.close()


def test_legacy_pages_follow_the_flag_in_a_real_browser(server):
    mode, base = server
    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            ctx = browser.new_context()
            ctx.add_cookies([{"name": COOKIE_NAME,
                              "value": create_session_token(user_id="radar01-u", username="radar01-u"), "url": base}])
            page = ctx.new_page()
            response = page.goto(base + "/radar/r-live", wait_until="load")
            if mode == "0":
                assert response.status == 404
                assert page.locator(".proto-nav").count() == 0
                for asset in ("/static/radar/r_live_table.js", "/static/css/yield.css"):
                    assert ctx.request.get(base + asset).status == 404, asset
            else:
                assert response.status == 200
                # Market-local navigation exists only on the direct rollback page.
                assert page.locator('.proto-nav [data-testid="proto-nav-primary"] a[href="/radar"]').count() == 1
                assert ctx.request.get(base + "/static/radar/r_live_table.js").status == 200
        finally:
            browser.close()
