from contextlib import asynccontextmanager
from typing import Literal

from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from healthbot.settings import Settings


class Database:
    def __init__(self, settings: Settings):
        def pool(statement_timeout_ms: int) -> AsyncConnectionPool:
            return AsyncConnectionPool(
                min_size=1,
                max_size=10,
                timeout=2,
                open=False,
                check=AsyncConnectionPool.check_connection,
                kwargs={
                    **settings.connection_kwargs,
                    "row_factory": dict_row,
                    "options": f"-c statement_timeout={statement_timeout_ms}",
                },
            )

        self._pool = pool(4_000)
        # Separate pool: an operation holds its lock while it needs another connection.
        # With a single pool, ten simultaneous operations would block each other.
        self._locks = pool(30_000)

    async def open(self) -> None:
        # Does not wait: the service starts, and answers "unavailable", without a database.
        await self._pool.open()
        await self._locks.open()

    async def close(self) -> None:
        await self._pool.close()
        await self._locks.close()

    @asynccontextmanager
    async def transaction(self, role: Literal["hb_agent", "hb_console"]):
        """One transaction with the permissions of `role` and nothing more."""
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(
                sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role))
            )
            yield connection

    @asynccontextmanager
    async def call_lock(self, call_ref: str):
        """Run the operations of one conversation one at a time.

        Without it, a repeated booking can tell patients that their own slot is taken.
        Flagging an emergency must NOT use this lock: it cannot wait.
        """
        async with self._locks.connection() as connection, connection.transaction():
            await connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (call_ref,)
            )
            yield

    async def applied_migration(self) -> str:
        async with self._pool.connection() as connection:
            cursor = await connection.execute("SELECT version_num FROM alembic_version")
            return (await cursor.fetchone())["version_num"]
