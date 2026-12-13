"""Statements: detail-row labels meet WCAG 2 AA text contrast.

Found by the post-Run three-vertical browser sweep: on the default Statements page every detail-row label (Revenues,
Operating Expenses, ...) was drawn in #697b8b on the #fbfcfc label cell at 10 px, a 4.25:1 contrast ratio, below the 4.5:1
WCAG 2 AA minimum, so axe-core reported a serious ``color-contrast`` violation for every vertical. The label colour is now
#5a6b7b (>= 4.8:1 on the row, the selected-row and the hover backgrounds), and the expand chevron #718293 keeps the
WCAG 1.4.11 3:1 non-text minimum on the row and selected backgrounds (was #8594a1, 2.73:1 when selected). Presentation only: no value, Save or Run change.
Synthetic reference project only.
"""
from __future__ import annotations

import os

import pytest

from tests.test_finco53_bess_browser import USER, live, session, wait_fresh  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser  # noqa: F401


def _axe_path():
    path = os.environ.get("FINCO_AXE_CORE_PATH")
    if not path or not os.path.isfile(path):
        pytest.fail("FINCO_AXE_CORE_PATH must point at the pinned axe-core build (model_ci.yml installs it)")
    return path


def _contrast_ratio(fg: str, bg: str) -> float:
    def lum(rgb: str) -> float:
        parts = [int(x) / 255 for x in rgb[rgb.index("(") + 1:rgb.index(")")].split(",")[:3]]
        lin = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("width", [390, 1440])
def test_statement_detail_row_labels_meet_wcag_aa_contrast(live, browser, width):  # noqa: F811
    from app.services.reference_seed_service import create_reference_seeded_project

    record = create_reference_seeded_project(user_id=USER, template_source="generic_solar_reference",
                                             requested_name=f"Contrast {width}", capacity_mw=20.0)
    context, page, log = session(browser, live, width=width, height=900)
    try:
        page.goto(f"{live}/v2/model-react/{record.project_code}#overview")
        page.wait_for_selector("[data-wf-run='true']", timeout=30000)
        page.locator("[data-wf-run='true']").click()
        wait_fresh(page, "CURRENT")
        page.goto("about:blank")
        page.goto(f"{live}/v2/model-react/{record.project_code}#statements")
        page.wait_for_selector("tr.fm-sw-detail button.fm-sw-row-select", timeout=30000)
        page.wait_for_load_state("networkidle")
        # Independent oracle: the computed label colour against the label cell's own background.
        pairs = page.evaluate("""() => [...document.querySelectorAll('tr.fm-sw-detail th.fm-sw-label')].map(th => {
            const b = th.querySelector('button.fm-sw-row-select:not([aria-label])');
            return {fg: getComputedStyle(b).color, bg: getComputedStyle(th).backgroundColor, label: b.innerText};
        })""")
        assert pairs, "no statement detail rows rendered"
        low = [(p["label"], round(_contrast_ratio(p["fg"], p["bg"]), 2)) for p in pairs
               if _contrast_ratio(p["fg"], p["bg"]) < 4.5]
        assert not low, low
        # The expand chevron (non-text, WCAG 1.4.11) keeps >= 3:1 on the row background.
        chevrons = page.evaluate("""() => [...document.querySelectorAll('tr.fm-sw-detail .fm-sw-chevron, tr .fm-sw-chevron')].slice(0, 5)
            .map(c => ({fg: getComputedStyle(c).color, bg: getComputedStyle(c.closest('th')).backgroundColor}))""")
        assert all(_contrast_ratio(c["fg"], c["bg"]) >= 3.0 for c in chevrons), chevrons
        # Selected (trace-open) row: the label keeps >= 4.5:1 on the selected background.
        first = page.locator("tr.fm-sw-detail button.fm-sw-row-select:not([aria-label])").first
        first.click()
        page.wait_for_selector("tr.fm-sw-row-selected", timeout=10000)
        sel = page.evaluate("""() => { const th = document.querySelector('tr.fm-sw-row-selected th.fm-sw-label');
            const b = th.querySelector('button.fm-sw-row-select:not([aria-label])');
            return {fg: getComputedStyle(b).color, bg: getComputedStyle(th).backgroundColor}; }""")
        assert _contrast_ratio(sel["fg"], sel["bg"]) >= 4.5, sel
        page.mouse.move(0, 0)
        page.add_script_tag(path=_axe_path())
        out = page.evaluate("async () => (await axe.run(document.body, {runOnly: ['color-contrast']}))"
                            ".violations.map(v => ({id: v.id, impact: v.impact, n: v.nodes.length}))")
        assert not out, out
        assert not log["errors"] and not log["failed"], log
    finally:
        context.close()
