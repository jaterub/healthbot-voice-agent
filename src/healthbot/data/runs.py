"""Which nodes each conversation went through. Codes only, never patient data."""
import asyncio
import logging
from typing import Any
from uuid import UUID

from psycopg import Error, OperationalError
from psycopg_pool import PoolTimeout

from healthbot.contracts import ToolResult
from healthbot.db import Database

log = logging.getLogger(__name__)


class RunLog:
    """Saves in the background, in order: the patient never waits for it.

    A failure never reaches the conversation; it only leaves the run incomplete.
    """

    def __init__(self, db: Database):
        self._db = db
        self._pending: asyncio.Queue = asyncio.Queue(maxsize=1_000)
        self._writer: asyncio.Task | None = None

    async def start(self, run: Any) -> None:
        self._insert("hb.run", run)

    async def step(self, record: Any) -> None:
        self._insert("hb.run_step", record)

    async def finish(self, end: Any) -> None:
        self._later(
            end.run_id,
            """UPDATE hb.run SET ended_at = %s, status = %s, result = %s, matched_expected = %s
               WHERE run_id = %s""",
            end.ended_at, end.status, end.result, end.matched_expected, end.run_id,
        )

    def _insert(self, table: str, record: Any) -> None:
        # The records of the conversation graph have the names of the columns.
        values = vars(record)
        self._later(
            record.run_id,
            f"""INSERT INTO {table} ({", ".join(values)})
                VALUES ({", ".join(["%s"] * len(values))})""",
            *values.values(),
        )

    async def flush(self) -> None:
        """Wait until everything is saved or has failed. For tests and for shutdown."""
        await self._pending.join()

    def _later(self, run_id: str, query: str, *args) -> None:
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
