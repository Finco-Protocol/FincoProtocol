"""FINCO53E-A - deterministic "Edit in Construction timing" focus (synthetic Wind only).

Root cause of the hosted FINCO51 failure: the delegated grid / Project & Timeline jump links reopened the collapsed timing
section (which remounts ConstructionTiming in its loading state) and then polled for the start input for a fixed 15 animation
frames.  When the construction-timing read took longer than that, focus was silently never applied.  The jump now records one
pending focus intent for the current project that ConstructionTiming consumes exactly once, after its start input is mounted
and its read is ready.  These tests slow that read down deliberately (route delay) so the race is reproduced on every run.
"""
from __future__ import annotations

from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import session

FOCUSED_START = "() => document.activeElement?.matches('[data-timing-start]') === true"


def _slow_timing(page, delay_ms: int) -> None:
    """Answer every construction-timing read ``delay_ms`` late (in the page; nothing else about the read changes)."""
    page.evaluate("""(ms) => {
        window.__timingReads = 0;
        const original = window.fetch.bind(window);
        window.fetch = async (input, init) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url.includes('/v2/model-react/construction-timing')) {
                window.__timingReads += 1;
                const response = await original(input, init);
                await new Promise(r => setTimeout(r, ms));
                return response;
            }
            return original(input, init);
        };
    }""", delay_ms)


def _open_inputs(page, live_server, code):
    page.goto(f"{live_server}/v2/model-react/{code}#inputs")
    page.wait_for_selector("[data-sheet-editor='project_setup']", timeout=30000)
    page.wait_for_selector("[data-timing='ready']", timeout=30000)
    page.wait_for_selector("[data-open-timing-from-grid='true']", state="attached", timeout=30000)


def _close_timing(page):
    page.locator("[data-timing-section] > summary").click()
    assert page.locator("[data-timing-section]").get_attribute("open") is None
    page.wait_for_function("() => !document.querySelector('[data-timing-start]')", timeout=15000)   # toggle is async


def test_grid_and_setup_jumps_focus_the_start_after_a_slow_timing_read_every_time(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco53e-timing-focus", "wind")
    try:
        _open_inputs(page, live_server, record.project_code)
        _slow_timing(page, 1200)                                                  # far beyond the old 15-frame budget
        for round_ in range(3):                                                  # repeated open/close through both links
            for link in ("[data-open-timing-from-grid='true']",
                         "[data-open-timing-from-setup='project_setup.technical.construction_months']"):
                _close_timing(page)
                page.locator(link).click()
                page.wait_for_selector("[data-timing='loading']", timeout=5000)  # the slow read is really in flight
                page.wait_for_function(FOCUSED_START, timeout=15000)
                assert page.locator("[data-timing-section]").get_attribute("open") is not None
                assert page.locator("[data-timing-start]").count() == 1          # one timing editor, never a duplicate
                assert page.locator("[data-timing='ready']").count() == 1
        assert page.evaluate("window.__timingReads") == 6
        # Keyboard: the focused start input is a real, editable control and Tab continues inside the same editor.
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement?.closest('[data-timing=\"ready\"]') !== null")
        assert not errors, errors
    finally:
        context.close()


def test_user_focus_elsewhere_or_navigation_cancels_a_pending_timing_focus(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco53e-timing-cancel", "wind")
    try:
        _open_inputs(page, live_server, record.project_code)
        _slow_timing(page, 1500)
        # 1. The user moves on (focuses the Assumptions search) while the read is pending: focus is not stolen afterwards.
        _close_timing(page)
        page.locator("[data-open-timing-from-grid='true']").click()
        page.wait_for_selector("[data-timing='loading']", timeout=5000)
        page.locator("[data-ci-search='true']").focus()
        page.wait_for_selector("[data-timing='ready']", timeout=15000)
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert page.evaluate("document.activeElement?.matches('[data-ci-search=\"true\"]') === true")
        # 2. Navigating to another workspace route while the read is pending cancels the intent.
        _close_timing(page)
        page.locator("[data-open-timing-from-grid='true']").click()
        page.wait_for_selector("[data-timing='loading']", timeout=5000)
        page.evaluate("() => { window.location.hash = 'overview'; }")
        page.wait_for_function("() => !document.querySelector('[data-timing-section]')", timeout=15000)
        page.evaluate("() => { window.location.hash = 'inputs'; }")
        page.wait_for_selector("[data-timing='ready']", timeout=30000)
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert not page.evaluate("document.activeElement?.matches('[data-timing-start]') === true")
        # 3. An ordinary reload (no jump) never moves focus into the timing editor.
        page.reload()
        page.wait_for_selector("[data-timing='ready']", timeout=30000)
        assert not page.evaluate("document.activeElement?.matches('[data-timing-start]') === true")
        assert not errors, errors
    finally:
        context.close()
