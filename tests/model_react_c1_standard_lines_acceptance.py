"""Batch C1 real-Chromium body: "Standard lines" on the OPEX / CAPEX grid (preview first, explicit confirmed add, separate from the staged Save)."""
from __future__ import annotations

from tests.finco61_support import save_via_review
from tests.model_react_overnight_b_acceptance import horizontal_overflow
from tests.model_react_wf06b_acceptance import _costlines, _open_sheet, vertical_session

STD_URL = "/v2/model-react/costlines/standard-additions"


def _by_code(context, base, code, sheet):
    return {l["finco_display_code"]: l for l in _costlines(context, base, code, sheet)["projection"]["lines"]}


def check_standard_lines_preview_confirm_add_and_staged_edit_survives(browser, base, kind):
    context, page, record, errors = vertical_session(browser, base, f"c1-std-{kind}", kind)
    try:
        grid = _open_sheet(page, base, record.project_code, "opex")
        before = _costlines(context, base, record.project_code, "opex")
        before_ids = {l["sub_line_id"] for l in before["lines"]}
        posts: list[str] = []
        page.on("request", lambda r: posts.append(f"{r.method} {r.url}") if r.method != "GET" else None)

        # a staged (unsaved) amount edit must survive the separately saved addition
        row = next(l for l in before["lines"] if l["active"] and l["category"] == "B.02")
        cell = grid.locator(f"tr[data-line='{row['sub_line_id']}'] input[data-c='1']")
        new_value = str(round(float(row["amount_keur"]) + 7.0, 3))
        cell.fill(new_value)
        cell.blur()

        grid.locator("[data-cost-standard-open='opex']").click()
        panel = page.locator("[data-standard-lines='opex']")
        panel.wait_for(state="visible")
        panel.locator("[data-standard-table]").wait_for()
        assert posts == [], f"opening the preview must send nothing: {posts}"
        rows = panel.locator("tr[data-standard-row]")
        assert rows.count() == 18, rows.count()
        summary = panel.locator("[data-standard-summary]").inner_text()
        assert "18 can be added" in summary and "19 already in the project" in summary, summary
        assert "separately from Save changes" in panel.inner_text()

        # Layout: the open panel never causes horizontal page overflow at the supported widths.
        for width in (320, 390, 768, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
        page.set_viewport_size({"width": 1440, "height": 1000})

        # Nothing can be added until the explicit confirmation is ticked.
        add = panel.locator("[data-standard-add]")
        assert add.is_disabled()
        # untick everything but two lines (selection is the user's); the button reflects the exact count
        for code in [c for c in panel.locator("tr[data-standard-row]").evaluate_all("rs => rs.map(r => r.dataset.standardRow)") if c not in ("B.03.01", "B.12.01")]:
            panel.locator(f"tr[data-standard-row='{code}'] input[type=checkbox]").uncheck()
        assert add.is_disabled()
        panel.locator("[data-standard-confirm]").check()
        assert "Add 2 lines at 0" in add.inner_text() and add.is_enabled()
        add.click()
        panel.wait_for(state="detached")
        assert page.evaluate("document.activeElement && document.activeElement.hasAttribute('data-cost-standard-open')"), "focus must return to the opener"
        note = grid.locator("[data-paste-note]").inner_text()
        assert "2 standard lines added at 0" in note and "separate from your staged changes" in note, note
        add_posts = [p for p in posts if STD_URL in p]
        assert len(add_posts) == 1 and not [p for p in posts if "/run" in p], posts

        after = _costlines(context, base, record.project_code, "opex")
        created = [l for l in after["lines"] if l["sub_line_id"] not in before_ids]
        assert sorted(l["label"] for l in created) == ["Environmental Monitoring", "Vegetation Management"], [l["label"] for l in created]
        assert all(float(l["amount_keur"]) == 0.0 and l["active"] for l in created)
        codes = _by_code(context, base, record.project_code, "opex")
        assert "B.03.01" in codes and "B.12.01" in codes and codes["B.03.01"]["lineage"] == "template"
        # the staged edit is untouched (still staged, not saved) and saves through the ONE global review
        assert cell.input_value().replace(",", "") == new_value or float(cell.input_value().replace(",", "")) == float(new_value)
        saved_now = {l["sub_line_id"]: l for l in after["lines"]}[row["sub_line_id"]]
        assert float(saved_now["amount_keur"]) == float(row["amount_keur"]), "the addition must not save the staged edit"
        save_via_review(page)
        final = {l["sub_line_id"]: l for l in _costlines(context, base, record.project_code, "opex")["lines"]}
        assert float(final[row["sub_line_id"]]["amount_keur"]) == float(new_value)
        assert {l["sub_line_id"] for l in final.values()} == {l["sub_line_id"] for l in after["lines"]}

        # Idempotent: the preview now offers 16 and never the two already added.
        grid.locator("[data-cost-standard-open='opex']").click()
        panel = page.locator("[data-standard-lines='opex']")
        panel.locator("[data-standard-table]").wait_for()
        assert panel.locator("tr[data-standard-row]").count() == 16
        assert panel.locator("tr[data-standard-row='B.03.01']").count() == 0
        assert not errors, errors
    finally:
        context.close()


def check_standard_lines_axe(browser, base, axe_path, kind="solar", sheet="opex"):
    context, page, record, errors = vertical_session(browser, base, f"c1-axe-{kind}", kind)
    try:
        grid = _open_sheet(page, base, record.project_code, sheet)
        grid.locator(f"[data-cost-standard-open='{sheet}']").click()
        panel = page.locator(f"[data-standard-lines='{sheet}']")
        panel.wait_for(state="visible")
        if sheet == "opex":
            panel.locator("[data-standard-table]").wait_for()
            assert panel.locator("tr[data-standard-row] input[type=checkbox]").first.get_attribute("aria-label")
        page.add_script_tag(path=axe_path)
        out = page.evaluate("async () => (await axe.run(document.querySelector('[data-standard-lines]'), {runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => ({id: v.id, impact: v.impact, n: v.nodes.length}))")
        assert not [v for v in out if v["impact"] in ("serious", "critical")], out
    finally:
        context.close()


def check_standard_lines_capex_has_nothing_to_add(browser, base, kind):
    context, page, record, errors = vertical_session(browser, base, f"c1-capex-{kind}", kind)
    try:
        grid = _open_sheet(page, base, record.project_code, "capex")
        advisory = page.locator("[data-cost-advisory='CAPEX_SCOPE_OVERLAP_POSSIBLE']")
        advisory.wait_for(state="visible")
        text = advisory.inner_text()
        assert "Scope check" in text and "C.01 Production Units" in text and "has not changed, merged or rescaled any amount" in text, text
        grid.locator("[data-cost-standard-open='capex']").click()
        panel = page.locator("[data-standard-lines='capex']")
        panel.locator("[data-standard-summary]").wait_for()
        assert "0 can be added" in panel.locator("[data-standard-summary]").inner_text()
        assert panel.locator("[data-standard-add]").is_disabled() and panel.locator("tr[data-standard-row]").count() == 0
        assert not errors, errors
    finally:
        context.close()
