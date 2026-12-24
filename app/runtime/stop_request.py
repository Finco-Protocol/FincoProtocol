"""Stopping a comparison nobody waits for any more.

The web process marks a calculation as abandoned (a small file); the worker looks for the mark before every run of the engine
and ends there. A run of the engine is never cut in half, no result changes, and the mark is removed when the calculation has
ended. Only analyses ask for this: a Run that will be stored always finishes.
"""
from __future__ import annotations

import os
import tempfile
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable

_MARK: ContextVar[str | None] = ContextVar("finco_stop_mark", default=None)


class CalculationStopped(BaseException):
    """Ends the worker's calculation. Not an ``Exception``: no handler may read it as a failed case and go on."""


class StopMark:
    def __init__(self) -> None:
        self.path = os.path.join(tempfile.gettempdir(), f"finco-stop-{uuid.uuid4().hex}")

    def set(self) -> None:
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except OSError:          # already there, or no place for it: the calculation then simply finishes
            pass

    def remove(self) -> None:
        try:
            os.unlink(self.path)
        except OSError:
            pass


@dataclass(frozen=True)
class StoppableCall:
    """The same call, which ends before its next run of the engine once the mark exists. Picklable."""

    fn: Callable[..., Any]
    path: str

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        token = _MARK.set(self.path)
        try:
            raise_if_stopped()
            return self.fn(*args, **kwargs)
        finally:
            _MARK.reset(token)


def raise_if_stopped() -> None:
    path = _MARK.get()
    if path is not None and os.path.exists(path):
        raise CalculationStopped()
