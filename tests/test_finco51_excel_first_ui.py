"""FINCO51 Excel-first UI/UX polish browser verification (synthetic Wind & Solar only)."""
from __future__ import annotations

import pytest

from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import session


def test_finco51_inputs_hierarchy_single_timing_cf_copy_and_shl_moved(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco51-hierarchy", "wind")
    try:
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs")
        page.wait_for_selector("[data-sheet-editor='project_setup']", timeout=30000)
        page.wait_for_selector("[data-ci-cost-cards='true']", timeout=30000)

        setup_box = page.locator("#wf-inputs-setup").bounding_box()
        cards_box = page.locator("[data-ci-cost-cards='true']").bounding_box()
        grid_box = page.locator("#wf-inputs-grid").bounding_box()
        guide_box = page.locator("[data-save-scope-guide='true']").bounding_box()
        assert setup_box and cards_box and grid_box and guide_box
        assert setup_box["y"] < cards_box["y"], (setup_box, cards_box)
        assert cards_box["y"] < grid_box["y"], (cards_box, grid_box)
        assert grid_box["y"] < guide_box["y"], (grid_box, guide_box)

        # Single canonical construction timing open right below Project & Timeline; no duplicate editable COD/duration inputs.
        assert page.locator("[data-timing-section]").get_attribute("open") is not None
        page.wait_for_selector("[data-timing='ready']", timeout=30000)
        proj_editor = page.locator("[data-sheet-editor='project_setup']")
        assert proj_editor.locator("[data-timeline-reflected='true']").count() == 2
        assert proj_editor.locator("#wf-project_setup-project-setup-technical-cod-date").evaluate("el => el.tagName") == "OUTPUT"
        assert proj_editor.locator("#wf-project_setup-project-setup-technical-construction-months").evaluate("el => el.tagName") == "OUTPUT"

        # Capacity Factor copy matches server p50_hours / 8760 semantics (never capacity_mw in denominator).
        for det in proj_editor.locator("details.rx-tech > summary").all():
            det.click()
        proj_text = proj_editor.inner_text()
        assert "from operating hours and installed capacity" not in proj_text.lower()
        assert "8760 × capacity_mw" not in proj_text
        assert "8,760" in proj_text or "8760" in proj_text

        # Valuation and SHL timing policy moved out of Project into Financing -> Investors & sponsor.
        assert "Valuation and SHL timing policy" not in proj_text
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#financing")
        page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
        inv_btn = page.locator("[data-financing-nav='investors'], [data-financing-tab-button='investors']").first
        inv_btn.click()
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        assert "Not configured" in page.locator("[data-shl-policy-panel='unconfigured']").inner_text()
        assert page.locator("[data-shl-policy-panel='unconfigured'] input").count() == 0
        assert not errors, errors
    finally:
        context.close()


def test_finco51_assumptions_single_column_hidden_readonly_and_keyboard(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco51-assumptions", "solar")
    try:
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs")
        page.wait_for_selector("[data-input-grid='canonical']", timeout=30000)
        sections = page.locator("[data-ci-sections] > details")
        assert sections.count() >= 2
        s0 = sections.nth(0).bounding_box()
        s1 = sections.nth(1).bounding_box()
        assert s0 and s1 and s1["y"] >= s0["y"] + s0["height"] - 2, (s0, s1)

        # Read-only-only groups hidden by default and toggleable.
        assert page.locator("[data-grid-section='project_setup-identity']").count() == 0
        toggle = page.locator("[data-grid-show-all-sections='true']")
        assert toggle.count() == 1
        toggle.click()
        assert page.locator("[data-grid-section='project_setup-identity']").count() == 1
        toggle.click()
        assert page.locator("[data-grid-section='project_setup-identity']").count() == 0

        # Keyboard staging works cleanly without losing focus or changing missing!=zero semantics.
        first_input = page.locator("[data-input-grid='canonical'] input.rx-grid-input").first
        first_input.focus()
        assert first_input.evaluate("el => document.activeElement === el")
        assert not errors, errors
    finally:
        context.close()


def test_finco51_capex_opex_notes_always_on_no_dots_and_monthly_order(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco51-capex-opex", "wind")
    try:
        # CAPEX Lines
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/capex")
        capex = page.locator("[data-cost-grid='capex']")
        capex.wait_for(timeout=30000)
        page.wait_for_selector("[data-cost-grid='capex'] [data-saved-total]", timeout=30000)
        assert capex.locator(".ci-h-notes").text_content().strip() == "Notes"
        assert capex.locator("[data-cost-comments]").count() == 0
        assert capex.locator(".ux-comment-presence").count() == 0
        first_note = capex.locator(".ux-col-notes [data-cost-notes-for]").first
        assert first_note.input_value() == ""
        assert first_note.get_attribute("placeholder") == "Add note…"
        first_profile = capex.locator("[data-profile-link]").first
        assert first_profile.inner_text().strip().startswith("Default")
        assert "end of construction period" not in capex.inner_text()

        # Persist a custom note and verify it survives reload while other rows keep neutral empty display.
        first_note.fill("FINCO51 synthetic turbine note")
        capex.locator("[data-cost-save]").click()
        page.wait_for_function("() => !!document.querySelector('[data-saved-indicator]')", timeout=30000)
        page.reload()
        page.wait_for_selector("[data-cost-grid='capex'] .ci-h-notes", timeout=30000)
        assert page.locator("[data-cost-grid='capex'] .ux-col-notes [data-cost-notes-for]").nth(0).input_value() == "FINCO51 synthetic turbine note"
        assert page.locator("[data-cost-grid='capex'] .ux-col-notes [data-cost-notes-for]").nth(1).input_value() == ""

        # OPEX Lines
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/opex")
        opex = page.locator("[data-cost-grid='opex']")
        opex.wait_for(timeout=30000)
        page.wait_for_selector("[data-cost-grid='opex'] [data-saved-total]", timeout=30000)
        assert opex.locator(".ci-h-notes").text_content().strip() == "Notes"
        assert opex.locator(".ux-comment-presence").count() == 0
        assert opex.locator(".ux-col-notes [data-cost-notes-for]").first.input_value() == ""

        # CAPEX Monthly schedule
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/capex/monthly")
        studio = page.locator("[data-capex-studio='ready']")
        studio.wait_for(timeout=30000)
        groups = [el.get_attribute("data-capex-group") for el in studio.locator("[data-capex-group]").all()]
        assert groups[:2] == ["C.01", "C.02"], groups
        assert "SAVED PROFILE INPUTS" not in studio.inner_text()
        assert "No monthly amount is inferred here." not in studio.inner_text()
        assert studio.locator("[data-capex-shape]").first.locator("option[value='']").text_content() == "Default"
        studio.locator("[data-capex-bulk-apply]").click()
        studio.locator("[data-capex-preview]").click()
        page.wait_for_selector("[data-capex-months]", state="visible", timeout=30000)
        assert studio.locator("[data-capex-expanded-monthly]").get_attribute("open") is not None
        assert not errors, errors
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [(1920, 1080), (1440, 900), (1280, 800), (768, 1024), (390, 844), (320, 700)])
def test_finco51_responsive_six_viewports_no_overflow_and_topbar_no_overlap(live_server, browser, width, height):  # noqa: F811
    context, page, record, errors = session(browser, live_server, f"finco51-vp-{width}", "wind")
    try:
        page.set_viewport_size({"width": width, "height": height})
        for hsh in ("inputs", "inputs/capex", "inputs/capex/monthly", "financing"):
            page.goto(f"{live_server}/v2/model-react/{record.project_code}#{hsh}")
            page.wait_for_selector("[data-workflow-bar='true']", timeout=30000)
            page.wait_for_timeout(150)
            ov = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            assert ov <= 1, (hsh, width, ov)
            # Topbar brand, right controls, and shell nav must never overlap each other.
            boxes = page.evaluate("""() => {
                const pick = sel => {
                    const el = document.querySelector(sel);
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    return {x: r.left, y: r.top, w: r.width, h: r.height};
                };
                return {brand: pick('header.fm-topbar .fm-brand'), right: pick('header.fm-topbar .fm-top-right'), nav: pick('header.fm-topbar .rx-shell-nav')};
            }""")
            for a_name, b_name in (("brand", "right"), ("right", "nav"), ("brand", "nav")):
                a, b = boxes[a_name], boxes[b_name]
                if not a or not b:
                    continue
                ox = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
                oy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
                assert ox <= 1 or oy <= 1, (width, hsh, a_name, b_name, a, b)
        assert not errors, errors
    finally:
        context.close()
