import json
from uuid import uuid4

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import ValidationError

from healthbot.access import require_role
from healthbot.contracts import ToolResult
from healthbot.main import create_app
from healthbot.settings import Settings


def test_service_and_page_answer(client):
    assert client.get("/health/ready").json()["database"] == "ok"
    assert "Solo datos ficticios" in client.get("/").text


def send(client, text):
    call_ref = client.post("/api/chat/sessions").json()["call_ref"]
    response = client.post(f"/api/chat/sessions/{call_ref}/messages", json={"text": text})
    assert response.status_code == 200
    return [json.loads(line) for line in response.text.splitlines()]


def test_chat_answers_without_any_key(client):
    [event] = send(client, "Hola")
    assert event["message"].startswith("[Simulado]")


def test_messages_sent_before_a_failure_still_reach_the_patient(local_settings):
    class FailsAfterFirstMessage:
        async def turn(self, call_ref, text, send):
            await send("first")
            raise RuntimeError("private words")

    app = create_app(local_settings, FailsAfterFirstMessage())
    with TestClient(app, base_url="http://localhost") as client:
        assert send(client, "Hola") == [{"message": "first"}, {"error": "unavailable"}]


def test_invalid_request_does_not_repeat_what_the_patient_wrote(client):
    response = client.post(
        f"/api/chat/sessions/{uuid4()}/messages", json={"text": {"x": "private words"}}
    )
    assert response.status_code == 422
    assert "private words" not in response.text


def test_without_database_the_service_lives_and_the_chat_still_answers():
    settings = Settings(environment="local", demo_access=True, db_port=1)
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503
        assert "message" in send(client, "Hola")[0]


def test_roles_are_checked_by_the_server(local_settings):
    app = create_app(local_settings)

    @app.router.get("/api/only-support", dependencies=[Depends(require_role("support"))])
    def only_support():
        return "ok"

    app.router.routes.insert(0, app.router.routes.pop())  # before the static files

    with TestClient(app, base_url="http://localhost") as client:
        def status(user):
            headers = {"X-Demo-User": user} if user else {}
            return client.get("/api/only-support", headers=headers).status_code

        assert status("demo-support") == 200
        assert status("demo-business") == 403
        assert status("nobody") == 401
        assert status(None) == 401


def test_demo_users_do_not_exist_when_demo_access_is_off(database):
    with TestClient(create_app(Settings()), base_url="http://localhost") as client:
        headers = {"X-Demo-User": "demo-support"}
        assert client.get("/api/console/me", headers=headers).status_code == 401
        assert client.get("/api/console/demo-users").json() == []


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
