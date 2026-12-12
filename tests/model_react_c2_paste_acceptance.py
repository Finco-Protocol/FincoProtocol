"""Batch C2 real-Chromium body: "Paste rows" on the CAPEX / OPEX grid (review before staging, one global Save, no create, no POST on paste)."""
from __future__ import annotations

from tests.finco61_support import save_via_review
from tests.model_react_overnight_b_acceptance import horizontal_overflow
from tests.model_react_wf06b_acceptance import _costlines, _open_sheet, vertical_session


def _unique_active_lines(lines, count):
    labels = [l["label"] for l in lines]
    picked = [l for l in lines if l["active"] and labels.count(l["label"]) == 1 and l["amount_keur"] is not None and float(l["amount_keur"]) > 0 and float(l["amount_keur"]) != 1234.5]
    assert len(picked) >= count, "the generic reference has fewer uniquely-named active lines than the body needs"
    return picked[:count]


def _by_id(context, base, code, sheet):
    return {l["sub_line_id"]: l for l in _costlines(context, base, code, sheet)["lines"]}


def check_paste_rows_preview_stage_and_one_global_save(browser, base, kind, sheet="capex"):
    context, page, record, errors = vertical_session(browser, base, f"c2-paste-{sheet}-{kind}", kind)
    try:
        grid = _open_sheet(page, base, record.project_code, sheet)
        before = _by_id(context, base, record.project_code, sheet)
        first, second = _unique_active_lines(list(before.values()), 2)
        writes: list[str] = []
        page.on("request", lambda r: writes.append(f"{r.method} {r.url}") if r.method != "GET" else None)

        grid.locator(f"[data-cost-paste-open='{sheet}']").click()
        panel = page.locator(f"[data-cost-paste='{sheet}']")
        panel.wait_for(state="visible")
        text = f"{first['label']}\t1234.5\n{second['label']}\t0\nBrand New Standard Line\t40\n"
        panel.locator("[data-cost-paste-text]").fill(text)

        # Nothing can be staged until the unit and the number format are DECLARED (no guessing).
        stage = panel.locator("[data-cost-paste-stage]")
        assert stage.is_disabled()
        panel.locator("[data-cost-paste-unit]").select_option("kEUR")
        assert stage.is_disabled()
        panel.locator("[data-cost-paste-mark]").select_option(".")
        assert stage.is_enabled()
        statuses = panel.locator("tr[data-paste-status]").evaluate_all("rows => rows.map(r => r.dataset.pasteStatus)")
        assert statuses == ["ready", "ready", "no_match"], statuses
        summary = panel.locator("[data-cost-paste-summary]").inner_text()
        assert "2 will stage" in summary and "1 need creation" in summary, summary
        assert "Needs creation" in panel.locator("tr[data-paste-status='no_match']").inner_text()
        assert writes == [], f"pasting and previewing must send nothing: {writes}"
        assert _by_id(context, base, record.project_code, sheet) == before, "preview changed saved data"

        # Layout: the open panel never causes horizontal page overflow at the supported widths.
        for width in (320, 390, 768, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
        page.set_viewport_size({"width": 1440, "height": 1000})

        # Stage: the cells show the pasted amounts, still nothing saved or created.
        stage.click()
        panel.wait_for(state="detached")                                       # the panel closes: the grid's note reports the staging
        assert page.evaluate("document.activeElement && document.activeElement.hasAttribute('data-cost-paste-open')"), "focus must return to the opener"
        note = grid.locator("[data-paste-note]").inner_text()
        assert "2 pasted amounts staged" in note and "Nothing is saved yet" in note and "1 pasted row matched no saved line" in note, note
        row = grid.locator(f"tr[data-line='{first['sub_line_id']}']")
        assert float(row.locator("input[data-c='1']").input_value().replace(",", "")) == 1234.5
        assert writes == [], f"staging must not write: {writes}"
        assert _by_id(context, base, record.project_code, sheet) == before

        # One global review + one atomic save; the proposed new line was NOT created.
        save_via_review(page)
        after = _by_id(context, base, record.project_code, sheet)
        assert set(after) == set(before), "paste must not create or remove lines"
        assert float(after[first["sub_line_id"]]["amount_keur"]) == 1234.5
        assert float(after[second["sub_line_id"]]["amount_keur"]) == 0.0           # explicit 0 is a value
        untouched = [i for i in before if i not in (first["sub_line_id"], second["sub_line_id"])]
        assert all(after[i]["amount_keur"] == before[i]["amount_keur"] and after[i]["label"] == before[i]["label"] for i in untouched)
        assert not errors, errors
    finally:
        context.close()


def check_paste_rows_blocks_invalid_blank_duplicate_and_unknown_group(browser, base, kind, sheet="capex"):
    context, page, record, errors = vertical_session(browser, base, f"c2-block-{sheet}-{kind}", kind)
    try:
        grid = _open_sheet(page, base, record.project_code, sheet)
        before = _by_id(context, base, record.project_code, sheet)
        first, second = _unique_active_lines(list(before.values()), 2)
        grid.locator(f"[data-cost-paste-open='{sheet}']").click()
        panel = page.locator(f"[data-cost-paste='{sheet}']")
        panel.locator("[data-cost-paste-unit]").select_option("kEUR")
        panel.locator("[data-cost-paste-mark]").select_option(".")
        box, stage = panel.locator("[data-cost-paste-text]"), panel.locator("[data-cost-paste-stage]")
        cases = {
            "invalid": f"{first['label']}\tabc\n",
            "negative": f"{first['label']}\t-3\n",
            "duplicate": f"{first['label']}\t1\n{first['label']}\t2\n",
            "unknown_group": f"{first['label']}\t1\tZ.99\n",
        }
        for name, text in cases.items():
            box.fill(text)
            assert stage.is_disabled(), name
        # blank is missing, not 0: skipped, nothing to stage
        box.fill(f"{first['label']}\t\n")
        assert stage.is_disabled()
        assert panel.locator("tr[data-paste-status='blank']").count() == 1
        # a mixed block with one bad row stages nothing at all (all-or-nothing)
        box.fill(f"{first['label']}\t5\n{second['label']}\tabc\n")
        assert stage.is_disabled()
        assert _by_id(context, base, record.project_code, sheet) == before
        assert not errors, errors
    finally:
        context.close()


def check_paste_panel_has_no_serious_or_critical_axe_violations(browser, base, axe_path, kind="solar", sheet="capex"):
    """Open panel with a populated mixed preview (ready / no_match / invalid): WCAG 2 A/AA, no serious or critical violation; controls are labelled."""
    context, page, record, errors = vertical_session(browser, base, f"c2-axe-{kind}", kind)
    try:
        grid = _open_sheet(page, base, record.project_code, sheet)
        first, = _unique_active_lines(_costlines(context, base, record.project_code, sheet)["lines"], 1)
        grid.locator(f"[data-cost-paste-open='{sheet}']").click()
        panel = page.locator(f"[data-cost-paste='{sheet}']")
        panel.locator("[data-cost-paste-text]").fill(f"{first['label']}\t12\nNo Such Line\t3\n{first['label']} x\tabc\n")
        panel.locator("[data-cost-paste-unit]").select_option("kEUR")
        panel.locator("[data-cost-paste-mark]").select_option(".")
        for control in ("[data-cost-paste-text]", "[data-cost-paste-unit]", "[data-cost-paste-mark]"):
            assert panel.locator(control).evaluate("el => el.labels && el.labels.length === 1"), control      # a real <label for>, not a placeholder
        page.add_script_tag(path=axe_path)
        out = page.evaluate("async () => (await axe.run(document.querySelector('[data-cost-paste]'), {runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => ({id: v.id, impact: v.impact, n: v.nodes.length}))")
        assert not [v for v in out if v["impact"] in ("serious", "critical")], out
    finally:
        context.close()


def check_paste_rows_currency_unit_guard_blocks_then_corrected_paste_saves_exact_keur(browser, base, kind, sheet="capex"):
    """Owner-reported blocker: a euro/foreign marker must never be stripped into another unit.

    A valid row plus a wrong-unit or foreign-currency row stages NOTHING and sends NO request; the corrected paste (declared EUR) stages the exact kEUR
    figure, and one global review + Save writes it. No Run is started and no line is created.
    """
    context, page, record, errors = vertical_session(browser, base, f"c2-currency-{sheet}-{kind}", kind)
    try:
        grid = _open_sheet(page, base, record.project_code, sheet)
        before = _by_id(context, base, record.project_code, sheet)
        first, second = _unique_active_lines(list(before.values()), 2)
        requests: list[str] = []
        page.on("request", lambda r: requests.append(f"{r.method} {r.url}") if r.method != "GET" else None)
        grid.locator(f"[data-cost-paste-open='{sheet}']").click()
        panel = page.locator(f"[data-cost-paste='{sheet}']")
        panel.wait_for(state="visible")
        box, stage = panel.locator("[data-cost-paste-text]"), panel.locator("[data-cost-paste-stage]")
        panel.locator("[data-cost-paste-unit]").select_option("kEUR")
        panel.locator("[data-cost-paste-mark]").select_option(",")

        # (1) "€ 1.500" under a declared kEUR must block (never 1500 kEUR); a valid row beside it does not rescue the paste.
        box.fill(f"{first['label']}\t12,5\n{second['label']}\t€ 1.500\n")
        assert stage.is_disabled()
        assert panel.locator("tr[data-paste-status='invalid']").count() == 1
        assert "declared unit" in panel.locator("tr[data-paste-status='invalid']").inner_text()
        # (2) a foreign currency is refused outright (never converted, never read as euro) - also under the other unit.
        for unit in ("kEUR", "EUR"):
            panel.locator("[data-cost-paste-unit]").select_option(unit)
            for cell in ("$ 1.500", "1.500 USD", "£ 1.500", "1.500 GBP"):
                box.fill(f"{first['label']}\t12,5\n{second['label']}\t{cell}\n")
                assert stage.is_disabled(), (unit, cell)
                assert "Only euro amounts" in panel.locator("tr[data-paste-status='invalid']").inner_text(), (unit, cell)
        assert requests == [], f"a blocked paste must send nothing: {requests}"
        assert _by_id(context, base, record.project_code, sheet) == before, "a blocked paste changed saved data"

        # (3) corrected paste: declared EUR, "€ 1.500" is exactly 1.5 kEUR; the other row "12.500" is 12 500 EUR = 12.5 kEUR with the comma decimal mark.
        panel.locator("[data-cost-paste-unit]").select_option("EUR")
        box.fill(f"{first['label']}\t12.500\n{second['label']}\t€ 1.500\n")
        assert stage.is_enabled()
        statuses = panel.locator("tr[data-paste-status]").evaluate_all("rows => rows.map(r => r.dataset.pasteStatus)")
        assert statuses == ["ready", "ready"], statuses
        stage.click()
        panel.wait_for(state="detached")
        assert requests == [], f"staging must not write: {requests}"
        save_via_review(page)
        after = _by_id(context, base, record.project_code, sheet)
        assert set(after) == set(before), "paste must not create or remove lines"
        assert float(after[first["sub_line_id"]]["amount_keur"]) == 12.5
        assert float(after[second["sub_line_id"]]["amount_keur"]) == 1.5
        assert not [r for r in requests if "/run" in r.lower()], f"no Run may start: {requests}"
        assert not errors, errors
    finally:
        context.close()
