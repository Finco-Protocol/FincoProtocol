"""Fewer repeats give the same answer, and a poor proposal is never accepted for one."""
from __future__ import annotations

import pytest

from financial_engine.fewer_repeats import Proposals


def _count(answer, start, proposals=None, tolerance=1e-10, most=200):
    x = list(start)
    for n in range(1, most):
        g = answer(x)
        if max(abs(a - b) for a, b in zip(g, x)) <= tolerance:
            return n, x
        x = list(g) if proposals is None else proposals.next(x, g)
    raise AssertionError("not found")


def _linear(shift):
    m = [[0.5, 0.1, 0.0], [0.0, 0.4, 0.2], [0.1, 0.0, 0.3]]
    return lambda x: [sum(p * q for p, q in zip(row, x)) + s for row, s in zip(m, shift)]


def test_the_same_answer_in_fewer_repeats_also_for_a_slightly_different_project():
    proposals, first, second = Proposals(), _linear([100.0, 20.0, 3.0]), _linear([101.0, 20.0, 3.0])
    plain, right = _count(first, [0.0] * 3)
    fewer, found = _count(first, [0.0] * 3, proposals)
    assert fewer < plain / 3 and found == pytest.approx(right, abs=1e-8)
    proposals.again()
    again, moved = _count(second, found, proposals)
    assert again <= fewer and moved == pytest.approx(_count(second, right)[1], abs=1e-8)


def test_an_answer_with_corners_is_still_found():
    """Tax has corners: no tax on a loss, a limit that starts to count."""
    def answer(x):
        return [50.0 + 0.4 * max(0.0, x[1] - 30.0), 10.0 + 0.7 * min(x[0], 60.0)]
    plain, right = _count(answer, [0.0, 0.0])
    fewer, found = _count(answer, [0.0, 0.0], Proposals([1.0, 1000.0]))
    assert fewer <= plain and found == pytest.approx(right, abs=1e-8)


def test_the_first_step_and_a_standstill_are_the_plain_way():
    p = Proposals()
    assert p.next([1.0, 2.0], [3.0, 5.0]) == [3.0, 5.0]
    assert p.next([1.0, 2.0], [3.0, 5.0]) == [3.0, 5.0]           # nothing changed, so nothing was learned
    assert Proposals().next([], []) == []
