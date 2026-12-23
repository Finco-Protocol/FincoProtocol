"""FINCO61 — the ONE Save review, the exclusive balancing-cost basis, and Save -> separate Run, in real Chromium against the canonical HTTP path.

Synthetic Wind project only.  Nothing here mocks the Save or the Run: the dual-basis refusal below is the server's own verdict.
"""
import re

import pytest
from playwright.sync_api import expect

from tests.finco61_support import open_review
from tests.model_react_mvp_acceptance import api, explicit_run, session
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import live_server, browser  # noqa: F401

PCT = "revenue.balancing.merchant_pct"
MWH = "revenue.balancing.cost_eur_per_mwh"
TARIFF = "revenue.ppa.base_tariff"


def _cell(page, field):
    return page.locator(f"[data-input-grid='canonical'] [data-field-id='{field}']")


def _saved(context, base, code, field):
    rows = [r for sec in api(context, base, f"/v2/model-react/inputs?project={code}")["grid"]["sections"]
            for c in sec["categories"] for r in c["rows"] if (r["field_id"] or r["code"]) == field]
    assert rows, field
    return rows[0]["value"]


def _runs(context, base, code):
    return api(context, base, f"/v2/model-react/runs?project={code}")["runs"]


def _open_revenue(page, base, code):
    page.goto(f"{base}/v2/model-react/{code}#inputs/revenue")
    page.wait_for_selector("[data-input-grid='canonical']", timeout=30000)


def _writes(page):
    sent = []
    page.on("request", lambda r: sent.append((r.method, r.url.split("?")[0])) if r.method not in ("GET", "HEAD") else None)
    return sent


def test_one_review_balancing_conflict_is_pointed_at_and_resolved_then_one_save_and_a_separate_run(live_server, browser, rcm_react_flag):
    context, page, record, errors = session(browser, live_server, "finco61-wind", "wind")
    try:
        code = record.project_code
        _open_revenue(page, live_server, code)
        sent = _writes(page)
        before_hash = api(context, live_server, f"/v2/model-react/inputs?project={code}")["save"]["content_hash"]
        _cell(page, TARIFF).fill("80")
        _cell(page, PCT).fill("1")
        _cell(page, MWH).fill("2")
        bar = page.locator("[data-workflow-bar='true']")
        expect(bar).to_have_attribute("data-unsaved", "3")
        expect(page.locator("[data-bar-save-all]")).to_contain_text("Save changes (3)")
        assert page.locator("[data-changes-toggle], [data-changes-drawer='closed']").count() == 0       # no second inline panel or toggle
        expect(page.locator("[data-input-grid='canonical'] [data-balancing-conflict='true']")).to_have_count(2)   # both rows say so in Revenue itself

        # opening the review is not a Save
        modal = open_review(page)
        assert sent == [], sent
        expect(modal.locator("h2")).to_have_text("Review changes (3)")
        assert page.get_by_role("dialog", name=re.compile(r"Review changes")).count() == 1
        assert modal.locator("[data-save-all='true']").count() == 1 and page.locator("[data-save-all='true']").count() == 1   # one commit action only
        assert "Saving does not run the model." in modal.inner_text()
        expect(modal.locator("[data-review-confirm='true']")).to_be_disabled()
        assert modal.locator("[data-review-conflict='true']").count() == 2                               # both balancing rows are marked
        assert "Choose one balancing cost method" in modal.inner_text()
        assert modal.locator("[data-review-footer='true']").is_visible()

        # Cancel keeps every edit and issues nothing
        modal.locator("[data-review-cancel='true']").click()
        expect(page.locator("[data-review-modal='true']")).to_have_count(0)
        expect(bar).to_have_attribute("data-unsaved", "3")
        assert sent == []
        expect(page.locator("[data-bar-save-all]")).to_be_focused()                                      # focus restored to the opener

        # explicit resolution: keep the 1 % basis -> the per-MWh basis is staged to an explicit 0 (visible, unsaved)
        modal = open_review(page)
        modal.locator("[data-balancing-keep='pct']").click()
        expect(modal.locator("[data-review-confirm='true']")).to_be_enabled()
        assert modal.locator("[data-review-conflict='true']").count() == 0
        assert sent == []
        assert _saved(context, live_server, code, MWH) in ("", "0", None) or float(_saved(context, live_server, code, MWH) or 0) == 0
        modal.locator("[data-review-confirm='true']").dblclick()                                         # double activation: still ONE request
        expect(page.locator("[data-review-modal='true']")).to_have_count(0, timeout=30000)
        expect(page.locator("[data-save-all-message='ok']")).to_contain_text("Saved. Run model to update results.")
        saves = [s for s in sent if s[0] == "POST"]
        assert len(saves) == 1, sent
        assert float(_saved(context, live_server, code, PCT)) == 1.0
        assert float(_saved(context, live_server, code, TARIFF)) == 80.0
        assert float(_saved(context, live_server, code, MWH)) == 0.0
        assert api(context, live_server, f"/v2/model-react/inputs?project={code}")["save"]["content_hash"] != before_hash
        expect(bar).to_have_attribute("data-unsaved", "0")
        assert _runs(context, live_server, code) == []                                                   # Save never ran the model
        expect(page.locator("[data-wf-run='true']")).to_be_enabled(timeout=30000)                        # Run is ready after the confirmed Save
        # A fresh page must hydrate the one saved basis, with no draft or automatic Run.
        before_reload = len(sent)
        page.reload()
        page.wait_for_selector("[data-input-grid='canonical']", timeout=30000)
        expect(_cell(page, PCT)).to_have_value(re.compile(r"^1(?:[.,]0+)?$"))
        expect(_cell(page, MWH)).to_have_value(re.compile(r"^0(?:[.,]0+)?$"))
        expect(bar).to_have_attribute("data-unsaved", "0")
        expect(page.locator("[data-wf-run='true']")).to_be_enabled()
        assert _runs(context, live_server, code) == []
        assert not [r for r in sent[before_reload:] if "/workbook/save" in r[1] or "/workbook/run" in r[1]]
        n_posts = len(sent)
        explicit_run(page)                                                                               # the separate deliberate Run, through the UI
        assert len(_runs(context, live_server, code)) == 1
        assert [s for s in sent[n_posts:] if "/run" in s[1]], sent
        assert not errors, errors
    finally:
        context.close()


def test_server_refusal_of_the_dual_basis_keeps_every_edit_and_names_the_rows(live_server, browser, rcm_react_flag):
    context, page, record, errors = session(browser, live_server, "finco61-wind-refusal", "wind")
    try:
        code = record.project_code
        _open_revenue(page, live_server, code)
        _cell(page, MWH).fill("2")                                  # legitimate save of the per-MWh basis alone
        open_review(page).locator("[data-review-confirm='true']").click()
        expect(page.locator("[data-save-all-message='ok']")).to_be_visible(timeout=30000)
        assert float(_saved(context, live_server, code, MWH)) == 2.0
        hash_after_first = api(context, live_server, f"/v2/model-react/inputs?project={code}")["save"]["content_hash"]
        # the browser cannot read the saved per-MWh value (its read is withheld), so no local claim is made: the SERVER decides
        page.route("**/v2/model-react/inputs?*", lambda route: route.abort())
        sent = _writes(page)
        _cell(page, PCT).fill("1")
        _cell(page, TARIFF).fill("81")
        modal = open_review(page)
        expect(modal.locator("[data-review-confirm='true']")).to_be_enabled()
        modal.locator("[data-review-confirm='true']").click()
        expect(page.locator("[data-review-issue='true']")).to_be_visible(timeout=30000)
        issue = page.locator("[data-review-issue='true']")
        assert "Choose one balancing cost method" in issue.inner_text() and "Nothing was saved. Your changes are retained." in issue.inner_text()
        assert "DUAL_BALANCING_COST_BASIS_FORBIDDEN" in modal.locator(".ws2-review-diag").text_content()   # technical detail only behind a disclosure
        assert modal.locator("[data-review-conflict='true']").count() == 1                              # the staged balancing row (the other side is not staged)
        assert len([s for s in sent if s[0] == "POST"]) == 1
        page.unroute("**/v2/model-react/inputs?*")
        # nothing changed, the staged edits and the saved state are intact
        assert api(context, live_server, f"/v2/model-react/inputs?project={code}")["save"]["content_hash"] == hash_after_first
        assert float(_saved(context, live_server, code, PCT) or 0) == 0.0
        expect(page.locator("[data-workflow-bar='true']")).to_have_attribute("data-unsaved", "2")
        assert modal.locator("[data-review-footer='true']").is_visible()
        # explicit, visible correction: keep the percentage, stage the per-MWh basis at 0 (not saved yet), then one Save
        modal.locator("[data-balancing-keep='pct']").click()
        expect(modal.locator("[data-review-confirm='true']")).to_be_enabled()
        assert float(_saved(context, live_server, code, MWH)) == 2.0                                     # staging saved nothing
        modal.locator("[data-review-confirm='true']").click()
        expect(page.locator("[data-save-all-message='ok']")).to_be_visible(timeout=30000)
        assert float(_saved(context, live_server, code, PCT)) == 1.0 and float(_saved(context, live_server, code, MWH)) == 0.0
        assert float(_saved(context, live_server, code, TARIFF)) == 81.0
        assert _runs(context, live_server, code) == []
        assert not [e for e in errors if "ERR_FAILED" not in e and "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_edit_in_revenue_leaves_focus_on_the_field_and_the_open_review_has_no_axe_violations(live_server, browser, rcm_react_flag):
    import os
    from pathlib import Path
    context, page, record, errors = session(browser, live_server, "finco61-focus", "wind")
    try:
        _open_revenue(page, live_server, record.project_code)
        _cell(page, PCT).fill("1")
        _cell(page, MWH).fill("2")
        modal = open_review(page)
        axe_path = os.environ.get("FINCO_AXE_CORE_PATH", "")
        if not axe_path or not Path(axe_path).is_file():
            pytest.skip("axe-core not available: set FINCO_AXE_CORE_PATH")   # CI strict-skips turns this into a failure
        page.add_script_tag(path=axe_path)
        violations = page.evaluate(
            "async () => (await axe.run(document.querySelector('[data-review-modal]'), {runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}))"
            ".violations.filter(v => v.impact === 'serious' || v.impact === 'critical').map(v => ({id: v.id, n: v.nodes.length}))")
        assert not violations, violations
        modal.locator("[data-balancing-focus='true']").click()
        expect(page.locator("[data-review-modal='true']")).to_have_count(0)
        # the review's return-focus-to-opener must not override the move to the field it just pointed at
        expect(page.locator(f"[data-field-id='{PCT}']")).to_be_focused(timeout=5000)
        assert not errors, errors
    finally:
        context.close()


def test_a_retry_refused_at_the_door_after_a_lost_answer_never_says_nothing_was_saved(live_server, browser, rcm_react_flag):
    """The Save was stored and its answer lost. A retry that is refused before the server looks for it proves nothing; the next one is confirmed."""
    context, page, record, errors = session(browser, live_server, "finco61-retry-door", "wind")
    try:
        code = record.project_code
        _open_revenue(page, live_server, code)
        _cell(page, TARIFF).fill("80")
        save_all, sent = "**/v2/workbook/save-all", _writes(page)
        page.route(save_all, lambda route: (route.fetch(), route.abort()))
        modal = open_review(page)
        confirm = modal.locator("[data-review-confirm='true']")
        confirm.click()
        expect(confirm).to_contain_text("Retry save", timeout=20000)
        assert float(_saved(context, live_server, code, TARIFF)) == 80.0
        page.unroute(save_all)
        for status_code in (404, 429):
            door = {"ok": False, "code": "RATE_LIMITED", "message": "Nothing was saved."}
            with page.expect_response(save_all):
                page.route(save_all, lambda route: route.fulfill(status=status_code, json=door), times=1)
                confirm.click()
            expect(confirm).to_be_enabled()
            expect(confirm).to_contain_text("Retry save")
            assert "Nothing was saved" not in modal.inner_text()
        confirm.click()
        expect(page.locator("[data-review-modal='true']")).to_have_count(0, timeout=30000)
        assert len([s for s in sent if s[0] == "POST"]) == 4 and _runs(context, live_server, code) == []
        assert float(_saved(context, live_server, code, TARIFF)) == 80.0
        assert [e for e in errors if "Failed to load resource" not in e] == []
    finally:
        context.close()
