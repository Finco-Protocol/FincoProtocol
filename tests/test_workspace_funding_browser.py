"""B1c: the Funding page of the new workspace in real Chromium. Every saved value is read back from the server."""
from __future__ import annotations

import json
import os
import re

import pytest
from playwright.sync_api import expect

from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status, stored  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import api, runs

ROW = "[data-funding-source='%s']"


def owners(record):
    raw = stored(record).get("equity_shl_config_json") or ""
    return json.loads(raw) if raw else None


def term(page, name):
    return page.locator(f"[data-eqshl-field='{name}']")


def save(page):
    page.locator("[data-frame-save]").click()
    status(page, "Saved.")


def shot(page, name):
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/{name}.png", full_page=True)


def funding(page):
    go(page, "funding")
    page.wait_for_selector("[data-who-pays-editor]")
    page.wait_for_selector("[data-funding-sources]:not([data-funding-sources='UNKNOWN'])")


def amount(page, key):
    text = page.locator(ROW % key + " td.num").inner_text().replace(",", "").replace("\u202f", "")
    return None if text.strip() == "—" else float(text)


def test_one_question_decides_who_pays_and_the_loan_keeps_its_terms(opened, live_server):  # noqa: F811
    context, page, record = opened()
    page.set_default_timeout(20000)
    funding(page)
    assert page.locator("[data-funding-no-run]").count() == 1 and amount(page, "senior") is None     # not run is not zero
    assert page.locator(ROW % "senior").inner_text().find("at most 75 %") > 0
    assert page.locator(ROW % "unavailable").inner_text().find("Not available yet") > 0
    term(page, "annual_coupon_pct").fill("7.25")
    term(page, "share_capital_keur").fill("600")
    save(page)
    first = owners(record)
    assert first["shl"]["annual_coupon_pct"] == 7.25 and first["share_capital_keur"] == 600.0

    page.locator("[data-frame-save-run]").click() if page.locator("[data-frame-save-run]").is_enabled() else page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    funding(page)
    expect(page.locator(ROW % "need" + " td.num")).not_to_have_text("—", timeout=20000)
    expect(page.locator(ROW % "capital" + " td.num")).not_to_have_text("—", timeout=20000)         # the owners' amounts come with a second read
    shot(page, "funding-loan")
    need, total = amount(page, "need"), amount(page, "total")
    parts = [amount(page, k) for k in ("senior", "capital", "premium", "other", "rest", "shl")]
    assert need and abs(need - total) < 0.2 and all(p is not None for p in parts) and abs(sum(parts) - need) <= 3      # shown in whole k€
    studio = api(context, live_server, f"/v2/model-react/financing/studio?project={record.project_code}")
    rows = studio["sources_uses"]["view"]["construction_rows"]
    gaps = [abs(f["value"]) for r in rows for f in r["fields"] if f["component_key"] == "sources_uses_difference_keur"]
    assert len(gaps) == len(rows) >= 2 and max(gaps) < 1e-6                              # money equals need on every date
    loan = parts[5]
    assert loan > 0 and parts[4] == 0
    shot(page, "funding-loan")

    page.locator("[data-who-pays='CAPITAL']").check()
    expect(page.locator(ROW % "shl")).to_contain_text("Its terms are kept")
    expect(page.locator(ROW % "rest")).to_contain_text("Pays the rest")
    assert page.get_by_text("cannot be restored").count() == 0
    save(page)
    capital = owners(record)
    assert capital["shl"] is None and capital["kept_shl"] == first["shl"] and "remainder_payer" not in capital

    page.locator("[data-who-pays='NOBODY']").check()
    save(page)
    assert owners(record)["remainder_payer"] == "NOBODY" and owners(record)["kept_shl"] == first["shl"]
    before = len(runs(context, live_server, record))
    page.locator("[data-frame-run]").click()
    page.wait_for_selector("[data-run-failure]")
    told = page.locator("[data-run-failure]").inner_text()
    shot(page, "funding-nobody")
    missing = float(re.search(r"([\d,]+\.\d) k(?:€|EUR) is missing", told).group(1).replace(",", ""))
    assert missing == pytest.approx(loan, rel=0.05) and missing > 0                    # building interest differs slightly without the loan
    assert "FUNDING_GAP" not in told.split("Details for support")[0]
    assert len(runs(context, live_server, record)) == before
    assert page.locator("[data-run-failure-links] a").all_inner_texts() == ["Open Funding"] and page.locator(".wsf-notes .rx-status").count() == 0

    page.reload()
    funding(page)
    assert page.locator("[data-who-pays='NOBODY']").is_checked()
    page.locator("[data-who-pays='LOAN']").check()
    assert term(page, "annual_coupon_pct").input_value() == "7.25"
    save(page)
    assert owners(record) == first


def test_the_owners_amounts_are_never_those_of_an_earlier_run(opened, live_server):  # noqa: F811
    """The totals and the owners' amounts are two reads. While the second one is on its way, the amounts of the run before must not stand in."""
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    late, hold = [], [False]
    page.route("**/financing/equity-shl**", lambda route: late.append(route) if hold[0] else route.continue_())
    keys = ("capital", "premium", "other", "rest")
    funding(page)
    for capital in (600.0, 900.0):
        term(page, "share_capital_keur").fill(f"{capital:.0f}")
        save(page)
        expect(page.locator("[data-frame-run]")).to_be_enabled()
        page.wait_for_load_state("networkidle")
        loan = amount(page, "shl")
        hold[0] = True
        page.locator("[data-frame-run]").click()
        status(page, "Results are up to date", 90000)
        page.wait_for_selector("[data-funding-owners-pending]")
        assert amount(page, "need") > 0 and amount(page, "shl") not in (None, loan) and [amount(page, k) for k in keys] == [None] * 4
        hold[0] = False
        for route in late:
            route.continue_()
        late.clear()
        expect(page.locator(ROW % "capital" + " td.num")).to_have_text(f"{capital:.0f}")
        assert page.locator("[data-funding-owners-pending]").count() == 0
        assert abs(sum(amount(page, k) for k in ("senior", "shl", *keys)) - amount(page, "need")) <= 3


def test_money_above_the_need_is_refused_and_missing_interest_is_named(opened, live_server):  # noqa: F811
    _context, page, record = opened()
    page.set_default_timeout(20000)
    funding(page)
    before = owners(record)
    term(page, "share_capital_keur").fill("900000")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    told = page.locator("[data-save-report='refused']").inner_text()
    assert "more than" in told and "EQUITY_SHL" not in told.split("Details for support")[0]
    assert owners(record) == before
    page.locator("[data-eqshl-discard]").click()
    term(page, "annual_coupon_pct").fill("")
    assert page.locator("[data-eqshl-problems]").inner_text()
    page.locator("[data-frame-save]").click()
    assert owners(record) == before


def test_the_page_is_accessible_and_fits_a_phone(opened):  # noqa: F811
    _context, page, _record = opened()
    funding(page)
    page.evaluate("document.querySelectorAll('.wsf-page details').forEach((d) => { d.open = true })")
    assert axe_violations(page) == []
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".wsf-more > summary").click()
    box = page.locator(".wsf-menu").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    page.locator(".wsf-more > summary").click()
    wide = page.evaluate("""() => { const held = (e) => { for (let p = e.parentElement; p; p = p.parentElement) if (getComputedStyle(p).overflowX !== 'visible') return true; return false; };
      return [...document.querySelectorAll('body *')].filter((e) => e.getBoundingClientRect().right > innerWidth + 1 && !held(e)).slice(0, 8).map((e) => e.tagName + '.' + e.className); }""")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), wide
    page.add_style_tag(content="* { font-family: 'DejaVu Sans' !important }")      # a wide font, as on some computers
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    shot(page, "funding-phone")
