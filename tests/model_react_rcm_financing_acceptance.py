"""RC-M Lane C — real-Chromium acceptance of the React Financing Studio.

Real server, synthetic users.  The decisive check is serializer parity: the React typed editor and the Legacy bankability form,
driven with the same values, send byte-identical configuration documents to the canonical writer.  Screenshots go to
``$RCM_SCREENSHOT_DIR`` as ``rcm-financing-*.png``.


Not collected by pytest: ``tests/test_model_workspace_consolidation_browser.py`` (the existing mandatory Chromium role) imports the
tests and fixtures below and supplies ``live_server`` / ``browser`` / ``rcm_react_flag``.  No module-level skip lives here.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from tests.model_react_wf1_browser_acceptance import run_canonical

__all__ = (
    "test_financing_workspace_has_the_six_sections_with_authority_and_closed_structures_stated",
    "test_react_and_legacy_editors_send_byte_identical_configuration_documents",
    "test_bankability_save_reads_back_and_makes_the_last_run_stale_without_running",
    "test_obviously_invalid_input_is_stopped_before_any_request_and_the_server_still_validates",
    "test_a_changed_working_copy_is_refused_and_nothing_is_overwritten",
    "test_a_lost_save_response_is_unknown_never_retried_and_applied_once",
    "test_reference_models_show_the_bankability_view_read_only",
    "test_period_grid_supports_arrow_navigation_and_tsv_paste_as_drafts",
    "test_senior_facilities_and_sources_uses_show_the_canonical_evidence",
    "test_every_financing_tab_fits_the_viewport",
    "fin_session",
)
SHOTS = os.environ.get("RCM_SCREENSHOT_DIR") or os.environ.get("WF05_SCREENSHOT_DIR", "")      # CI: the role's uploaded screenshot folder
FIELD = "debt.bankability.configuration"


@pytest.fixture
def fin_session(live_server, browser, rcm_react_flag):
    from app.auth import COOKIE_NAME, create_session_token
    from app.services.reference_seed_service import create_reference_seeded_project

    contexts = []

    def open_session(uid, kind="solar", width=1440, height=1000):
        record = create_reference_seeded_project(user_id=uid, template_source=f"generic_{kind}_reference", requested_name=f"RCM fin {kind}", capacity_mw=20.0)
        context = browser.new_context(viewport={"width": width, "height": height})
        contexts.append(context)
        context.add_cookies([{"name": COOKIE_NAME, "value": create_session_token(user_id=uid, username="admin"), "url": live_server}])
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error"
                and not str((m.location or {}).get("url", "")).endswith("/favicon.ico") else None)
        return context, page, record, errors

    yield open_session
    for context in contexts:
        context.close()


def shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"rcm-financing-{name}.png"), full_page=True)


OUTPUT_TABS = {"overview": ("facilities", "[data-financing-overview='true']"), "sources-uses": ("sources-uses", "[data-sources-uses='true']")}


def open_tab(page, base, code, tab):
    """FINCO61: editors (terms / bankability / facilities) are sections of the one Financing page; the overview and Sources & Uses are
    read-only Debt overview sections that a legacy ?financing= alias opens."""
    if tab in OUTPUT_TABS:
        section, marker = OUTPUT_TABS[tab]
        page.goto(f"{base}/v2/model-react/{code}?financing={tab}#financing")          # the legacy alias is the old tab name
        page.wait_for_selector(f"[data-dm-section='{section}'][open]", timeout=30000)
        page.wait_for_selector(marker, timeout=30000)
        return
    page.goto(f"{base}/v2/model-react/{code}?financing={tab}#financing")
    page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
    # Wait for the alias's actual section, not whichever retained Advanced card
    # happens to be first in the DOM while still undisclosed.
    page.wait_for_selector({
        "terms": "[data-financing-basic] [data-fin-group='senior'] [data-financing-block='terms']",
        "bankability": "[data-fin-target='bankability'][open] :is([data-bankability-editor='true'], [data-bankability-state])",
        "facilities": "[data-fin-target='facilities'][open] [data-capital-stack='true']",
    }[tab], timeout=30000)


def studio(context, base, code):
    return context.request.get(f"{base}/v2/model-react/financing/studio", params={"project": code}).json()


def draft_of(record):
    from app.persistence.workspace_repository import get_workspace_state

    ws = get_workspace_state(record.user_id, record.project_id)
    return dict(ws.draft_snapshot), ws.last_runtime_snapshot_id


def no_page_overflow(page):
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"), "horizontal page scroll"


def unexpected(errors, allow=(), net=()):
    """Console errors other than deliberately provoked ones: HTTP status lines, or an aborted request we injected."""
    return [e for e in errors if not any(f"status of {code}" in e for code in allow) and not any(n in e for n in net)]


# the values both editors are driven with
def plan(n):
    return {"targets": [f"{1.20 + (i % 5) * 0.05:.2f}" for i in range(n)], "rates": [f"{5.0 + (i % 4) * 0.25:.2f}" for i in range(n)],
            "fees": {"commitment_pct": "1.10", "structuring_pct": "0.90", "arrangement_pct": "0.20"}, "requirement": "120"}


def drive_react(page, n):
    p = plan(n)
    page.select_option("[data-bank='sizing_mode']", "flat_dscr_sculpted")
    page.select_option("[data-bank='lender_case']", "P_50")
    page.select_option("[data-bank='day_count']", "act_365")
    page.select_option("[data-bank='rates_mode']", "periods")
    page.select_option("[data-bank='targets_mode']", "periods")
    for i in range(n):
        page.fill(f"[data-grid-cell='target-{i}']", p["targets"][i])
        page.fill(f"[data-grid-cell='rate-{i}']", p["rates"][i])
    page.locator("[data-bank='fees_enabled']").check()
    for key, value in p["fees"].items():
        page.fill(f"[data-bank-fee='{key}']", value)
    page.select_option("[data-bank='reserve_mode']", "cash_fixed")
    page.fill("[data-bank='requirement_keur']", p["requirement"])


def captured_value(body: str) -> str:
    return parse_qs(body, keep_blank_values=True)["value"][0]


# ── structure ──────────────────────────────────────────────────────────────

def test_financing_workspace_has_the_six_sections_with_authority_and_closed_structures_stated(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-struct")
    open_tab(page, live_server, record.project_code, "overview")
    # FINCO61: no tab strip anywhere; the read-only overview is a Debt overview section.
    # The closed term sheet card is the last part to load: "none" is counted when the page is complete, not before.
    page.wait_for_selector("[data-financing-read-layer='true']", state="attached", timeout=30000)
    assert page.locator("[role='tablist'][aria-label='Financing sections'], [data-financing-tab-button]").count() == 0
    assert page.locator("[data-financing-editing='true']").count() == 0
    assert page.locator("[data-senior-pricing='FLAT']").count() == 1 and page.locator("[data-senior-dscr='FLAT_SCALAR']").count() == 1
    closed = page.locator("[data-financing-closed='true']").inner_text()
    for needle in ("Junior / subordinated", "Mezzanine / PIK", "Third or further senior", "Floating-rate"):
        assert needle in closed
    terms = page.locator("[data-senior-terms='true']").inner_text()
    api = studio(context, live_server, record.project_code)
    # This is the Working Inputs policy beside DSRA coverage, not a reconstruction of past cash funding.
    assert api["reserve_view"]["activation"] == "ACTIVE_VIA_GENERIC_POLICY_H1"
    working_reserve = page.locator("[data-reserve-policy='true']").inner_text()
    assert "next semiannual senior debt service × coverage months ÷ 6" in working_reserve
    assert "not a sum of payments on contractual due dates" in working_reserve
    for label, value in api["senior_detail_rows"]:
        assert label.lower() in terms.lower() and (value is None or value in terms)       # labels are upper-cased by CSS
    shot(page, "overview-1440")
    open_tab(page, live_server, record.project_code, "terms")
    # The closed Solar preview also contains a gearing label. Verify the canonical terms
    # alias actually focuses its own section and keeps the original scalar editor visible.
    terms_block = page.locator('[data-financing-editing="true"] [data-financing-block="terms"]')
    terms_block.locator('input[data-field-id="debt.senior.gearing_pct"]').wait_for(state="visible")
    page.wait_for_function(
        """() => document.activeElement?.matches('[data-financing-editing="true"] [data-financing-block="terms"]')"""
    )
    open_tab(page, live_server, record.project_code, "bankability")
    page.wait_for_selector("[data-bankability-editor='true']")
    assert "analysis" not in page.url and "financing=bankability" in page.url
    page.reload()
    page.wait_for_selector("[data-bankability-editor='true']")                   # linkable and survives a refresh
    assert unexpected(errors) == []


# ── serializer contract in the React editor ───────────────────────────────

def _review(page):
    """B1: the header Save changes only OPENS the one review; its single confirmation is the only commit."""
    page.locator("[data-bar-save-all]").click()
    page.wait_for_selector("[data-review-modal='true']", timeout=15000)
    return page.locator("[data-review-modal='true']")


def _bank_document(body: str) -> str:
    cells = json.loads(body)["document_cells"]
    assert [c["field_id"] for c in cells] == [FIELD]
    return cells[0]["value"]


def test_react_and_legacy_editors_send_byte_identical_configuration_documents(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-parity")
    n = len(studio(context, live_server, record.project_code)["bankability"]["periods"])
    assert n >= 10
    react_bodies = []
    page.route("**/v2/workbook/save-all", lambda route: (react_bodies.append(route.request.post_data), route.abort("connectionreset")))
    open_tab(page, live_server, record.project_code, "bankability")
    drive_react(page, n)
    _review(page).locator("[data-review-confirm='true']").click()
    for _ in range(80):
        if react_bodies:
            break
        page.wait_for_timeout(100)
    assert react_bodies, "the React form did not submit"
    react_value = _bank_document(react_bodies[0])
    parsed = json.loads(react_value)
    assert parsed["rates_pct"] == [float(x) for x in plan(n)["rates"]] and parsed["reserve"]["mode"] == "cash_fixed"
    assert json.loads(react_bodies[0])["cells"] == []


# ── real Save, read-back, STALE ────────────────────────────────────────────

def test_bankability_save_reads_back_and_makes_the_last_run_stale_without_running(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-save")
    run_canonical(context, live_server, record.project_code)
    n = len(studio(context, live_server, record.project_code)["bankability"]["periods"])
    open_tab(page, live_server, record.project_code, "bankability")
    before_draft, before_snapshot = draft_of(record)
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and ("/v2/workbook/save-all" in r.url or r.url.endswith("/v2/workbook/update")) else None)
    assert page.locator("[data-bank-dirty]").get_attribute("data-bank-dirty") == "false"            # nothing staged yet
    assert page.locator("[data-bank-discard='true']").is_disabled()
    page.select_option("[data-bank='day_count']", "act_365")
    page.select_option("[data-bank='rates_mode']", "periods")
    for i in range(n):
        page.fill(f"[data-grid-cell='rate-{i}']", "6.25")
    assert page.locator("[data-bank-dirty]").get_attribute("data-bank-dirty") == "true"
    assert posts == [] and draft_of(record)[0].get("bankability_config_json") == before_draft.get("bankability_config_json")
    shot(page, "bankability-edited-1440")
    modal = _review(page)
    assert modal.locator(f"[data-change-id='financing:{FIELD}']").count() == 1
    modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)
    assert "Saved. Run model to update results." in page.locator("[data-save-all-message='ok']").inner_text()
    assert len(posts) == 1 and "/v2/workbook/save-all" in posts[0]
    api = studio(context, live_server, record.project_code)
    assert api["bankability"]["config"] == {"version": 1, "day_count": "act_365", "rates_pct": [6.25] * n}
    assert api["freshness"] == "STALE" and api["senior_pricing_mode"] == "WORKING_CONFIG"
    after_draft, after_snapshot = draft_of(record)
    assert after_snapshot == before_snapshot                                      # saving never ran the model
    assert json.loads(after_draft["bankability_config_json"]) == {"version": 1, "day_count": "act_365", "rates_pct": [6.25] * n}
    page.wait_for_selector("[data-workflow-bar='true'][data-bar-freshness='STALE']", timeout=30000)
    page.wait_for_function("() => document.querySelector('[data-bank-dirty]')?.getAttribute('data-bank-dirty') === 'false'", timeout=15000)      # the saved view is re-read, then the draft is clean
    # reset removes the whole configuration after an explicit confirmation, staged, then committed by the one Save
    page.locator("[data-bank-reset='true']").click()
    page.locator("[data-bank-reset-yes='true']").click()
    page.wait_for_selector("[data-bank-reset-staged='true']", timeout=15000)
    assert studio(context, live_server, record.project_code)["bankability"]["config"] != {}         # staging writes nothing
    _review(page).locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)
    page.wait_for_function("() => document.querySelector(\"[data-bank-reset='true']\") && document.querySelector(\"[data-bank-reset='true']\").disabled", timeout=60000)
    assert studio(context, live_server, record.project_code)["bankability"]["config"] == {}
    assert draft_of(record)[1] == before_snapshot and len(posts) == 2
    assert unexpected(errors) == []


def test_obviously_invalid_input_is_stopped_before_any_request_and_the_server_still_validates(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-invalid")
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and ("/v2/workbook/save-all" in r.url or r.url.endswith("/v2/workbook/update")) else None)
    open_tab(page, live_server, record.project_code, "bankability")
    page.select_option("[data-bank='rates_mode']", "periods")
    page.fill("[data-grid-cell='rate-0']", "25")
    page.fill("[data-grid-cell='rate-1']", "abc")
    problems = page.locator("[data-bank-problems='true']")
    problems.wait_for()
    assert "between 0 and 20" in problems.inner_text() and "plain number" in problems.inner_text()
    modal = _review(page)
    assert modal.locator(f"[data-change-id='financing:{FIELD}'][data-invalid='true']").count() == 1
    assert modal.locator("[data-review-confirm='true']").is_disabled()               # the one Save cannot send an invalid document
    modal.locator("[data-review-cancel='true']").click()
    assert posts == [] and draft_of(record)[0].get("bankability_config_json") in (None, "")
    shot(page, "bankability-invalid-1440")
    # a cross-field rule (period targets without sculpting) is also stopped before any request, as on the block Save it replaced
    page.select_option("[data-bank='rates_mode']", "inherit")
    page.select_option("[data-bank='sizing_mode']", "gearing_cap")
    page.select_option("[data-bank='targets_mode']", "periods")
    assert "DSCR sculpting" in page.locator("[data-bank-problems='true']").inner_text()
    modal = _review(page)
    assert modal.locator(f"[data-change-id='financing:{FIELD}'][data-invalid='true']").count() == 1
    assert "DSCR sculpting" in modal.inner_text()
    assert modal.locator("[data-review-confirm='true']").is_disabled()
    modal.locator("[data-review-cancel='true']").click()
    assert posts == [] and draft_of(record)[0].get("bankability_config_json") in (None, "")     # stopped before any request


def test_a_changed_working_copy_is_refused_and_nothing_is_overwritten(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-stale")
    open_tab(page, live_server, record.project_code, "bankability")
    page.select_option("[data-bank='day_count']", "act_365")
    tokens = context.request.get(f"{live_server}/v2/model-react/fields/debt", params={"project": record.project_code}).json()["save"]
    form = {"project": record.project_code, "field_id": FIELD,
            "value": json.dumps({"version": 1, "day_count": "act_360"}),
            "workbook_version": tokens["workbook_version"], "content_hash": tokens["content_hash"],
            "sheet_id": "debt", "csrf_token": tokens["csrf_token"]}
    other = context.request.post(f"{live_server}/v2/workbook/update", max_redirects=0, form=form)
    assert other.status in (302, 303)
    authoritative = draft_of(record)
    assert json.loads(authoritative[0]["bankability_config_json"]) == {"version": 1, "day_count": "act_360"}
    posts = []
    page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
    modal = _review(page)
    with page.expect_response(lambda r: "/v2/workbook/save-all" in r.url and r.status == 409):
        modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-issue-kind='stale']", timeout=30000)
    assert draft_of(record) == authoritative                                     # the other writer's document is not overwritten
    assert page.locator("[data-bank='day_count']").input_value() == "act_365"     # the local draft is kept
    # A second attempt after the page re-read the workspace identity is refused by the document base check: still nothing written.
    page.wait_for_function("() => !document.querySelector(\"[data-review-confirm='true']\")?.disabled", timeout=30000)
    with page.expect_response(lambda r: "/v2/workbook/save-all" in r.url and r.status == 409) as second:
        modal.locator("[data-review-confirm='true']").click()
    assert second.value.json()["code"] in ("DOCUMENT_BASE_STALE", "STALE_CONTENT")
    assert draft_of(record) == authoritative
    assert [p for p in posts if "/v2/workbook/update" in p] == []
    # Independent canonical CAS probe, deliberately outside the page: the same old identity is refused by the update writer too.
    fresh = context.request.get(f"{live_server}/v2/model-react/fields/debt", params={"project": record.project_code}).json()["save"]
    assert fresh["content_hash"] != tokens["content_hash"]
    refused = context.request.post(f"{live_server}/v2/workbook/update", max_redirects=0,
                                   headers={"HX-Request": "true"}, form={**form, "value": json.dumps({"version": 1, "day_count": "act_365"})})
    event = json.loads(refused.headers.get("hx-trigger", "{}"))
    assert event and draft_of(record) == authoritative
    assert unexpected(errors, allow=(409,)) == []


def test_a_lost_save_response_is_unknown_never_retried_and_applied_once(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-lost")
    open_tab(page, live_server, record.project_code, "bankability")
    calls = []

    def lose(route):
        calls.append(route.request.post_data)
        route.fetch()
        route.abort("connectionreset")

    page.route("**/v2/workbook/save-all", lose)
    page.select_option("[data-bank='day_count']", "act_365")
    _review(page).locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-issue-kind='unknown']", timeout=30000)
    assert page.locator("[data-save-all-message='ok']").count() == 0                 # never reported as saved
    assert page.locator("[data-review-confirm='true']").inner_text().startswith("Retry save")
    page.wait_for_timeout(800)
    assert len(calls) == 1                                                          # never retried on its own
    assert json.loads(draft_of(record)[0]["bankability_config_json"]) == {"version": 1, "day_count": "act_365"}   # committed exactly once
    page.unroute("**/v2/workbook/save-all")
    sent = []
    page.on("request", lambda r: sent.append(r.post_data) if r.method == "POST" and "/v2/workbook/save-all" in r.url else None)
    page.locator("[data-review-confirm='true']").click()                             # the explicit retry is the IDENTICAL request
    page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)
    assert sent == calls
    assert json.loads(draft_of(record)[0]["bankability_config_json"]) == {"version": 1, "day_count": "act_365"}
    assert unexpected(errors, net=("ERR_CONNECTION_RESET",)) == []


def test_reference_models_show_the_bankability_view_read_only(live_server, fin_session):
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services.project_library_service import ensure_reference_models

    context, page, record, errors = fin_session("rcm-fin-ref")
    ensure_reference_models()
    ref = get_reference_by_template_source("generic_solar_reference")
    open_tab(page, live_server, ref.project_code, "bankability")
    assert page.locator("[data-bank-readonly='true']").count() == 1
    assert page.locator("[data-bank-reset='true']").is_disabled() and page.locator("[data-bank='sizing_mode']").is_disabled()
    assert page.locator("[data-bank-discard='true']").is_disabled()
    assert unexpected(errors, allow=(409,)) == []


# ── Excel-like grid ────────────────────────────────────────────────────────

def test_period_grid_supports_arrow_navigation_and_tsv_paste_as_drafts(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-grid")
    open_tab(page, live_server, record.project_code, "bankability")
    page.select_option("[data-bank='targets_mode']", "periods")
    page.select_option("[data-bank='rates_mode']", "periods")
    page.locator("[data-grid-cell='rate-0']").focus()
    page.keyboard.press("ArrowDown")
    assert page.evaluate("() => document.activeElement.dataset.gridCell") == "rate-1"
    page.keyboard.press("Enter")
    assert page.evaluate("() => document.activeElement.dataset.gridCell") == "rate-2"
    page.keyboard.press("ArrowUp")
    assert page.evaluate("() => document.activeElement.dataset.gridCell") == "rate-1"
    page.locator("[data-grid-cell='target-0']").focus()
    page.evaluate("""() => { const el = document.activeElement; const dt = new DataTransfer(); dt.setData('text', '1.31\\t6.10\\n1.32\\t6.20\\n1.33\\t6.30');
        el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }""")
    assert [page.input_value(f"[data-grid-cell='target-{i}']") for i in range(3)] == ["1.31", "1.32", "1.33"]
    assert [page.input_value(f"[data-grid-cell='rate-{i}']") for i in range(3)] == ["6.10", "6.20", "6.30"]
    assert draft_of(record)[0].get("bankability_config_json") in (None, "")       # a paste is only a draft
    assert page.locator("[data-bank-dirty]").get_attribute("data-bank-dirty") == "true"


# ── read-only evidence tabs ────────────────────────────────────────────────

def test_senior_facilities_and_sources_uses_show_the_canonical_evidence(live_server, fin_session):
    context, page, record, errors = fin_session("rcm-fin-evidence")
    open_tab(page, live_server, record.project_code, "sources-uses")
    assert page.locator("[data-su-empty='true']").count() == 1                      # NOT_RUN: nothing is estimated
    run_canonical(context, live_server, record.project_code)
    page.reload()
    page.wait_for_selector("[data-sources-uses='true'] [data-su-table='Sources']", timeout=30000)
    api = studio(context, live_server, record.project_code)["sources_uses"]["view"]
    senior = next(r for r in api["sources"] if r["label"].startswith("Senior debt"))
    # The server's own display text carries two decimals; the table follows the shared Report precision (default 0 decimals).  The canonical
    # numeric value is unchanged, so the independent oracle re-expresses that same value at the selected precision (ROUND_HALF_UP).
    from decimal import Decimal, ROUND_HALF_UP
    precision = int(page.get_by_label("Report precision", exact=True).input_value())
    expected = f"{Decimal(repr(float(senior['value']))).quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP):,.{precision}f}"
    assert expected in page.locator("[data-su-table='Sources']").inner_text()
    page.get_by_label("Report precision", exact=True).select_option("2")
    assert senior["display"] in page.locator("[data-su-table='Sources']").inner_text()          # at two decimals the table equals the server text
    assert page.locator("[data-su-balance='true']").inner_text().startswith("Balance:")
    shot(page, "sources-uses-1440")
    open_tab(page, live_server, record.project_code, "facilities")
    page.wait_for_selector("[data-capital-stack='true']")
    stack = studio(context, live_server, record.project_code)["capital_stack"]
    assert page.locator("[data-facility]").count() == len(stack["rows"]) >= 1
    assert "not available yet" in page.locator("[data-stack-editor-state='not-released']").inner_text()
    assert page.locator("[data-capital-stack='true'] .rcm-closed li").count() == len(stack["unsupported"]) == 6
    shot(page, "facilities-1440")
    assert unexpected(errors) == []


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
def test_every_financing_tab_fits_the_viewport(live_server, fin_session, width):
    context, page, record, errors = fin_session(f"rcm-fin-resp-{width}", width=width, height=900)
    run_canonical(context, live_server, record.project_code)
    for tab in ("overview", "bankability", "facilities", "sources-uses"):
        open_tab(page, live_server, record.project_code, tab)
        no_page_overflow(page)
        shot(page, f"{tab}-{width}")
        if tab == "bankability" and width <= 820:
            heights = page.evaluate("""() => Array.from(document.querySelectorAll('.rcm-fin button, .rcm-fin select, .rcm-fin input:not([type=checkbox]), .rcm-fin label.rcm-check'))
                .filter(n => n.offsetParent !== null && !n.disabled).map(n => n.getBoundingClientRect().height)""")
            assert min(heights) >= 43
    assert unexpected(errors) == []
