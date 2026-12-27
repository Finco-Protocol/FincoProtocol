"""The two earlier files calculate the last Run again. They are given out only when all they calculate is what the Run stored."""
from __future__ import annotations

import csv
import io
import json

import pytest
from openpyxl import load_workbook

from app.persistence.db import get_connection
from app.services import last_run_match as M
from app.services.export_service import build_institutional_workbook_export, build_runtime_summary_csv_export
from tests.test_finco53_bess_creator_lifecycle import released  # noqa: F401
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_model_financing_f2 import run

CSV, XLSX = build_runtime_summary_csv_export, build_institutional_workbook_export
OWNER = "decision-user"


def export(build, record):
    return build(record.template_source, safe_project=record.project_code, project_record=record, user_id=OWNER)


def column(record, name, value=None):
    """The stored text of one column of the last Run; written when a value is given."""
    with get_connection() as con:
        if value is not None:
            con.execute(f"UPDATE workspace_states SET {name}=? WHERE project_id=?", (value, record.project_id))
            con.commit()
        return con.execute(f"SELECT {name} FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone()[0]


def refused(build, record, code):
    reply = export(build, record)
    assert reply.status_code == 400 and code in reply.error_content and "Run History" in reply.error_content and reply.bytes_data is None, (code, reply.error_content)
    return reply.error_content


@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_an_unchanged_run_of_every_technology_is_exported(env, kind):  # noqa: F811
    record = env.create(kind)
    run(env, record)
    for build in (CSV, XLSX):
        reply = export(build, record)
        assert reply.status_code == 200 and reply.bytes_data, reply.error_content


def test_each_figure_of_the_csv_is_compared_and_a_missing_one_is_not_waved_through(env):  # noqa: F811
    record = env.create("solar")
    run(env, record)
    rows = list(csv.DictReader(io.StringIO(export(CSV, record).bytes_data.decode())))

    def is_number(text):
        try:
            return float(text) is not None
        except ValueError:
            return False
    assert {row["metric"] for row in rows if is_number(row["value"])} <= set(M.HEADLINE)            # nothing in the file is left out of the check
    true = column(record, "last_runtime_summary_json")
    stored = json.loads(true)
    for key in M.HEADLINE:
        for change, code in (({**stored, key: stored[key] * (1 + 1e-6) if stored[key] else 1.0}, "LAST_RUN_FIGURES_DIFFER"), ({**stored, key: None}, "LAST_RUN_FIGURES_DIFFER"),
                             ({k: v for k, v in stored.items() if k != key}, "LAST_RUN_NOT_VERIFIED")):
            column(record, "last_runtime_summary_json", json.dumps(change))
            assert key in refused(CSV, record, code)
    column(record, "last_runtime_summary_json", "{}")                                             # a Run from before figures were stored
    refused(CSV, record, "LAST_RUN_NOT_VERIFIED")
    refused(XLSX, record, "LAST_RUN_NOT_VERIFIED")
    column(record, "last_runtime_summary_json", true)
    assert export(CSV, record).status_code == 200


def test_the_workbook_is_refused_when_only_one_period_of_one_table_differs(env):  # noqa: F811
    """The nine headline figures are the same in every case here."""
    record = env.create("solar")
    run(env, record)
    for table, path in (("financial_statements", ("pnl", "periods", 3)), ("financial_statements", ("balance_sheet", "periods", 5)),
                        ("financial_statements", ("pf_cash_waterfall", "periods", 4)), ("debt_schedule", ("periods", 4)),
                        ("tax_schedule", ("periods", 4)), ("distribution_schedule", ("periods", 4)), ("sponsor_schedule", ())):
        name = f"last_{table}_json"
        true = column(record, name)
        changed = json.loads(true)
        at = changed
        for step in path[:-1]:
            at = at[step]
        last = path[-1] if path else None
        if last is None or isinstance(at[last], dict):                                              # the first amount found below this place
            at = at if last is None else at[last]
            at, last = next(iter(_amounts(at)))
        assert isinstance(at[last], (int, float)), (table, path)
        at[last] += 0.01
        column(record, name, json.dumps(changed))
        assert table in refused(XLSX, record, "LAST_RUN_FIGURES_DIFFER")
        assert export(CSV, record).status_code == 200                                              # the CSV holds none of these
        column(record, name, "{}")
        assert table in refused(XLSX, record, "LAST_RUN_NOT_VERIFIED")
        column(record, name, true)
    assert export(XLSX, record).status_code == 200


def _amounts(value):
    if isinstance(value, dict):
        for key, found in value.items():
            if isinstance(found, float):
                yield value, key
            else:
                yield from _amounts(found)
    elif isinstance(value, list):
        for found in value:
            yield from _amounts(found)


def test_every_calculated_number_of_the_workbook_is_one_that_was_compared(env):  # noqa: F811
    """So that a figure added to the workbook later is not exported outside the check."""
    record = env.create("wind")
    run(env, record)
    known = set()
    for name in ("runtime_summary", *M.TABLES):
        known |= {round(abs(at[key]), 2) for at, key in _amounts(json.loads(column(record, f"last_{name}_json")))} | {0.0}
    book = load_workbook(io.BytesIO(export(XLSX, record).bytes_data), data_only=True)
    for title in ("Runtime Summary", "Revenue", "Senior Debt", "SHL", "Tax", "P&L", "Cash Flow", "Balance Sheet", "Returns", "Reconciliation"):
        sheet, seen = book[title], 0
        for row in sheet.iter_rows(min_col=2):
            cells = [c.value for c in row if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)
                     and not (isinstance(c.value, int) and 2000 <= c.value <= 2100)]                 # a year is no figure
            if len(cells) < 10:                                                                   # single figures: inputs, and the headline ones above
                continue
            if sheet.cell(row=row[0].row, column=1).value == "SHL Opening Balance":                 # the first one is an input, and says so
                cells = cells[1:]
            total = round(sum(cells[:-1]), 1) == round(cells[-1], 1)
            seen += 1
            assert not [v for v in (cells[:-1] if total else cells) if round(abs(v), 2) not in known], (title, sheet.cell(row=row[0].row, column=1).value)
        assert seen or title in ("Runtime Summary", "Returns", "Reconciliation", "Revenue", "Senior Debt"), title


def test_a_battery_run_is_exported_and_checked_too(released):  # noqa: F811
    from app.persistence.projects_repository import get_project_by_code
    from tests.bess_run_confirmation import run_storage
    from tests.test_finco53_bess_creator_lifecycle import BASE, _projection, _save, _shorten
    client = released.client
    options = client.get(f"{BASE}/options").json()
    created = client.post(f"{BASE}/create", json={"request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": "Battery", "technology": "storage",
                                                  "country": "XC", "capacity_mw": 10.0, "acknowledge_preview": True}).json()
    record = get_project_by_code(OWNER, created["project"]["code"])
    _shorten(released, record)
    plan = _projection(released, record)
    assert _save(released, record, plan["contract"], plan).status_code == 303
    run_storage(released, record)
    for build in (CSV, XLSX):
        reply = export(build, record)
        assert reply.status_code == 200 and reply.bytes_data, reply.error_content
    column(record, "last_tax_schedule_json", "{}")
    refused(XLSX, record, "LAST_RUN_NOT_VERIFIED")
