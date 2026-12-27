"""Fewer repeats of a calculation that is run again until its own answer no longer moves.

Each repeat takes an input ``x`` and answers with ``g(x)``; the calculation is finished when both agree. The plain way enters the answer
as the next input. This one also looks at how the difference reacted to the last changes and goes there directly (Anderson's method).

It only proposes the next input. Whether a result is accepted is decided by the caller with its own unchanged tolerance on a full
calculation, so a proposal is never itself a result. The gain is large only where the plain way needs many repeats (a loan that its cover limits
strongly); elsewhere both need about the same number. What was learned is kept when the calculation is run again for a
slightly different project (``again``), because the reaction is nearly the same there.
"""
from __future__ import annotations

import math
from typing import Sequence

_REMEMBER = 6
_FURTHEST = 10.0                      # how many times a remembered change may be repeated in one step


def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    n = len(b)
    rows = [list(r) + [v] for r, v in zip(a, b)]
    for i in range(n):
        best = max(range(i, n), key=lambda r: abs(rows[r][i]))
        if abs(rows[best][i]) <= 0.0:
            return None
        rows[i], rows[best] = rows[best], rows[i]
        for r in range(i + 1, n):
            by = rows[r][i] / rows[i][i]
            rows[r] = [p - by * q for p, q in zip(rows[r], rows[i])]
    out = [0.0] * n
    for i in reversed(range(n)):
        out[i] = (rows[i][n] - sum(rows[i][k] * out[k] for k in range(i + 1, n))) / rows[i][i]
    return out


class Proposals:
    """``weights`` bring the parts of the input to one size, for example amounts in kEUR and covers near one."""

    def __init__(self, weights: Sequence[float] | None = None) -> None:
        self._weights = weights
        self._changes: list[tuple[list[float], list[float]]] = []
        self._last: tuple[list[float], list[float]] | None = None
        self._size = float("inf")

    def again(self) -> None:
        self._last, self._size = None, float("inf")

    def next(self, x: Sequence[float], answer: Sequence[float]) -> list[float]:
        weights = self._weights or [1.0] * len(x)
        off = [(g - v) for v, g in zip(x, answer)]
        size = sum((w * f) ** 2 for w, f in zip(weights, off))
        if self._last is not None:
            before, earlier = self._last
            if size > self._size:                            # it went the wrong way: forget and take the plain step
                self._changes.clear()
            else:
                self._changes.append(([p - q for p, q in zip(x, before)], [p - q for p, q in zip(off, earlier)]))
                del self._changes[:-_REMEMBER]
        self._last, self._size = (list(x), off), size
        goal = [w * f for w, f in zip(weights, off)]
        used = []
        for dx, df in self._changes:                         # each change is brought to length one, so that small and large ones count alike
            column = [w * v for w, v in zip(weights, df)]
            length = math.sqrt(sum(v * v for v in column))
            if length > 0.0:
                used.append(([v / length for v in dx], [v / length for v in df], [v / length for v in column], length))
        while used:
            normal = [[sum(p * q for p, q in zip(a[2], b[2])) for b in used] for a in used]
            for i in range(len(normal)):
                normal[i][i] += 1e-12
            shares = _solve(normal, [sum(p * q for p, q in zip(a[2], goal)) for a in used])
            if shares is not None and all(abs(s) <= _FURTHEST * u[3] for s, u in zip(shares, used)):
                return [g - sum(s * (u[0][i] + u[1][i]) for s, u in zip(shares, used)) for i, g in enumerate(answer)]
            used.remove(min(used, key=lambda u: u[3]))       # a change much smaller than what is still off says little about it
        return list(answer)


__all__ = ["Proposals"]
