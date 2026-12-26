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
        assert "All capital of the owners" in page.locator(ROW % "equity").inner_text()               # one amount of the run itself, named as what it is
        assert abs(sum(amount(page, k) for k in ("senior", "shl", "equity")) - amount(page, "need")) <= 3
        hold[0] = False
        for route in late:
            route.continue_()
        late.clear()
        expect(page.locator(ROW % "capital" + " td.num")).to_have_text(f"{capital:.0f}")
        assert page.locator("[data-funding-owners-pending]").count() == 0 and page.locator(ROW % "equity").count() == 0
        assert abs(sum(amount(page, k) for k in ("senior", "shl", *keys)) - amount(page, "need")) <= 3


def test_other_reads_that_fail_and_a_look_at_a_past_run_leave_the_sources_true(opened, live_server):  # noqa: F811
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    funding(page)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    expect(page.locator(ROW % "capital" + " td.num")).not_to_have_text("—")
    keys = ("need", "senior", "shl", "capital", "premium", "other", "rest")
    shown, table = {k: amount(page, k) for k in keys}, page.locator("[data-funding-sources]")
    text, say = table.inner_text(), page.locator("[data-funding-owners-pending]")
    down = lambda route: route.fulfill(status=503, json={"ok": False, "code": "UNAVAILABLE", "message": "no"})  # noqa: E731

    page.locator("[data-inv-history-id]").first.evaluate("(b) => { for (let d = b.closest('details'); d; d = d.parentElement?.closest('details')) d.open = true; b.click(); }")
    page.wait_for_selector("text=Read-only historical Run")
    assert table.inner_text() == text and say.count() == 0                                   # looking at a past run says nothing new about the last one

    # a past run that cannot be read: the last run stays, and there is a way back
    page.reload()
    funding(page)
    expect(page.locator(ROW % "capital" + " td.num")).not_to_have_text("—")
    page.route("**/investors/agreement?**history_id=**", down)
    page.locator("[data-inv-history-id]").first.evaluate("(b) => { for (let d = b.closest('details'); d; d = d.parentElement?.closest('details')) d.open = true; b.click(); }")
    back = page.get_by_role("button", name="Back to the last run")
    back.wait_for()
    expect(say).to_have_count(0)
    assert table.inner_text() == text and say.count() == 0
    with page.expect_response(lambda reply: "/financing/equity-shl" in reply.url, timeout=90000):
        page.locator("[data-frame-run]").click()                                             # a run made now is read, although the past one still is not
    status(page, "Results are up to date", 90000)
    page.wait_for_load_state("networkidle")
    expect(page.locator(ROW % "capital" + " td.num")).to_have_text(f"{shown['capital']:.0f}", timeout=20000)
    assert back.count() == 1 and say.count() == 0
    page.unroute_all(behavior="wait")
    back.click()
    page.wait_for_selector("[data-who-pays-editor]")

    page.route("**/model-react/investors/agreement**", down)                                          # without this read the owners' terms are not asked for at all
    page.reload()
    go(page, "funding")
    expect(say).to_have_attribute("data-funding-owners-pending", "failed")
    page.unroute_all(behavior="wait")
    say.get_by_role("button", name="Load again").click()
    expect(page.locator(ROW % "capital")).to_contain_text("Fixed amount")
    assert {k: amount(page, k) for k in keys} == shown and say.count() == 0

    term(page, "share_capital_keur").fill("700")
    save(page)
    expect(page.locator("[data-frame-run]")).to_be_enabled()
    page.route("**/financing/studio**", down)                                                # the totals of the new run cannot be read
    page.locator("[data-frame-run]").click()
    page.wait_for_selector(".wsf-alert[role='alert']", timeout=90000)
    page.wait_for_timeout(1500)
    assert "still loading" not in table.inner_text()
    page.unroute_all(behavior="wait")
    if say.count():
        say.get_by_role("button", name="Load again").click()
    else:
        page.reload()
        go(page, "funding")
    expect(page.locator(ROW % "capital" + " td.num")).to_have_text("700")


def test_the_first_run_whose_totals_cannot_be_read_is_not_denied(opened, live_server):  # noqa: F811
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    funding(page)
    page.route("**/financing/studio**", lambda route: route.fulfill(status=503, json={"ok": False, "code": "UNAVAILABLE", "message": "no"}))
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    unread = page.locator("[data-funding-unread]")
    unread.wait_for()
    assert "Amounts appear after a run" not in page.locator("[data-funding-sources]").inner_text()
    page.unroute_all(behavior="wait")
    unread.get_by_role("button", name="Load again").click()
    expect(page.locator(ROW % "need" + " td.num")).not_to_have_text("—")
    assert unread.count() == 0


def test_a_new_run_is_read_also_while_a_past_run_is_open(opened, live_server):  # noqa: F811
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    funding(page)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    expect(page.locator(ROW % "capital" + " td.num")).to_have_text("500")
    term(page, "share_capital_keur").fill("700")
    save(page)
    expect(page.locator("[data-frame-run]")).to_be_enabled()
    page.locator("[data-inv-history-id]").first.evaluate("(b) => { for (let d = b.closest('details'); d; d = d.parentElement?.closest('details')) d.open = true; b.click(); }")
    page.wait_for_selector("text=Read-only historical Run")
    page.locator("[data-frame-run]").click()
    expect(page.locator(ROW % "capital" + " td.num")).to_have_text("700", timeout=90000)
    expect(page.locator("[data-funding-owners-pending]")).to_have_count(0)


def test_capital_above_the_cost_lines_is_named_on_the_page(opened, live_server):  # noqa: F811
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    funding(page)
    assert page.locator("[data-eqshl-run-note]").count() == 0
    page.route("**/financing/equity-shl**", lambda route: (lambda d: (d["equity_shl"].update(run_note="A run uses the lines"), route.fulfill(json=d)))(route.fetch().json()))
    page.reload()
    funding(page)
    assert "A run uses the lines" in page.locator("[data-eqshl-run-note]").inner_text()


def test_a_late_answer_for_the_scenario_before_is_not_shown_for_the_one_in_use(opened, live_server):  # noqa: F811
    """The owners' terms of one scenario are still on their way when the base case comes back into use. They arrive last and change nothing."""
    _context, page, _record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    page.locator("#wf-new-scenario").fill("More capital")
    page.locator("button[aria-label='Create scenario']").click()
    page.wait_for_selector("[data-scenario-column='More capital']")
    late, hold = [], [True]

    def reply(route):
        if hold[0]:
            return late.append((route, route.fetch().json()))
        return route.continue_()
    page.route("**/financing/equity-shl**", reply)
    page.reload()
    go(page, "funding")
    page.wait_for_function("() => document.querySelector('.wsf-page')?.innerText.includes('Loading')")
    for _ in range(50):
        if late:
            break
        page.wait_for_timeout(100)
    assert late                                                                              # the read for the scenario waits
    hold[0] = False
    go(page, "scenarios")
    page.locator("button[aria-label='Use scenario UX02 browser']").click()
    page.wait_for_function("() => document.querySelector(\"[data-scenario-column='Base']\")?.textContent.includes('in use')")
    funding(page)
    now = term(page, "share_capital_keur").input_value()
    for route, document in late:
        old = re.sub(r'("share_capital_keur": )("?)[0-9.]+', r"\g<1>\g<2>7777", json.dumps(document))
        assert "7777" in old
        try:
            route.fulfill(body=old, content_type="application/json")
        except Exception:                                                                    # the page may have dropped the read itself
            pass
    page.wait_for_timeout(500)
    assert term(page, "share_capital_keur").input_value() == now and "7777" not in page.locator(".wsf-page").inner_text().replace(",", "")


def test_a_missing_split_of_the_owners_capital_says_why_and_can_be_loaded_again(opened, live_server):  # noqa: F811
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    funding(page)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    expect(page.locator(ROW % "capital" + " td.num")).not_to_have_text("—")
    shown = {k: amount(page, k) for k in ("need", "senior", "shl", "capital", "premium", "other", "rest")}
    together = sum(shown[k] for k in ("capital", "premium", "other", "rest"))
    say = page.locator("[data-funding-owners-pending]")

    def answer(change):
        """The second read of the page, answered with ``change`` applied to the real document."""
        def reply(route):
            if change is None:
                return route.fulfill(status=503, json={"ok": False, "code": "UNAVAILABLE", "message": "no"})
            document = route.fetch().json()
            change(document["equity_shl"])
            return route.fulfill(json=document)
        page.unroute_all(behavior="wait")
        page.route("**/financing/equity-shl**", reply)

    def again():
        page.reload()
        go(page, "funding")
        expect(page.locator(ROW % "need" + " td.num")).not_to_have_text("—")

    for state, change, retry in (
            ("not-stored", lambda d: d["last_run"].update(run_snapshot_id=None), 0), ("not-stored", lambda d: d["last_run"].update(terms_persisted=False), 0),
            ("other-run", lambda d: d["last_run"].update(run_snapshot_id="another"), 1), ("failed", None, 1), ("invalid", lambda d: d.update(parse_error="x"), 0)):
        answer(change)
        again()
        expect(say).to_have_attribute("data-funding-owners-pending", state)
        assert say.locator("button").count() == retry and "oading" not in page.locator("[data-funding-sources]").inner_text()
        row = "capital" if state in ("failed", "invalid") else "equity"                              # without the terms there is one row for all of it
        assert "All capital of the owners" in page.locator(ROW % row).inner_text()
        assert amount(page, row) == pytest.approx(together, abs=2) and amount(page, "shl") == shown["shl"] and amount(page, "need") == shown["need"]

    answer(None)
    again()
    expect(say).to_have_attribute("data-funding-owners-pending", "failed")
    page.unroute_all(behavior="wait")
    say.get_by_role("button", name="Load again").click()
    expect(page.locator(ROW % "capital")).to_contain_text("Fixed amount")
    assert {k: amount(page, k) for k in shown} == shown and say.count() == 0


@pytest.mark.parametrize("kind", ["data_center", "ev_charging"])
def test_a_project_without_owners_terms_shows_every_source_of_its_run(opened, kind):  # noqa: F811
    """The shareholder loan was not listed, so the sources did not reach their own total, and the page said "Loading" for ever."""
    _context, page, _record = opened(kind)
    page.set_default_timeout(20000)
    go(page, "funding")
    page.wait_for_selector("[data-funding-sources='FIXED']")
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    expect(page.locator(ROW % "need" + " td.num")).not_to_have_text("—")
    assert amount(page, "shl") > 0 and abs(sum(amount(page, k) for k in ("senior", "capital", "shl")) - amount(page, "total")) <= 2
    text = page.locator("[data-funding-sources]").inner_text()
    assert "oading" not in text and "Solar and wind" not in text and "All capital of the owners" in text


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


def test_with_two_senior_loans_the_page_says_that_capital_pays_the_rest(opened, live_server):  # noqa: F811
    """The run took the rest from share capital, while the page said that the shareholder loan pays it and share capital is not used."""
    from app.persistence.db import get_connection
    from app.workbook.input_set import ProjectInputSet
    from tests.test_model_financing_f3_workspace import collection_for_inputs, state
    _context, page, record = opened()
    page.set_default_timeout(20000)
    funding(page)
    assert "Pays the rest" in page.locator(ROW % "shl").inner_text() and page.locator("[data-pair-owners]").count() == 0
    draft = dict(stored(record))
    draft["financing_instruments_json"] = state(active=True, collection=collection_for_inputs(ProjectInputSet.from_snapshot(draft).to_projectinputs()))
    with get_connection() as con:
        con.execute("UPDATE workspace_states SET draft_snapshot_json=?, saved_snapshot_json=? WHERE project_id=?",
                    (json.dumps(draft), json.dumps(draft), record.project_id))
        con.commit()
    page.reload()
    funding(page)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    expect(page.locator(ROW % "need" + " td.num")).not_to_have_text("—")
    text = lambda key: page.locator(ROW % key).inner_text()   # noqa: E731
    assert "Two senior loans" in text("senior") and "Two loans with fixed amounts" in text("senior") and amount(page, "senior") > 0
    assert "Pays the rest" in text("rest") and amount(page, "rest") > 0
    assert "Not used with two senior loans" in text("shl") and amount(page, "shl") == 0
    assert "Mezzanine loan" in text("unavailable") and "Second loan" not in page.locator("[data-funding-sources]").inner_text()
    assert page.locator("[data-pair-owners]").count() == 1
    assert sum(amount(page, k) for k in ("senior", "capital", "premium", "other", "rest", "shl")) == pytest.approx(amount(page, "total"), abs=3)


def test_terms_that_cannot_be_read_again_are_not_shown_as_the_present_ones(opened, live_server):  # noqa: F811
    """A later read failed: the terms of the read before stayed on the page as if they were current."""
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    funding(page)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    expect(page.locator(ROW % "need" + " td.num")).not_to_have_text("—")
    before = {k: amount(page, k) for k in ("capital", "rest", "shl", "need")}
    old = page.locator("[data-funding-owners-old]")
    assert old.count() == 0
    page.route("**/financing/equity-shl**", lambda route: route.fulfill(status=503, json={"ok": False, "code": "UNAVAILABLE", "message": "no"}))
    term_of_project = page.locator("[data-frame-run]")
    term_of_project.click()                                              # a new run asks for everything again
    expect(old).to_contain_text("may have changed")
    assert "Fixed amount" in page.locator(ROW % "capital").inner_text() and amount(page, "need") == before["need"]
    page.unroute_all(behavior="wait")
    page.locator("[data-funding-sources]").get_by_role("button", name="Load again").click()
    expect(old).to_have_count(0)
    expect(page.locator(ROW % "capital" + " td.num")).not_to_have_text("—")
    assert {k: amount(page, k) for k in before} == before
