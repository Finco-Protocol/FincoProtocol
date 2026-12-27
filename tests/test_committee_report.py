"""N-12: the Word report on one stored Run says what that Run holds, whatever happened to the project later."""
from __future__ import annotations

import io
import json
import re

import pytest
from docx import Document

from app.export import committee_report as R
from app.persistence.db import get_connection
from app.persistence.run_history_repository import get_run_history
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_model_financing_f2 import run

OWNER = "decision-user"
URL = "/v2/model-react/runs/report"


def ask(env, record, entry):  # noqa: F811
    return env.client.get(URL, params={"project": record.project_code, "history_id": entry.history_id})


def last(record):
    return get_run_history(OWNER, record.project_id, limit=5)[0]


def read(content):
    doc = Document(io.BytesIO(content))
    tables = [[[c.text for c in row.cells] for row in t.rows] for t in doc.tables]
    facts = {}
    for t in tables:
        for row in t:
            if len(row) == 2:
                facts.setdefault(row[0], row[1])
    return facts, tables, "\n".join(p.text for p in doc.paragraphs)


def shown(value):
    return f"{value:,.0f}"


@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_the_figures_are_those_of_the_stored_run(env, kind):  # noqa: F811
    record = env.create(kind)
    run(env, record)
    entry = last(record)
    reply = ask(env, record, entry)
    assert reply.status_code == 200 and reply.headers["content-type"] == R.MEDIA_TYPE and ".docx" in reply.headers["content-disposition"]
    rs, su = entry.runtime_summary, entry.runtime_summary["financing_evidence"]["sources_uses"]
    facts, tables, text = read(reply.content)
    assert facts["Project IRR"] == f"{rs['project_irr'] * 100:.2f}%" and facts["IRR of all money of the owners"] == f"{rs['total_sponsor_xirr'] * 100:.2f}%"
    assert facts["Senior loan, kEUR"] == facts["Senior loan"] == facts["Loan, kEUR"] == shown(su["senior_debt_keur"])
    assert facts["All that has to be paid, kEUR"] == shown(su["total_uses_keur"]) and facts["Shareholder loan"] == shown(su["shareholder_loan_cash_keur"])
    assert facts["Lowest cover (DSCR)"] == f"{rs['min_dscr']:.3f}" and facts["Revenue"] == shown(rs["total_revenue_keur"])
    assert facts["Lowest cover over the loan's life (LLCR)"] == R.NONE                          # the run does not hold it: never a zero
    assert facts["Run"] == entry.history_id and facts["Inputs"] == entry.composite_hash
    assert "DO NOT MATCH" not in text and "main checks of this run passed" in text
    plan = tables[-2]
    stored = [p for p in entry.financial_statements["pf_cash_waterfall"]["periods"] if not p["is_construction"]]
    assert plan[0][1] == "Revenue" and [row[1] for row in plan[1:]] == [shown(p["revenue_cash_keur"]) for p in stored]
    number = lambda cell: 0.0 if cell == "—" else float(cell.replace(",", ""))   # noqa: E731
    assert sum(number(row[5]) for row in plan[1:]) == pytest.approx(rs["total_senior_ds_keur"], abs=len(plan))
    ends = {p["date"]: p for p in entry.debt_schedule["periods"] if p["is_operation"]}
    for row, p in zip(plan[1:], stored):                                                        # a dash only where the run has no loan any more
        d = ends[p["date"]]
        assert (row[7] == "—") is (d["senior_balance_keur"] is None) and (row[6] == "—") is (not d["senior_ds_keur"])
        assert row[6] == "—" or float(row[6]) == pytest.approx(d["dscr"], abs=0.0051) and len(row[6].split(".")[1]) == 3
    paid = [float(row[6]) for row in plan[1:] if row[6] != "—"]
    assert min(paid) == pytest.approx(rs["min_dscr"], abs=5e-4)


def test_what_set_the_loan_is_what_the_run_stored(env):  # noqa: F811
    from tests.test_model_financing_f2 import config, save
    from app.workbook.input_set import ProjectInputSet
    record = env.create("solar")
    ws, _ = run(env, record)
    first = last(record)
    n = ProjectInputSet.from_snapshot(ws.draft_snapshot).to_projectinputs().financing.senior_tenor_years * 2
    assert "field-error-banner" not in save(env, record, config(lender_case="P_50", targets=[2.2] * n, rates_pct=[6.5] * n)).text
    run(env, record)
    second = last(record)
    assert [e.runtime_summary["financing_evidence"]["bankability"]["binding_senior_constraint"] for e in (first, second)] == ["GEARING", "DSCR"]
    said = [read(ask(env, record, e).content)[0] for e in (first, second)]
    assert [f["What set the amount"] for f in said] == ["The limit on the loan's share of the project", "The cover the lender asks for"]
    assert [f["This is"] for f in said] == ["An earlier run. A newer one exists", "The last run"]
    assert said[0]["Loan, kEUR"] != said[1]["Loan, kEUR"]


def test_a_later_change_or_run_never_alters_the_report_and_reading_writes_and_calculates_nothing(env, monkeypatch):  # noqa: F811
    from app.services import production_financial_authority as pfa, production_waterfall_seam as seam
    from tests.test_model_financing_f2 import save
    record = env.create("solar")
    run(env, record)
    entry = last(record)
    before = ask(env, record, entry).content
    assert ask(env, record, entry).content == before                                            # the same run gives the same file
    assert "field-error-banner" not in save(env, record, "1.55", field="debt.senior.target_dscr").text

    def forbidden(*_a, **_k):
        pytest.fail("the report calculated")
    monkeypatch.setattr(pfa, "run_clean_production", forbidden)
    monkeypatch.setattr(seam, "execute_production_waterfall", forbidden)

    def everything():
        with get_connection() as con:
            return "\n".join(line for line in con.iterdump())
    stored = everything()
    after = ask(env, record, entry)
    assert after.status_code == 200 and everything() == stored
    old, new = (read(c) for c in (before, after.content))
    assert old[0]["This is"] == "The last run" and new[0]["This is"] == "The last run. The inputs were changed after it"
    assert {k: v for k, v in old[0].items() if k != "This is"} == {k: v for k, v in new[0].items() if k != "This is"} and old[1][1:] == new[1][1:]


def test_two_loans_are_named_and_no_cover_test_is_invented(env):  # noqa: F811
    from app.workbook.input_set import ProjectInputSet
    from tests.test_model_financing_f3_workspace import collection_for_inputs, state
    record = env.create("solar")
    ws, _ = run(env, record)
    draft = dict(ws.draft_snapshot)
    draft["financing_instruments_json"] = state(active=True, collection=collection_for_inputs(ProjectInputSet.from_snapshot(draft).to_projectinputs()))
    with get_connection() as con:
        con.execute("UPDATE workspace_states SET draft_snapshot_json=?, saved_snapshot_json=?, dirty=1 WHERE project_id=?",
                    (json.dumps(draft), json.dumps(draft), record.project_id))
        con.commit()
    run(env, record)
    facts, tables, _ = read(ask(env, record, last(record)).content)
    assert facts["What set the amount"] == "Amounts entered by the user" and not {"Most the cover allows, kEUR", "Cover the lender asks for", "Limit on that share"} & set(facts)
    loans = next(t for t in tables if t[0][0] == "Loan")
    assert [r[0] for r in loans[1:]] == ["Senior 1", "Senior 2"] and sum(float(r[1].replace(",", "")) for r in loans[1:]) == pytest.approx(float(facts["Loan, kEUR"].replace(",", "")), abs=1)


def test_a_run_that_cannot_be_read_or_is_not_yours_gives_no_report(env):  # noqa: F811
    record, other = env.create("solar"), env.create("wind")
    run(env, record)
    entry = last(record)
    get = lambda **params: env.client.get(URL, params=params, follow_redirects=False)   # noqa: E731
    assert get(project=record.project_code).status_code == 400
    assert get(project=record.project_code, history_id="nobody").status_code == 404
    assert get(project=other.project_code, history_id=entry.history_id).status_code == 404
    assert get(project="no-such-project", history_id=entry.history_id).status_code == 404
    env.client.cookies.clear()
    assert get(project=record.project_code, history_id=entry.history_id).status_code == 302


def _parts(entry, record):
    from app.export.run_evidence import evidence_from_history_entry
    from app.v2.credit_decision_projection import HISTORICAL, RunInput, build_credit_decision
    ev = evidence_from_history_entry(entry, record, last_run_snapshot_id=None, last_run_is_stale=False, freshness_source="test")
    return ev, build_credit_decision([RunInput(entry=entry, state=HISTORICAL, scenario_label=None, terms=None, working=None)], project_code="p")


def test_a_cover_never_reads_as_equal_to_a_limit_it_misses():
    assert [R.cover(v) for v in (0.9996, 1.0, 1.0 - 1e-12, 0.9999995, 1.31, None)] == ["0.9996", "1.000", "1.000", "0.9999995", "1.310", R.NONE]
    assert R.cover(1.1996, 1.2) == "1.1996" and R.cover(1.19999999, 1.2) == "1.200" and R.cover(0.99999, 1.2) == "0.99999"


def test_a_remainder_smaller_than_shown_does_not_contradict_the_check(env):  # noqa: F811
    record = env.create("solar")
    run(env, record)
    ev, credit = _parts(last(record), record)
    r = credit["runs"][0]
    r["structure"]["maturity"]["status"]["v"], r["structure"]["maturity"]["balance_at_maturity"]["v"] = "OUTSTANDING_AT_MATURITY", 1.33e-5
    credit["findings"] = [{"id": "x:CD-MATURITY", "status": "FAIL", "actual": {"v": "OUTSTANDING_AT_MATURITY", "d": "OUTSTANDING_AT_MATURITY"}, "threshold": {"v": None}},
                          {"id": "x:CD-INTEGRITY", "status": "FAIL", "actual": {"v": "FAIL", "d": "FAIL"}, "threshold": None}]
    content = R.report_content(ev, credit)
    text = json.dumps(content)
    assert "0.0000133 kEUR left" in text and "OUTSTANDING" not in text and '"FAIL"' not in text and "This run did not pass all its checks" in text
    plan = content[5][1][-1][1]
    ended = R.day(r["structure"]["tenor"]["contractual_maturity_date"]["v"])
    at = next(i for i, row in enumerate(plan) if row[0] == ended)
    assert plan[at][7] == "0.0000133" and all(row[5:8] == (R.NONE,) * 3 for row in plan[at + 1:]) and plan[at + 1:]     # owed, so never a dash
    credit["findings"], r["identity"]["integrity"] = [], "UNAVAILABLE"
    assert "checks of the loan could not be read" in json.dumps(R.report_content(ev, credit))


@pytest.mark.parametrize("left,words", [(1.33e-5, "0.0000133"), (0.0099, "0.0099"), (3e-9, "Less than 0.0000001"), (0.0, "Less than 0.0000001"), (None, R.NONE)])
def test_a_loan_the_run_calls_not_repaid_never_reads_as_repaid(env, left, words):  # noqa: F811
    """The Run decides, not the size of what is left."""
    record = env.create("solar")
    run(env, record)
    ev, credit = _parts(last(record), record)
    m = credit["runs"][0]["structure"]["maturity"]
    repaid = R.report_content(ev, credit)
    assert ("Repaid by the end of the contract", "Yes") in repaid[3][1][0][1] and ["—"] * 3 == list(repaid[5][1][-1][1][-1][5:8])
    m["status"]["v"], m["balance_at_maturity"]["v"] = "OUTSTANDING_AT_MATURITY", left
    content = R.report_content(ev, credit)
    facts, plan = dict(content[3][1][0][1]), content[5][1][-1][1]
    assert facts["Repaid by the end of the contract"] == "No" and facts["Left to pay at the end of the contract, kEUR"] == words
    assert plan[-1][5:8] == (R.NONE,) * 3
    ended = R.day(credit["runs"][0]["structure"]["tenor"]["contractual_maturity_date"]["v"])
    assert [row[7] for row in plan if row[0] == ended] == [words]
    before = [row[7] for row in plan[:next(i for i, row in enumerate(plan) if row[0] == ended)]]
    assert "Less than 0.01" in before and not {"0", "0.00", "—"} & set(before)                    # no earlier period reads as repaid either
    credit["runs"][0]["structure"]["tenor"]["contractual_maturity_date"]["v"] = None
    assert not {"0", "0.00", "—"} & {row[7] for row in R.report_content(ev, credit)[5][1][-1][1]}
    credit["runs"][0]["structure"]["tenor"]["contractual_maturity_date"]["v"] = "2045-12-31"
    m["status"]["v"], m["balance_at_maturity"]["v"] = None, 0.004                                # nothing said, something left: not repaid either
    content = R.report_content(ev, credit)
    assert dict(content[3][1][0][1])["Repaid by the end of the contract"] == R.NONE and content[5][1][-1][1][-1][5:8] == (R.NONE,) * 3


def test_the_only_run_is_not_called_an_earlier_one(env):  # noqa: F811
    from app.persistence.scenarios_repository import list_scenarios, select_scenario
    from tests.test_no_senior_loan_earlier_runs import save_scenario
    record = env.create("solar")
    ws, _ = run(env, record)
    other = [save_scenario(OWNER, record.project_id, name, record.project_code, record.template_source, dict(ws.draft_snapshot)) for name in ("Base Case", "Low price")][1]
    with get_connection() as con:
        con.execute("UPDATE scenarios SET overrides_json=?, is_base_case=0 WHERE scenario_id=?", ('{"tariff_eur_mwh": 70.0}', other.scenario_id))
        con.commit()
    select_scenario(user_id=OWNER, project_id=record.project_id, scenario_id=other.scenario_id)
    only = last(record)
    assert read(ask(env, record, only).content)[0]["This is"] == "The newest run. Another scenario is in use now"
    run(env, record)
    assert read(ask(env, record, only).content)[0]["This is"] == "An earlier run. A newer one exists"
    second = last(record)
    base = next(x for x in list_scenarios(OWNER, record.project_id) if x.scenario_name == "Base Case")
    select_scenario(user_id=OWNER, project_id=record.project_id, scenario_id=base.scenario_id)
    run(env, record)
    third = last(record)
    select_scenario(user_id=OWNER, project_id=record.project_id, scenario_id=other.scenario_id)
    assert [read(ask(env, record, e).content)[0]["This is"] for e in (second, third)] == [
        "The last run of the scenario in use. A newer run of another scenario exists", "The newest run. Another scenario is in use now"]


def test_missing_and_zero_are_told_apart_and_a_failed_run_says_so(env):  # noqa: F811
    from dataclasses import replace
    record = env.create("solar")
    run(env, record)
    ev, credit = _parts(last(record), record)
    flat = lambda e, c: json.dumps(R.report_content(e, c))   # noqa: E731
    assert R.money(0) == "0" and R.money(-0.2) == "0" and R.money(None) == R.money("x") == R.NONE and R.cover(0.9994) == "0.999"
    summary = json.loads(json.dumps(ev.runtime_summary))
    summary["project_irr"] = None
    del summary["financing_evidence"]["sources_uses"]["capitalized_idc_keur"]
    said = dict(row for _t, blocks in R.report_content(replace(ev, runtime_summary=summary), credit) for b in blocks if not isinstance(b, str) and len(b[0]) == 2 for row in b[1])
    assert said["Project IRR"] == said["Interest while building"] == R.NONE and "Developer fee" not in said      # zero is left out, missing is named
    summary["financing_evidence"]["sources_uses"]["total_sources_keur"] = None
    assert "DO NOT MATCH" in flat(replace(ev, runtime_summary=summary), credit)
    credit["runs"][0]["identity"]["integrity"] = "FAIL"
    assert "CHECKS OF THIS RUN FAILED" in flat(ev, credit)
    credit["runs"][0]["structure"]["commitment"]["v"] = 0
    assert "This run has no senior loan" in flat(ev, credit) and "What set the amount" not in flat(ev, credit)
    with pytest.raises(ValueError, match="COMMITTEE_REPORT_RUN_MISMATCH"):
        R.report_content(replace(ev, history_id="another"), credit)


def test_the_words_of_the_report_are_plain(env):  # noqa: F811
    record = env.create("solar")
    run(env, record)
    _facts, tables, text = read(ask(env, record, last(record)).content)
    text += "\n".join(c for t in tables[:-1] for row in t for c in row)
    assert not re.search(r"[A-Za-z]_[A-Za-z]|UNAVAILABLE|None|\bnan\b", text), text
