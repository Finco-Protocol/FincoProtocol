"""B-10: the total of the cost page counts every line once, the percentage line once over them, and equals what the Run uses."""
from __future__ import annotations

import pytest

from tests.test_batch_e2_contingency_derived import _run_base_capex, _set_pct
from tests.test_pr394_staging_corrections_v1 import costlines, env  # noqa: F401


def page_total(env, record, sheet):
    return costlines(env, record, sheet)["contingency"]["page_total"]


def hand_sum(env, record, sheet):
    """Lines of the page and the group amounts that a Run uses, added by hand."""
    payload = costlines(env, record, sheet)
    lines = sum(float(line["amount_keur"]) for line in payload["lines"] if line["active"])
    return lines + sum(float(b["value"] or 0) for b in payload["projection"].get("bases", []) if b["used_by_run"])


def first_year_of_run(env, record):
    """The reference starts on 1 March 2031, so the Run shows 306 of the 365 days of the first year in 2031."""
    body = env.client.get(f"/v2/model-react/statements?project={record.project_code}").json()
    row = next(r for r in body["snapshot"]["sheets"][0]["rows"] if r["id"] == "operating_expenses_keur")
    return next(v for v in row["annual_v"] if v) * 365 / 306


@pytest.mark.parametrize("pct", [None, 0, 7.5])
def test_building_costs_total_is_lines_plus_reserve_once_and_equals_the_run(env, pct):  # noqa: F811
    record = env.create("solar")
    if pct is not None:
        assert _set_pct(env, record, pct).status_code == 200
    total = page_total(env, record, "capex")
    assert total["lines_keur"] == pytest.approx(8250.0)
    if pct is not None:
        assert total["reserve_keur"] == pytest.approx(8250.0 * pct / 100)
    assert total["total_keur"] == pytest.approx(total["lines_keur"] + total["reserve_keur"])
    assert _run_base_capex(env, record) == pytest.approx(total["total_keur"], abs=1e-6)


@pytest.mark.parametrize("pct", [None, 0, 10])
def test_running_costs_total_is_the_first_year_the_run_uses(env, pct):  # noqa: F811
    record = env.create("solar")
    if pct is not None:
        assert _set_pct(env, record, pct, kind="opex").status_code == 200
    total = page_total(env, record, "opex")
    if pct is not None:
        assert total["reserve_keur"] == pytest.approx(total["lines_keur"] * pct / 100)      # over the lines, never over itself
    assert total["lines_keur"] == pytest.approx(hand_sum(env, record, "opex"))
    _run_base_capex(env, record)
    assert first_year_of_run(env, record) == pytest.approx(total["total_keur"], abs=0.02)            # statements show two decimals
