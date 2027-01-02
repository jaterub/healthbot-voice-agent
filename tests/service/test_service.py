import json
from importlib.resources import files
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from healthbot.access import DEMO_USERS
from healthbot.contracts import ToolResult
from healthbot.data import demo
from healthbot.main import create_app
from healthbot.settings import Settings


def test_service_and_page_answer(client):
    assert client.get("/health/ready").json()["database"] == "ok"
    assert "Solo datos ficticios" in client.get("/").text
    assert "Incidencias" in client.get("/console.js").text
    assert 'src="console.js"' in client.get("/console.html").text


def test_emergency_notice_is_in_the_page_itself(client):
    # It must be seen even if the script or the service fail.
    page = client.get("/").text
    for text in ("¿Es una emergencia?", "Is this an emergency?", 'href="tel:911"', 'href="tel:988"'):
        assert text in page


def test_page_keeps_the_approved_words_for_when_the_model_is_down(client):
    messages = json.loads(files("healthbot.orchestration").joinpath("messages_e1.json").read_text("utf-8"))
    page = client.get("/chat.js").text
    for text in messages["messages"]["sys_model_down"].values():
        assert "988" in text
        assert text in page


def test_page_says_that_the_model_is_simulated_until_the_service_denies_it(client):
    assert '<p id="simulated" data-t="simulated">Modelo simulado' in client.get("/").text


def send(client, text):
    call_ref = client.post("/api/chat/sessions").json()["call_ref"]
    response = client.post(f"/api/chat/sessions/{call_ref}/messages", json={"text": text})
    assert response.status_code == 200
    return [json.loads(line) for line in response.text.splitlines()]


def test_chat_answers_without_any_key(client):
    [question] = send(client, "Hola")  # the page itself has greeted the patient
    assert "¿Está de acuerdo?" in question["message"]


def test_the_page_can_tell_whether_the_model_is_simulated(client, local_settings):
    assert client.get("/api/chat/info").json() == {"simulated": True}
    real = create_app(local_settings.model_copy(update={"model": "any:model"}))
    with TestClient(real, base_url="http://localhost") as client:
        assert client.get("/api/chat/info").json() == {"simulated": False}


def test_messages_sent_before_a_failure_still_reach_the_patient(local_settings):
    class FailsAfterFirstMessage:
        async def turn(self, call_ref, text, send):
            await send("first")
            raise RuntimeError("private words")

        async def close(self, call_ref):
            pass

    app = create_app(local_settings, FailsAfterFirstMessage())
    with TestClient(app, base_url="http://localhost") as client:
        assert send(client, "Hola") == [{"message": "first"}, {"error": "unavailable"}]


def test_invalid_request_does_not_repeat_what_the_patient_wrote(client):
    response = client.post(
        f"/api/chat/sessions/{uuid4()}/messages", json={"text": {"x": "private words"}}
    )
    assert response.status_code == 422
    assert "private words" not in response.text


def test_without_database_the_service_lives_and_the_chat_still_answers(tmp_path):
    settings = Settings(
        environment="local", demo_access=True, db_port=1, outbox_path=tmp_path / "outbox"
    )
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503
        assert "message" in send(client, "Hola")[0]


def test_demo_users_do_not_exist_when_demo_access_is_off(database, tmp_path):
    settings = Settings(outbox_path=tmp_path / "outbox")
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        headers = {"X-Demo-User": "demo-support-1"}
        assert client.get("/api/console/me", headers=headers).status_code == 401
        assert client.get("/api/console/demo-users").json() == {}


def test_demo_access_refuses_to_start_outside_local(monkeypatch):
    with pytest.raises(ValidationError):
        Settings(environment="production", demo_access=True)
    monkeypatch.setenv("CONTAINER_APP_NAME", "anything")
    with pytest.raises(ValidationError):
        Settings(environment="local", demo_access=True)


def test_demo_access_only_answers_on_this_computer(client):
    assert client.get("/health/live", headers={"Host": "example.com"}).status_code == 400


def test_an_outage_never_looks_like_a_business_result():
    ToolResult(technical_status="ok", business_result="booked")
    ToolResult(technical_status="unavailable")
    with pytest.raises(ValidationError):
        ToolResult(technical_status="unavailable", business_result="not_found")
    with pytest.raises(ValidationError):
        ToolResult(technical_status="ok")


def test_demo_users_match_the_demo_data(demo_database):
    with psycopg.connect(demo_database) as connection:
        rows = connection.execute(
            "select provider_subject, staff_id::text, display_name, array_agg(role) "
            "from hb.staff join hb.staff_role using (staff_id) group by 1, 2, 3"
        ).fetchall()
    assert {(s, i, n, tuple(sorted(r))) for s, i, n, r in rows} == {
        (s, u.staff_id, u.display_name, tuple(sorted(u.roles))) for s, u in DEMO_USERS.items()
    }


def test_demo_data_can_be_loaded_again_but_never_outside_local(demo_database):
    demo.load(Settings(environment="local"))
    with pytest.raises(RuntimeError):
        demo.load(Settings())
