"""Release cases for E1. They check what is left in PostgreSQL, not only the answer.

Nothing here is switched on by hand: a case stops being "expected to fail" as soon as
the piece it needs is connected to the application.
"""
import json
from concurrent.futures import Future
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from healthbot.settings import Settings
from healthbot.simulated import SimulatedDialogue


@pytest.fixture
def people():
    """Invented people that the simulated insurer knows (demo data)."""
    return SimpleNamespace(
        insured=dict(first_name="Ana", last_name="Prueba", dob="1990-01-15", zip="10001",
                     phone="+12125550110", language="es", payer="Demo Health",
                     member_id="DH1001"),
        also_insured=dict(first_name="Sam", last_name="Sample", dob="1984-07-22", zip="10002",
                          phone="+12125550112", language="en", payer="Sample Care",
                          member_id="SC1002"),
        inactive=dict(first_name="Eva", last_name="Inactiva", dob="1979-11-02", zip="10003",
                      phone="+12125550113", language="es", payer="Demo Health",
                      member_id="DH1003"),
    )


class Records:
    """Reads the database of the test as its owner."""

    def __init__(self, name: str):
        self.name = name

    def rows(self, query, *args) -> list[dict]:
        with psycopg.connect(**Settings().connection_kwargs, row_factory=dict_row) as c:
            return c.execute(query, args).fetchall()

    def count(self, table: str) -> int:
        query = sql.SQL("SELECT count(*) AS n FROM hb.{}").format(sql.Identifier(table))
        return self.rows(query)[0]["n"]

    def free_slot(self) -> str:
        """The first free opening for a first visit."""
        return str(self.rows("""
            SELECT slot_id FROM hb.slot s WHERE visit_type = 'first' AND NOT EXISTS (
                SELECT FROM hb.appointment a WHERE a.status = 'booked'
                AND a.provider_id = s.provider_id AND a.during && s.during)
            ORDER BY lower(during), provider_id LIMIT 1""")[0]["slot_id"])

    def tables_containing(self, word: str) -> list[str]:
        tables = self.rows("""
            SELECT schemaname, tablename FROM pg_tables
            WHERE schemaname NOT IN ('pg_catalog', 'information_schema')""")
        query = sql.SQL("SELECT EXISTS (SELECT FROM {} t WHERE t::text ILIKE %s) AS found")
        return [
            t["tablename"] for t in tables
            if self.rows(query.format(sql.Identifier(t["schemaname"], t["tablename"])),
                         f"%{word}%")[0]["found"]
        ]

    def outage(self, down: bool) -> None:
        """Cuts every connection to this database and refuses new ones, or undoes it."""
        admin = {**Settings().connection_kwargs, "dbname": "postgres"}
        with psycopg.connect(**admin, autocommit=True) as c:
            c.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}").format(
                sql.Identifier(self.name), sql.Literal(not down)))
            if down:
                c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                          "WHERE datname = %s", (self.name,))


@pytest.fixture
def records(database):
    return Records(database)


class Call:
    """One conversation that uses the operations directly, without a dialogue."""

    def __init__(self, client):
        self._client, self.ref = client, str(uuid4())

    def start(self, name: str, **args) -> Future:
        tools = self._client.app.state.tools
        return self._client.portal.start_task_soon(tools.call, name, args, self.ref)

    def __call__(self, name: str, **args):
        return self.start(name, **args).result(timeout=20)

    def enroll(self, person: dict):
        self("record_consent", kind="data_use", granted=True)
        return self("enroll_patient", **person, key=str(uuid4()))


@pytest.fixture
def new_call(client):
    if not hasattr(client.app.state, "tools"):
        pytest.xfail("The operations are not connected yet (app.state.tools)")
    return lambda: Call(client)


class Chat:
    """What a patient does on the page: write, and read the replies."""

    def __init__(self, client):
        self._client = client
        self.ref = client.post("/api/chat/sessions").json()["call_ref"]

    def write(self, text: str) -> list[str]:
        response = self._client.post(
            f"/api/chat/sessions/{self.ref}/messages", json={"text": text})
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()]
        return [event["message"] for event in events if "message" in event]


@pytest.fixture
def new_chat(client):
    if isinstance(client.app.state.dialogue, SimulatedDialogue):
        pytest.xfail("The dialogue is not connected yet")
    return lambda: Chat(client)
