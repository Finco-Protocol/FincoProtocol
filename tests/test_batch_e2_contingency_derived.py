"""Batch E (E2) — the derived CAPEX contingency (C.13) amount is shown from the canonical authority and reconciles to the Run.

Synthetic reference-seeded Solar. Before: the grid showed the typed percentage but its saved total (8,250 kEUR) silently omitted the derived
contingency the Run adds (Run base CAPEX 8,662.5 kEUR at 5 %). Proven here, with arithmetic done by hand (not by the code under test):

* basis = sum of the saved ACTIVE totals of the eligible groups (never C.13 itself, never the derived C.17 / C.18, never an inactive line);
* amount = pct x basis (5 % x 8,250 = 412.5); all-in = 8,662.5 and equals the Run's ``base_project_capex_keur``;
* unset percentage (reference rule) shows no derived amount and no all-in total (never a guessed zero), a 0 % is an explicit 0;
* the preview is read-only, follows a saved amount change, ignores a deactivated line, and a stale/forged write changes nothing.
"""
from __future__ import annotations

import pytest

from tests.test_pr394_staging_corrections_v1 import costlines, env, history, run_json  # noqa: F401


def _derived(env, record):
    return costlines(env, record, "capex")["contingency"]["derived"]


def _set_pct(env, record, pct, *, kind="capex"):
    payload = costlines(env, record, kind)
    body = {"project": record.project_code, "kind": kind, "csrf_token": payload["save"]["contingency"]["csrf_token"],
            "content_hash": payload["save"]["content_hash"], "workbook_version": payload["save"]["workbook_version"]}
    if pct is None:
        body["clear"] = True
    else:
        body["contingency_pct"] = pct
    return env.client.post("/v2/model-react/costlines/contingency", json=body)


def _run_base_capex(env, record):
    from app.persistence.run_history_repository import get_run_history
    assert run_json(env, record).json()["outcome"] == "COMMITTED"
    entry = get_run_history(record.user_id, record.project_id)[0]
    return entry.runtime_summary["financing_evidence"]["sources_uses"]["base_project_capex_keur"]


def test_unset_percentage_shows_no_derived_amount_and_never_a_guessed_zero(env):
    record = env.create("solar")
    derived = _derived(env, record)
    assert derived["mode"] == "reference_amount" and derived["all_in_total_keur"] is None
    assert derived["basis_keur"] == pytest.approx(8250.0)               # 750+5000+500+1250+750 (hand-added from the grid groups)


def test_five_percent_is_412_5_on_8250_and_the_all_in_total_equals_the_run(env):
    record = env.create("solar")
    assert _set_pct(env, record, 5).status_code == 200
    derived = _derived(env, record)
    assert derived == {"mode": "percentage", "basis_keur": pytest.approx(8250.0), "amount_keur": pytest.approx(412.5),
                       "all_in_total_keur": pytest.approx(8662.5)}
    assert costlines(env, record, "capex")["projection"]["saved_total_keur"] == pytest.approx(8250.0)   # the lines themselves are unchanged
    assert _run_base_capex(env, record) == pytest.approx(derived["all_in_total_keur"], abs=1e-9)          # UI == Run


def test_explicit_zero_is_zero_and_clear_returns_to_the_reference_rule(env):
    record = env.create("solar")
    assert _set_pct(env, record, 0).status_code == 200
    assert _derived(env, record)["amount_keur"] == 0.0 and _derived(env, record)["mode"] == "percentage"
    assert _set_pct(env, record, None).status_code == 200
    assert _derived(env, record)["mode"] == "reference_amount"


def test_a_saved_amount_change_and_a_deactivated_line_move_the_basis_exactly(env):
    from app.persistence.capex_sub_lines import get_active_sub_lines_for_project
    from app.persistence.projects_repository import get_project_by_id
    from app.v2 import capex_commands as commands
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    record = env.create("solar")
    assert _set_pct(env, record, 10).status_code == 200
    sub = next(s for s in get_active_sub_lines_for_project(record.project_id) if s.parent_category_code == "C.03")
    before = _derived(env, record)
    assert before["amount_keur"] == pytest.approx(825.0)                 # 10 % x 8,250
    identity = assemble_consistent_for_get(record.user_id, record.project_id, WORKBOOK.version).composite_hash
    commands.deactivate_capex_line(project_record=get_project_by_id(record.project_id), user_id=record.user_id, sub_line_id=sub.sub_line_id,
                                   row_version=sub.updated_at, workbook_version=WORKBOOK.version, expected_content_hash=identity)
    removed = float(sub.amount_keur)
    after = _derived(env, record)
    assert after["basis_keur"] == pytest.approx(8250.0 - removed)
    assert after["amount_keur"] == pytest.approx(0.10 * (8250.0 - removed))
    assert _run_base_capex(env, record) == pytest.approx(after["all_in_total_keur"], abs=1e-9)


def test_preview_is_read_only_and_a_forged_write_changes_nothing(env):
    record = env.create("solar")
    before = costlines(env, record, "capex")
    again = costlines(env, record, "capex")
    assert before["save"]["content_hash"] == again["save"]["content_hash"] and history(env, record) == []
    bad = env.client.post("/v2/model-react/costlines/contingency", json={"project": record.project_code, "kind": "capex", "contingency_pct": 5,
                                                                          "csrf_token": "forged", "content_hash": before["save"]["content_hash"],
                                                                          "workbook_version": before["save"]["workbook_version"]})
    assert bad.status_code == 403
    assert costlines(env, record, "capex")["contingency"]["pct"] is None


def test_opex_payload_has_no_capex_derived_block(env):
    record = env.create("solar")
    assert costlines(env, record, "opex")["contingency"]["derived"] is None


def test_a_category_with_no_active_line_keeps_its_base_exactly_as_the_run_does(env):
    """Independent review finding: deactivating EVERY C.03 line makes the Run retain the C.03 base amount (REPLACE fold), so the derived basis
    must keep it as well; summing saved line totals would drop it and show a figure the Run does not use."""
    from app.persistence.capex_sub_lines import get_active_sub_lines_for_project
    from app.persistence.projects_repository import get_project_by_id
    from app.v2 import capex_commands as commands
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    record = env.create("solar")
    assert _set_pct(env, record, 5).status_code == 200
    for sub in [s for s in get_active_sub_lines_for_project(record.project_id) if s.parent_category_code == "C.03"]:
        identity = assemble_consistent_for_get(record.user_id, record.project_id, WORKBOOK.version).composite_hash
        commands.deactivate_capex_line(project_record=get_project_by_id(record.project_id), user_id=record.user_id, sub_line_id=sub.sub_line_id,
                                       row_version=sub.updated_at, workbook_version=WORKBOOK.version, expected_content_hash=identity)
    assert not [s for s in get_active_sub_lines_for_project(record.project_id) if s.parent_category_code == "C.03"]
    derived = _derived(env, record)
    run_base = _run_base_capex(env, record)
    assert derived["amount_keur"] == pytest.approx(0.05 * derived["basis_keur"])
    assert derived["all_in_total_keur"] == pytest.approx(run_base, abs=1e-9)
    assert derived["basis_keur"] + derived["amount_keur"] == pytest.approx(run_base, abs=1e-9)


def test_a_saved_c13_line_is_replaced_by_the_typed_percentage_and_never_double_counted(env):
    """Independent review finding: with a typed percentage the saved C.13 line drops out of the Run; the all-in must be basis + amount."""
    from tests.test_pr394_staging_corrections_v1 import save_batch, wire_edit
    record = env.create("solar")
    payload = costlines(env, record, "capex")
    c13 = next(l for l in payload["lines"] if l["category"] == "C.13")
    assert save_batch(env, record, payload, [wire_edit("capex", c13, "100.000")]).status_code in (200, 303)
    assert _set_pct(env, record, 5).status_code == 200
    derived = _derived(env, record)
    assert derived["amount_keur"] == pytest.approx(0.05 * derived["basis_keur"])
    assert derived["all_in_total_keur"] == pytest.approx(derived["basis_keur"] + derived["amount_keur"])
    assert _run_base_capex(env, record) == pytest.approx(derived["all_in_total_keur"], abs=1e-9)
