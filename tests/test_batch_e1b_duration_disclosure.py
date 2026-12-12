"""Batch E follow-up (E1b) — the CAPEX schedule's duration disclosure states the binder's EXISTING rules, and those rules hold.

The disclosure (``frontend/src/app/capex/CapexStudio.tsx::DurationDisclosure``) is presentation only. Each sentence is pinned here to the
authority it describes (``app/capex_profiles/contract.py::build_weights`` / ``allocate``), with hand arithmetic:

* Uniform / Front-loaded / Back-loaded follow the saved duration (weights regenerated from n months);
* an explicit percentage list needs exactly n entries: 12 entries bind to 12 months and are REFUSED (never stretched or cut) at 10 or 14;
* a milestone keeps its month number: month 12 stays month 12 at 14 months and is refused at 10 months;
* a valid non-uniform list (7 % x 13 + 9 % = 100 %) allocates 8,250 kEUR exactly (577.5 x 13 + 742.5); 99 % and 101 % are refused;
* a zero amount allocates zero in every month.
The component reads only the shapes the draft already holds: no request, no save, no Run, no rescaling.
"""
from __future__ import annotations

import re
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from app.capex_profiles.contract import ProfileError, ProfileShape, ProfileSpec, allocate, build_weights

ROOT = Path(__file__).resolve().parent.parent
STUDIO = ROOT / "frontend" / "src" / "app" / "capex" / "CapexStudio.tsx"


def _spec(shape, explicit=(), milestone=None):
    return ProfileSpec("C.01.01", ProfileShape(shape), tuple(explicit), milestone, "persisted")


@pytest.mark.parametrize("shape", ["UNIFORM", "FRONT_LOADED", "BACK_LOADED"])
@pytest.mark.parametrize("months", [10, 12, 14])
def test_shapes_follow_the_saved_duration(shape, months):
    weights = build_weights(_spec(shape), months)
    assert len(weights) == months and sum(weights) == 1
    if shape == "UNIFORM":
        assert set(weights) == {Fraction(1, months)}
    if shape == "FRONT_LOADED":                                    # hand: 2(n-k) / n(n+1), first month the largest
        assert weights[0] == Fraction(2 * months, months * (months + 1)) and weights[0] > weights[-1]


def test_explicit_list_is_refused_not_rescaled_after_a_duration_change():
    twelve = ["7"] * 11 + ["23"]
    assert len(build_weights(_spec("EXPLICIT", twelve), 12)) == 12
    for months in (10, 14):
        with pytest.raises(ProfileError) as exc:
            build_weights(_spec("EXPLICIT", twelve), months)
        assert exc.value.code == "CAPEX_PROFILE_PERIOD_COUNT_MISMATCH"


def test_milestone_keeps_its_month_number_and_is_refused_beyond_the_duration():
    at_12 = build_weights(_spec("MILESTONE", milestone=12), 12)
    at_14 = build_weights(_spec("MILESTONE", milestone=12), 14)
    assert at_12.index(Fraction(1)) == 11 and at_14.index(Fraction(1)) == 11 and len(at_14) == 14       # not moved to month 14
    with pytest.raises(ProfileError) as exc:
        build_weights(_spec("MILESTONE", milestone=12), 10)
    assert exc.value.code == "CAPEX_PROFILE_MILESTONE_MONTH_INVALID"


def test_valid_non_uniform_list_allocates_exactly_and_99_or_101_percent_is_refused():
    ok = ["7"] * 13 + ["9"]                                         # 7 % x 13 + 9 % = 100 %
    result = allocate(_spec("EXPLICIT", ok), "8250", 14)
    amounts = [row.amount_keur for row in result.months]
    assert amounts[:13] == [Decimal("577.5")] * 13 and amounts[13] == Decimal("742.5")    # hand: 8,250 x 7 % and 8,250 x 9 %
    assert sum(amounts) == Decimal("8250") and result.unallocated_keur == 0
    for bad in (["7"] * 13 + ["8"], ["7"] * 13 + ["10"]):          # 99 % and 101 %
        with pytest.raises(ProfileError) as exc:
            allocate(_spec("EXPLICIT", bad), "8250", 14)
        assert exc.value.code == "CAPEX_PROFILE_WEIGHT_SUM_INVALID"


def test_zero_amount_allocates_zero_in_every_month():
    result = allocate(_spec("FRONT_LOADED"), "0", 12)
    assert all(row.amount_keur == 0 for row in result.months) and result.total_keur == 0


def test_the_disclosure_is_presentation_only_and_states_exactly_these_rules():
    source = STUDIO.read_text(encoding="utf-8")
    body = source[source.index("function DurationDisclosure"):]
    for phrase in ("follow the saved duration", "exactly one entry per construction month", "never stretched, cut or rescaled",
                   "keeps its month number", "It is not moved", "the Run is refused until you correct",
                   "a change takes effect only when you save, and the model runs only when you Run"):
        assert phrase in body, phrase
    # no request, no save, no Run, no state of its own: it only counts the shapes already held by the saved and staged draft
    assert not re.search(r"\bfetch\(|useState|useEffect|onClick|\.save|run\(", body)
    assert "<DurationDisclosure months={data.months} saved={saved} draft={draft} />" in source
