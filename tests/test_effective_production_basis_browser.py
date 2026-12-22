"""Real UI guard: a staged P50 change must not masquerade as saved values."""
from __future__ import annotations

import pytest

from tests.finco61_support import save_via_review
from tests.test_workflow_c_browser_v1 import Sess, browser, live_server  # noqa: F401


@pytest.mark.parametrize("width", [390, 1440])
def test_saved_production_basis_moves_only_after_save(live_server, browser, width):
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, f"production-basis-{width}",
                viewport={"width": width, "height": 900})
    try:
        sess.open("#inputs")
        page = sess.page
        basis = page.get_by_role("region", name="Saved production basis")
        p50 = page.locator("input[data-field-id='project_setup.technical.p50_hours']")
        expect(basis.get_by_role("row", name="Gross annual P50", exact=False)).to_contain_text("60,000")
        expect(basis.get_by_role("row", name="P50 after availability", exact=False)).to_contain_text("58,806")
        expect(basis.locator("input, select, button")).to_have_count(0)
        expect(p50).to_have_count(1)
        p50.fill("1752")
        expect(basis.get_by_role("row", name="Gross annual P50", exact=False)).to_contain_text("60,000")
        save_via_review(page)
        expect(basis.get_by_role("row", name="Gross annual P50", exact=False)).to_contain_text("70,080", timeout=15000)
        expect(basis.get_by_role("row", name="P50 after availability", exact=False)).to_contain_text("68,685.41")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        response = sess.ctx.request.get(f"{live_server}/v2/model-react/runs?project={sess.rec.project_code}")
        assert response.ok and response.json()["runs"] == []
        assert not sess.pageerrors
    finally:
        sess.ctx.close()


@pytest.mark.parametrize("width", [390, 1440])
def test_net_energy_and_zero_degradation_are_staged_saved_and_reloaded(live_server, browser, width):
    """Net MWh entry end to end: converter, loss basis, explicit 0 %; one Save, no Run."""
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, f"net-energy-{width}", viewport={"width": width, "height": 900})
    try:
        sess.open("#inputs")
        page = sess.page
        prefix = "project_setup.technical."
        basis = page.get_by_role("region", name="Saved production basis")
        expect(basis.get_by_role("row", name="Annual degradation", exact=False)).to_contain_text("Model default")
        energy = page.get_by_label("Enter P50 as annual energy (MWh/yr)")
        energy.fill("0")
        energy.press("Enter")
        expect(page.get_by_text("Enter annual energy above zero.")).to_be_visible()
        energy.fill("100000")
        energy.press("Enter")
        expect(page.locator(f"input[data-field-id='{prefix}p50_hours']")).to_have_value("2500")
        expect(page.get_by_text("Not saved yet.")).to_be_visible()
        page.locator(f"select[data-field-id='{prefix}yield_loss_basis']").select_option("NET_OF_PLANT_AND_GRID_AVAILABILITY")
        page.locator(f"input[data-field-id='{prefix}annual_degradation_pct']").fill("0")
        expect(basis.get_by_role("row", name="Gross annual P50", exact=False)).to_contain_text("60,000")
        save_via_review(page)
        expect(page.get_by_text("Not saved yet.")).to_have_count(0)
        for _ in range(2):      # after Save, and again after a full reload
            expect(basis.get_by_role("row", name="P50 after availability", exact=False)).to_contain_text("100,000", timeout=15000)
            expect(basis.get_by_role("row", name="Plant availability", exact=False)).to_contain_text("not applied again")
            degradation = basis.get_by_role("row", name="Annual degradation", exact=False)
            expect(degradation).to_contain_text("Entered; no loss in any year")
            expect(page.locator(f"input[data-field-id='{prefix}annual_degradation_pct']")).to_have_value("0")
            page.reload()
            page.wait_for_selector('[data-workflow-bar="true"]', timeout=30000)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        response = sess.ctx.request.get(f"{live_server}/v2/model-react/runs?project={sess.rec.project_code}")
        assert response.ok and response.json()["runs"] == []
        assert not sess.pageerrors
    finally:
        sess.ctx.close()
