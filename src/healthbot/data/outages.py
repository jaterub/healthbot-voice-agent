import asyncio
import logging
from collections.abc import Awaitable, Callable

import psycopg
from psycopg_pool import PoolClosed, PoolTimeout

from healthbot.contracts import ToolResult

log = logging.getLogger(__name__)
LIMIT_SECONDS = 3.0  # below the 4 s that a conversation gives each step, so that it hears the answer


async def guarded(operation: Callable[[], Awaitable[ToolResult]], *, writes: bool) -> ToolResult:
    """Turn an outage into a technical status, never into a business result.

    When a write loses its connection nobody knows whether it was saved: that is
    "unconfirmed", and repeating it with the same key is safe.
    """
    unknown = ToolResult(technical_status="unconfirmed" if writes else "unavailable")
    unavailable = ToolResult(technical_status="unavailable")
    try:
        async with asyncio.timeout(LIMIT_SECONDS):
            return await operation()
    except (PoolTimeout, PoolClosed):
        return unavailable  # never got a connection, so nothing was written
    except psycopg.OperationalError as error:
        # The server answered with an error, so it rolled back. Classes 08 and 57P mean
        # that the connection died, and without a code there was no answer at all.
        answered = error.sqlstate and not error.sqlstate.startswith(("08", "57P"))
        return unavailable if answered else unknown
    except TimeoutError:
        return unknown
    except psycopg.Error as error:
        # A mistake of ours, already rolled back. The code only: the text may hold patient data.
        log.error("database rejected an operation sqlstate=%s", error.sqlstate)
        return unavailable
