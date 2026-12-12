"""Batch E follow-up real-Chromium bodies (synthetic Solar / Wind): OPEX B.13 split in the calculated preview and the CAPEX duration disclosure.

Not collected by pytest (``tests/test_batch_e2b_e1b_browser.py`` supplies the fixtures). Amounts are synthetic; no private material.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from tests.model_react_overnight_b_acceptance import horizontal_overflow
from tests.model_react_wf06b_acceptance import _open_sheet, vertical_session

WIDTHS = (320, 390, 768, 1024, 1440)
CODE = re.compile(r"\b[CB]\.\d{2}(?:\.\d{2}|\.U\d{3})?\b")      # PR-U1 rule: no cost code on a cost surface


def up(x):
    return f"{Decimal(str(x)).quantize(Decimal('1'), rounding=ROUND_HALF_UP):,}"


def _axe(page, axe_path, selector):
    page.add_script_tag(path=axe_path)
    out = page.evaluate("async (s) => (await axe.run(document.querySelector(s), {runOnly: ['wcag2a', 'wcag2aa']})).violations"
                        ".map(v => ({id: v.id, impact: v.impact, n: v.nodes.length}))", selector)
    assert not [v for v in out if v["impact"] in ("serious", "critical")], out


def _set_opex_pct(page, pct):
    page.locator("[data-contingency-editor='opex']").wait_for(state="visible")
    if pct is None:
        page.locator("[data-contingency-clear='opex']").click()
        page.wait_for_selector("[data-contingency-editor='opex'][data-contingency-source='reference_amount']", timeout=15000)
    else:
        page.locator("[data-contingency-input='opex']").fill(str(pct))
        page.locator("[data-contingency-save='opex']").click()
        page.wait_for_selector("[data-contingency-editor='opex'][data-contingency-source='project']", timeout=15000)


def _open_years(page, base, code):
    page.goto(f"{base}/v2/model-react/{code}#inputs/opex/years")
    page.reload()
    page.wait_for_selector("[data-opex-projection='ready'] [data-opex-operating-preview]", timeout=60000)


def check_opex_b13_split(browser, base, kind, axe_path):
    context, page, record, errors = vertical_session(browser, base, f"e2b-{kind}", kind)
    try:
        posts: list[str] = []
        page.on("request", lambda r: posts.append(r.url) if r.method != "GET" and "/run" in r.url else None)
        _open_sheet(page, base, record.project_code, "opex")
        _set_opex_pct(page, 5)
        _open_years(page, base, record.project_code)

        api = context.request.get(f"{base}/v2/model-react/opex-projection?project={record.project_code}").json()["operating_preview"]
        assert api["contingency"]["status"] == "CALCULATED" and api["contingency"]["pct"] == 5.0
        note = page.locator("[data-opex-preview-b13='CALCULATED']")
        text = note.inner_text()
        assert "5% (project percentage)" in text and "group base amounts included" in text and "not a Run result" in text, text
        assert "not annualised" in text and "not an editable line" in text, text
        # every B.13 cell is the server figure as displayed (kEUR, 0 decimals) and splits the canonical OPEX exactly
        for c in api["calendar_years"]:
            cell = page.locator(f"[data-opex-preview-b13-cell='{c['calendar_year']}']").inner_text().strip()
            assert cell == up(c["contingency_b13_keur"]), (c, cell)
            assert abs(c["contingency_b13_keur"] + c["opex_excl_contingency_keur"] - c["operating_expenses_keur"]) < 1e-9
            assert abs(c["contingency_b13_keur"] - c["operating_expenses_keur"] * 0.05 / 1.05) < 1e-9          # hand: p / (1 + p)
        label = page.locator("[data-opex-row='contingency'] th").inner_text()
        assert "contingency on these line items (5.0%)" in label.lower(), label      # CSS upper-cases row headers
        shown = page.locator("[data-cost-workbench]").inner_text()
        assert not CODE.search(shown), CODE.search(shown)

        # keyboard: the canonical table region is reachable and focusable for horizontal scrolling
        region = page.locator("[aria-label='Canonical operating preview by calendar year']")
        region.focus()
        assert page.evaluate("() => document.activeElement?.getAttribute('aria-label')") == "Canonical operating preview by calendar year"

        for width in WIDTHS:
            page.set_viewport_size({"width": width, "height": 900})
            assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
        page.set_viewport_size({"width": 1440, "height": 1000})
        _axe(page, axe_path, "[data-opex-projection='ready']")

        # no percentage: the Run adds no B.13 and no figure is shown (never 0)
        _open_sheet(page, base, record.project_code, "opex")
        _set_opex_pct(page, None)
        _open_years(page, base, record.project_code)
        page.wait_for_selector("[data-opex-preview-b13='NOT_APPLIED']", timeout=30000)
        assert page.locator("[data-opex-preview-row='b13']").count() == 0
        assert posts == [], f"setting a percentage or reading the preview must not Run: {posts}"
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def check_capex_duration_disclosure(browser, base, kind, axe_path):
    context, page, record, errors = vertical_session(browser, base, f"e1b-{kind}", kind)
    try:
        posts: list[str] = []
        page.on("request", lambda r: posts.append(r.url) if r.method != "GET" else None)
        page.goto(f"{base}/v2/model-react/{record.project_code}#inputs/capex/monthly")
        page.reload()
        page.wait_for_selector("[data-capex-studio='ready']", timeout=60000)
        box = page.locator("[data-capex-duration-disclosure='true']")
        assert box.get_attribute("open") is None                                     # collapsed by default
        summary = box.locator("summary")
        summary.focus()
        page.keyboard.press("Enter")                                                 # keyboard opens it
        page.wait_for_function("() => document.querySelector(\"[data-capex-duration-disclosure='true']\").open")
        text = box.inner_text()
        assert "follow the saved duration" in text and "never stretched, cut or rescaled" in text and "keeps its month number" in text, text
        assert "Saved profile: 0 items with explicit percentages, 0 items with a milestone." in text, text
        for width in WIDTHS:
            page.set_viewport_size({"width": width, "height": 900})
            assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
        page.set_viewport_size({"width": 1440, "height": 1000})
        _axe(page, axe_path, "[data-capex-duration-disclosure='true']")
        assert posts == [], f"opening the disclosure must not write or Run: {posts}"
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()
