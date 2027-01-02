import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from healthbot.data.runs import RunLog
from healthbot.db import Database
from healthbot.settings import Settings


def with_runs(scenario, settings=None):
    async def main():
        db = Database(settings or Settings())
        await db.open()
        try:
            return await scenario(RunLog(db))
        finally:
            await db.close()

    return asyncio.run(main())


def now():
    return datetime.now(UTC)


def run_of(run_id, origin="chat", use_case=None):
    return SimpleNamespace(run_id=run_id, call_ref="x", origin=origin, use_case=use_case,
                           graph_version="1", started_at=now())


def step(run_id, seq=1, **changes):
    return SimpleNamespace(**dict(
        run_id=run_id, call_ref="x", turn=1, seq=seq, node="record_consent",
        technical_status="ok", business_result="saved", started_at=now(),
        duration_ms=3, attempts=1,
    ) | changes)


def end(run_id, status, result, matched_expected=None):
    return SimpleNamespace(run_id=run_id, ended_at=now(), status=status, result=result,
                           matched_expected=matched_expected)


def test_a_run_keeps_its_steps_in_order(database):
    async def scenario(runs):
        run_id = str(uuid4())
        await runs.start(run_of(run_id, "test", "new_patient_booked"))
        await runs.step(step(run_id, 2, node="assistant", business_result=None,
                             model="simulated", input_tokens=10, output_tokens=5))
        await runs.step(step(run_id, 1))
        await runs.finish(end(run_id, "ok", "booked", True))
        await runs.flush()
        run = (await runs.get_run(run_id)).data["run"]
        assert [s["node"] for s in run["steps"]] == ["record_consent", "assistant"]
        assert (run["status"], run["matched_expected"], run["incomplete"]) == ("ok", True, False)
        assert len((await runs.list_runs()).data["runs"]) == 1

    with_runs(scenario)


def test_patient_text_is_rejected_and_the_run_is_marked_incomplete(database, caplog):
    async def scenario(runs):
        run_id = str(uuid4())
        await runs.start(run_of(run_id))
        await runs.step(step(run_id, business_result="My chest hurts"))
        await runs.step(step(run_id, patient_name="Ana"))
        await runs.flush()
        run = (await runs.get_run(run_id)).data["run"]
        assert run["steps"] == [] and run["incomplete"]

    with_runs(scenario)
    assert "chest" not in caplog.text and "Ana" not in caplog.text


def test_a_burst_of_calls_loses_nothing(database):
    async def scenario(runs):
        ids = [str(uuid4()) for _ in range(100)]
        for run_id in ids:
            await runs.start(run_of(run_id))
        for seq in range(1, 31):
            for run_id in ids:
                await runs.step(step(run_id, seq))
        await runs.flush()
        for run_id in ids:
            run = (await runs.get_run(run_id)).data["run"]
            assert (len(run["steps"]), run["incomplete"]) == (30, False)

    with_runs(scenario)


def test_a_run_that_lost_an_entry_says_so(database, monkeypatch):
    monkeypatch.setattr("healthbot.data.runs.QUEUE", 2)

    async def scenario(runs):
        run_id = str(uuid4())
        await runs.start(run_of(run_id))
        for seq in range(1, 4):
            await runs.step(step(run_id, seq))
        await runs.flush()
        run = (await runs.get_run(run_id)).data["run"]
        assert (len(run["steps"]), run["incomplete"]) == (1, True)

    with_runs(scenario)


def test_database_down_does_not_break_the_conversation():
    async def scenario(runs):
        run_id = str(uuid4())
        before = time.monotonic()
        await runs.start(run_of(run_id))
        await runs.step(step(run_id))
        await runs.finish(end(run_id, "failed", "abandoned"))
        assert time.monotonic() - before < 0.1
        await runs.flush()
        assert (await runs.get_run(run_id)).technical_status == "unavailable"

    with_runs(scenario, Settings(db_port=1))


def test_unknown_run(database):
    async def scenario(runs):
        assert (await runs.get_run(uuid4())).business_result == "not_found"
        assert (await runs.list_runs()).business_result == "none"

    with_runs(scenario)
