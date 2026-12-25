import asyncio

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from healthbot.db import Database
from healthbot.settings import Settings


def with_database(scenario):
    async def main():
        db = Database(Settings())
        await db.open()
        try:
            return await scenario(db)
        finally:
            await db.close()

    return asyncio.run(main())


def test_migrations_go_up_down_and_up_again(empty_database):
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")


def test_each_role_only_sees_what_it_was_granted(database):
    with psycopg.connect(**Settings().connection_kwargs) as owner:
        owner.execute("CREATE TABLE staff_only (id int)")
        owner.execute("GRANT SELECT ON staff_only TO staff_api")

    async def scenario(db):
        async with db.transaction("staff_api") as connection:
            await connection.execute("SELECT * FROM staff_only")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            async with db.transaction("agent_api") as connection:
                await connection.execute("SELECT * FROM staff_only")
        # The role must not leak to the next user of the same connection.
        async with db._pool.connection() as connection:
            row = await (await connection.execute("SELECT current_user AS who")).fetchone()
        assert row["who"] == Settings().db_user

    with_database(scenario)


def test_one_conversation_is_handled_in_order_and_others_do_not_wait(database):
    async def scenario(db):
        running, overlaps = set(), []

        async def turn(call_ref):
            async with db.call_lock(call_ref):
                overlaps.append(call_ref in running)
                running.add(call_ref)
                await asyncio.sleep(0.05)
                running.discard(call_ref)

        await asyncio.gather(*(turn("same") for _ in range(5)))
        assert not any(overlaps)

        async def other_conversation():
            async with db.call_lock("other"):
                return True

        async with db.call_lock("same"):
            assert await asyncio.wait_for(other_conversation(), 1)

    with_database(scenario)


def test_more_turns_than_connections_do_not_block_each_other(database):
    async def scenario(db):
        async def turn(number):
            async with db.call_lock(str(number)):
                async with db.transaction("agent_api") as connection:
                    await connection.execute("SELECT pg_sleep(0.01)")

        await asyncio.gather(*(turn(number) for number in range(30)))

    with_database(scenario)
