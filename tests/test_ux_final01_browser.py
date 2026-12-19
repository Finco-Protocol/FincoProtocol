"""UX-FINAL-01 local browser proof (synthetic project, temporary build; never replaces served assets).

Five viewports; no horizontal page scroll; Financing units sit beside their labels; the NOT_RUN banner is plain; the phone project bar keeps
every control reachable at touch size; nothing is written. Screenshots go to $UX_FINAL01_SCREENSHOT_DIR when set.
"""
from pathlib import Path
import os
import re
import shutil
import subprocess

import pytest
from tests.finco61_support import assert_two_card_financing_layout, fin_group, fin_output, open_advanced_lender_settings  # noqa: F401

from tests.test_workflow_c_browser_v1 import live_server, browser  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow, unexpected  # noqa: F401


@pytest.fixture(scope="module")
def ux_build(tmp_path_factory):
    root = Path(__file__).resolve().parents[1]
    build = tmp_path_factory.mktemp("ux-final01-build")
    subprocess.run([shutil.which("npm") or "npm", "run", "build", "--", "--outDir", str(build)], cwd=root / "frontend", check=True, capture_output=True)
    return build


def _assets(context, build):
    for ext, mime in (("js", "application/javascript"), ("css", "text/css")):
        context.route(f"**/static/react/finco-react.{ext}*", lambda route, request, ext=ext, mime=mime:
                      route.fulfill(path=str(build / f"finco-react.{ext}"), content_type=mime))


def _shot(page, name):
    if folder := os.environ.get("UX_FINAL01_SCREENSHOT_DIR"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / f"{name}.png"), full_page=False)


@pytest.mark.parametrize("width", [1440, 1024, 768, 390, 320])
def test_financing_no_run_layout_units_and_bar(live_server, fin_session, ux_build, width):  # noqa: F811
    context, page, record, errors = fin_session(f"ux-final01-{width}", width=width, height=900)
    _assets(context, ux_build)
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method not in ("GET", "HEAD") else None)
    page.goto(f"{live_server}/v2/model-react/{record.project_code}#financing")
    page.wait_for_selector("[data-financing-page='single']", timeout=30000)
    assert page.locator("[role='tablist']").count() == 0                       # FINCO61: no tab strip, no nested tabs
    page.wait_for_selector("[data-financing-editing='true'] .pr3b2-row", timeout=30000)
    # Check plain NOT_RUN banner on Term Sheet & Run Compare too
    fin_output(page)                                                           # Debt overview is the read-only output; before a Run it says so plainly
    assert "No committed Run yet" in page.locator("[data-dm-empty]").inner_text()
    page.evaluate("() => { location.hash = '#financing'; }")
    page.wait_for_selector("[data-financing-editing='true'] .pr3b2-row", timeout=30000)
    fin_group(page, "senior")
    page.wait_for_selector("[data-financing-editing='true'] .pr3b2-row", timeout=30000)
    # Basic is immediately visible. Advanced rows must not be exposed until
    # explicitly opened, then their own label/unit pairs must also align.
    basic = page.locator("[data-financing-basic] .pr3b2-row")
    advanced = page.locator("[data-financing-advanced] .pr3b2-row")
    assert basic.count() >= 3 and advanced.count() >= 2
    assert advanced.locator("input:visible").count() == 0
    no_page_overflow(page)
    open_advanced_lender_settings(page)
    for group, rows in (("basic", basic), ("advanced", advanced)):
        for i in range(rows.count()):
            geo = rows.nth(i).evaluate("""(row) => { const r = (s) => row.querySelector(s).getBoundingClientRect();
                const l = r('.pr3b2-label'), u = r('.pr3b2-unit'); return {lh: l.height, lt: l.top, lb: l.bottom, ut: u.top, ub: u.bottom, uw: u.width}; }""")
            assert 0 < geo["lh"] < 48, f"{group} label {i} has invalid geometry: {geo}"
            assert geo["uw"] > 0 and geo["ut"] < geo["lb"] and geo["ub"] > geo["lt"], f"{group} unit {i} is not on its label's line: {geo}"
    # the project bar keeps Reload, Save changes and Run model reachable at touch size on phones
    for selector in ("[data-wf-reload]", "[data-bar-save-all]", "[data-wf-run]"):
        box = page.locator(selector).bounding_box()
        assert box, selector
        if width <= 820:        # the existing touch-target rule (rc-react-mvp.css) applies at tablet and phone widths
            assert box["width"] >= 44 and box["height"] >= 44, (selector, box)
        assert 0 <= box["x"] and box["x"] + box["width"] <= width + 1, (selector, box)
    # the one-row phone chrome: the origin chip never overlaps the FM mark (it did by ~7px at 320px)
    mark = page.locator("header.fm-topbar .fm-brand").bounding_box()
    chip = page.locator("header.fm-topbar [data-origin-chip]").bounding_box()
    assert mark and chip
    overlap_x = min(mark["x"] + mark["width"], chip["x"] + chip["width"]) - max(mark["x"], chip["x"])
    overlap_y = min(mark["y"] + mark["height"], chip["y"] + chip["height"]) - max(mark["y"], chip["y"])
    assert overlap_x <= 0.5 or overlap_y <= 0.5, (width, mark, chip)
    no_page_overflow(page)
    _shot(page, f"financing-no-run-{width}")
    assert not writes
    assert not errors


@pytest.mark.parametrize("width", [1440, 768])
def test_financing_is_one_responsive_input_page_without_a_side_evidence_pane(live_server, fin_session, ux_build, width):  # noqa: F811
    """One Inputs page with responsive cards, no tab strip, split-screen inspector or new writer."""
    context, page, record, errors = fin_session(f"ux-final01-single-{width}", width=width, height=900)
    _assets(context, ux_build)
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method not in ("GET", "HEAD") else None)
    page.goto(f"{live_server}/v2/model-react/{record.project_code}#financing")
    page.wait_for_selector("[data-financing-page='single'] [data-fin-group='equity']", timeout=30000)
    assert page.locator("[role='tablist'], [data-financing-tab-button], .ux-fin-evidence, [data-financing-inspector]").count() == 0
    assert_two_card_financing_layout(page, width)
    assert page.locator("[data-fin-open-debt-overview='true']").count() == 1
    no_page_overflow(page)
    _shot(page, f"financing-single-{width}")
    assert not writes
    assert not unexpected(errors, allow=(404,))
