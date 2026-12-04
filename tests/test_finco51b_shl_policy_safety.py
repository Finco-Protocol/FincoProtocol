"""FINCO51B — SHL/Valuation policy commit-verification, preservation, and workflow-guard tests."""
from __future__ import annotations

import json
import sqlite3
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from tests.model_react_mvp_acceptance import session
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def _rich_policy_doc(
    *,
    shl_timing_basis: str = "ABSOLUTE_INDEX",
    project_authority: str = "FINANCIAL_OWNER:Project Desk Alpha",
    project_rate: float = 6.75,
    sponsor_authority: str = "FINANCIAL_OWNER:Sponsor IC Beta",
    sponsor_rate: float = 11.25,
) -> dict:
    return {
        "schema_version": "FIN_V2_3_POLICY_V1",
        "rate_unit": "human_percent_v1",
        "shl_timing_basis": shl_timing_basis,
        "project": {
            "authority_label": project_authority,
            "discount_convention": "PERIODIC_COMPOUNDING",
            "periodic_rate_conversion": "AS_QUOTED_PER_MODEL_PERIOD",
            "periods_per_year": 2,
            "first_cashflow_timing": "END_OF_FIRST_PERIOD",
            "discount_rate_pct": project_rate,
            "valuation_date_policy": "EXPLICIT_DATE",
            "explicit_valuation_date": "2030-01-15",
        },
        "coverage": {
            "authority_label": "FINANCIAL_OWNER:Lender Coverage Committee",
            "discount_convention": "PERIODIC_COMPOUNDING",
            "periodic_rate_conversion": "AS_QUOTED_PER_MODEL_PERIOD",
            "periods_per_year": 2,
            "first_cashflow_timing": "END_OF_FIRST_PERIOD",
            "discount_rate_pct": 5.5,
            "cfads_case": "BANK",
            "calculation_date_policy": "FIRST_SENIOR_PERIOD_OPENING",
            "llcr_cashflow_basis": "SENIOR_ELIGIBLE_CFADS",
            "plcr_cashflow_basis": "RAW_SELECTED_CFADS",
            "denominator_basis": "SENIOR_OPENING_BALANCE",
            "rolling_loan_life": "CONTRACTUAL_MATURITY",
        },
        "sponsor": {
            "authority_label": sponsor_authority,
            "discount_convention": "ACT_365_FIXED",
            "discount_rate_pct": sponsor_rate,
            "valuation_date_policy": "EXPLICIT_DATE",
            "explicit_valuation_date": "2029-06-30",
        },
    }


def _api_write_policy(context, base: str, project_code: str, raw_value: str) -> None:
    sf = context.request.get(f"{base}/v2/model-react/fields/project_setup", params={"project": project_code}).json()
    sv = sf["save"]
    resp = context.request.post(
        f"{base}{sv['url']}",
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        form={
            "project": project_code,
            "field_id": "debt.valuation.configuration",
            "value": raw_value,
            "sheet_id": "project_setup",
            "workbook_version": str(sv["workbook_version"]),
            "content_hash": str(sv["content_hash"]),
            "csrf_token": str(sv["csrf_token"]),
        },
        max_redirects=0,
    )
    assert resp.status in (200, 303), resp.text()[:300]
    sf_after = context.request.get(f"{base}/v2/model-react/fields/project_setup", params={"project": project_code}).json()
    field = next(f for f in sf_after["fields"] if f["field_id"] == "debt.valuation.configuration")
    assert str(field.get("value") or "") != "" if raw_value else str(field.get("value") or "") == ""


def _api_read_policy(context, base: str, project_code: str) -> str:
    sf = context.request.get(f"{base}/v2/model-react/fields/project_setup", params={"project": project_code}).json()
    field = next(f for f in sf["fields"] if f["field_id"] == "debt.valuation.configuration")
    return str(field.get("value") or "")


def _open_investors(page, live_server: str, project_code: str, expected_panel: str) -> None:
    page.goto(f"{live_server}/v2/model-react/{project_code}#financing")
    page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
    page.locator("[data-financing-tab-button='equity-shl'], [data-financing-nav='investors'], [data-financing-tab-button='investors']").first.click()
    page.wait_for_selector(f"[data-shl-policy-panel='{expected_panel}']", timeout=30000)


def _open_policy_editor(page) -> None:
    ed = page.locator("[data-shl-policy-editor='true']")
    ed.wait_for(timeout=15000)
    summary = ed.locator("> summary")
    if summary.count() > 0 and ed.get_attribute("open") is None:
        summary.click()


@pytest.mark.parametrize(
    "scenario",
    [
        "unchanged_old_nonempty",
        "competing_nonempty",
        "missing_field_on_save",
        "missing_field_on_clear",
        "lost_response",
    ],
)
def test_finco51b_shl_policy_negative_verification_and_lock(live_server, browser, scenario):  # noqa: F811
    context, page, record, errors = session(browser, live_server, f"finco51b-neg-{scenario}", "wind")
    try:
        initial_doc = _rich_policy_doc(project_rate=6.5, sponsor_rate=10.5)
        competing_doc = _rich_policy_doc(shl_timing_basis="COD_RELATIVE", project_rate=9.9, sponsor_rate=14.4)
        _api_write_policy(context, live_server, record.project_code, json.dumps(initial_doc))

        _open_investors(page, live_server, record.project_code, "configured")
        _open_policy_editor(page)

        if scenario in ("missing_field_on_clear",):
            page.locator("[data-shl-policy-editor='true']").wait_for()
        else:
            page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
            page.locator("[data-shl-project-rate='true']").fill("7.8")
            page.locator("[data-shl-sponsor-rate='true']").fill("12.1")

        # Intercept canonical POST/GET AFTER opening so only commit + readback are altered.
        post_seen = 0
        fields_calls = 0

        def handle_update_redirect(route):
            nonlocal post_seen
            post_seen += 1
            if scenario == "lost_response":
                route.abort("failed")
                return
            route.fulfill(
                status=303,
                headers={"Location": f"{live_server}/v2/model-react/{record.project_code}"},
            )

        def handle_fields(route):
            nonlocal fields_calls
            fields_calls += 1
            try:
                resp = route.fetch()
                data = json.loads(resp.text())
            except Exception:
                return
            if scenario == "unchanged_old_nonempty":
                pass
            elif scenario == "competing_nonempty":
                for f in data.get("fields", []):
                    if f.get("field_id") == "debt.valuation.configuration":
                        f["value"] = json.dumps(competing_doc)
            elif scenario in ("missing_field_on_save", "missing_field_on_clear"):
                data["fields"] = [f for f in data.get("fields", []) if f.get("field_id") != "debt.valuation.configuration"]
            try:
                route.fulfill(status=resp.status, content_type="application/json", body=json.dumps(data))
            except Exception:
                pass

        page.route("**/v2/workbook/update", handle_update_redirect)
        if scenario != "lost_response":
            page.route("**/v2/model-react/fields/project_setup*", handle_fields)

        if scenario == "missing_field_on_clear":
            page.locator("[data-shl-policy-clear='true']").click()
        else:
            page.locator("[data-shl-policy-save='true']").click()

        # Must report UNKNOWN conflict, NEVER ok status.
        page.wait_for_selector("[data-shl-policy-status='conflict']", timeout=15000)
        assert page.locator("[data-shl-policy-status='ok']").count() == 0
        status_text = page.locator("[data-shl-policy-status='conflict']").inner_text().upper()
        assert "UNKNOWN" in status_text, status_text

        # Unresolved lock must block resubmission and Run.
        page.wait_for_selector("[data-shl-policy-locked='true']", timeout=15000)
        assert page.locator("[data-shl-policy-save='true']").is_disabled()
        if page.locator("[data-shl-policy-clear='true']").count() > 0:
            assert page.locator("[data-shl-policy-clear='true']").is_disabled()
        assert page.locator("[data-wf-run='true']").is_disabled()

        # Attempted values must remain retained (never clobbered by stale readback).
        if scenario != "missing_field_on_clear":
            assert page.locator("[data-shl-timing-basis='true']").input_value() == "COD_RELATIVE"
            assert page.locator("[data-shl-project-rate='true']").input_value() == "7.8"
            assert page.locator("[data-shl-sponsor-rate='true']").input_value() == "12.1"

        # Lock survives switching Financing tabs and returning; only explicit reload clears it.
        page.locator("[data-financing-tab-button='debt-bankability']").click()
        # Leave-guard modal must guard navigation when dirty/unresolved!
        confirm_btn = page.locator("button:has-text('Discard document and continue'), button:has-text('Leave anyway')")
        if confirm_btn.count() > 0:
            confirm_btn.first.click()
        page.wait_for_selector("[data-financing-editing='true']", timeout=15000)
        page.locator("[data-financing-tab-button='equity-shl']").click()
        page.wait_for_selector("[data-shl-policy-locked='true']", timeout=15000)
        assert page.locator("[data-shl-policy-save='true']").is_disabled()

        # Explicit reload clears the unresolved lock cleanly.
        page.unroute("**/v2/workbook/update")
        if scenario != "lost_response":
            page.unroute("**/v2/model-react/fields/project_setup*")
        page.reload()
        page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
        page.locator("[data-financing-tab-button='equity-shl'], [data-financing-nav='investors'], [data-financing-tab-button='investors']").first.click()
        page.wait_for_selector("[data-shl-policy-panel='configured']", timeout=30000)
        assert page.locator("[data-shl-policy-locked='true']").count() == 0
        assert not [e for e in errors if "Failed to load resource" not in e and "ERR_FAILED" not in e], errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()


def test_finco51b_shl_single_flight_and_workflow_guards(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco51b-guards", "wind")
    try:
        # Expose Save All as available on /workspace to prove Save All cannot bypass dirty SHL policy!
        def handle_workspace(route):
            try:
                resp = route.fetch()
                data = json.loads(resp.text())
            except Exception:
                return
            data["save_all"] = {
                "available": True,
                "url": "/v2/workbook/save-all",
                "csrf_token": "synthetic-test-token",
                "sections": ["inputs", "financing", "capex", "opex", "ppa"],
            }
            try:
                route.fulfill(status=resp.status, content_type="application/json", body=json.dumps(data))
            except Exception:
                pass

        forbidden_posts: list[str] = []

        def track_forbidden(req):
            if req.method == "POST" and ("/v2/workbook/run" in req.url or "/v2/workbook/save-all" in req.url):
                forbidden_posts.append(req.url)

        page.on("request", track_forbidden)
        page.route("**/v2/model-react/workspace*", handle_workspace)
        _open_investors(page, live_server, record.project_code, "unconfigured")
        _open_policy_editor(page)
        page.locator("[data-shl-project-authority='true'], [data-shl-authority='true']").first.fill("FINANCIAL_OWNER:Guard Owner")
        page.locator("[data-shl-project-rate='true']").fill("8.2")

        # 1. Run is blocked while SHL policy edit is dirty.
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()

        # 2. Save All in top bar and Changes drawer is disabled and states SHL policy reason.
        # FINCO61: the header button only opens the one review; the single confirmation stays disabled and the SHL policy editor is
        # listed there as saved separately (action required).
        page.locator("[data-bar-save-all='true']").click()
        expect(page.locator("[data-save-all='true']")).to_be_disabled()
        assert "policy" in page.locator("[data-save-all-reason='true']").inner_text().lower()
        assert page.locator("[data-review-separate='true'] [data-separate-key='sheet-debt-shl-policy']").count() == 1
        page.locator("[data-review-cancel='true']").click()

        # 3. Switching Financing tab prompts leave confirmation instead of silently dropping edit.
        page.locator("[data-financing-tab-button='debt-bankability']").click()
        page.wait_for_selector("button:has-text('Stay and keep editing')", timeout=15000)
        page.locator("button:has-text('Stay and keep editing')").click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "8.2"

        # 4. Global section navigation (Overview) triggers leave guard naming Valuation & SHL timing policy.
        page.locator("[data-nav='overview'], a[href='#overview'], button:has-text('Overview')").first.click()
        page.wait_for_selector("button:has-text('Stay and keep editing')", timeout=15000)
        assert "valuation & shl timing policy" in page.locator("[role='dialog'], [role='alertdialog']").first.inner_text().lower()
        page.locator("button:has-text('Stay and keep editing')").click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "8.2"
        assert forbidden_posts == []

        # 4. Single-flight: rapid repeat click during in-flight POST triggers only 1 POST request.
        post_count = 0

        def slow_post(route):
            nonlocal post_count
            post_count += 1
            page.wait_for_timeout(350)
            route.continue_()

        page.route("**/v2/workbook/update", slow_post)
        page.evaluate("""() => {
            const btn = document.querySelector("[data-shl-policy-save='true']");
            btn.click();
            btn.click();
        }""")
        page.wait_for_selector("[data-shl-policy-status='ok']", timeout=30000)
        assert post_count == 1, f"Expected single-flight 1 POST, got {post_count}"
        page.wait_for_selector("[data-saved-indicator='true']", timeout=15000)
        assert not errors, errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()


def test_finco51b_shl_policy_roundtrip_preservation_clear_and_history_isolation(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco51b-preserve", "wind")
    try:
        rich = _rich_policy_doc()
        _api_write_policy(context, live_server, record.project_code, json.dumps(rich))

        _open_investors(page, live_server, record.project_code, "configured")
        _open_policy_editor(page)

        # Both distinct authorities must load accurately.
        assert page.locator("[data-shl-project-authority='true'], [data-shl-authority='true']").first.input_value() == "FINANCIAL_OWNER:Project Desk Alpha"
        assert page.locator("[data-shl-sponsor-authority='true']").input_value() == "FINANCIAL_OWNER:Sponsor IC Beta"

        # 1. Edit ONLY shl_timing_basis -> preserve project, coverage, sponsor verbatim (including PERIODIC_COMPOUNDING & dates).
        page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
        page.locator("[data-shl-policy-save='true']").click()
        page.wait_for_selector("[data-shl-policy-status='ok']", timeout=30000)

        saved1 = json.loads(_api_read_policy(context, live_server, record.project_code))
        assert saved1["shl_timing_basis"] == "COD_RELATIVE"
        assert saved1["project"] == rich["project"]
        assert saved1["coverage"] == rich["coverage"]
        assert saved1["sponsor"] == rich["sponsor"]

        # 2. Edit ONLY project discount rate -> sponsor, coverage, and project periodic/date metadata remain preserved.
        page.locator("[data-shl-project-rate='true']").fill("7.125")
        page.locator("[data-shl-policy-save='true']").click()
        page.wait_for_selector("[data-shl-policy-status='ok']", timeout=30000)
        saved2 = json.loads(_api_read_policy(context, live_server, record.project_code))
        assert saved2["project"]["discount_rate_pct"] == 7.125
        assert saved2["project"]["authority_label"] == "FINANCIAL_OWNER:Project Desk Alpha"
        assert saved2["project"]["discount_convention"] == "PERIODIC_COMPOUNDING"
        assert saved2["project"]["periods_per_year"] == 2
        assert saved2["project"]["explicit_valuation_date"] == "2030-01-15"
        assert saved2["coverage"] == rich["coverage"]
        assert saved2["sponsor"] == rich["sponsor"]

        # 3. Edit ONLY sponsor authority & sponsor rate -> project and coverage remain unchanged.
        page.locator("[data-shl-sponsor-authority='true']").fill("FINANCIAL_OWNER:Sponsor Desk Gamma")
        page.locator("[data-shl-sponsor-rate='true']").fill("13.5")
        page.locator("[data-shl-policy-save='true']").click()
        page.wait_for_selector("[data-shl-policy-status='ok']", timeout=30000)
        saved3 = json.loads(_api_read_policy(context, live_server, record.project_code))
        assert saved3["sponsor"]["authority_label"] == "FINANCIAL_OWNER:Sponsor Desk Gamma"
        assert saved3["sponsor"]["discount_rate_pct"] == 13.5
        assert saved3["sponsor"]["discount_convention"] == "ACT_365_FIXED"
        assert saved3["sponsor"]["valuation_date_policy"] == "EXPLICIT_DATE"
        assert saved3["sponsor"]["explicit_valuation_date"] == "2029-06-30"
        assert saved3["project"] == saved2["project"]
        assert saved3["coverage"] == rich["coverage"]

        # 4. Reload & verify persistence + still 0 Runs.
        page.reload()
        page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
        page.locator("[data-financing-tab-button='equity-shl'], [data-financing-nav='investors'], [data-financing-tab-button='investors']").first.click()
        page.wait_for_selector("[data-shl-policy-panel='configured']", timeout=30000)
        assert "13.5%" in page.locator("[data-shl-policy-panel='configured']").inner_text()
        assert len(context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]) == 0

        # 5. Run once, verify historical isolation & dirty SHL prompt on history switch, then clear cleanly.
        page.locator("[data-wf-run='true']").click()
        page.wait_for_selector("[data-bar-freshness='CURRENT']", timeout=60000)
        _open_investors(page, live_server, record.project_code, "configured")
        _open_policy_editor(page)
        page.locator("[data-shl-project-rate='true']").fill("8.88")
        page.locator("[data-investor-history='true'] > summary").click()
        page.locator("[data-inv-history-id]").first.click()
        page.wait_for_selector("[data-inv-history-dirty-prompt='true']", timeout=15000)
        page.locator("[data-inv-history-keep-draft='true']").click()
        page.wait_for_selector("[data-investor-workflow='HISTORICAL']", timeout=30000)
        expect(page.locator("[data-investor-draft-parked='true']")).to_have_count(1)
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        assert page.locator("[data-shl-policy-panel]").count() == 0
        page.locator("[data-inv-history-current-banner='true']").click()
        page.wait_for_selector("[data-shl-policy-panel='configured']", timeout=30000)
        # Kept dirty draft value survives historical peek!
        _open_policy_editor(page)
        assert page.locator("[data-shl-project-rate='true']").input_value() == "8.88"
        page.locator("[data-shl-policy-discard='true']").click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "7.125"

        # Clear succeeds and persists empty string cleanly.
        page.locator("[data-shl-policy-clear='true']").click()
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        assert _api_read_policy(context, live_server, record.project_code) == ""
        assert not errors, errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()


def test_finco51b_invalid_stored_policy_fails_closed_on_save_allows_clear(live_server, browser):  # noqa: F811
    context, page, record, errors = session(browser, live_server, "finco51b-invalid", "wind")
    try:
        invalid_doc = _rich_policy_doc()
        invalid_doc["sponsor"]["discount_convention"] = "PERIODIC_COMPOUNDING"  # unsupported on sponsor!

        def handle_fields(route):
            resp = route.fetch()
            data = json.loads(resp.text())
            for f in data.get("fields", []):
                if f.get("field_id") == "debt.valuation.configuration":
                    f["value"] = json.dumps(invalid_doc)
            route.fulfill(status=resp.status, content_type="application/json", body=json.dumps(data))

        page.route("**/v2/model-react/fields/project_setup*", handle_fields)
        _open_investors(page, live_server, record.project_code, "invalid")
        _open_policy_editor(page)
        assert page.locator("[data-shl-policy-save='true']").is_disabled()
        assert not page.locator("[data-shl-policy-clear='true']").is_disabled()

        # Clearing resets against real backend cleanly.
        page.unroute("**/v2/model-react/fields/project_setup*")
        page.locator("[data-shl-policy-clear='true']").click()
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        assert _api_read_policy(context, live_server, record.project_code) == ""
        assert not errors, errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()


def test_finco51c_shl_same_turn_immediate_actions_and_delayed_workspace(live_server, browser):  # noqa: F811
    """Adversarial proof: same-turn edit + immediate Run/Save-All/navigation/history click & delayed workspace read never bypass SHL guards."""
    context, page, record, errors = session(browser, live_server, "finco51c-same-turn", "wind")
    try:
        # First create 1 committed Run so Run History exists, then verify guards with Run enabled initially.
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#financing")
        page.wait_for_selector("[data-wf-run='true']", timeout=30000)
        expect(page.locator("[data-wf-run='true']")).to_be_enabled()
        page.locator("[data-wf-run='true']").click()
        page.wait_for_selector("[data-bar-freshness='CURRENT']", timeout=60000)

        ws_hits = 0
        delayed_ws_resolved = False
        forbidden_posts: list[str] = []

        def track_forbidden(req):
            if req.method == "POST" and ("/v2/workbook/run" in req.url or "/v2/workbook/save-all" in req.url):
                forbidden_posts.append(req.url)

        def handle_workspace(route):
            nonlocal ws_hits, delayed_ws_resolved
            ws_hits += 1
            hit = ws_hits
            try:
                if hit >= 2:
                    page.wait_for_timeout(250)
                resp = route.fetch()
                data = json.loads(resp.text())
                data["save_all"] = {
                    "available": True,
                    "url": "/v2/workbook/save-all",
                    "csrf_token": "synthetic-test-token",
                    "sections": ["inputs", "financing", "capex", "opex", "ppa"],
                }
                route.fulfill(status=resp.status, content_type="application/json", body=json.dumps(data))
                if hit >= 2:
                    delayed_ws_resolved = True
            except Exception:
                pass

        page.on("request", track_forbidden)
        page.route("**/v2/model-react/workspace*", handle_workspace)
        _open_investors(page, live_server, record.project_code, "unconfigured")
        _open_policy_editor(page)
        expect(page.locator("[data-wf-run='true']")).to_be_enabled()

        # 1. Same-turn edit + immediate Run click -> zero POST /v2/workbook/run and Run settles disabled.
        page.evaluate("""() => {
            const setInput = (sel, val) => {
                const el = document.querySelector(sel);
                Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, val);
                el.dispatchEvent(new Event('input', { bubbles: true }));
            };
            setInput("[data-shl-project-authority='true'], [data-shl-authority='true']", "FINANCIAL_OWNER:SameTurn");
            setInput("[data-shl-project-rate='true']", "8.2");
            document.querySelector("[data-wf-run='true']").click();
        }""")
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("8.2")
        assert forbidden_posts == []

        # 2. Same-turn immediate Save All click cannot fire POST /v2/workbook/save-all.
        page.locator("[data-shl-policy-discard='true']").click()
        expect(page.locator("[data-wf-run='true']")).to_be_enabled()
        page.evaluate("""() => {
            const el = document.querySelector("[data-shl-project-rate='true']");
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, "8.3");
            el.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector("[data-bar-save-all='true']").click();
        }""")
        expect(page.locator("[data-save-all='true']")).to_be_disabled()           # the review that the click opened cannot confirm while the policy draft is open
        page.locator("[data-review-cancel='true']").click()
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("8.3")
        assert forbidden_posts == []

        # 3. Same-turn immediate Financing tab switch opens leave dialog instead of dropping draft.
        page.evaluate("""() => {
            const el = document.querySelector("[data-shl-project-rate='true']");
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, "8.4");
            el.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector("[data-financing-tab-button='debt-bankability']").click();
        }""")
        page.wait_for_selector("button:has-text('Stay and keep editing')", timeout=15000)
        page.locator("button:has-text('Stay and keep editing')").click()
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("8.4")

        # 4. Same-turn global navigation (#overview) opens leave dialog + delayed /workspace resolution preserves draft.
        page.evaluate("""() => {
            const el = document.querySelector("[data-shl-project-rate='true']");
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, "8.5");
            el.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector("a[data-workspace-destination='overview'], a[href='#overview']").click();
        }""")
        page.wait_for_selector("button:has-text('Stay and keep editing')", timeout=15000)
        page.locator("button:has-text('Stay and keep editing')").click()
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("8.5")
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        if ws_hits >= 2:
            assert delayed_ws_resolved is True

        # 5. Same-turn immediate History selection opens dirty prompt & parked draft keeps Run blocked.
        page.locator("[data-shl-policy-discard='true']").click()
        expect(page.locator("[data-wf-run='true']")).to_be_enabled()
        page.locator("[data-investor-history='true'] > summary").click()
        page.wait_for_selector("[data-inv-history-id]", timeout=15000)
        page.evaluate("""() => {
            const el = document.querySelector("[data-shl-project-rate='true']");
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, "8.6");
            el.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector("[data-inv-history-id]").click();
        }""")
        page.wait_for_selector("[data-inv-history-dirty-prompt='true']", timeout=15000)
        page.locator("[data-inv-history-keep-draft='true']").click()
        page.wait_for_selector("[data-investor-workflow='HISTORICAL']", timeout=30000)
        expect(page.locator("[data-investor-draft-parked='true']")).to_have_count(1)
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        page.evaluate("""() => { document.querySelector("[data-wf-run='true']").click(); }""")
        page.locator("[data-inv-history-current-banner='true']").click()
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        _open_policy_editor(page)
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("8.6")

        # 6. UNKNOWN lock keeps Run blocked and issues 0 forbidden POSTs even on programmatic click.
        def stale_fields(route):
            try:
                resp = route.fetch()
                data = json.loads(resp.text())
                for f in data.get("fields", []):
                    if f.get("field_id") == "debt.valuation.configuration":
                        f["value"] = ""
                route.fulfill(status=resp.status, content_type="application/json", body=json.dumps(data))
            except Exception:
                pass

        page.route("**/v2/model-react/fields/project_setup*", stale_fields)
        page.locator("[data-shl-project-authority='true'], [data-shl-authority='true']").first.fill("FINANCIAL_OWNER:SameTurnLock")
        page.locator("[data-shl-policy-save='true']").click()
        page.wait_for_selector("[data-shl-policy-status='conflict']", timeout=30000)
        expect(page.locator("[data-shl-policy-locked='true']")).to_have_count(1)
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        page.evaluate("""() => { document.querySelector("[data-wf-run='true']").click(); }""")
        assert forbidden_posts == []
        assert not [e for e in errors if "Failed to load resource" not in e and "ERR_FAILED" not in e], errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()
