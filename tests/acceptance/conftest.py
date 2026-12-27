"""Release cases for E1. They check what is left in PostgreSQL, not only the answer.

The conversation, the operations, the database and the console are the real ones. Only the
language model is scripted, so these cases say nothing about how well a model understands.
"""
import json
from concurrent.futures import Future
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from healthbot.orchestration.dialogue import TextDialogue
from healthbot.orchestration.messages import text as fixed_text
from healthbot.orchestration.model import ModelError, ScriptedModel
from healthbot.orchestration.records import MemoryRunLog
from healthbot.settings import Settings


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

    def __init__(self):
        self.name = Settings().db_name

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
def records(demo_database):
    return Records()


class Call:
    """One conversation that uses the operations directly, without a dialogue."""

    def __init__(self, client):
        self._client, self.ref = client, str(uuid4())

    def start(self, name: str, /, **args) -> Future:
        tools = self._client.app.state.tools
        return self._client.portal.start_task_soon(tools.call, name, args, self.ref)

    def __call__(self, name: str, /, **args):
        return self.start(name, **args).result(timeout=20)

    def enroll(self, person: dict):
        self("record_consent", kind="data_use", granted=True)
        return self("enroll_patient", **person, key=str(uuid4()))


@pytest.fixture
def new_call(client):
    return lambda: Call(client)


NOTICES = [fixed_text("sys_model_down", language) for language in ("es", "en")]


class Chat:
    """What a patient does on the page. The model does exactly what each message says."""

    def __init__(self, client, model):
        self._client, self._model = client, model
        self.ref = client.post("/api/chat/sessions").json()["call_ref"]

    def write(self, text: str, *actions, screen="none") -> list[str]:
        """`screen` is what the model thinks of this message: is it an emergency?
        Without actions, the model is down for everything."""
        self._model.do(actions, screen if actions else ModelError("model_unavailable"))
        response = self._client.post(
            f"/api/chat/sessions/{self.ref}/messages", json={"text": text})
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines()]
        if "error" in events[-1]:  # the page opens the callback form, after the notice
            assert events.pop() == {"error": "unavailable"}
            assert events[-1]["message"] in NOTICES
        return [event["message"] for event in events]  # an error anywhere else fails here

    def leave_message(self, **form) -> dict:
        """The form that the page offers when the conversation cannot continue."""
        response = self._client.post(f"/api/chat/sessions/{self.ref}/callback", json=form)
        assert response.status_code == 200
        return response.json()

    def until_openings(self, person: dict) -> list[str]:
        """Consent, details read back, enrollment and openings shown."""
        self.write("Hola, quiero una cita", "¿Está de acuerdo?")
        self.write("Sí", ("record_consent", {"granted": True}), "Dígame sus datos")
        self.write("Mis datos", ("enroll_patient", person))
        return self.write("Todo bien", ("enroll_patient", person), ("find_slots", {"range": {}}))


class Model(ScriptedModel):
    def do(self, actions, screen) -> None:
        self._actions, self.screens = list(actions), [screen] * 2  # it is asked twice if it fails


@pytest.fixture
def runs():
    """What engineering can see of each conversation."""
    return MemoryRunLog()


@pytest.fixture
def new_chat(client, runs):
    model = Model([])
    client.app.state.dialogue = TextDialogue(client.app.state.tools, runs, lambda: model)
    return lambda: Chat(client, model)


@pytest.fixture
def book_first_opening():
    """The model books the first opening that it was shown."""
    def action(messages):
        shown = [json.loads(m.content) for m in messages if m.type == "tool"]
        slots = [s for answer in shown for s in answer.get("data", {}).get("slots", [])]
        return "book_appointment", {"slot_id": slots[0]["slot_id"]}
    return action


class Staff:
    """What a person of the clinic does in the console."""

    def __init__(self, client, user: str):
        self._client, self._headers = client, {"X-Demo-User": user}

    def get(self, path: str, **params):
        return self._client.get(f"/api/console/{path}", headers=self._headers, params=params)

    def post(self, path: str, **body):
        return self._client.post(f"/api/console/{path}", headers=self._headers, json=body)

    def cases(self, **params) -> list[dict]:
        return self.get("cases", **params).json()["data"]["cases"]

    def act(self, case: dict, action: str, **body) -> str:
        return self.post(f"cases/{case['case_id']}/{action}", **body).json()["business_result"]


@pytest.fixture
def staff(client):
    return SimpleNamespace(
        one=Staff(client, "demo-support-1"), two=Staff(client, "demo-support-2"),
        engineering=Staff(client, "demo-engineering"), business=Staff(client, "demo-business"),
    )
