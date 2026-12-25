"""Which nodes each conversation went through. Codes only, never patient data."""
import asyncio
import logging
from typing import Any, Literal
from uuid import UUID

from psycopg import Error, OperationalError
from psycopg_pool import PoolTimeout

from healthbot.contracts import ToolResult
from healthbot.db import Database

log = logging.getLogger(__name__)
STEP = (
    "run_id", "seq", "call_ref", "turn", "node", "technical_status", "business_result",
    "phase_from", "phase_to", "error_type", "started_at", "duration_ms", "attempts",
    "model", "input_tokens", "output_tokens",
)


class RunLog:
    """Saves in the background, in order: the patient never waits for it.

    A failure never reaches the conversation; it only leaves the run incomplete.
    """

    def __init__(self, db: Database):
        self._db = db
        self._pending: asyncio.Queue = asyncio.Queue(maxsize=1_000)
        self._writer: asyncio.Task | None = None

    def start(
        self, run_id: UUID, call_ref: str, graph_version: str,
        origin: Literal["chat", "test"] = "chat", use_case: str | None = None,
    ) -> None:
        self._later(
            run_id,
            """INSERT INTO hb.run (run_id, call_ref, graph_version, origin, use_case)
               VALUES (%s, %s, %s, %s, %s)""",
            run_id, call_ref, graph_version, origin, use_case,
        )

    def step(self, record: dict[str, Any]) -> None:
        """`record` uses the names in STEP. An unknown name is an error, not a new column."""
        if unknown := record.keys() - set(STEP):
            raise ValueError(f"Unknown step fields: {sorted(unknown)}")
        columns = [name for name in STEP if name in record]
        self._later(
            record["run_id"],
            f"""INSERT INTO hb.run_step ({", ".join(columns)})
                VALUES ({", ".join(["%s"] * len(columns))})""",
            *(record[name] for name in columns),
        )

    def finish(
        self, run_id: UUID, status: Literal["ok", "handed_off", "failed", "blocked"],
        result: str | None = None, matched_expected: bool | None = None,
    ) -> None:
        self._later(
            run_id,
            """UPDATE hb.run SET ended_at = now(), status = %s, result = %s, matched_expected = %s
               WHERE run_id = %s""",
            status, result, matched_expected, run_id,
        )

    async def flush(self) -> None:
        """Wait until everything is saved or has failed. For tests and for shutdown."""
        await self._pending.join()

    def _later(self, run_id: UUID, query: str, *args) -> None:
        try:
            self._pending.put_nowait((run_id, query, args))
        except asyncio.QueueFull:
            log.error("run log full, entry dropped run_id=%s", run_id)
            return
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._write())

    async def _write(self) -> None:
        while not self._pending.empty():
            run_id, query, args = self._pending.get_nowait()
            try:
                if not await self._save(query, *args):
                    await self._save("UPDATE hb.run SET incomplete = true WHERE run_id = %s", run_id)
            finally:
                self._pending.task_done()

    async def _save(self, query: str, *args) -> bool:
        try:
            async with self._db.transaction("hb_agent") as c:
                await c.execute(query, args)
            return True
        except (Error, PoolTimeout) as error:
            log.error("run log not saved error=%s", type(error).__name__)
            return False

    async def list_runs(self) -> ToolResult:
        return await self._read(
            "runs", "SELECT * FROM hb.run ORDER BY started_at DESC LIMIT 100", empty="none"
        )

    async def get_run(self, run_id: UUID) -> ToolResult:
        """The run with its steps in order. Safe for engineering: there is no patient data."""
        return await self._read(
            "run",
            """SELECT r.*, (SELECT coalesce(json_agg(s ORDER BY s.seq), '[]')
                            FROM hb.run_step s WHERE s.run_id = r.run_id) AS steps
               FROM hb.run r WHERE r.run_id = %s""",
            run_id, empty="not_found",
        )

    async def _read(self, name: str, query: str, *args, empty: str) -> ToolResult:
        try:
            async with self._db.transaction("hb_console") as c:
                rows = await (await c.execute(query, args)).fetchall()
        except (OperationalError, PoolTimeout):
            return ToolResult(technical_status="unavailable")
        if not rows:
            return ToolResult(technical_status="ok", business_result=empty)
        data = {name: rows if name == "runs" else rows[0]}
        return ToolResult(technical_status="ok", business_result="found", data=data)
