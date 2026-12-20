"""FINCO61 — shared browser helpers for the one Save review (header Save changes -> review modal -> single confirmation)."""


def open_review(page):
    """The header button only OPENS the review: no request leaves the page."""
    page.locator("[data-bar-save-all]").click()
    page.wait_for_selector("[data-review-modal='true']", timeout=15000)
    return page.locator("[data-review-modal='true']")


def save_via_review(page):
    """Open the review and press its single confirmation (the one atomic Save All request)."""
    modal = open_review(page)
    modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)      # a committed Save closes the review
    return modal


def assert_review_cannot_save(page, separate_key=None):
    """The review opens (no request) but its single confirmation stays disabled; a separately-saved editor is listed there."""
    from playwright.sync_api import expect
    modal = open_review(page)
    expect(modal.locator("[data-review-confirm='true']")).to_be_disabled()
    if separate_key:
        assert modal.locator(f"[data-review-separate='true'] [data-separate-key='{separate_key}']").count() == 1
    modal.locator("[data-review-cancel='true']").click()


def fin_group(page, group):
    """FINCO61: Financing is ONE Inputs page; its groups (senior / equity) are sections, not tabs. This replaces a tab click: it only brings the group into view."""
    page.wait_for_selector(f"[data-fin-group='{group}']", timeout=30000)
    page.locator(f"[data-fin-group='{group}']").scroll_into_view_if_needed()


def open_sponsor_valuation(page):
    """The existing typed sponsor valuation and timing settings are disclosed only on demand."""
    disclosure = page.locator("details[data-fin-target='valuation-policy']")
    disclosure.wait_for(timeout=30000)
    if disclosure.get_attribute("open") is None:
        disclosure.locator("> summary").click()


def open_advanced_lender_settings(page):
    disclosure = page.locator("details[data-financing-advanced]")
    disclosure.wait_for(timeout=30000)
    if disclosure.get_attribute("open") is None:
        disclosure.locator("> summary").click()


def assert_two_card_financing_layout(page, width):
    # Read both cards in the same browser task. Separate bounding_box() calls
    # can straddle asynchronous Financing hydration or scroll anchoring and
    # compare coordinates from different layouts rather than one actual frame.
    senior, sponsor = page.locator("[data-financing-basic]").evaluate("""grid => {
        const measure = group => {
            const card = grid.querySelector('[data-fin-group="' + group + '"]');
            if (!card || !card.getClientRects().length) return null;
            const {x, y, width, height} = card.getBoundingClientRect();
            return {x, y, width, height};
        };
        return [measure("senior"), measure("equity")];
    }""")
    assert senior and sponsor, "both Basic financing cards must be rendered"
    assert all(box["width"] > 0 and box["height"] > 0 for box in (senior, sponsor))
    if width >= 1200:
        assert abs(senior["y"] - sponsor["y"]) <= 2
        assert sponsor["x"] >= senior["x"] + senior["width"], "the two cards should sit side by side, with no overlap"
    else:
        assert sponsor["y"] >= senior["y"] + senior["height"], "the Sponsor card should follow Senior at narrow widths"
    assert all(0 <= box["x"] and box["x"] + box["width"] <= width + 1 for box in (senior, sponsor))

def fin_output(page, section="overview"):
    """FINCO61: Sources & Uses / term sheet / Run compare are read-only Debt overview sections (opened here)."""
    page.evaluate("() => { location.hash = '#debt-metrics'; }")
    page.wait_for_selector("[data-debt-metrics='true'], [data-dm-empty]", timeout=30000)
    if section != "overview":
        page.locator(f"[data-dm-section='{section}'] > summary").click()


def editable_debt_field(page, context, base, record):
    """FINCO61: the first numeric, bound `debt` field that the one Financing page renders as an editable input -> (field payload, input locator)."""
    import re
    from tests.model_react_wf2_browser_acceptance import fields
    for f in fields(context, base, record, "debt"):
        if (f["binding_label"] == "bound" and f["field_type"] in ("float", "keur", "mw", "mwh", "pct", "years", "int", "months")
                and f.get("value") not in (None, "") and re.fullmatch(r"[+-]?\d+(\.\d+)?", str(f["value"]))):
            loc = page.locator(f"[data-financing-editing] input[data-field-id='{f['field_id']}']")
            if loc.count() == 1:
                return f, loc
    raise AssertionError("no editable numeric debt input on the Financing page")


def sheet_numeric_fields(page, context, base, record, sheet="project_setup", n=1):
    """FINCO61: numeric, bound fields whose single editable control is the compact sheet row (a field the canonical grid shows is edited
    there instead, so it is never repeated in the sheet).  Returns `n` field payloads (waits for the compact rows to load)."""
    import re
    from tests.model_react_wf2_browser_acceptance import field_input_id, fields
    page.wait_for_selector(f"[data-sheet-editor='{sheet}'] .wfx-row", timeout=30000)
    picked = []
    for f in fields(context, base, record, sheet):
        if (f["binding_label"] == "bound" and f["field_type"] in ("float", "keur", "mw", "mwh", "pct", "years", "int", "months")
                and f.get("value") not in (None, "") and re.fullmatch(r"[+-]?\d+(\.\d+)?", str(f["value"]))
                and page.locator(f"input#{field_input_id(sheet, f['field_id'])}").count() == 1):
            picked.append(f)
            if len(picked) == n:
                return picked
    raise AssertionError(f"fewer than {n} numeric compact-row fields in {sheet}: {[p['field_id'] for p in picked]}")


def open_coinvestors(page):
    """B1: the co-investor agreement (its own versioned Save) is a collapsed section of the Equity group; open it before editing it.
    A no-op where the section is not rendered (e.g. a read-only historical view)."""
    page.wait_for_selector("[data-investors-panel='true'], [data-investors-state]", timeout=30000)
    section = page.locator("details[data-fin-target='investors']")
    if section.count() == 1 and section.get_attribute("open") is None:
        section.locator("> summary").click()


def open_last_run(page):
    """B1: Last Run evidence is a read-only output, collapsed by default on the Financing page; open it before reading it."""
    section = page.locator("details[data-fin-lastrun='true']")
    section.wait_for(state="attached", timeout=30000)
    if section.get_attribute("open") is None:
        section.locator("> summary").click()
    expect_open = section.get_attribute("open")
    assert expect_open is not None
