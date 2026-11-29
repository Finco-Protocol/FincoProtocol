"""FINCO49B — real-Chromium acceptance for C1F-A-1 (import) and P1-OPEX-02 (grid Save) refusals.

Not collected by pytest: executed by the existing mandatory Chromium role (``tests/test_model_workspace_consolidation_browser.py``
imports ``__all__`` and supplies ``browser`` / ``react_enabled``).  No module-level skip lives here.

The browser must (a) show a line-owned CAPEX mapping as blocked with the reason, never as a saveable row, and (b) render the
server's typed grid refusal as a rejection — never as "Saved" — while nothing is persisted and no Run is created.
"""
from __future__ import annotations

import copy
import json

from tests.model_react_wf1_browser_acceptance import make_session
from tests.model_react_wf2_browser_acceptance import history_count, open_workspace

__all__ = (
    "test_f49b_import_shows_line_owned_capex_as_blocked_and_saves_nothing",
    "test_f49b_grid_save_renders_the_typed_line_owned_refusal_not_success",
)
OWNED = "capex.C.grid_connection"
FREE = "opex.lines.om_preventive"
CIT = "tax.assumptions.cit_rate_pct"
CIT_CELL = f"[data-grid-cell='{CIT}']"


def _draft(record):
    from app.persistence.workspace_repository import get_workspace_state
    ws = get_workspace_state(record.user_id, record.project_id)
    return copy.deepcopy(ws.draft_snapshot)


def _csv(*rows):
    return ("Assumption,Value,Unit\n" + "".join(",".join(r) + "\n" for r in rows)).encode("utf-8")


def _open_import(page, base, code):
    page.goto(f"{base}/v2/model-react/{code}#inputs")
    page.reload()
    page.locator("[data-inputs-import] > summary").click()
    page.wait_for_selector("[data-import-workspace='true']", timeout=60000)


def _choose(page, data):
    page.set_input_files("[data-import-file='true']", files=[{"name": "plan.csv", "mimeType": "text/csv", "buffer": data}])
    page.locator("[data-import-upload='true']").click()
    page.wait_for_selector("[data-import-panel='review']", timeout=60000)


def test_f49b_import_shows_line_owned_capex_as_blocked_and_saves_nothing(browser, react_enabled):
    context, page, record, errors = make_session(browser, react_enabled, "f49b-import")
    base = react_enabled
    try:
        before = _draft(record)
        writes = []
        page.on("request", lambda r: writes.append(r.url.rsplit("/", 1)[-1].split("?")[0])
                if r.method == "POST" and "/import/" in r.url else None)
        _open_import(page, base, record.project_code)
        _choose(page, _csv((OWNED, "5000", "kEUR"), (FREE, "40", "kEUR")))

        owned = page.locator(f"[data-import-row][data-import-field='{OWNED}']")
        free = page.locator(f"[data-import-row][data-import-field='{FREE}']")
        assert owned.get_attribute("data-import-status") == "unsupported_for_apply"
        assert free.get_attribute("data-import-status") == "ready"
        assert owned.locator("input[type=checkbox]").is_disabled()                       # a blocked row cannot be selected
        text = owned.inner_text()
        assert "Cannot be imported here" in text and "cost lines" in text.lower()          # visible reason + remedy
        assert _draft(record) == before                                                   # review writes nothing

        page.locator("[data-import-select-ready='true']").click()
        assert "1 selected" in page.locator("[data-import-selected]").inner_text()        # only the valid row
        page.locator("[data-import-confirm='true']").click()
        page.wait_for_selector("[data-import-panel='confirm']", timeout=60000)
        approved = page.locator("[data-import-approved-field]")
        assert approved.count() == 1 and approved.get_attribute("data-import-approved-field") == FREE
        page.locator("[data-import-apply='true']").click()
        page.wait_for_selector("[data-import-result='true']", timeout=60000)
        after = _draft(record)
        changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        assert changed == {"opex_o_and_m_preventive_and_corrective_y1_keur"}              # the line-owned scalar was never written
        assert history_count(context, base, record) == 0                                  # Save never runs the model
        assert writes == ["preview", "confirm", "apply"]
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_f49b_grid_save_renders_the_typed_line_owned_refusal_not_success(browser, react_enabled):
    context, page, record, errors = make_session(browser, react_enabled, "f49b-grid")
    base = react_enabled
    try:
        open_workspace(page, base, record, "inputs")
        page.wait_for_selector(CIT_CELL)
        before = _draft(record)

        def forge(route):
            body = json.loads(route.request.post_data)
            body["cells"] = list(body["cells"]) + [{"field_id": OWNED, "value": "5000"}]
            route.continue_(post_data=json.dumps(body))

        page.route("**/v2/workbook/grid/save", forge)
        page.locator(CIT_CELL).fill("21")
        page.locator("#rx-grid-save").click()
        page.wait_for_selector("[data-save-state='rejected']", timeout=60000)
        assert page.locator("[data-save-state='saved']").count() == 0
        assert "cost lines" in page.locator("main, body").first.inner_text().lower()      # actionable per-cell refusal text
        assert page.locator(CIT_CELL).input_value() == "21"                               # the user's draft is kept
        assert _draft(record) == before                                                   # all-or-none: the valid cell was not saved either
        assert history_count(context, base, record) == 0
    finally:
        context.close()
