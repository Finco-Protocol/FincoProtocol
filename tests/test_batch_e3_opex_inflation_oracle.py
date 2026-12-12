"""Batch E3 — OPEX annual amount + inflation authority, proven with a small hand-computed schedule.

The only supported OPEX schedule input is the Year-1 amount and the line's own annual inflation (the WF-11 authority report: one-off, monthly and
seasonal OPEX have NO approved authority).  This proves, end to end and read-only: a standard line is added at an explicit 0 amount and 0% inflation
(flat), an exact amount is saved (still flat), an inflation is saved, and the existing read-only Years view equals ``Y1 * (1 + i)^(t-1)`` computed
here by hand.  Save never Runs.
"""
from __future__ import annotations

import math

from tests.test_pr394_staging_corrections_v1 import costlines, env, history, save_batch, wire_edit  # noqa: F401

URL = "/v2/model-react/costlines/standard-additions"


def _add_standard_line(env, record, code):
    pv = env.client.get(URL, params={"project": record.project_code, "sheet": "opex"}).json()
    row = next(r for r in pv["plan"]["rows"] if r["code"] == code) if "plan" in pv else next(r for r in pv["rows"] if r["code"] == code)
    assert row["amount_keur"] == 0.0 and row["inflation_pct"] == 0.0, row            # explicit 0 amount and explicit 0% inflation
    body = {"project": record.project_code, "sheet": "opex", "codes": [code], "confirm": "1", "csrf_token": pv["apply"]["csrf_token"],
            "content_hash": pv["apply"]["content_hash"], "workbook_version": pv["apply"]["workbook_version"]}
    assert env.client.post(URL, json=body).status_code == 200


def _years_row(env, record, sub_line_id):
    payload = env.client.get("/v2/model-react/opex-projection/lines", params={"project": record.project_code}).json()
    row = next(r for g in payload["groups"] for r in g["lines"] if r["sub_line_id"] == sub_line_id)
    return payload["years"], row["values"]


def test_new_standard_line_is_flat_at_zero_inflation_then_follows_the_saved_inflation_exactly(env):
    record = env.create("solar")
    runs_before = len(history(env, record))
    _add_standard_line(env, record, "B.03.01")
    payload = costlines(env, record, "opex")
    line = next(l for l in payload["lines"] if l["category"] == "B.03" and l["label"] == "Vegetation Management")
    assert float(line["amount_keur"]) == 0.0 and float(line["inflation_pct"]) == 0.0
    sid = line["sub_line_id"]

    # exact amount, 0% inflation -> flat 120 in every year (hand: 120 * 1.00^(t-1))
    r = save_batch(env, record, payload, [wire_edit("opex", line, "120.000", "0")], sheet="opex")
    assert r.status_code in (200, 303), r.text[:200]
    years, values = _years_row(env, record, sid)
    assert all(math.isclose(v, 120.0, abs_tol=1e-9) for v in values), values[:4]

    # 3% inflation -> hand-computed 120, 123.6, 127.308, 131.12724
    payload = costlines(env, record, "opex")
    line = next(l for l in payload["lines"] if l["sub_line_id"] == sid)
    r = save_batch(env, record, payload, [wire_edit("opex", line, "120.000", "3")], sheet="opex")
    assert r.status_code in (200, 303), r.text[:200]
    years, values = _years_row(env, record, sid)
    hand = [120.0, 123.6, 127.308, 131.12724]
    assert years[:4] == [1, 2, 3, 4] and all(math.isclose(a, b, abs_tol=1e-9) for a, b in zip(values, hand)), values[:4]
    # the saved row is the ONLY source: nothing was Run by saving
    assert len(history(env, record)) == runs_before
