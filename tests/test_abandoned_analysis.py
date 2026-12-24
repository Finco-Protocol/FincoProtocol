"""An analysis nobody waits for any more gives its slot back; a Run that will be stored always finishes."""
from __future__ import annotations

import asyncio
import glob
import os
import tempfile
import time

import pytest

import p0_exec_helpers as helpers
from app.runtime import model_execution as me
from app.runtime.model_execution import ModelExecutionConfig, ModelExecutionTimeout, ModelExecutor, stops_with_its_caller


@pytest.fixture(autouse=True)
def _own_executor():
    yield
    me.reset_model_executor_for_tests(None)


class Caller:
    def __init__(self):
        self.gone = False

    async def receive(self):
        while not self.gone:
            await asyncio.sleep(0.02)
        return {"type": "http.disconnect"}


def executor(mode="process", timeout=60):
    made = ModelExecutor(ModelExecutionConfig(1, mode, timeout))
    me.reset_model_executor_for_tests(made)
    return made


@stops_with_its_caller
async def analysis(request, folder, steps=40, seconds=0.2):
    try:
        return await me.run_model_process(helpers.engine_steps, str(folder), steps, seconds)
    except Exception:  # noqa: BLE001 - as in the routes: a failed case, never an abandoned one
        return "FAILED CASE"


async def free_again(made, within=6.0):
    end = time.monotonic() + within
    while made.stats()["active"] and time.monotonic() < end:
        await asyncio.sleep(0.05)
    assert made.stats()["active"] == 0


@pytest.mark.parametrize("mode", ["process", "thread"])
def test_the_slot_is_free_soon_after_the_caller_has_gone(tmp_path, mode):
    made, caller = executor(mode), Caller()

    async def go():
        waiting = asyncio.create_task(analysis(request=caller, folder=tmp_path))
        while not list(tmp_path.iterdir()):
            await asyncio.sleep(0.05)
        caller.gone = True
        answer = await asyncio.wait_for(waiting, 3)
        assert answer.status_code == 499
        await free_again(made)
        assert await me.run_model_process(helpers.add, 1, 2) == 3             # somebody else is served
    asyncio.run(go())
    done = len(list(tmp_path.iterdir()))
    time.sleep(0.5)
    assert len(list(tmp_path.iterdir())) == done < 40                          # and no engine run started afterwards
    assert made.stats()["abandoned"] == 1
    assert not glob.glob(os.path.join(tempfile.gettempdir(), "finco-stop-*"))


def test_an_analysis_that_is_waited_for_and_a_stored_run_are_not_touched(tmp_path):
    made = executor()

    async def go():
        assert await analysis(request=Caller(), folder=tmp_path, steps=3, seconds=0.01) == 3
        run = asyncio.create_task(me.run_model_process(helpers.engine_steps, str(tmp_path), 6, 0.2))        # an ordinary Run
        await asyncio.sleep(0.5)
        run.cancel()                                                            # its browser has gone
        with pytest.raises(asyncio.CancelledError):
            await run
        await free_again(made)
    asyncio.run(go())
    assert (tmp_path / "step-5").exists() and "abandoned" not in made.stats()


def test_time_over_also_ends_the_calculation(tmp_path):
    made = executor(timeout=2)

    async def go():
        with pytest.raises(ModelExecutionTimeout):
            token = me._CURRENT_CALLER.set(Caller())
            try:
                await me.run_model_process(helpers.engine_steps, str(tmp_path), 100, 0.2)
            finally:
                me._CURRENT_CALLER.reset(token)
        await free_again(made)
    asyncio.run(go())
    assert len(list(tmp_path.iterdir())) < 100


def test_every_engine_run_looks_for_the_stop():
    from app import project_factories as pf
    from app.runtime.stop_request import CalculationStopped, StopMark, StoppableCall
    from app.services.production_financial_authority import _POLICY_RUN_CACHE, run_clean_production
    from app.services.sensitivity_matrix import run_matrix_points

    _POLICY_RUN_CACHE.clear()                                                   # an answer already known needs no engine and no stop
    mark, inputs = StopMark(), pf.create_generic_solar_reference()
    seen = []

    def points(*args):
        seen.append(1)
        mark.set()                                                              # the caller goes away after the start
        return run_matrix_points(*args)
    try:
        with pytest.raises(CalculationStopped):                                 # not "a failed case", and no further cases
            StoppableCall(points, mark.path)("Solar", [inputs, inputs, inputs])
    finally:
        mark.remove()
    assert seen == [1] and run_clean_production(inputs, project_type="solar") is not None
