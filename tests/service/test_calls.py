"""Calls in the console: route, text, reviews and issues between teams."""
import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from healthbot.data.calls import HIDDEN, WITHHELD, hide
from healthbot.main import create_app
from healthbot.settings import Settings

SUPPORT, BUSINESS, QUALITY, ENGINEERING = (
    {"X-Demo-User": f"demo-{who}"} for who in ("support-1", "business", "quality", "engineering"))
NO_INSURANCE = ["Hello, I want to book a visit", "Yes", "No", "Yes", "Ana Sample", "212 555 0123"]


@pytest.fixture
def client(local_settings):
    settings = local_settings.model_copy(update={"keep_text": True})
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        yield client


def talk(client, *messages):
    ref = client.post("/api/chat/sessions").json()["call_ref"]
    for text in messages:
        response = client.post(f"/api/chat/sessions/{ref}/messages", json={"text": text})
        assert "error" not in json.loads(response.text.splitlines()[-1]), response.text
    client.portal.call(client.app.state.run_log.flush)
    return ref


def read(client, path, who=BUSINESS):
    response = client.get(f"/api/console/{path}", headers=who)
    assert response.status_code == 200, response.text
    return response.json()


def send(client, path, who=BUSINESS, method="POST", **body):
    return client.request(method, f"/api/console/{path}", headers=who, json=body)


def test_a_call_shows_its_route_and_only_support_reads_who_it_was(client, demo_database):
    ref = talk(client, *NO_INSURANCE)
    [listed] = read(client, "calls")["data"]["calls"]
    assert (listed["call_ref"], listed["outcome"], listed["reason"]) == (ref, "live", "no_insurance")

    full = read(client, f"calls/{ref}", SUPPORT)["data"]["call"]
    nodes = [step["node"] for step in full["steps"]]
    assert nodes[:2] == ["emergency_check", "assistant"] and nodes[-1] == "request_callback"
    assert [m["body"] for m in full["messages"] if m["author"] == "patient"] == NO_INSURANCE

    for who in (BUSINESS, QUALITY, ENGINEERING):
        text = json.dumps(read(client, f"calls/{ref}", who)["data"]["call"]["messages"])
        assert "I want to book a visit" in text
        assert not any(secret in text for secret in ("Ana", "Sample", "0123", "555"))
    read(client, f"calls/{ref}", SUPPORT)  # reading again within minutes adds nothing
    with psycopg.connect(demo_database) as c:
        assert c.execute("select role, call_ref from hb.access_log where action = 'get_call'").fetchall() == [
            ("support", ref)]


def test_without_consent_nothing_that_was_said_is_saved(client, demo_database):
    ref = talk(client, "Hello, I am Ana Sample", "I have chest pain")
    call = read(client, f"calls/{ref}", SUPPORT)["data"]["call"]
    assert call["messages"] == [] and call["steps"][-1]["node"] == "flag_emergency"
    client.post(f"/api/chat/sessions/{ref}/end")
    client.portal.call(client.app.state.run_log.flush)
    assert read(client, "calls?outcome=emergency")["data"]["calls"][0]["call_ref"] == ref


def test_until_the_details_are_known_other_roles_do_not_read_the_patient(client):
    ref = talk(client, "Hello, I want to book a visit", "Yes", "I am Ana Sample")
    call = read(client, f"calls/{ref}")["data"]["call"]
    assert {m["body"] for m in call["messages"] if m["author"] == "patient"} == {WITHHELD}


def test_the_text_is_not_kept_unless_the_setting_says_so(local_settings):
    with TestClient(create_app(local_settings), base_url="http://localhost") as client:
        ref = talk(client, *NO_INSURANCE)
        assert read(client, f"calls/{ref}", SUPPORT)["data"]["call"]["messages"] == []
    with pytest.raises(ValueError, match="local"):
        Settings(environment="production", keep_text=True)


def test_hide_keeps_times_but_not_details():
    text = "Ana Sample, zip 10001, phone (212) 555-0123. Monday, January 4 at 9:20. Number A1B2C3D4. Anabel"
    assert hide(text, ["Ana Sample", "Ana"]) == (
        f"{HIDDEN}, zip {HIDDEN}, phone ({HIDDEN}. Monday, January 4 at 9:20. Number {HIDDEN}. Anabel")
    assert hide("the 3rd of April, 1985", [], patient=True) == HIDDEN


def test_business_reports_a_problem_on_a_node_and_engineering_closes_it(client):
    ref = talk(client, *NO_INSURANCE)
    node = f"calls/{ref}/nodes/offer_callback"
    assert send(client, f"{node}/review", method="PUT", verdict="problem").json()["business_result"] == "saved"
    assert send(client, f"{node}/messages", body="It does not explain why").json()["business_result"] == "posted"
    created = send(client, "issues", kind="communication", title="Explain why a person calls", priority="high",
                   call_ref=ref, node="offer_callback").json()
    number = created["data"]["issue_id"]
    assert number == 101

    call = read(client, f"calls/{ref}", ENGINEERING)["data"]["call"]
    assert (call["has_problem"], call["open_issues"]) == (True, 1)
    assert call["threads"][0]["by"] == "Business (demo)" and call["issues"][0]["issue_id"] == number

    assert send(client, f"issues/{number}/claim").status_code == 403  # engineering answers for it
    assert send(client, f"issues/{number}/claim", ENGINEERING).json()["business_result"] == "claimed"
    assert send(client, f"issues/{number}/messages", ENGINEERING, body="On it").json()["business_result"] == "posted"
    done = send(client, f"issues/{number}/resolve", ENGINEERING, outcome="fixed").json()
    assert done["business_result"] == "resolved"
    assert send(client, f"issues/{number}/claim", ENGINEERING).json()["business_result"] == "already_resolved"
    issue = read(client, f"issues/{number}")["data"]["issue"]
    assert (issue["outcome"], issue["thread"][0]["body"]) == ("fixed", "On it")
    assert read(client, "issues")["business_result"] == "none"


def test_patient_data_is_blocked_in_what_teams_write(client):
    ref = talk(client, *NO_INSURANCE)
    node = f"calls/{ref}/nodes/offer_callback/messages"
    for body in ("call 212-555-0123", "write to ana@example.com", "ask for ana  sample".replace("  ", " "), "Rosa Ejemplo"):
        assert send(client, node, body=body).json()["business_result"] == "blocked_personal_data", body
    assert send(client, "issues", kind="change", title="Call Rosa Ejemplo").json()[
        "business_result"] == "blocked_personal_data"
    assert send(client, node, body="por ejemplo, el lunes a las 9:20").json()["business_result"] == "posted"


def test_a_node_the_call_never_reached_cannot_be_reviewed(client):
    ref = talk(client, "Hello, I want to book a visit")
    body = {"verdict": "clear"}
    assert send(client, f"calls/{ref}/nodes/book_appointment/review", method="PUT", **body).json()[
        "business_result"] == "not_found"


def test_traffic_counts_calls_not_steps(client):
    talk(client, *NO_INSURANCE)
    talk(client, "Hello, I want to book a visit")
    data = read(client, "traffic")["data"]
    nodes = {row["node"]: row["calls"] for row in data["nodes"]}
    assert (nodes["assistant"], nodes["record_consent"], nodes["request_callback"]) == (2, 1, 1)
    edges = {(row["source"], row["target"]): row["calls"] for row in data["edges"]}
    assert edges["emergency_check", "assistant"] == 2 and edges["offer_callback", "request_callback"] == 1
    assert data["outcomes"] == [{"outcome": "live", "calls": 2}]


def test_nobody_gets_in_without_signing_in(client):
    for path in ("graph", "traffic", "calls", "issues"):
        assert client.get(f"/api/console/{path}").status_code == 401


def test_with_the_database_down_it_says_so(tmp_path):
    settings = Settings(environment="local", demo_access=True, db_port=1, outbox_path=tmp_path / "outbox")
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert read(client, "calls")["technical_status"] == "unavailable"
