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
        window.__timingReads = { saved: 0, preview: 0 };
        const original = window.fetch.bind(window);
        window.fetch = async (input, init) => {
            const url = new URL(input instanceof Request ? input.url : String(input), window.location.href);
            if (url.pathname === '/v2/model-react/construction-timing') {
                // Both read the same route. A parameterized plan is not a second saved-value read.
                const planner = ['start', 'months', 'end'].some((key) => url.searchParams.has(key));
                window.__timingReads[planner ? 'preview' : 'saved'] += 1;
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
    page.wait_for_selector("[data-open-timing-from-setup='project_setup.technical.construction_months']", state="attached", timeout=30000)


def _close_timing(page):
    page.locator("[data-timing-section] > summary").click()
    assert page.locator("[data-timing-section]").get_attribute("open") is None
    page.wait_for_function("() => !document.querySelector('[data-timing-start]')", timeout=15000)   # toggle is async


def test_grid_and_setup_jumps_focus_the_start_after_a_slow_timing_read_every_time(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco53e-timing-focus", "wind")
    try:
        _open_inputs(page, live_server, record.project_code)
        # Exclude the initial mount and its legitimate, debounced plan from the measured remounts.
        page.wait_for_selector("[data-timing-plan='valid']", timeout=30000)
        _slow_timing(page, 1200)                                                  # far beyond the old 15-frame budget
        for round_ in range(3):                                                  # repeated open/close through the one link
            # FINCO61: ONE link to the one construction-timing group (the grid no longer repeats the timing scalar).
            for link in ("[data-open-timing-from-setup='project_setup.technical.construction_months']",):
                _close_timing(page)
                page.locator(link).click()
                page.wait_for_selector("[data-timing='loading']", timeout=5000)  # the slow read is really in flight
                page.wait_for_function(FOCUSED_START, timeout=15000)
                assert page.locator("[data-timing-section]").get_attribute("open") is not None
                assert page.locator("[data-timing-start]").count() == 1          # one timing editor, never a duplicate
                assert page.locator("[data-timing='ready']").count() == 1
                # Wait for the ordinary preview instead of racing its debounce against the next close.
                page.wait_for_selector("[data-timing-plan='valid']", timeout=15000)
                assert page.evaluate("window.__timingReads") == {"saved": round_ + 1, "preview": round_ + 1}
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
        page.locator("[data-open-timing-from-setup='project_setup.technical.construction_months']").click()
        page.wait_for_selector("[data-timing='loading']", timeout=5000)
        page.locator("[data-ci-search='true']").focus()
        page.wait_for_selector("[data-timing='ready']", timeout=15000)
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert page.evaluate("document.activeElement?.matches('[data-ci-search=\"true\"]') === true")
        # 2. Navigating to another workspace route while the read is pending cancels the intent.
        _close_timing(page)
        page.locator("[data-open-timing-from-setup='project_setup.technical.construction_months']").click()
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


def test_a_background_inputs_refresh_never_moves_focus_back_to_the_routed_group(live_server, browser):  # noqa: F811
    """FINCO53E-A: the #inputs/<group> deep link focuses its group once per navigation, not again on every Inputs refresh
    (a refresh after any Save used to pull focus out of the field the user was typing in - FINCO53D keyboard flake)."""
    context, page, record, errors = session(browser, live_server, "finco53e-route-focus", "wind")
    try:
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/technical")
        page.wait_for_selector("[data-timing='ready']", timeout=30000)
        page.wait_for_selector("[data-grid-section='project_setup-technical']", timeout=30000)
        page.evaluate("""() => { window.__inputsReads = 0; const f = window.fetch.bind(window);
            window.fetch = async (u, o) => { const r = await f(u, o);
                if (String(typeof u === 'string' ? u : u.url).includes('/v2/model-react/inputs?')) window.__inputsReads += 1; return r; }; }""")
        page.locator("[data-timing-start]").fill("2029-07-01")
        page.locator("[data-timing-months='true']").fill("24")
        page.locator("[data-timing-unit='true']").select_option("months")
        page.wait_for_selector("[data-timing-plan='valid']", timeout=15000)
        page.locator("[data-timing-save='true']").click()
        page.wait_for_selector("[data-timing-outcome='ok']", timeout=30000)
        page.locator("[data-ci-search='true']").focus()                          # the user carries on elsewhere
        page.keyboard.type("Constr")
        page.wait_for_function("() => window.__inputsReads >= 1", timeout=30000)  # the post-Save Inputs refresh has landed
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert page.evaluate("document.activeElement?.matches('[data-ci-search=\"true\"]') === true"), page.evaluate(
            "document.activeElement?.outerHTML.slice(0, 160)")
        assert page.locator("[data-ci-search='true']").input_value() == "Constr"
        assert not errors, errors
    finally:
        context.close()


def test_a_late_inputs_read_never_takes_focus_from_a_control_the_user_moved_into(live_server, browser):  # noqa: F811
    """FINCO53E-A: the #inputs/<group> focus can only be applied once the Inputs read has rendered the group.  When that read is
    slow and the user has meanwhile moved into an editable control, the late jump must leave their focus alone (hosted FINCO53D
    keyboard flake: focus left the cost field the user was typing in)."""
    context, page, record, errors = session(browser, live_server, "finco53e-late-route-focus", "wind")
    try:
        context.add_init_script("""(() => { window.__inputsReads = 0; const original = window.fetch.bind(window);
            window.fetch = async (input, init) => { const response = await original(input, init);
                if (String(typeof input === 'string' ? input : input.url).includes('/v2/model-react/inputs?')) {
                    await new Promise(r => setTimeout(r, 1500)); window.__inputsReads += 1; }
                return response; }; })()""")
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/technical")
        precision = page.locator("select[aria-label='Report precision']")
        precision.wait_for(state="visible", timeout=30000)
        assert page.locator("[data-grid-section='project_setup-technical']").count() == 0   # the slow read is really pending
        precision.focus()
        page.wait_for_selector("[data-grid-section='project_setup-technical']", timeout=30000)
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert page.evaluate("document.activeElement?.getAttribute('aria-label')") == "Report precision", page.evaluate(
            "document.activeElement?.outerHTML.slice(0, 160)")
        # Without a competing user focus the same slow deep link still lands on its group.
        page.goto("about:blank")
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/technical")
        page.wait_for_selector("[data-grid-section='project_setup-technical']", timeout=30000)
        page.wait_for_function("() => document.activeElement?.matches(\"[data-grid-section='project_setup-technical']\") === true",
                               timeout=15000)
        assert not errors, errors
    finally:
        context.close()
