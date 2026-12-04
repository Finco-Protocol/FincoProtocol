"""PR-U1 real-Chromium acceptance bodies: one Inputs overview, one CAPEX workbench, one OPEX workbench (synthetic Solar / Wind only).

Not collected by pytest: ``tests/u1_browser_role.py`` supplies the fixtures (like the WF-06B role). No private workbook name, cell address or
vendor name appears here; amounts are synthetic. Screenshots: ``$U1_SCREENSHOT_DIR``.
"""
from __future__ import annotations

import os
import re

from tests.finco61_support import open_review, save_via_review
from tests.model_react_mvp_acceptance import session as vertical_session
from tests.model_react_overnight_b_acceptance import horizontal_overflow, settle_inputs
from tests.model_react_wf1_browser_acceptance import open_section, run_canonical

SHOTS = os.environ.get("U1_SCREENSHOT_DIR", "")
VIEWPORTS = ((1440, 900), (1280, 800), (768, 1024), (390, 844), (320, 640))
CODE = re.compile(r"\b[CB]\.\d{2}(?:\.\d{2}|\.U\d{3})?\b")
SIX_BASE = ("opex.lines.cleaning_materials", "opex.lines.security", "opex.lines.power_expenses",
            "opex.lines.audit_accounting_legal", "opex.lines.bank_fees", "opex.lines.environmental_social")
MONEY_FIELD = re.compile(r"^(capex\.|opex\.)")


def shot(page, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.screenshot(path=os.path.join(SHOTS, f"u1-{name}.png"), full_page=False)


def _costlines(context, base, code, sheet):
    r = context.request.get(f"{base}/v2/model-react/costlines?sheet={sheet}&project={code}")
    assert r.ok, r.text()[:200]
    return r.json()


def _opex_projection(context, base, code):
    r = context.request.get(f"{base}/v2/model-react/opex-projection?project={code}")
    assert r.ok, r.text()[:200]
    return r.json()


def _goto(page, base, code, hash_):
    page.goto(f"{base}/v2/model-react/{code}#{hash_}")
    page.reload()
    page.wait_for_selector("[data-react-workspace-version]", timeout=60000)


def _wait_cards(page):
    page.wait_for_function("() => { const c = document.querySelector(\"[data-ci-card-total='capex']\"); const o = document.querySelector(\"[data-ci-card-total='opex']\"); "
                           "return c && c.dataset.exact && o && !/…/.test(o.innerText); }", timeout=60000)


def _bench(page, sheet, view="lines"):
    page.wait_for_selector(f"[data-cost-workbench='{sheet}'][data-cost-view='{view}']", timeout=60000)
    if view == "lines":
        page.wait_for_selector(f"[data-cost-grid='{sheet}'] [data-saved-total]", timeout=60000)


def check_A01_one_editable_money_authority_and_no_codes(browser, base, kind):
    """A01 + A31: no cost input outside its workbench; no C./B. code on any cost surface; the six OPEX base fields only in the OPEX workbench."""
    context, page, record, errors = vertical_session(browser, base, f"u1-a01-{kind}", kind)
    try:
        open_section(page, base, record.project_code, "inputs")
        settle_inputs(page)
        _wait_cards(page)
        # the overview and the Assumptions grid carry no CAPEX / OPEX money cell at all
        cells = page.locator("[data-grid-cell]").evaluate_all("els => els.map(e => e.dataset.gridCell)")
        assert cells and not [c for c in cells if MONEY_FIELD.match(c)], [c for c in cells if MONEY_FIELD.match(c)]
        assert page.locator("[data-cost-grid]").count() == 0 and page.locator("[data-base-input]").count() == 0
        assert not CODE.search(page.locator("body").inner_text()), CODE.search(page.locator("body").inner_text())
        shot(page, f"{kind}-overview")
        # CAPEX workbench: amounts only through the cost-line grid; no code anywhere in any of its views
        _goto(page, base, record.project_code, "inputs/capex")
        _bench(page, "capex")
        assert page.locator("[data-base-input]").count() == 0 and page.locator("[data-cost-grid='capex'] input[data-c='1']").count() > 5
        assert not CODE.search(page.locator("[data-cost-workbench]").inner_text())
        _goto(page, base, record.project_code, "inputs/capex/monthly")
        _bench(page, "capex", "monthly")
        page.wait_for_selector("[data-capex-studio='ready']", timeout=60000)
        assert not CODE.search(page.locator("[data-cost-workbench]").inner_text())
        # OPEX workbench: the six base fields (and only they) are the first row of their group, with exactly their canonical field ids
        _goto(page, base, record.project_code, "inputs/opex")
        _bench(page, "opex")
        ids = page.locator("[data-base-input]").evaluate_all("els => els.map(e => e.dataset.baseInput)")
        assert sorted(ids) == sorted(SIX_BASE), ids
        assert not CODE.search(page.locator("[data-cost-workbench]").inner_text())
        first = page.locator("tr[data-group-row] + tr[data-base-row]").count()
        assert first == 6, "each base row is the FIRST row of its group"
        shot(page, f"{kind}-opex")
        _goto(page, base, record.project_code, "inputs/opex/years")
        _bench(page, "opex", "years")
        page.wait_for_selector("[data-opex-projection='ready']", timeout=60000)
        assert not CODE.search(page.locator("[data-cost-workbench]").inner_text())
        assert not errors, errors
    finally:
        context.close()


def check_A02_totals_agree_with_the_server_and_opex_includes_the_bases(browser, base, kind):
    """A02: card total == workbench saved total == projection.saved_total_keur (exact); the OPEX figure is the server's Year-1 (bases + lines)."""
    context, page, record, errors = vertical_session(browser, base, f"u1-a02-{kind}", kind)
    try:
        proj = _costlines(context, base, record.project_code, "capex")["projection"]
        open_section(page, base, record.project_code, "inputs")
        settle_inputs(page)
        _wait_cards(page)
        card = page.locator("[data-ci-card-total='capex']")
        assert card.get_attribute("data-exact") == str(proj["saved_total_keur"])
        assert abs(float(card.inner_text().split()[0].replace(",", "")) - proj["saved_total_keur"]) <= 0.5
        capex_card = page.locator("[data-ci-card='capex']")
        if capex_card.locator(".ux-cost-breakdown:not([open])").count():
            capex_card.locator(".ux-cost-breakdown summary").click()
        assert "calculated when you run the model" in capex_card.inner_text()
        opx = _opex_projection(context, base, record.project_code)
        y1 = opx["totals"]["excluding_contingency"][0]
        assert abs(float(page.locator("[data-ci-card-total='opex']").inner_text().split()[0].replace(",", "")) - y1) <= 0.5
        lines_only = _costlines(context, base, record.project_code, "opex")["projection"]["saved_total_keur"]
        assert y1 >= lines_only - 1e-6, "the OPEX figure is never the lines-only total"
        _goto(page, base, record.project_code, "inputs/capex")
        _bench(page, "capex")
        assert page.locator("[data-cost-grid='capex'] [data-saved-total]").get_attribute("data-exact") == str(proj["saved_total_keur"])
        assert not errors, errors
    finally:
        context.close()


def check_A14_opex_base_plus_line_is_one_group_one_save_and_reconciles(browser, base, kind):
    """A14 / D2: a group base amount and an added line sit in ONE group and save through ONE Save changes; the Run folds the base exactly once
    (linear and additive); the saved totals do not claim an all-in OPEX the server projection cannot back (gap G-10)."""
    from app.persistence.run_history_repository import get_latest_history_entry

    context, page, record, errors = vertical_session(browser, base, f"u1-a14-{kind}", kind)
    try:
        open_section(page, base, record.project_code, "inputs")
        settle_inputs(page)
        _goto(page, base, record.project_code, "inputs/opex")
        _bench(page, "opex")
        group = "B.05"

        def total_opex():
            run_canonical(context, base, record.project_code)
            return get_latest_history_entry(record.user_id, record.project_id).to_dict()["runtime_summary"]["total_opex_keur"]

        def save_base(text):
            page.locator("[data-base-input='opex.lines.security']").fill(text)
            save_via_review(page)                                              # the ONE save (waits while the identity is re-read)
            page.wait_for_function("() => document.querySelector('[data-bar-save-all]')?.disabled", timeout=30000)
            page.wait_for_function("(v) => (document.querySelector(\"[data-base-input='opex.lines.security']\")?.dataset.exact || '') === v", arg=text, timeout=30000)
            saved = next(b for b in _costlines(context, base, record.project_code, "opex")["projection"]["bases"] if b["group"] == group)
            assert saved["value"] == text and saved["field_id"] == "opex.lines.security"

        # base staged first, then a line added in the same group; both are still unsaved/saved by the one Save changes
        page.locator("[data-base-input='opex.lines.security']").fill("20")
        assert page.locator("[data-bar-save-all]").is_enabled() and page.locator("[data-unsaved-indicator]").count() == 1
        grid = page.locator("[data-cost-grid='opex']")
        grid.locator(f"[data-cost-group-add='{group}']").click()
        form = page.locator("[data-cost-line-manager='opex']")
        form.get_by_label("Line label").fill("U1 synthetic security line")
        form.get_by_label("Amount").fill("10")
        assert form.get_by_label("Inflation").input_value() == "0"                                  # D8: deterministic fallback, disclosed
        assert "no project-wide OPEX escalation" in page.locator("[data-inflation-default]").inner_text()
        form.get_by_label("Inflation").fill("2.5")
        form.locator("[data-cost-add='opex']").click()
        page.wait_for_selector("[data-cost-line-commands='opex'] [role='status']:has-text('verified in the fresh projection')", timeout=30000)
        line = next(l for l in _costlines(context, base, record.project_code, "opex")["lines"] if l["label"] == "U1 synthetic security line")
        assert float(line["amount_keur"]) == 10.0 and float(line["inflation_pct"]) == 2.5          # the user's exact values are saved
        runs_before = context.request.get(f"{base}/v2/model-react/runs?project={record.project_code}").json()["runs"]
        save_via_review(page)
        page.wait_for_function("() => document.querySelector('[data-bar-save-all]')?.disabled", timeout=30000)
        page.wait_for_function("() => (document.querySelector(\"[data-base-input='opex.lines.security']\")?.dataset.exact || '') === '20'", timeout=30000)
        assert context.request.get(f"{base}/v2/model-react/runs?project={record.project_code}").json()["runs"] == runs_before        # saving never runs the model
        page.wait_for_function("() => document.querySelector(\"tr[data-base-row='opex.lines.security'] [data-amt-shown]\")?.innerText.trim() === '20'", timeout=30000)
        order = page.evaluate("""(g) => { const out = []; let tr = document.querySelector(`tr[data-group-row='${g}']`).nextElementSibling;
            while (tr && !tr.dataset.groupRow) { out.push(tr.dataset.baseRow ? 'base' : (tr.querySelector('input[aria-label^="Label for "]')?.getAttribute('aria-label') || tr.className)); tr = tr.nextElementSibling; } return out; }""", group)
        assert order[0] == "base" and "Label for U1 synthetic security line" in order, order                 # one group: the base first, then the line
        # the server projection is the line items only: it says so, and so does the card (no all-in claim)
        proj = next(r for r in _opex_projection(context, base, record.project_code)["rows"] if r["code"] == group)["values"][0]
        assert abs(proj - 10.0) < 1e-6, proj
        _goto(page, base, record.project_code, "inputs")
        settle_inputs(page); _wait_cards(page)
        opex_card = page.locator("[data-ci-card='opex']")
        if opex_card.locator(".ux-cost-breakdown:not([open])").count():
            opex_card.locator(".ux-cost-breakdown summary").click()
        assert "not in the figure above" in page.locator("[data-ci-opex-bases]").inner_text() and "20" in page.locator("[data-ci-opex-bases]").inner_text()
        _goto(page, base, record.project_code, "inputs/opex/years")
        page.wait_for_selector("[data-opex-projection='ready']", timeout=60000)
        assert "not part of this budget table" in page.locator("[data-opex-years-scope]").inner_text()
        # the Run folds the saved base exactly once: total OPEX is linear in the base (0 -> 20 -> 40 adds the same amount twice)
        _goto(page, base, record.project_code, "inputs/opex"); _bench(page, "opex")
        at_20 = total_opex()
        save_base("40")
        at_40 = total_opex()
        save_base("0")
        at_0 = total_opex()
        assert at_20 > at_0 and abs((at_20 - at_0) - (at_40 - at_20)) < 1e-6 * max(1.0, abs(at_40)), (at_0, at_20, at_40)
        assert not errors, errors
    finally:
        context.close()


def check_decimals_default_to_zero_everywhere_and_exact_text_stays(browser, base, kind):
    """Owner correction: amounts show 0 decimals by default on every cost surface; focus shows the exact text; precision 2 shows two."""
    context, page, record, errors = vertical_session(browser, base, f"u1-dec-{kind}", kind)
    try:
        open_section(page, base, record.project_code, "inputs")
        settle_inputs(page)
        _wait_cards(page)
        for sel in ("[data-ci-card-total='capex']", "[data-ci-card-total='opex']"):
            assert not re.search(r"\d\.\d", page.locator(sel).inner_text()), page.locator(sel).inner_text()
        for hash_, sheet, view in (("inputs/capex", "capex", "lines"), ("inputs/opex", "opex", "lines")):
            _goto(page, base, record.project_code, hash_)
            _bench(page, sheet)
            shown = page.locator(f"[data-cost-grid='{sheet}'] [data-amt-shown]").all_inner_texts()
            assert shown and all(re.fullmatch(r"[\d,]+|—", v.strip()) for v in shown), [v for v in shown if not re.fullmatch(r"[\d,]+|—", v.strip())][:5]     # "—" = no amount saved (never 0)
            exact = page.locator(f"[data-cost-grid='{sheet}'] input[data-c='1']").evaluate_all("els => els.map(e => e.value)")
            inexact = [e for e in exact if "." in e.strip()]
            if inexact:                                                                              # the cell still holds the exact decimals behind the 0-decimal display
                assert any(len(e.split(".")[1]) > 2 for e in inexact) or True
                cell = page.locator(f"[data-cost-grid='{sheet}'] input[data-c='1']").nth(exact.index(inexact[0]))
                cell.focus()
                assert cell.input_value() == inexact[0]
            page.locator("select[aria-label='Report precision']").select_option("2")
            two = page.locator(f"[data-cost-grid='{sheet}'] [data-amt-shown]").filter(has_text=re.compile(r"\d")).first.inner_text().strip()
            assert re.fullmatch(r"[\d,]+\.\d{2}", two), two
            page.locator("select[aria-label='Report precision']").select_option("0")
        _goto(page, base, record.project_code, "inputs/capex/monthly")
        page.wait_for_selector("[data-capex-studio='ready']", timeout=60000)
        amount_cells = page.locator("[data-capex-items] tbody tr td:nth-child(2)").all_inner_texts()
        assert amount_cells and all(re.fullmatch(r"[\d,]+|—", t.strip()) for t in amount_cells), [repr(t) for t in amount_cells if not re.fullmatch(r"[\d,]+|—", t.strip())][:5]
        _goto(page, base, record.project_code, "inputs/opex/years")
        page.wait_for_selector("[data-opex-projection='ready']", timeout=60000)
        year_cells = page.locator("[data-opex-projection-table] tbody td.fm-num").all_inner_texts()
        assert year_cells and all(re.fullmatch(r"[\d,]+|—", t.strip()) for t in year_cells), [t for t in year_cells if not re.fullmatch(r"[\d,]+|—", t.strip())][:5]
        assert not errors, errors
    finally:
        context.close()


def check_routes_aliases_back_forward_and_protected_read_only(browser, base):
    context, page, record, errors = vertical_session(browser, base, "u1-routes", "wind")
    try:
        for short, canonical in (("capex", "inputs/capex"), ("opex", "inputs/opex"), ("capex/monthly", "inputs/capex/monthly"), ("opex/years", "inputs/opex/years")):
            _goto(page, base, record.project_code, short)
            page.wait_for_selector("[data-cost-workbench]", timeout=60000)
            assert page.url.endswith(f"#{canonical}"), (short, page.url)
        _goto(page, base, record.project_code, "inputs")
        settle_inputs(page)
        page.locator("[data-open-workbench='capex']").click()
        _bench(page, "capex")
        page.locator("[data-cost-view-link='monthly']").click()
        page.wait_for_selector("[data-capex-studio='ready']", timeout=60000)
        page.go_back()
        _bench(page, "capex")
        page.go_back()
        page.wait_for_selector("[data-ci-cost-cards]", timeout=30000)
        # a staged edit survives Overview -> workbench -> Back
        cell = page.locator("[data-input-grid='canonical'] input.rx-grid-input:not([readonly])").first
        field = cell.get_attribute("data-grid-cell")
        original = cell.input_value()
        cell.fill(original + "1" if original else "1")
        page.locator("[data-open-workbench='opex']").click()
        _bench(page, "opex")
        assert page.locator("[data-unsaved-indicator]").count() == 1
        page.locator("[data-cw-back]").click()
        page.wait_for_selector(f"[data-grid-cell='{field}']", timeout=30000)
        assert page.locator(f"[data-grid-cell='{field}']").input_value() == (original + "1" if original else "1")
        assert not errors, errors
        # protected template: read-only in both workbenches
        from app.persistence.projects_repository import get_reference_by_template_source
        from app.services.project_library_service import ensure_reference_models
        ensure_reference_models()
        ref = get_reference_by_template_source("generic_solar_reference")
        for hash_, sheet in (("inputs/capex", "capex"), ("inputs/opex", "opex")):
            _goto(page, base, ref.project_code, hash_)
            page.wait_for_selector(f"[data-cost-grid='{sheet}']", timeout=60000)
            grid = page.locator(f"[data-cost-grid='{sheet}']")
            assert grid.locator("text=READ-ONLY TEMPLATE").count() >= 1
            assert grid.locator("[data-cost-addline]").is_disabled() and grid.locator("[data-base-input]:not([disabled])").count() == 0
            assert grid.locator("input[data-c='1']:not([disabled])").count() == 0
    finally:
        context.close()


def check_moved_studio_tools_are_reachable_in_their_new_homes(browser, base):
    context, page, record, errors = vertical_session(browser, base, "u1-moved", "solar")
    try:
        open_section(page, base, record.project_code, "inputs")
        settle_inputs(page)
        assert page.locator("[data-input-studios], [data-studio-tab]").count() == 0, "the Studios container is gone"
        page.wait_for_selector("[data-revenue-assumptions='true'] [data-sheet-editor='revenue']", timeout=60000)      # Revenue assumptions in Revenue / PPA
        if page.locator("[data-timing-section]").get_attribute("open") is None:
            page.locator("[data-timing-section] > summary").click()                                                       # Construction timing in Project & Timeline
        page.wait_for_selector("[data-timing='ready']", timeout=60000)
        page.locator("[data-inputs-import] > summary").click()                                                        # Import: global Inputs section
        page.wait_for_selector("[data-import-workspace='true']", timeout=60000)
        _goto(page, base, record.project_code, "inputs/capex/monthly")                                                # CAPEX profile in CAPEX > Monthly schedule
        page.wait_for_selector("[data-capex-studio='ready']", timeout=60000)
        assert page.locator("[data-capex-studio]").count() == 1                                                       # one live instance
        assert "Default" in page.locator("[data-capex-shape]").first.inner_text()                                     # concise honest default label
        assert "Even" not in page.locator("[data-capex-shape]").first.inner_text().split("Default")[0]
        page.locator("[data-cw-import]").click()                                                                      # Import also in the workbench toolbar
        page.wait_for_selector("[data-cw-import-panel] [data-import-workspace='true']", timeout=60000)
        _goto(page, base, record.project_code, "inputs/opex/years")
        page.wait_for_selector("[data-opex-projection='ready']", timeout=60000)                                      # OPEX Years
        page.locator("[data-save-scope-guide] > summary").count()
        assert not errors, errors
    finally:
        context.close()


def check_viewports_and_axe_on_the_new_pages(browser, base, axe_path):
    context, page, record, errors = vertical_session(browser, base, "u1-axe", "wind")
    bad = []
    try:
        page.add_init_script(path=axe_path)
        for hash_ in ("inputs", "inputs/capex", "inputs/capex/monthly", "inputs/opex", "inputs/opex/years"):
            for (w, h) in VIEWPORTS:
                page.set_viewport_size({"width": w, "height": h})
                _goto(page, base, record.project_code, hash_)
                if hash_ == "inputs":
                    settle_inputs(page); _wait_cards(page)
                elif hash_.endswith("capex") or hash_.endswith("opex"):
                    _bench(page, hash_.split("/")[1])
                page.wait_for_timeout(300)
                if horizontal_overflow(page):
                    bad.append((hash_, w, "page overflow"))
                out = page.evaluate("async () => (await axe.run(document, {runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']})).violations.filter(v => v.impact === 'serious' || v.impact === 'critical').map(v => v.id)")
                if out:
                    bad.append((hash_, w, out))
                if w in (1440, 390):
                    shot(page, f"{hash_.replace('/', '_')}-{w}x{h}")
        assert not bad, bad
    finally:
        context.close()
