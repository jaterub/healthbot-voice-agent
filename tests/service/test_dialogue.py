"""The two journeys of the first release: page, graph, operations and database. Only the model is simulated."""
import json
import re

import psycopg
import pytest
from fastapi.testclient import TestClient

from healthbot.data.runs import RunLog
from healthbot.main import create_app

ANA = ["Ana", "Prueba", "15 de enero de 1990", "10001", "212 555 0110", "Demo Health", "DH1001"]


@pytest.fixture
def chat(client):
    ref = client.post("/api/chat/sessions").json()["call_ref"]

    def write(*texts):
        for text in texts:
            answer = client.post(f"/api/chat/sessions/{ref}/messages", json={"text": text})
        return [json.loads(line)["message"] for line in answer.text.splitlines()]

    write.ref = ref
    return write


def rows(url, query):
    with psycopg.connect(url) as c:
        return c.execute(query).fetchall()


def cases(client):
    headers = {"X-Demo-User": "demo-support-1"}
    return client.get("/api/console/cases", headers=headers).json()["data"]["cases"]


def test_a_new_insured_patient_gets_the_appointment_of_the_database(client, chat, demo_database):
    readback = chat("Hola, quiero una cita", "Sí", "Sí", *ANA)[-1]
    assert "15 de enero de 1990" in readback and "¿Está todo bien?" in readback
    chat("Sí")
    [confirmation] = chat("La primera")
    [(number,)] = rows(demo_database, "select confirmation_number from hb.appointment")
    assert number in confirmation
    assert cases(client) == []


def test_the_same_journey_in_english(client, chat, demo_database):
    chat("Hello, I want an appointment", "Yes", "Yes", "Ana", "Prueba", "January 15, 1990", *ANA[3:])
    assert "confirmation number" in chat("Yes", "The second one")[0]
    assert len(rows(demo_database, "select 1 from hb.appointment")) == 1


def test_an_uninsured_patient_becomes_a_case(client, chat):
    chat("Hola, quiero una cita", "Sí", "No tengo")
    [saved] = chat("Sí, soy Luis Ejemplo, 212 555 0124")
    assert "(212) 555-0124" in saved
    [case] = cases(client)
    assert (case["reason"], case["name"], case["phone"]) == (
        "no_insurance", "Luis Ejemplo", "+12125550124")


EVA = ["Eva", "Inactiva", "1979-11-02", "10003", "212 555 0113", "Demo Health", "DH1003"]


@pytest.mark.parametrize("details, reason", [
    ([*ANA[:5], "Test Mutual", "TM1"], "payer_not_accepted"),
    ([*ANA[:5], "Unknown", "X1"], "other"),
    (EVA, "coverage_inactive"),
])
def test_an_insurance_problem_asks_for_permission_and_keeps_the_reason(
    client, chat, details, reason
):
    chat("Hola, quiero una cita", "Sí", "Sí", *details)
    assert "¿Me permite" in chat("Sí")[-1]
    assert cases(client) == []  # nothing is saved before the permission
    chat("Sí")
    [case] = cases(client)
    assert (case["type"], case["reason"]) == ("callback", reason)


def test_an_existing_patient_is_not_told_and_the_case_says_it(client, chat):
    chat("Hola, quiero una cita", "Sí", "Sí", *ANA, "Sí")
    ref = client.post("/api/chat/sessions").json()["call_ref"]
    answers = []
    for text in ["Hola, quiero una cita", "Sí", "Sí", *ANA, "Sí", "Sí"]:
        answers.append(client.post(f"/api/chat/sessions/{ref}/messages", json={"text": text}).text)
    assert not re.search("duplic|ya existe|registrad", " ".join(answers))
    [case] = cases(client)
    assert case["reason"] == "possible_duplicate"


def test_refusing_the_callback_saves_nothing(client, chat):
    chat("Hola, quiero una cita", "Sí", "No tengo", "No")
    assert cases(client) == []


def test_the_route_of_a_conversation_is_saved_and_closed(client, chat):
    runs: RunLog = client.app.state.run_log
    chat("Hola, quiero una cita", "Sí", "No tengo", "Sí, soy Luis Ejemplo, 212 555 0124")
    for _ in range(2):  # ending it again does nothing
        assert client.post(f"/api/chat/sessions/{chat.ref}/end").status_code == 204
    client.portal.call(runs.flush)
    [header] = client.portal.call(runs.list_runs).data["runs"]
    run = client.portal.call(runs.get_run, header["run_id"]).data["run"]
    assert (run["status"], run["result"], run["incomplete"]) == ("handed_off", "callback", False)
    nodes = [step["node"] for step in run["steps"] if step["node"] not in ("assistant", "emergency_check")]
    assert nodes == ["record_consent", "offer_callback", "request_callback"]
    # The whole phone: "555" alone also appears in random identifiers and times.
    assert not re.search(r"Luis|555\W*0124", str(run))


def test_conversations_are_closed_when_the_service_stops(local_settings, demo_database):
    app = create_app(local_settings)
    with TestClient(app, base_url="http://localhost") as client:
        ref = client.post("/api/chat/sessions").json()["call_ref"]
        client.post(f"/api/chat/sessions/{ref}/messages", json={"text": "Hola"})
    assert app.state.dialogue.sessions == {}
    assert rows(demo_database, "select status, result from hb.run") == [("failed", "abandoned")]
