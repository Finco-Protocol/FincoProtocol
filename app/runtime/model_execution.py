"""One bounded admission boundary for expensive FINCO model computation.

REQUEST -> ADMISSION -> BOUNDED EXECUTOR -> CALCULATION -> RESULT -> existing persistence / CAS

Why: the financial engine is CPU-heavy pure Python (one product run is ~20 s). Running it inside an
``async`` handler blocks the Uvicorn event loop for the whole run; running it in a thread keeps the
loop alive but serialises concurrent runs on the GIL (measured: two runs take 43 s each in threads,
20 s each in processes; see ``tools/bench_model_execution.py`` and the review dossier). So:

- picklable, pure calls (workbook run, sensitivity grid, API run) execute in a bounded pool of
  spawned worker processes;
- closure-bound legacy routes that cannot be pickled use a bounded thread offload behind the SAME
  admission gate, so total concurrent expensive computation is one number, not two.

This module changes WHEN and WHERE a calculation runs, never WHAT it calculates. It never touches
``financial_engine`` internals and never cancels a calculation midway: once admitted a calculation
runs to completion; if the client goes away the result is discarded and the slot is released when
the calculation actually finishes (so capacity reflects real CPU use and can never leak). One exception:
an analysis route marked ``stops_with_its_caller`` stores nothing, so its calculation ends before its next
run of the engine once nobody waits for it. A Run that will be stored always runs to completion.

Scope: the bound is PROCESS-LOCAL. Each Uvicorn worker owns its own gate and pool, so the host-wide
ceiling is ``workers x FINCO_MODEL_EXECUTION_CONCURRENCY``. No shared/global limiter is built.
"""
from __future__ import annotations

import asyncio
import atexit
import contextlib
import contextvars
import functools
import logging
import multiprocessing
import os
import threading
import time
from collections import deque
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Callable

LOG = logging.getLogger("finco.model_execution")

ENV_CONCURRENCY = "FINCO_MODEL_EXECUTION_CONCURRENCY"
ENV_MODE = "FINCO_MODEL_EXECUTION_MODE"          # process (default) | thread (dev/test fallback)
ENV_TIMEOUT = "FINCO_MODEL_EXECUTION_TIMEOUT_SECONDS"

DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 8
DEFAULT_TIMEOUT_SECONDS = 180
MAX_TIMEOUT_SECONDS = 900
RETRY_AFTER_SECONDS = 5
# Pool-replacement bound (P0): a worker pool is replaced only on demand (the next deliberately submitted
# calculation), never automatically. This circuit breaker additionally refuses to create a further replacement
# while MAX_POOL_RETIREMENTS pools were already retired within POOL_RETIREMENT_WINDOW_SECONDS, so a worker that
# dies on every start cannot turn demand into an unbounded spawn loop.
MAX_POOL_RETIREMENTS = 8
POOL_RETIREMENT_WINDOW_SECONDS = 60.0

BUSY_CODE = "MODEL_EXECUTION_BUSY"
BUSY_MESSAGE = "Calculation capacity is currently busy. Please retry."
FAILED_CODE = "MODEL_EXECUTION_FAILED"
TIMEOUT_CODE = "MODEL_EXECUTION_TIMEOUT"
CONFIG_INVALID_CODE = "MODEL_EXECUTION_CONFIG_INVALID"


class ModelExecutionBusy(RuntimeError):
    """Admission rejected: all execution slots are in use. Not a calculation failure."""

    code = BUSY_CODE
    retry_after_seconds = RETRY_AFTER_SECONDS

    def __init__(self) -> None:
        super().__init__(BUSY_CODE)


class ModelExecutionFailed(RuntimeError):
    """The executor itself failed (not the model). No internals are exposed."""

    code = FAILED_CODE

    def __init__(self) -> None:
        super().__init__(FAILED_CODE)


class ModelExecutionTimeout(RuntimeError):
    """The caller stopped waiting. The calculation may still be finishing; its slot stays held."""

    code = TIMEOUT_CODE

    def __init__(self) -> None:
        super().__init__(TIMEOUT_CODE)


class ModelExecutionAbandoned(BaseException):
    """Whoever asked for this analysis has gone. Not an ``Exception``: it is no failed case, and no loop goes on after it."""


class ModelExecutionConfigError(ValueError):
    """Invalid configuration. Carries only the variable name, never a value."""

    code = CONFIG_INVALID_CODE


def _int_env(env: dict[str, str], name: str, default: int, *, maximum: int) -> int:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ModelExecutionConfigError(f"{CONFIG_INVALID_CODE}: {name} must be an integer") from None
    if value < 1 or value > maximum:
        raise ModelExecutionConfigError(f"{CONFIG_INVALID_CODE}: {name} must be between 1 and {maximum}")
    return value


class ModelExecutionConfig:
    __slots__ = ("concurrency", "mode", "timeout_seconds")

    def __init__(self, concurrency: int = DEFAULT_CONCURRENCY, mode: str = "process",
                 timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> None:
        if not 1 <= concurrency <= MAX_CONCURRENCY:
            raise ModelExecutionConfigError(f"{CONFIG_INVALID_CODE}: concurrency")
        if mode not in ("process", "thread"):
            raise ModelExecutionConfigError(f"{CONFIG_INVALID_CODE}: {ENV_MODE}")
        if not 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise ModelExecutionConfigError(f"{CONFIG_INVALID_CODE}: timeout")
        self.concurrency, self.mode, self.timeout_seconds = concurrency, mode, timeout_seconds

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> "ModelExecutionConfig":
        env = dict(os.environ if environ is None else environ)
        mode = str(env.get(ENV_MODE, "process")).strip().lower() or "process"
        return cls(_int_env(env, ENV_CONCURRENCY, DEFAULT_CONCURRENCY, maximum=MAX_CONCURRENCY),
                   mode, _int_env(env, ENV_TIMEOUT, DEFAULT_TIMEOUT_SECONDS, maximum=MAX_TIMEOUT_SECONDS))


def validate_model_execution_config(environ: dict[str, str] | None = None) -> ModelExecutionConfig:
    """Fail fast at startup on an invalid setting (typed error, no values)."""
    return ModelExecutionConfig.from_env(environ)


class ModelWorkerError(RuntimeError):
    """The calculation raised inside the worker. Carries only closed, picklable fields.

    Exceptions are never pickled across the process boundary: a custom exception whose
    constructor differs from its ``args`` can fail to unpickle and would mark the whole pool
    broken. The worker therefore returns a plain envelope and the parent re-raises this type.
    """

    def __init__(self, error_type: str, message: str, reason_code: str | None = None,
                 detail: str | None = None) -> None:
        super().__init__(error_type)
        self.error_type, self.message = error_type, message
        self.reason_code, self.detail = reason_code, detail


class _WorkerFailure:
    __slots__ = ("error_type", "message", "reason_code", "detail")

    def __init__(self, error_type: str, message: str, reason_code, detail) -> None:
        self.error_type, self.message = error_type, message
        self.reason_code, self.detail = reason_code, detail


def _process_entry(fn: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
    """Runs in the worker. Converts any failure into a plain, always-picklable envelope."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        def _text(value: object) -> str | None:
            return None if value is None else str(value)[:500]

        return _WorkerFailure(type(exc).__name__, _text(exc) or "", _text(getattr(exc, "reason_code", None)),
                              _text(getattr(exc, "detail", None)))


def _unwrap(value: Any) -> Any:
    if isinstance(value, _WorkerFailure):
        raise ModelWorkerError(value.error_type, value.message, value.reason_code, value.detail)
    return value


# V10 dormant authoritative shadow (default OFF; see app.runtime.native_shadow). The observer is OWNED
# by one ModelExecutor: created on the first shadowed call while the environment enables it, replaced
# only after the previous one shut down completely, and stopped with the executor.
ENV_NATIVE_SHADOW = "FINCO_NATIVE_V10_SHADOW"
NATIVE_SHADOW_SHUTDOWN_TIMEOUT_SECONDS = 30.0


def _worker_init() -> None:
    """Warm the worker once: pay the import cost at pool start, not on the first request."""
    import app.api.project_runner  # noqa: F401


def _worker_warmup_probe() -> dict:
    """Runtime V2 prewarm probe — NON-FINANCIAL.

    Executed once per worker process at application startup.  Forces the
    worker to spawn and complete the import graph the canonical Run needs
    (engine orchestration, tax engine, production authority) WITHOUT
    executed any project model.  Returns a readiness payload including the
    worker PID so the parent can prove DISTINCT workers were actually
    warmed (not just that N futures completed).
    """
    import os

    import app.api.project_runner  # noqa: F401  (canonical run entry)
    from financial_engine.orchestrator import run_operating_model  # noqa: F401
    from financial_engine.tax.engine import (  # noqa: F401
        calculate_cfads_and_cash_tax,
        calculate_tax,
    )
    from financial_engine.senior_debt.solver import solve_senior_debt  # noqa: F401
    from app.services.production_financial_authority import (  # noqa: F401
        classify_production_authority,
    )
    from financial_engine.version import ENGINE_VERSION

    return {"engine_version": ENGINE_VERSION, "warm": True, "pid": os.getpid()}


class ModelExecutor:
    """Admission gate + bounded process pool + bounded thread pool (shared gate, no queue)."""

    def __init__(self, config: ModelExecutionConfig | None = None) -> None:
        self.config = config or ModelExecutionConfig.from_env()
        self._gate = threading.BoundedSemaphore(self.config.concurrency)
        self._lock = threading.Lock()
        # Lock order: _pool_lock -> _lock (never the reverse). _pool_lock guards pool selection, submission,
        # retirement and the generation counter, so a pool can never be retired between being chosen and used.
        self._pool_lock = threading.Lock()
        self._process_pool: ProcessPoolExecutor | None = None
        self._pool_generation = 0                       # generation of the CURRENT process pool (0 = none yet)
        self._pools_created = 0
        self._retirements: deque[float] = deque(maxlen=MAX_POOL_RETIREMENTS)
        self._closed = False
        self._thread_pool: ThreadPoolExecutor | None = None
        self._active = 0
        self._counters = {"admitted": 0, "busy_rejected": 0, "completed": 0, "failed": 0, "timed_out": 0}
        self._durations: deque[float] = deque(maxlen=100)
        self._warm = False
        self._warmup_duration_s: float | None = None
        self._warm_workers: int = 0
        self._warm_pids: tuple[int, ...] = ()
        self._shadow_lock = threading.Lock()
        self._shadow_transition = threading.Lock()     # serialises create / replace / stop (off the loop)
        self._shadow_observer = None                    # app.runtime.native_shadow.ShadowObserver | None
        self._shadow_retired: list = []                 # observers whose shutdown was incomplete
        self._shadow_disabled_reason: str | None = None

    # ── admission ─────────────────────────────────────────────────────────────────────
    def _admit(self) -> None:
        if not self._gate.acquire(blocking=False):
            with self._lock:
                self._counters["busy_rejected"] += 1
            LOG.warning("model_execution busy_rejected limit=%s", self.config.concurrency)
            raise ModelExecutionBusy()
        with self._lock:
            self._active += 1
            self._counters["admitted"] += 1

    def _finish(self, started: float, future: Future) -> None:
        elapsed = time.monotonic() - started
        failed = future.cancelled() or future.exception() is not None or isinstance(
            future.result(), _WorkerFailure)
        with self._lock:
            self._active -= 1
            self._counters["failed" if failed else "completed"] += 1
            self._durations.append(elapsed)
        self._gate.release()  # ALWAYS released when the calculation actually ends
        LOG.info("model_execution %s duration_s=%.1f", "failed" if failed else "completed", elapsed)

    # ── startup prewarm (Runtime V2) ──────────────────────────────────────────────
    def warm_up(self) -> dict:
        """Spawn every configured worker and complete its import warmup NOW.

        Runtime V2: the pool was previously created lazily on the first user
        Run, so the first request paid process spawn + the full canonical
        import graph.  ``warm_up`` runs at application startup: it creates
        the process pool and drives the dedicated NON-FINANCIAL
        ``_worker_warmup_probe`` through every configured worker process,
        proving readiness by UNIQUE WORKER PID (not by the number of
        submitted futures), so the first user Run never pays spawn/import
        cost.

        Preserved semantics: admission gating is bypassed ONLY for this
        internal pre-serving operation (user admission slots, counters and
        failure semantics untouched); no project model is executed; a
        warmup failure logs a warning and leaves the executor cold — the
        lazy path then serves the first Run exactly as before.  Retry is
        bounded (one extra sweep); if not every configured worker is
        CONFIRMED warm the state is truthfully partial/cold and the lazy
        fallback remains.  Startup is never blocked indefinitely (every
        wait is timeout-bounded).
        """
        if self.config.mode != "process" or self._warm:
            return self.warm_state()
        started = time.monotonic()
        workers = max(1, self.config.concurrency)
        confirmed_pids: set[int] = set()
        pool = None
        try:
            pool = self._pool("process")
            versions: set[str] = set()
            # bounded: initial sweep + one retry sweep for workers the
            # scheduler did not route a probe to
            for _sweep in range(2):
                futures = [pool.submit(_worker_warmup_probe)
                           for _ in range(workers)]
                for future in futures:
                    result = future.result(timeout=self.config.timeout_seconds)
                    pid = result.get("pid")
                    if pid is not None:
                        confirmed_pids.add(pid)
                    versions.add(str(result.get("engine_version")))
                if len(confirmed_pids) >= workers:
                    break
            warm = len(confirmed_pids) >= workers
            with self._pool_lock:
                # Publish readiness only for the generation that was actually probed: a pool retired meanwhile
                # must not leave the PIDs of destroyed workers recorded as warm.
                current = self._process_pool is pool
                with self._lock:
                    self._warmup_duration_s = round(time.monotonic() - started, 3)
                    if current:
                        self._warm = warm
                        self._warm_workers = len(confirmed_pids)
                        self._warm_pids = tuple(sorted(confirmed_pids))
            if not current:
                warm = False
                LOG.warning("model_execution prewarm discarded: the probed pool was retired meanwhile")
            if warm:
                LOG.info(
                    "model_execution prewarm complete confirmed_workers=%s "
                    "duration_s=%.3f versions=%s",
                    len(confirmed_pids), self._warmup_duration_s, sorted(versions))
            else:
                LOG.warning(
                    "model_execution prewarm partial: confirmed %s/%s workers "
                    "- lazy fallback retained", len(confirmed_pids), workers)
        except Exception as exc:  # noqa: BLE001 — never block startup on prewarm
            with self._lock:
                self._warm = False
                self._warm_workers = 0
                self._warm_pids = ()
                self._warmup_duration_s = round(time.monotonic() - started, 3)
            LOG.warning("model_execution prewarm failed — first Run will warm lazily: %s", exc)
            self._retire_process_pool(pool)
        return self.warm_state()

    def warm_state(self) -> dict:
        with self._lock:
            return {
                "warm": self._warm,
                "mode": self.config.mode,
                "warm_workers": self._warm_workers,
                "warm_pids": list(self._warm_pids),
                "warmup_duration_s": self._warmup_duration_s,
            }

    @property
    def is_warm(self) -> bool:
        with self._lock:
            return self._warm

    # ── pools ─────────────────────────────────────────────────────────────────────────
    def _pool(self, kind: str):
        with self._pool_lock:
            return self._pool_locked(kind)

    def _pool_locked(self, kind: str):
        """The pool for ``kind``; the caller holds ``_pool_lock``. Creates at most ONE process pool per generation."""
        if kind == "process" and self.config.mode == "process":
            if self._process_pool is None:
                if self._closed:
                    raise ModelExecutionFailed()
                now = time.monotonic()
                recent = [t for t in self._retirements if now - t < POOL_RETIREMENT_WINDOW_SECONDS]
                if len(recent) >= MAX_POOL_RETIREMENTS:
                    LOG.error("model_execution pool replacement refused: %s pools retired within %.0fs",
                              len(recent), POOL_RETIREMENT_WINDOW_SECONDS)
                    raise ModelExecutionFailed()
                self._process_pool = ProcessPoolExecutor(
                    max_workers=self.config.concurrency,
                    mp_context=multiprocessing.get_context("spawn"), initializer=_worker_init)
                self._pool_generation += 1
                self._pools_created += 1
            return self._process_pool
        if self._thread_pool is None:
            self._thread_pool = ThreadPoolExecutor(
                max_workers=self.config.concurrency, thread_name_prefix="finco-model")
        return self._thread_pool

    def _retire_process_pool(self, pool) -> bool:
        """Invalidate EXACTLY ``pool`` (identity, not 'whatever is current'); True only for the call that retired it.

        A generation is retired once: concurrent failures that observed the same broken pool find it already
        replaced and do nothing, and a newer healthy pool is never discarded. Warm evidence belongs to the retired
        generation and is cleared with it. The old pool is shut down after it was unpublished, so it can accept
        no further submission."""
        if pool is None:
            return False
        with self._pool_lock:
            if self._process_pool is not pool:
                return False
            self._process_pool = None
            self._retirements.append(time.monotonic())
            with self._lock:
                self._warm = False
                self._warm_workers = 0
                self._warm_pids = ()
        pool.shutdown(wait=False, cancel_futures=True)
        LOG.warning("model_execution process pool retired generation=%s", self._pool_generation)
        return True

    def _discard_broken_process_pool(self, pool=None) -> None:
        """Retire ``pool`` (default: the current pool at call time; internal callers always pass their own)."""
        if pool is None:
            with self._pool_lock:
                pool = self._process_pool
        self._retire_process_pool(pool)

    def _submit_in_lane(self, kind: str, fn: Callable[..., Any], args: tuple, kwargs: dict, lane: AdmissionLane | None) -> Future:
        """``_submit`` behind an optional narrower lane (FINCO53G D7); ``_submit`` itself is unchanged."""
        if lane is None:
            return self._submit(kind, fn, args, kwargs)
        lane.acquire()                                  # lane first: a lane refusal never touches the global gate
        try:
            future = self._submit(kind, fn, args, kwargs)
        except BaseException:
            lane.release()
            raise
        future.add_done_callback(lambda _f: lane.release())     # held until the calculation actually ends
        return future

    def _submit(self, kind: str, fn: Callable[..., Any], args: tuple, kwargs: dict) -> Future:
        self._admit()
        started = time.monotonic()
        pool = None
        try:
            with self._pool_lock:
                # chosen and used under one lock: the pool cannot be retired in between
                pool = self._pool_locked(kind)
                if pool is self._process_pool:
                    future = pool.submit(_process_entry, fn, args, kwargs)
                else:
                    future = pool.submit(fn, *args, **kwargs)
                future.finco_pool = pool
        except BrokenProcessPool:
            # submit() raised BEFORE the call was queued: nothing ran, nothing is retried. The broken
            # generation is invalidated so the NEXT deliberately submitted calculation gets a fresh pool.
            self._retire_process_pool(pool)
            with self._lock:
                self._active -= 1
                self._counters["failed"] += 1
            self._gate.release()
            raise ModelExecutionFailed() from None
        except BaseException:
            with self._lock:
                self._active -= 1
                self._counters["failed"] += 1
            self._gate.release()
            raise ModelExecutionFailed() from None
        future.add_done_callback(lambda f, s=started: self._finish(s, f))
        return future

    def _translate(self, exc: BaseException, future: Future | None = None) -> BaseException:
        if isinstance(exc, BrokenProcessPool):
            # retire the generation this future was submitted to, not whatever pool is current now
            self._retire_process_pool(getattr(future, "finco_pool", None))
            return ModelExecutionFailed()
        return exc

    # ── public API ────────────────────────────────────────────────────────────────────
    async def run_process(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Picklable pure call in a worker process (falls back to a thread in thread mode).

        Inside ``admission_lane(lane)`` the call must also pass that narrower lane (FINCO53G D7)."""
        shadow = None
        if self._shadow_observer is not None or os.environ.get(ENV_NATIVE_SHADOW) is not None:
            shadow = await self._native_shadow_begin(fn, args, kwargs)      # OFF: never reached
        caller = _CURRENT_CALLER.get()
        try:
            if caller is not None:
                value = await self._await_for(caller, fn, args, kwargs)
            else:
                value = await self._await(self._submit_in_lane("process", fn, args, kwargs, _CURRENT_LANE.get()))
        except (ModelExecutionBusy, ModelExecutionTimeout, ModelExecutionFailed, asyncio.CancelledError):
            raise                                   # not a calculation outcome: never shadowed
        except Exception as exc:
            if shadow is not None:
                shadow[0].observe(shadow[1], args, kwargs, error=exc)
            raise
        if shadow is not None:
            shadow[0].observe(shadow[1], args, kwargs, value=value)
        return value

    # ── V10 dormant native shadow (owned lifecycle) ───────────────────────────────────
    async def _native_shadow_begin(self, fn: Callable[..., Any], args: tuple, kwargs: dict):
        """(observer, input snapshot) for a shadowed call, else None. Never raises into the request."""
        try:
            from app.runtime import native_shadow as ns

            mode = ns.shadow_mode()
            observer = self._shadow_observer
            if observer is None or observer.mode != mode or observer.state != ns.RUNNING:
                # a lifecycle transition (create / replace / stop) may join a thread: off the event loop
                observer = await asyncio.to_thread(self._native_shadow_reconcile, mode)
            if observer is None:
                return None
            snapshot = observer.snapshot(fn, args, kwargs)
            return None if snapshot is None else (observer, snapshot)
        except Exception:  # noqa: BLE001
            LOG.warning("native_v10 shadow begin failed")
            return None

    # Lifecycle serialisation: every create / replace / stop runs under ``_shadow_transition`` (never
    # taken on the event loop). An observer leaves ``_shadow_observer`` only by moving into
    # ``_shadow_retired`` (still owned) BEFORE it is stopped, and leaves ``_shadow_retired`` only once it
    # is STOPPED (thread joined, candidate worker reaped). A replacement is created only while nothing
    # is retired, so no two observers - and no observer next to a surviving candidate worker - coexist.
    # ``_shadow_lock`` guards the fields for short, non-blocking reads/writes only.
    def _native_shadow_retire_current(self) -> None:
        with self._shadow_lock:
            current, self._shadow_observer = self._shadow_observer, None
            if current is not None:
                self._shadow_retired.append(current)

    def _native_shadow_stop_retired(self, deadline: float) -> list[str]:
        """Stop every retired observer within the shared deadline; return what survived (still owned)."""
        from app.runtime import native_shadow as ns

        with self._shadow_lock:
            retired = list(self._shadow_retired)
        failures = []
        for observer in retired:
            try:
                observer.shutdown(max(0.0, deadline - time.monotonic()))
            except ns.ShadowShutdownIncomplete as exc:
                failures.append(str(exc))
        with self._shadow_lock:
            self._shadow_retired = [o for o in self._shadow_retired if o.state != ns.STOPPED]
            if self._shadow_retired:
                self._shadow_disabled_reason = "; ".join(failures) or "native shadow shutdown incomplete"
        return failures

    def _native_shadow_reconcile(self, mode: str | None):
        """Make the owned observer match ``mode`` (None = off). Replaces only after a COMPLETE shutdown."""
        from app.runtime import native_shadow as ns

        deadline = time.monotonic() + NATIVE_SHADOW_SHUTDOWN_TIMEOUT_SECONDS
        if not self._shadow_transition.acquire(timeout=NATIVE_SHADOW_SHUTDOWN_TIMEOUT_SECONDS):
            return None                         # another transition still runs: no shadow for this call
        try:
            current = self._shadow_observer
            if current is not None and current.mode == mode and current.state == ns.RUNNING:
                return current
            with self._shadow_lock:
                survivors = bool(self._shadow_retired)
            if survivors:
                # an earlier incomplete shutdown: poll only (zero wait) so no request waits on a survivor
                self._native_shadow_stop_retired(time.monotonic())
            self._native_shadow_retire_current()
            if self._native_shadow_stop_retired(deadline if not survivors else time.monotonic()):
                LOG.error("native_v10 shadow disabled (fail closed): %s", self._shadow_disabled_reason)
            with self._shadow_lock:
                blocked = bool(self._shadow_retired) or self._shadow_disabled_reason is not None
            if mode is None or blocked:
                return None
            observer = ns.observer_from_environment(mode).start()
            with self._shadow_lock:
                self._shadow_observer = observer
            return observer
        finally:
            self._shadow_transition.release()

    def native_shadow_observer(self):
        """The currently owned RUNNING shadow observer (observability / tests); None when off."""
        return self._shadow_observer

    def native_shadow_owned(self) -> bool:
        """True while this executor owns any shadow observer (running, stopping or incomplete)."""
        with self._shadow_lock:
            return self._shadow_observer is not None or bool(self._shadow_retired)

    def shutdown_native_shadow(self, timeout: float | None = None) -> None:
        """Stop every owned observer within ONE total ``timeout`` (lock wait + all joins).

        Raises ``ShadowShutdownIncomplete`` when a thread or candidate worker survives the bound (it
        stays owned and re-checked by later calls; the executor stays shadow-disabled) or when a
        concurrent lifecycle transition does not finish within the bound.
        """
        from app.runtime import native_shadow as ns

        timeout = NATIVE_SHADOW_SHUTDOWN_TIMEOUT_SECONDS if timeout is None else max(0.0, timeout)
        deadline = time.monotonic() + timeout
        if not self._shadow_transition.acquire(timeout=timeout):
            raise ns.ShadowShutdownIncomplete("native shadow shutdown incomplete: lifecycle transition in progress")
        try:
            self._native_shadow_retire_current()
            failures = self._native_shadow_stop_retired(deadline)
        finally:
            self._shadow_transition.release()
        if failures:
            raise ns.ShadowShutdownIncomplete("; ".join(failures))

    async def run_thread(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Closure-bound legacy call in a bounded thread behind the same admission gate."""
        return await self._await(self._submit("thread", fn, args, kwargs))

    def run_process_sync(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """For plain ``def`` routes (already off the event loop): same gate, same pool."""
        future = self._submit("process", fn, args, kwargs)
        try:
            return _unwrap(future.result(timeout=self.config.timeout_seconds))
        except TimeoutError:
            with self._lock:
                self._counters["timed_out"] += 1
            raise ModelExecutionTimeout() from None
        except BaseException as exc:  # noqa: BLE001
            raise self._translate(exc, future) from None

    def admit_inline(self):
        """Admission only, for plain ``def`` routes whose work touches request-bound state (DB).

        The work stays in the calling threadpool thread (already off the event loop) but counts
        against the same gate, so it cannot exceed the process-wide bound. Released on exit.
        """
        executor = self

        class _Admission:
            def __enter__(self_inner):
                executor._admit()
                self_inner._started = time.monotonic()
                return self_inner

            def __exit__(self_inner, exc_type, exc, tb):
                elapsed = time.monotonic() - self_inner._started
                with executor._lock:
                    executor._active -= 1
                    executor._counters["failed" if exc_type else "completed"] += 1
                    executor._durations.append(elapsed)
                executor._gate.release()
                return False

        return _Admission()

    async def _await_for(self, caller: Any, fn: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
        """As ``_await``, for an analysis of ``caller`` (an HTTP request): when the caller has gone, or the time is over, the worker
        ends before its next run of the engine and the slot is free again. Nothing is stored either way."""
        from app.runtime.stop_request import StopMark, StoppableCall

        mark = StopMark()
        future = self._submit_in_lane("process", StoppableCall(fn, mark.path), args, kwargs, _CURRENT_LANE.get())
        future.add_done_callback(lambda _f: mark.remove())
        waiting = asyncio.ensure_future(self._await(future))
        gone = asyncio.ensure_future(_has_gone(caller))
        try:
            await asyncio.wait({waiting, gone}, return_when=asyncio.FIRST_COMPLETED)
            if not waiting.done() and not gone.cancelled() and gone.exception() is None:
                raise ModelExecutionAbandoned()
            return await waiting                 # also when the connection cannot be watched: then as for any other call
        except (ModelExecutionAbandoned, ModelExecutionTimeout, asyncio.CancelledError) as exc:
            mark.set()
            if future.done():                # it ended in between: its own clean-up has already run
                mark.remove()
            waiting.cancel()
            if not isinstance(exc, ModelExecutionTimeout):
                with self._lock:
                    self._counters["abandoned"] = self._counters.get("abandoned", 0) + 1
                LOG.info("model_execution analysis abandoned by its caller")
            raise
        finally:
            gone.cancel()

    async def _await(self, future: Future) -> Any:
        wrapped = asyncio.wrap_future(future)
        try:
            return _unwrap(await asyncio.wait_for(wrapped, timeout=self.config.timeout_seconds))
        except asyncio.TimeoutError:
            with self._lock:
                self._counters["timed_out"] += 1
            raise ModelExecutionTimeout() from None
        except asyncio.CancelledError:
            # Client disconnected / task cancelled: the calculation is NOT interrupted. The slot is
            # released by the done-callback when it finishes; the result is simply discarded.
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._translate(exc, future) from None

    # ── observability / lifecycle ─────────────────────────────────────────────────────
    def stats(self) -> dict:
        with self._lock:
            durations = sorted(self._durations)
            return {
                "scope": "PROCESS_LOCAL", "mode": self.config.mode,
                "concurrency": self.config.concurrency, "active": self._active,
                **self._counters,
                "duration_p50_s": round(durations[len(durations) // 2], 2) if durations else None,
                "warm": self._warm,
                "warm_workers": self._warm_workers,
                "warmup_duration_s": self._warmup_duration_s,
                "pool_generation": self._pool_generation,
                "pools_created": self._pools_created,
                "native_shadow": self._native_shadow_stats(),
            }

    def _native_shadow_stats(self) -> dict | None:
        observer = self._shadow_observer
        if observer is None and self._shadow_disabled_reason is None:
            return None
        return {"observer": observer.stats() if observer is not None else None,
                "disabled_reason": self._shadow_disabled_reason, "retired": len(self._shadow_retired)}

    def shutdown(self) -> None:
        with self._pool_lock:
            self._closed = True
            process, thread = self._process_pool, self._thread_pool
            self._process_pool = self._thread_pool = None
        for pool in (process, thread):
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
        if self.native_shadow_owned():
            try:
                self.shutdown_native_shadow()
            except Exception as exc:  # noqa: BLE001 - reported, never raised from interpreter exit
                LOG.error("native_v10 shadow shutdown incomplete at executor shutdown: %s", exc)

    def shutdown_and_join(self, timeout: float = 30.0) -> list[str]:
        """TEST/SUITE lifecycle: shut the pools down and PROVE their workers are gone.

        ``shutdown(wait=False)`` only requests termination; it does not show that
        worker processes/threads actually ended, and an interpreter that exits with a
        live worker can block in ``concurrent.futures`` exit handlers.  This joins every
        worker within ``timeout``; a process worker still alive after that is terminated
        (a test fixture may do this, a production request path never does) and reported.
        Returns descriptions of workers that did not end on their own.
        """
        with self._pool_lock:
            self._closed = True
            process, thread = self._process_pool, self._thread_pool
            self._process_pool = self._thread_pool = None
        procs = list(getattr(process, "_processes", {}).values()) if process is not None else []
        threads = list(getattr(thread, "_threads", ())) if thread is not None else []
        for pool in (process, thread):
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
        deadline = time.monotonic() + timeout
        stragglers: list[str] = []
        for p in procs:
            # The pool's own manager thread joins these same Process objects; a join racing
            # with it can return early (waitpid lost the race), so poll to the deadline.
            while p.is_alive() and time.monotonic() < deadline:
                p.join(0.05)
            if p.is_alive():
                stragglers.append(f"process pid={p.pid}")
                p.terminate()
                p.join(5.0)
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                stragglers.append(f"thread {t.name}")
        if self.native_shadow_owned():
            try:
                self.shutdown_native_shadow(max(1.0, deadline - time.monotonic()))
            except Exception as exc:  # noqa: BLE001
                stragglers.append(f"native shadow: {exc}")
        return stragglers


_EXECUTOR: ModelExecutor | None = None
_EXECUTOR_LOCK = threading.Lock()


def get_model_executor() -> ModelExecutor:
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = ModelExecutor()
        return _EXECUTOR


def peek_model_executor() -> ModelExecutor | None:
    """The global executor if one exists (never creates one)."""
    with _EXECUTOR_LOCK:
        return _EXECUTOR


def reset_model_executor_for_tests(executor: ModelExecutor | None = None) -> list[str]:
    """Swap the global executor (tests only) and join the previous one's workers.

    Returns workers that had to be forced down (empty when the pools ended cleanly).
    """
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        old, _EXECUTOR = _EXECUTOR, executor
    return old.shutdown_and_join() if old is not None else []


atexit.register(lambda: _EXECUTOR.shutdown() if _EXECUTOR is not None else None)


async def run_model_process(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return await get_model_executor().run_process(fn, *args, **kwargs)


async def run_model_thread(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return await get_model_executor().run_thread(fn, *args, **kwargs)


def run_model_process_sync(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return get_model_executor().run_process_sync(fn, *args, **kwargs)


# ── FINCO53G D7: process-local admission lanes (a narrower sub-limit inside the one gate) ─────────────────────────
class AdmissionLane:
    """A narrower, PROCESS-LOCAL sub-limit inside the one admission gate (FINCO53G D7: Storage-only Run envelope).

    A lane never widens the global gate: a lane call must ALSO pass the executor's own gate. A lane slot is held until
    the calculation actually ends (same done-callback as the gate), so a caller that stops waiting (timeout, disconnect)
    never frees a lane slot while its calculation still uses memory. Limit + 1 is the existing typed ``ModelExecutionBusy``.
    """

    def __init__(self, name: str, limit: int) -> None:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_CONCURRENCY:
            raise ModelExecutionConfigError(f"{CONFIG_INVALID_CODE}: lane limit")
        self.name, self.limit = name, limit
        self._gate = threading.BoundedSemaphore(limit)
        self._lock = threading.Lock()
        self.active = 0
        self.busy_rejected = 0

    def acquire(self) -> None:
        if not self._gate.acquire(blocking=False):
            with self._lock:
                self.busy_rejected += 1
            LOG.warning("model_execution lane=%s busy_rejected limit=%s", self.name, self.limit)
            raise ModelExecutionBusy()
        with self._lock:
            self.active += 1

    def release(self) -> None:
        with self._lock:
            self.active -= 1
        self._gate.release()


async def _has_gone(request: Any) -> None:
    """Ends when the connection of ``request`` is closed. Waits for the event itself: ``request.is_disconnected()`` always says no
    behind the HTTP middleware of the application."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


_CURRENT_CALLER: "contextvars.ContextVar[Any]" = contextvars.ContextVar("finco_model_execution_caller", default=None)


def stops_with_its_caller(route: Callable[..., Any]) -> Callable[..., Any]:
    """For an analysis route that stores nothing: its calculations stop when the browser no longer waits for them."""
    @functools.wraps(route)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        token = _CURRENT_CALLER.set(kwargs.get("request") or args[0])
        try:
            return await route(*args, **kwargs)
        except ModelExecutionAbandoned:
            from fastapi.responses import Response
            return Response(status_code=499)             # nobody reads it
        finally:
            _CURRENT_CALLER.reset(token)
    return wrapped


_CURRENT_LANE: "contextvars.ContextVar[AdmissionLane | None]" = contextvars.ContextVar("finco_model_execution_lane", default=None)


@contextlib.contextmanager
def admission_lane(lane: AdmissionLane | None):
    """Process calls submitted inside this block (same task context) must also pass ``lane``; ``None`` = no lane."""
    token = _CURRENT_LANE.set(lane)
    try:
        yield lane
    finally:
        _CURRENT_LANE.reset(token)
