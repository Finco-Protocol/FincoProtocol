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
    return modal


def assert_review_cannot_save(page, separate_key=None):
    """The review opens (no request) but its single confirmation stays disabled; a separately-saved editor is listed there."""
    from playwright.sync_api import expect
    modal = open_review(page)
    expect(modal.locator("[data-review-confirm='true']")).to_be_disabled()
    if separate_key:
        assert modal.locator(f"[data-review-separate='true'] [data-separate-key='{separate_key}']").count() == 1
    modal.locator("[data-review-cancel='true']").click()
