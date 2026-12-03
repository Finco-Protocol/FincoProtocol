"""FINCO53C-A - real Chromium: the all-equity Storage structure is chosen through the React UI (Save All), not only the API.

The financing mode and the explicit 0 % gearing are staged in the Project & Timeline and Debt & Equity editors and saved
together with the all-or-none Save All (a single-field Save of either one is refused, because neither is valid alone).
Run then needs the cost/tax confirmation, and the Storage panel and the persisted Run show no Senior facility.
"""
import json

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import sync_playwright, expect

from tests.test_finco53_bess_browser import (  # noqa: F401
    live, session, create_through_wizard, shorten_horizon, project_code_from, open_inputs, wait_fresh, shot, USER)

MODE = "project_setup.bess.financing_mode"
GEARING = "debt.senior.gearing_pct"


def _ws(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state
    return get_workspace_state(USER, get_project_by_code(USER, code).project_id)


def test_all_equity_is_selected_through_the_ui_and_runs_without_a_senior_facility(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        create_through_wizard(page, live, name="UI all equity")
        code = project_code_from(page)
        shorten_horizon(code)
        open_inputs(page, live, code)
        page.locator("[data-bess-ack]").check()
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        # Neither field is valid alone (a single-field Save of either is refused), so the Storage panel saves BOTH in one
        # all-or-none canonical Save All. First attempt: the server commits but the answer is lost -> UNKNOWN, Run blocked.
        editor = page.locator("[data-bess-structure-editor='true']")
        expect(editor).to_be_visible(timeout=30000)
        # A 0 % gearing under the Senior structure is a typed all-or-none refusal (never read as all equity), nothing written.
        page.locator("[data-bess-structure-gearing='true']").fill("0")
        page.locator("[data-bess-structure-save='true']").click()
        expect(page.locator("[data-bess-structure-note='error']")).to_contain_text("ZERO_SENIOR_GEARING_NOT_SUPPORTED", timeout=30000)
        assert (_ws(code).draft_snapshot.get("bess_financing_mode") or "") == "" and _ws(code).last_runtime_summary in (None, {})
        posts = []
        def lose(route):
            posts.append(route.request.post_data)
            route.fetch()
            route.abort("connectionreset")
        page.route("**/v2/workbook/save-all", lose)
        page.locator("[data-bess-structure-mode='true']").select_option("ALL_EQUITY")
        expect(page.locator("[data-bess-structure-gearing='true']")).to_have_value("0")
        expect(page.locator("[data-bess-structure-gearing='true']")).to_be_disabled()
        page.locator("[data-bess-structure-save='true']").dblclick()
        expect(page.locator("[data-bess-structure-note='conflict']")).to_contain_text("UNKNOWN", timeout=30000)
        assert len(posts) == 1, posts                                   # single-flight
        assert json.loads(posts[0])["cells"] == [{"field_id": MODE, "value": "ALL_EQUITY"}, {"field_id": GEARING, "value": "0"}]
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()   # Run blocked while unresolved
        page.unroute("**/v2/workbook/save-all")
        page.locator("[data-bess-structure-verify='true']").click()     # committed read-back resolves it
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Financing structure saved", timeout=30000)
        draft = _ws(code).draft_snapshot
        assert draft["bess_financing_mode"] == "ALL_EQUITY" and float(draft["gearing_pct"]) == 0.0
        assert _ws(code).last_runtime_summary in (None, {})                    # Save != Run
        expect(page.locator("[data-bess-financing-mode-label='true']")).to_contain_text("All equity")
        page.locator("[data-wf-run='true']").click()
        expect(page.locator("[data-bess-run-confirmation]")).to_be_visible(timeout=60000)
        page.locator("[data-bess-run-confirm-check='true']").check()
        page.locator("[data-bess-run-confirm-save='true']").click()
        expect(page.locator("[data-bess-run-confirmation]")).to_have_count(0, timeout=30000)
        page.locator("[data-wf-run='true']").click()
        wait_fresh(page, "CURRENT")
        summary = _ws(code).last_runtime_summary
        assert summary["bess_financing_structure"]["mode"] == "ALL_EQUITY"
        assert summary["financing_evidence"]["bankability"]["senior_facility"] == "NONE"
        shot(page, "53c-all-equity-ui-run")
        assert not log["failed"], log["failed"]
        context.close()
        browser.close()
