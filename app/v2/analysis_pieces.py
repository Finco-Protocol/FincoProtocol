"""An analysis with many model runs, answered in several short requests.

The web server in front of the product ends a request after one minute. When the size of the loan follows from its cover, one run can take
10 to 20 seconds, so a comparison of 15 runs was cut off and showed nothing. A page that asks for ``pieces`` gets an answer in time:

* the first request (``GET ...&pieces=1``) runs cases until about ``BUDGET_SECONDS`` are used. When all are done the answer is the usual one;
* otherwise it is ``{"kind": "partial", "done", "total", "piece"}``. ``piece`` holds the finished cases, signed by this server;
* the page sends all pieces back to the same address (``POST {"known": [...]}``) and the server runs the next cases, until the usual answer.

No server memory is used, because the next request may reach another process. A piece is accepted only for the same user, project,
question, inputs of every case and program files; a change in between drops the whole analysis, as before. Every batch is one admitted
execution under the unchanged limits, and the slot is free between two requests. The order of cases and every figure are those of one
long request. Nothing is stored and nothing is a Run.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence

from fastapi import Request
from fastapi.responses import JSONResponse

BUDGET_SECONDS = 20.0
MAX_AGE_SECONDS = 3600
MAX_BODY_BYTES = 4_000_000
EXPIRED = "This analysis took more than an hour and was stopped. Start it again."
_SALT = "finco-analysis-pieces-v1"
_ROOT = Path(__file__).resolve().parents[2]


def _program() -> str:
    """The program that calculates, by the content of its files, read when this process starts: a deployment in between drops the pieces."""
    found = hashlib.sha256()
    for folder in ("financial_engine", "finco_core", "domain", "app"):
        for path in sorted((_ROOT / folder).rglob("*.py")):
            found.update(str(path.relative_to(_ROOT)).encode() + b"\0" + path.read_bytes() + b"\0")
    return found.hexdigest()


_PROGRAM = _program()


def _way_of_calculating() -> list[str]:
    return sorted(f"{name}={value}" for name, value in os.environ.items() if name.startswith("FINCO_NATIVE_"))


class PiecesRefused(ValueError):
    pass


class MoreToDo(Exception):
    """The time of this request is used; the finished cases are in ``Pieces.fresh``."""


def _signer():
    from itsdangerous import URLSafeTimedSerializer

    from app.auth import SECRET_KEY
    return URLSafeTimedSerializer(SECRET_KEY, salt=_SALT)


class Pieces:
    def __init__(self, question: str, tokens: Sequence[str]) -> None:
        self._question, self._tokens = question, tokens
        self._binding = ""
        self.known: dict[str, dict] = {}
        self.fresh: dict[str, dict] = {}
        self._before = self._used = 0.0                    # seconds of calculation in the earlier requests and in this one

    def bind(self, *parts: Any, inputs: Sequence[Any]) -> None:
        """What the finished cases belong to: the question, the program and the ``inputs`` themselves. A piece of anything else is refused."""
        from itsdangerous import BadData, SignatureExpired

        about = [self._question, _PROGRAM, _way_of_calculating(), *map(str, parts), *map(repr, inputs)]
        self._binding = hashlib.sha256(json.dumps(about).encode()).hexdigest()
        for token in self._tokens:
            try:
                held = _signer().loads(token, max_age=MAX_AGE_SECONDS)
            except SignatureExpired as exc:
                raise PiecesRefused(EXPIRED) from exc
            except (BadData, ValueError) as exc:                                    # also a text that is no text of this server at all
                raise PiecesRefused("unreadable") from exc
            if held["for"] != self._binding:
                raise PiecesRefused("other inputs")
            self.known.update(held["cases"])
            self._before += held["seconds"]

    async def run(self, keys: Sequence[str], inputs: Sequence[Any], execute: Callable[[list[Any]], Awaitable[list[dict]]]) -> list[dict]:
        """The outputs in the order of ``keys``. Raises ``MoreToDo`` when the time of this request is used before all are done."""
        waiting = [(k, pi) for k, pi in zip(keys, inputs) if k not in self.known]
        while waiting:
            rate = self.seconds / len(self.known) if self.known else None              # how long one case takes, as far as it is known
            if self.fresh and self._used + rate > BUDGET_SECONDS:
                raise MoreToDo()
            size = 1 if rate is None else max(1, int((BUDGET_SECONDS - self._used) / max(rate, 1e-3)))
            now, waiting = waiting[:size], waiting[size:]
            started = time.monotonic()
            outputs = await execute([pi for _k, pi in now])
            self._used += time.monotonic() - started
            for (key, _pi), output in zip(now, outputs):
                # Read as it will be read when it comes back, so a case is the same whether it ran now or in an earlier request.
                self.known[key] = self.fresh[key] = json.loads(json.dumps(output))
        return [self.known[k] for k in keys]

    @property
    def seconds(self) -> float:
        return self._before + self._used

    def partial(self, total: int | None) -> JSONResponse:
        token = _signer().dumps({"for": self._binding, "cases": self.fresh, "seconds": self._used})
        return JSONResponse({"ok": True, "kind": "partial", "done": len(self.known), "total": total, "piece": token},
                            headers={"Cache-Control": "no-store"})


def _question(request: Request) -> str:
    return json.dumps([request.url.path, sorted((k, v) for k, v in request.query_params.multi_items() if k != "pieces")])


def asked(request: Request) -> Pieces | None:
    """The pieces of this request, or ``None`` for one long answer."""
    held = getattr(request.state, "analysis_pieces", None)
    if held is None and request.query_params.get("pieces") == "1":
        held = Pieces(_question(request), ())
    return held


async def read_known(request: Request) -> JSONResponse | None:
    """Reads the pieces the page sends back. The header comes first: a page of another site cannot send it."""
    from app.v2.react_analysis import REQUEST_HEADER, _fail
    from app.auth import resolve_request_session
    if request.headers.get(REQUEST_HEADER) != "1":
        return _fail(400, "REQUEST_HEADER_REQUIRED", "This analysis can only be started from the FINCO Model workspace.")
    if resolve_request_session(request) is None:
        return _fail(401, "SESSION_EXPIRED", "Your session expired. Sign in again.")
    wrong = _fail(422, "ANALYSIS_PIECES_INVALID", "The finished part of this analysis could not be read. Start it again.")
    size = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return wrong
        chunks.append(chunk)
    try:
        known = json.loads(b"".join(chunks))["known"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return wrong
    if not isinstance(known, list) or not 1 <= len(known) <= 64 or not all(isinstance(t, str) for t in known):
        return wrong
    request.state.analysis_pieces = Pieces(_question(request), known)
    return None
