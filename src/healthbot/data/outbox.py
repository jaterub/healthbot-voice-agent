"""A small store outside PostgreSQL, so an outage never loses these two things:

- callbacks: a patient asked a person to call back;
- emergency marks: from then on, that conversation cannot write anything else.

Callbacks are copied to the main database and then deleted here.
"""
import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid5

NAMESPACE = UUID("6f0f4a52-6a0b-4d0e-9a55-0d6c2f6f2b11")


def case_id(call_ref: str, type_: str, reason: str, about: str | None = None) -> str:
    """The same case always gets the same id, so copying it twice adds nothing.

    `about` is the phone or the appointment: with another one, it is another case."""
    return str(uuid5(NAMESPACE, f"{call_ref}|{type_}|{reason}|{about}"))


class Outbox:
    def __init__(self, path: Path):
        self._path = path

    def _run(self, *steps: tuple[str, tuple]) -> list[tuple]:
        with closing(sqlite3.connect(self._path, timeout=1)) as db, db:
            db.executescript("""
                PRAGMA synchronous = FULL;
                CREATE TABLE IF NOT EXISTS emergency (
                    call_ref TEXT PRIMARY KEY,
                    at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    copied INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS callback (
                    case_id TEXT PRIMARY KEY,
                    at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    body TEXT NOT NULL);
            """)
            rows = []
            for sql, args in steps:
                rows = db.execute(sql, args).fetchall()
            return rows

    async def _call(self, *steps: tuple[str, tuple]) -> list[tuple]:
        return await asyncio.wait_for(asyncio.to_thread(self._run, *steps), 2)

    async def mark_emergency(self, call_ref: str) -> None:
        await self._call(
            ("INSERT OR IGNORE INTO emergency (call_ref) VALUES (?)", (call_ref,))
        )

    async def has_emergency(self, call_ref: str) -> bool:
        return bool(await self._call(
            ("SELECT 1 FROM emergency WHERE call_ref = ?", (call_ref,))
        ))

    async def pending_emergencies(self) -> list[tuple[str, str]]:
        return await self._call(("SELECT call_ref, at FROM emergency WHERE copied = 0", ()))

    async def emergency_copied(self, call_ref: str) -> None:
        # The mark stays: it keeps blocking the conversation if the database fails later.
        await self._call(("UPDATE emergency SET copied = 1 WHERE call_ref = ?", (call_ref,)))

    async def add_callback(self, callback: dict) -> None:
        await self._call((
            "INSERT OR IGNORE INTO callback (case_id, body) VALUES (?, ?)",
            (callback["case_id"], json.dumps(callback)),
        ))

    async def callbacks(self) -> list[dict]:
        rows = await self._call(("SELECT body, at FROM callback ORDER BY at", ()))
        return [json.loads(body) | {"created_at": at} for body, at in rows]

    async def callback_copied(self, case_id: str) -> None:
        await self._call(("DELETE FROM callback WHERE case_id = ?", (case_id,)))
