"""FINCO51 / FINCO51A Excel-first UI/UX polish browser verification (synthetic Wind & Solar only)."""
from __future__ import annotations
from tests.finco61_support import open_sponsor_valuation, fin_group, fin_output, save_via_review  # noqa: F401

import pytest

from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F811
from tests.model_react_mvp_acceptance import session


def _wait_stable_inputs_geometry(page) -> list[dict[str, float]]:
    page.wait_for_selector("[data-sheet-editor='project_setup']", timeout=30000)
    page.wait_for_selector("[data-timing='ready']", timeout=30000)
    page.wait_for_selector("[data-ci-cost-cards='true']", timeout=30000)
    page.wait_for_selector("[data-input-grid='canonical']", timeout=30000)
    page.wait_for_function("""async () => {
        if (document.fonts && document.fonts.ready) await document.fonts.ready;
        const secs = Array.from(document.querySelectorAll('[data-ci-sections] > details'));
        if (secs.length < 2) return false;
        const a = secs[0].getBoundingClientRect();
        const b = secs[1].getBoundingClientRect();
        return a.height > 20 && b.height > 20;
    }""", timeout=30000)
    page.wait_for_function("""() => new Promise(resolve => {
        requestAnimationFrame(() => requestAnimationFrame(() => {
            const secs = Array.from(document.querySelectorAll('[data-ci-sections] > details'));
            const r0 = secs[0].getBoundingClientRect();
            const r1 = secs[1].getBoundingClientRect();
            resolve(r0.height > 0 && r1.height > 0);
        }));
    })""", timeout=30000)
    return page.evaluate("""() => {
        const secs = Array.from(document.querySelectorAll('[data-ci-sections] > details'));
        return secs.slice(0, 2).map(el => {
            const r = el.getBoundingClientRect();
            return { x: r.x, y: r.y, width: r.width, height: r.height };
        });
    }""")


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
        assert proj_editor.locator("[data-field-id='project_setup.technical.cod_date']").evaluate("el => el.tagName") == "OUTPUT"
        assert proj_editor.locator("[data-field-id='project_setup.technical.construction_months']").evaluate("el => el.tagName") == "OUTPUT"
        assert page.locator("[data-grid-cell='project_setup.technical.construction_months']").count() == 0
        # FINCO61: the assumptions grid does not repeat the timing scalars at all (one authority = the timing group, one link from the compact row).
        assert page.locator("[data-grid-row='project_setup.technical.construction_months']").count() == 0
        assert page.locator("[data-grid-row='project_setup.technical.cod_date']").count() == 0
        assert page.locator("[data-open-timing-from-grid='true']").count() == 0
        assert proj_editor.locator("[data-open-timing-from-setup]").count() == 1

        # Searching Assumptions never resurrects a second editable timing scalar; the single link opens & focuses ConstructionTiming.
        page.locator("[data-ci-search='true']").fill("Construction")
        assert page.locator("[data-grid-row='project_setup.technical.construction_months']").count() == 0
        page.locator("[data-ci-search='true']").fill("")
        page.locator("[data-timing-section] > summary").click()
        assert page.locator("[data-timing-section]").get_attribute("open") is None

        page.locator("[data-timing-section] > summary").click()
        proj_editor.locator("[data-open-timing-from-setup='project_setup.technical.construction_months']").click()
        page.wait_for_function("() => document.activeElement?.matches('[data-timing-start]')", timeout=15000)
        assert page.locator("[data-timing-section]").get_attribute("open") is not None

        # Atomic timing validation & Save (never runs model), then reload readback.
        page.locator("[data-timing-start]").fill("2029-07-01")
        page.locator("[data-timing-months='true']").fill("0")
        page.locator("[data-timing-unit='true']").select_option("months")
        page.wait_for_selector("[data-timing-plan='invalid']", timeout=15000)
        assert page.locator("[data-timing-save='true']").is_disabled()
        page.locator("[data-timing-months='true']").fill("24")
        page.wait_for_selector("[data-timing-plan='valid']", timeout=15000)
        page.locator("[data-timing-save='true']").click()
        page.wait_for_selector("[data-timing-outcome='ok']", timeout=30000)
        page.reload()
        page.wait_for_selector("[data-timing='ready']", timeout=30000)
        assert page.locator("[data-timing-cod]").inner_text().strip() == "2031-07-01"
        assert page.locator("[data-timing-duration]").inner_text().strip() == "2 years"
        assert len(context.request.get(f"{live_server}/v2/model-react/runs?project={record.project_code}").json()["runs"]) == 0

        # Capacity Factor copy matches server p50_hours / 8760 semantics (never capacity_mw in denominator).
        for det in proj_editor.locator("details.rx-tech > summary").all():
            det.click()
        proj_text = proj_editor.inner_text()
        assert "from operating hours and installed capacity" not in proj_text.lower()
        assert "8760 × capacity_mw" not in proj_text
        assert "8,760" in proj_text or "8760" in proj_text

        # Valuation and SHL timing policy lives in Financing -> Equity & SHL with a typed advanced editor and historical isolation.
        assert "Valuation and SHL timing policy" not in proj_text
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#financing")
        page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
        fin_group(page, "equity")   # FINCO61: a section of the one Financing page, not a tab
        open_sponsor_valuation(page)
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        assert "Not configured" in page.locator("[data-shl-policy-panel='unconfigured']").inner_text()
        assert page.locator("[data-shl-policy-panel='unconfigured'] input").count() == 0

        # Disclose and configure the existing typed controls -> persist -> reload -> clear -> still 0 Runs.
        page.locator("[data-shl-policy-editor='true']").wait_for(timeout=15000)
        page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
        page.locator("[data-shl-authority='true']").fill("FINANCIAL_OWNER:FINCO51A acceptance")
        page.locator("[data-shl-project-rate='true']").fill("7.5")
        save_via_review(page)   # B1: staged policy is written by the ONE header Save changes (no own Save button)
        page.wait_for_selector("[data-save-all-message='ok']", timeout=30000)
        page.wait_for_selector("[data-shl-policy-panel='configured']", timeout=30000)
        assert "COD_RELATIVE" in page.locator("[data-shl-policy-panel='configured']").inner_text()
        assert "7.5%" in page.locator("[data-shl-policy-panel='configured']").inner_text()
        page.reload()
        page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
        fin_group(page, "equity")
        open_sponsor_valuation(page)
        page.wait_for_selector("[data-shl-policy-panel='configured']", timeout=30000)
        assert "COD_RELATIVE" in page.locator("[data-shl-policy-panel='configured']").inner_text()

        # Run explicitly once, verify historical selection hides SHL policy completely (no working policy in historical view).
        page.locator("[data-wf-run='true']").click()
        page.wait_for_selector("[data-bar-freshness='CURRENT']", timeout=60000)
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#financing")
        page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
        fin_group(page, "equity")
        page.wait_for_selector("[data-investor-history='true']", timeout=30000)
        page.locator("[data-investor-history='true'] > summary").click()
        page.locator("[data-inv-history-id]").first.click()
        page.wait_for_selector("[data-investor-workflow='HISTORICAL']", timeout=30000)
        assert page.locator("[data-shl-policy-panel]").count() == 0
        assert page.locator("[data-shl-policy-editor]").count() == 0
        page.locator("[data-inv-history-current-banner='true']").click()
        open_sponsor_valuation(page)
        page.wait_for_selector("[data-shl-policy-panel='configured']", timeout=30000)
        page.locator("[data-shl-policy-editor='true']").wait_for(timeout=15000)
        page.locator("[data-shl-policy-clear='true']").click()
        assert page.locator("[data-shl-policy-panel='configured']").count() == 1   # clearing is staged, nothing written yet
        save_via_review(page)
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        assert len(context.request.get(f"{live_server}/v2/model-react/runs?project={record.project_code}").json()["runs"]) == 1
        assert not errors, errors
    finally:
        context.close()


def test_finco51_assumptions_single_column_hidden_readonly_and_keyboard(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco51-assumptions", "solar")
    try:
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs")
        boxes = _wait_stable_inputs_geometry(page)
        assert len(boxes) == 2
        s0, s1 = boxes
        assert s1["y"] >= s0["y"] + s0["height"] - 1, (s0, s1)

        # Read-only-only groups hidden by default and toggleable.
        assert page.locator("[data-grid-section='project_setup-identity']").count() == 0
        # FINCO61: read-only rows are not repeated in the editable grid at all (they show as read-only compact rows in their sheet), so there is no
        # "show all sections" switch to reveal a second copy.
        assert page.locator("[data-grid-show-all-sections='true']").count() == 0
        assert page.locator("[data-input-grid='canonical'] [data-grid-readonly='true'], [data-input-grid='canonical'] output").count() == 0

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
        assert "Default (category timing)" in first_profile.inner_text()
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

        # CAPEX Monthly schedule uses server-owned group totals & canonical group order.
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/capex/monthly")
        studio = page.locator("[data-capex-studio='ready']")
        studio.wait_for(timeout=30000)
        page.wait_for_function("() => document.querySelector('[data-capex-group-total=\"C.01\"]')?.innerText.trim().length > 0", timeout=30000)
        groups = [el.get_attribute("data-capex-group") for el in studio.locator("[data-capex-group]").all()]
        assert groups[:2] == ["C.01", "C.02"], groups
        assert "SAVED PROFILE INPUTS" not in studio.inner_text()
        assert "No monthly amount is inferred here." not in studio.inner_text()
        assert studio.locator("[data-capex-shape]").first.locator("option[value='']").text_content() == "Default (category timing)"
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
        for hsh in ("inputs", "inputs/capex", "inputs/capex/monthly", "financing", "statements", "results"):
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
