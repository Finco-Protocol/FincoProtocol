"""FINCO51B — SHL/Valuation policy commit-verification, preservation, and workflow-guard tests.

B1: the policy editor no longer has its own Save. Its edits are staged into the ONE shell store and committed by the header
Save changes -> review -> single confirmation (one atomic /v2/workbook/save-all, with a server-side base check of the stored
policy text). These tests keep FINCO51B's guarantees through that path: an unknown or refused outcome never reports success,
keeps the typed values and blocks Run; a policy saved elsewhere is never overwritten; single flight; leave guards; untouched
blocks are preserved verbatim; historical isolation; an invalid stored policy fails closed."""
from __future__ import annotations
from tests.finco61_support import open_sponsor_valuation, fin_group, fin_output, open_review, save_via_review  # noqa: F401

import json
import sqlite3
from urllib.parse import urlsplit

import httpx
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
    # Observe the actual saved policy using this fixture's signed-in session. A one-shot
    # read avoids the Playwright API sidecar's idle pooled loopback sockets across long
    # browser interactions. HTTP or transport failure still fails the test (no retries).
    url = f"{base}/v2/model-react/fields/project_setup"
    cookies = {cookie["name"]: cookie["value"] for cookie in context.cookies(url)}
    response = httpx.get(url, params={"project": project_code}, cookies=cookies,
                         timeout=30.0, trust_env=False)
    response.raise_for_status()
    sf = response.json()
    field = next(f for f in sf["fields"] if f["field_id"] == "debt.valuation.configuration")
    return str(field.get("value") or "")


def _open_investors(page, live_server: str, project_code: str, expected_panel: str) -> None:
    page.goto(f"{live_server}/v2/model-react/{project_code}#financing")
    page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
    fin_group(page, "equity")
    open_sponsor_valuation(page)
    page.wait_for_selector(f"[data-shl-policy-panel='{expected_panel}']", timeout=30000)


def _open_policy_editor(page) -> None:
    ed = page.locator("[data-shl-policy-editor='true']")
    ed.wait_for(timeout=15000)
    summary = ed.locator("> summary")
    if summary.count() > 0 and ed.get_attribute("open") is None:
        summary.click()


SAVED = "[data-save-all-message='ok']"
POLICY_CHANGE = "[data-change-id='financing:debt.valuation.configuration']"


def _stage_attempt(page) -> None:
    page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
    page.locator("[data-shl-project-rate='true']").fill("7.8")
    page.locator("[data-shl-sponsor-rate='true']").fill("12.1")


def _assert_attempt_retained(page) -> None:
    assert page.locator("[data-shl-timing-basis='true']").input_value() == "COD_RELATIVE"
    assert page.locator("[data-shl-project-rate='true']").input_value() == "7.8"
    assert page.locator("[data-shl-sponsor-rate='true']").input_value() == "12.1"


def _save_and_wait(page) -> None:
    save_via_review(page)
    page.wait_for_selector(SAVED, timeout=30000)


@pytest.mark.parametrize("scenario", ["lost_response", "network_failure", "competing_nonempty", "server_refused"])
def test_finco51b_shl_policy_negative_verification_and_lock(live_server, browser, scenario):  # noqa: F811
    context, page, record, errors = session(browser, live_server, f"finco51b-neg-{scenario}", "wind")
    try:
        initial_doc = _rich_policy_doc(project_rate=6.5, sponsor_rate=10.5)
        competing_doc = _rich_policy_doc(shl_timing_basis="COD_RELATIVE", project_rate=9.9, sponsor_rate=14.4)
        _api_write_policy(context, live_server, record.project_code, json.dumps(initial_doc))
        stored_before = _api_read_policy(context, live_server, record.project_code)

        _open_investors(page, live_server, record.project_code, "configured")
        _open_policy_editor(page)
        _stage_attempt(page)
        bodies: list[str] = []
        page.on("request", lambda r: bodies.append(r.post_data or "") if r.method == "POST" and "/v2/workbook/save-all" in r.url else None)

        if scenario == "lost_response":          # the server commits, the answer is lost
            page.route("**/v2/workbook/save-all", lambda route: (route.fetch(), route.abort("failed")))
        elif scenario == "network_failure":      # nothing reaches the server
            page.route("**/v2/workbook/save-all", lambda route: route.abort("failed"))
        elif scenario == "competing_nonempty":   # another writer saves the policy after this page read it
            _api_write_policy(context, live_server, record.project_code, json.dumps(competing_doc))
        elif scenario == "server_refused":       # a forged request is refused by the server
            page.route("**/v2/workbook/save-all", lambda route: route.continue_(
                post_data=json.dumps({**json.loads(route.request.post_data), "csrf_token": "forged"})))

        modal = open_review(page)
        assert modal.locator(POLICY_CHANGE).count() == 1
        modal.locator("[data-review-confirm='true']").click()
        expected_kind = {"lost_response": "unknown", "network_failure": "unknown", "competing_nonempty": "stale",
                         "server_refused": "rejected"}[scenario]
        page.wait_for_selector(f"[data-review-issue-kind='{expected_kind}']", timeout=30000)
        # Never reported as saved; the attempted values are kept; Run stays blocked while the change is pending.
        assert page.locator(SAVED).count() == 0
        _assert_attempt_retained(page)
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        page.unroute_all(behavior="ignoreErrors")

        if expected_kind == "unknown":
            # Retry re-sends the IDENTICAL request (same request id): committed at most once.
            assert modal.locator("[data-review-confirm='true']").inner_text().startswith("Retry save")
            modal.locator("[data-review-confirm='true']").click()
            page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)
            page.wait_for_selector(SAVED, timeout=30000)
            assert len(bodies) == 2 and bodies[0] == bodies[1]
            saved = json.loads(_api_read_policy(context, live_server, record.project_code))
            assert saved["shl_timing_basis"] == "COD_RELATIVE"
            assert saved["project"]["discount_rate_pct"] == 7.8 and saved["sponsor"]["discount_rate_pct"] == 12.1
            assert saved["coverage"] == initial_doc["coverage"]
        elif expected_kind == "stale":
            # The competitor is never overwritten. Even once the page has re-read the workspace identity, the server compares the
            # stored policy text the edit was made against and refuses again: the user must review the newer policy.
            assert json.loads(_api_read_policy(context, live_server, record.project_code)) == competing_doc
            page.wait_for_function("() => !document.querySelector(\"[data-review-confirm='true']\")?.disabled", timeout=30000)
            with page.expect_response(lambda r: "/v2/workbook/save-all" in r.url and r.status == 409) as second:
                modal.locator("[data-review-confirm='true']").click()
            assert second.value.json()["code"] in ("DOCUMENT_BASE_STALE", "STALE_CONTENT")
            assert json.loads(_api_read_policy(context, live_server, record.project_code)) == competing_doc
            _assert_attempt_retained(page)
        else:
            assert _api_read_policy(context, live_server, record.project_code) == stored_before
            modal.locator("[data-review-cancel='true']").click()
            # The staged change survives moving between the groups of the one Financing page.
            fin_group(page, "senior")
            fin_group(page, "equity")
            _assert_attempt_retained(page)
            # Undo restores the saved policy; nothing was written.
            page.locator("[data-shl-policy-discard='true']").click()
            assert page.locator("[data-shl-project-rate='true']").input_value() == "6.5"
            assert _api_read_policy(context, live_server, record.project_code) == stored_before
        assert len(context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]) == 0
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
        run_posts: list[str] = []
        save_posts: list[str] = []
        page.on("request", lambda r: (run_posts if "/v2/workbook/run" in r.url else save_posts if "/v2/workbook/save-all" in r.url else []).append(r.url)
                if r.method == "POST" else None)
        _open_investors(page, live_server, record.project_code, "unconfigured")
        _open_policy_editor(page)
        page.locator("[data-shl-project-authority='true'], [data-shl-authority='true']").first.fill("FINANCIAL_OWNER:Guard Owner")
        page.locator("[data-shl-project-rate='true']").fill("8.2")

        # 1. Run is blocked while the SHL policy change is staged.
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()

        # 2. The header Save only OPENS the one review; the policy change is listed there with the other Financing changes.
        modal = open_review(page)
        assert modal.locator(POLICY_CHANGE).count() == 1
        assert modal.locator("[data-review-separate='true'] [data-separate-key='sheet-debt-shl-policy']").count() == 0
        modal.locator("[data-review-cancel='true']").click()
        assert save_posts == [] and run_posts == []

        # 3. FINCO61: leaving the Financing page for the read-only Debt overview prompts leave confirmation instead of silently dropping the edit.
        page.evaluate("() => { location.hash = '#debt-metrics'; }")
        page.wait_for_selector("button:has-text('Stay and keep editing')", timeout=15000)
        page.locator("button:has-text('Stay and keep editing')").click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "8.2"

        # 4. Global section navigation (Overview) triggers the leave guard naming the Valuation & SHL timing policy.
        page.locator("[data-nav='overview'], a[href='#overview'], button:has-text('Overview')").first.click()
        page.wait_for_selector("button:has-text('Stay and keep editing')", timeout=15000)
        assert "valuation & shl timing policy" in page.locator("[role='dialog'], [role='alertdialog']").first.inner_text().lower()
        page.locator("button:has-text('Stay and keep editing')").click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "8.2"
        assert save_posts == [] and run_posts == []

        # 5. Single flight: a double activation of the one confirmation during an in-flight POST sends ONE request.
        def slow_post(route):
            page.wait_for_timeout(350)
            route.continue_()

        page.route("**/v2/workbook/save-all", slow_post)
        modal = open_review(page)
        modal.locator("[data-review-confirm='true']").dblclick()
        page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)
        page.wait_for_selector(SAVED, timeout=30000)
        assert len(save_posts) == 1, f"Expected single-flight 1 POST, got {save_posts}"
        assert json.loads(_api_read_policy(context, live_server, record.project_code))["project"]["discount_rate_pct"] == 8.2
        assert run_posts == []
        expect(page.locator("[data-wf-run='true']")).to_be_enabled(timeout=30000)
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
        _save_and_wait(page)
        saved1 = json.loads(_api_read_policy(context, live_server, record.project_code))
        assert saved1["shl_timing_basis"] == "COD_RELATIVE"
        assert saved1["project"] == rich["project"]
        assert saved1["coverage"] == rich["coverage"]
        assert saved1["sponsor"] == rich["sponsor"]
        expect(page.locator("[data-shl-timing-basis='true']")).to_have_value("COD_RELATIVE")

        # 2. Edit ONLY project discount rate -> sponsor, coverage, and project periodic/date metadata remain preserved.
        page.locator("[data-shl-project-rate='true']").fill("7.125")
        _save_and_wait(page)
        saved2 = json.loads(_api_read_policy(context, live_server, record.project_code))
        assert saved2["project"]["discount_rate_pct"] == 7.125
        assert saved2["project"]["authority_label"] == "FINANCIAL_OWNER:Project Desk Alpha"
        assert saved2["project"]["discount_convention"] == "PERIODIC_COMPOUNDING"
        assert saved2["project"]["periods_per_year"] == 2
        assert saved2["project"]["explicit_valuation_date"] == "2030-01-15"
        assert saved2["coverage"] == rich["coverage"]
        assert saved2["sponsor"] == rich["sponsor"]
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("7.125")

        # 3. Edit ONLY sponsor authority & sponsor rate -> project and coverage remain unchanged.
        page.locator("[data-shl-sponsor-authority='true']").fill("FINANCIAL_OWNER:Sponsor Desk Gamma")
        page.locator("[data-shl-sponsor-rate='true']").fill("13.5")
        _save_and_wait(page)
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
        fin_group(page, "equity")
        open_sponsor_valuation(page)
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
        open_sponsor_valuation(page)
        page.wait_for_selector("[data-shl-policy-panel='configured']", timeout=30000)
        # Kept dirty draft value survives historical peek!
        _open_policy_editor(page)
        assert page.locator("[data-shl-project-rate='true']").input_value() == "8.88"
        page.locator("[data-shl-policy-discard='true']").click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "7.125"

        # Clear is staged (nothing written until the one Save), then persists an empty value cleanly.
        page.locator("[data-shl-policy-clear='true']").click()
        assert _api_read_policy(context, live_server, record.project_code) != ""
        _save_and_wait(page)
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        assert _api_read_policy(context, live_server, record.project_code) == ""
        assert len(context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]) == 1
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
        # Fails closed: no typed control can stage an edit on top of an invalid stored policy; only Clear is offered.
        expect(page.locator("[data-shl-project-rate='true']")).to_be_disabled()
        expect(page.locator("[data-shl-timing-basis='true']")).to_be_disabled()
        assert not page.locator("[data-shl-policy-clear='true']").is_disabled()

        # Clearing is staged against the stored text this page read, and committed only by the one Save.
        page.locator("[data-shl-policy-clear='true']").click()
        modal = open_review(page)
        assert modal.locator(POLICY_CHANGE).count() == 1
        page.unroute("**/v2/model-react/fields/project_setup*")
        # The text this page was shown is NOT what the server holds (the test intercepted it): the server's base check refuses the
        # clear instead of writing over a document the page never saw. Nothing is written.
        with page.expect_response(lambda r: "/v2/workbook/save-all" in r.url and r.status == 409) as refused:
            modal.locator("[data-review-confirm='true']").click()
        assert refused.value.json()["code"] == "DOCUMENT_BASE_STALE"
        assert _api_read_policy(context, live_server, record.project_code) == ""
        assert page.locator(SAVED).count() == 0
        # A fresh read shows the real (unconfigured) policy.
        page.reload()
        page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
        fin_group(page, "equity")
        open_sponsor_valuation(page)
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()


def test_finco51c_shl_same_turn_immediate_actions_and_delayed_workspace(live_server, browser):  # noqa: F811
    """Adversarial proof: same-turn edit + immediate Run / Save / navigation / history click & a delayed workspace read never bypass
    the guards: no Run while a change is staged, nothing is saved without the one explicit confirmation."""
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
        run_posts: list[str] = []
        save_posts: list[str] = []

        def track(req):
            if req.method == "POST" and "/v2/workbook/run" in req.url:
                run_posts.append(req.url)
            if req.method == "POST" and "/v2/workbook/save-all" in req.url:
                save_posts.append(req.url)

        def handle_workspace(route):
            nonlocal ws_hits, delayed_ws_resolved
            ws_hits += 1
            hit = ws_hits
            try:
                if hit >= 2:
                    page.wait_for_timeout(250)
                route.continue_()
                if hit >= 2:
                    delayed_ws_resolved = True
            except Exception:
                pass

        page.on("request", track)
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
        assert run_posts == []

        # 2. Same-turn edit + immediate header Save click only OPENS the review (with that edit in it): nothing is posted.
        page.locator("[data-shl-policy-discard='true']").click()
        expect(page.locator("[data-wf-run='true']")).to_be_enabled()
        page.evaluate("""() => {
            const el = document.querySelector("[data-shl-project-rate='true']");
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, "8.3");
            el.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector("[data-bar-save-all='true']").click();
        }""")
        page.wait_for_selector("[data-review-modal='true']", timeout=15000)
        expect(page.locator(f"[data-review-modal='true'] {POLICY_CHANGE}")).to_have_count(1)
        page.locator("[data-review-cancel='true']").click()
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("8.3")
        assert save_posts == [] and run_posts == []

        # 3. FINCO61: same-turn immediate move from the Financing page to the read-only Debt overview opens the leave dialog instead of dropping the draft.
        page.evaluate("""() => {
            const el = document.querySelector("[data-shl-project-rate='true']");
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, "8.4");
            el.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector("[data-fin-open-debt-overview='true']").click();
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
        open_sponsor_valuation(page)
        page.wait_for_selector("[data-shl-policy-panel='unconfigured']", timeout=30000)
        _open_policy_editor(page)
        expect(page.locator("[data-shl-project-rate='true']")).to_have_value("8.6")

        # 6. An UNKNOWN Save outcome keeps Run blocked and issues no Run POST even on a programmatic click.
        page.locator("[data-shl-project-authority='true'], [data-shl-authority='true']").first.fill("FINANCIAL_OWNER:SameTurnLock")
        page.route("**/v2/workbook/save-all", lambda route: route.abort("failed"))
        modal = open_review(page)
        modal.locator("[data-review-confirm='true']").click()
        page.wait_for_selector("[data-review-issue-kind='unknown']", timeout=30000)
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        page.evaluate("""() => { document.querySelector("[data-wf-run='true']").click(); }""")
        assert run_posts == [] and len(save_posts) == 1
        assert _api_read_policy(context, live_server, record.project_code) == ""
        assert not [e for e in errors if "Failed to load resource" not in e and "ERR_FAILED" not in e], errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()
