"""Batch E2 real-Chromium body: the derived CAPEX C.13 amount shown next to the typed contingency percent."""
from __future__ import annotations

from tests.model_react_overnight_b_acceptance import horizontal_overflow
from tests.model_react_wf06b_acceptance import _costlines, _open_sheet, vertical_session


def up(x):
    """Display rounding as the grid shows it (half away from zero, thousands separators)."""
    from decimal import ROUND_HALF_UP, Decimal
    return f"{Decimal(str(x)).quantize(Decimal('1'), rounding=ROUND_HALF_UP):,}"


def check_capex_contingency_derived_amount(browser, base, axe_path=None):
    context, page, record, errors = vertical_session(browser, base, "e2-cont", "solar")
    try:
        grid = _open_sheet(page, base, record.project_code, "capex")
        editor = page.locator("[data-contingency-editor='capex']")
        editor.wait_for(state="visible")
        # unset: reference amount kept, no derived claim
        assert page.locator("[data-contingency-derived='capex']").count() == 0
        runs: list[str] = []
        page.on("request", lambda r: runs.append(r.url) if r.method != "GET" and "/run" in r.url else None)

        page.locator("[data-contingency-input='capex']").fill("5")
        page.locator("[data-contingency-save='capex']").click()
        derived = page.locator("[data-contingency-derived='capex']")
        derived.wait_for(state="visible", timeout=15000)
        amount = float(derived.get_attribute("data-derived-amount"))
        # independent oracle: 5% of the eligible saved total the server reports (basis), formatted as shown
        info = _costlines(context, base, record.project_code, "capex")["contingency"]["derived"]
        assert info["mode"] == "percentage" and abs(amount - info["basis_keur"] * 0.05) < 1e-6, (amount, info)
        assert abs(info["all_in_total_keur"] - (sum(l["amount_keur"] for l in _costlines(context, base, record.project_code, "capex")["lines"] if l["active"]) + amount)) < 1e-6
        text = derived.inner_text()
        assert f"= {up(amount)} kEUR on {up(info['basis_keur'])} kEUR" in text and f"all-in saved CAPEX {up(info['all_in_total_keur'])} kEUR" in text, (text, info, amount)
        assert "not a line" in text and "unsaved line edits are not included" in text.lower(), (text, info, amount)
        assert "_" not in text, (text, info, amount)
        assert runs == [], f"saving a contingency must not Run: {runs}"

        for width in (320, 390, 768, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
        page.set_viewport_size({"width": 1440, "height": 1000})

        if axe_path:
            page.add_script_tag(path=axe_path)
            out = page.evaluate("async () => (await axe.run(document.querySelector('[data-contingency-editor=\"capex\"]'), {runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => ({id: v.id, impact: v.impact, n: v.nodes.length}))")
            assert not [v for v in out if v["impact"] in ("serious", "critical")], out

        # clear returns to the kept reference amount and removes the derived claim
        page.locator("[data-contingency-clear='capex']").click()
        page.wait_for_selector("[data-contingency-editor='capex'][data-contingency-source='reference_amount']", timeout=15000)
        assert page.locator("[data-contingency-derived='capex']").count() == 0
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()
