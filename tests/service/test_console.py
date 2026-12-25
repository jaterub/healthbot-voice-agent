from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient

from healthbot.main import create_app
from healthbot.settings import Settings

ONE, TWO = {"X-Demo-User": "demo-support-1"}, {"X-Demo-User": "demo-support-2"}
FORM = {"permission": True, "reason": "no_insurance", "language": "es",
        "name": "Luis Ficticio", "phone": "212 555 0111"}


def leave_callback(client, **changes):
    ref = client.post("/api/chat/sessions").json()["call_ref"]
    return client.post(f"/api/chat/sessions/{ref}/callback", json=FORM | changes)


def cases(client, who=ONE, **params):
    return client.get("/api/console/cases", headers=who, params=params).json()["data"]["cases"]


def act(client, case, action, who, **body):
    url = f"/api/console/cases/{case['case_id']}/{action}"
    return client.post(url, headers=who, json=body).json()["business_result"]


def test_an_uninsured_patient_becomes_a_case_that_someone_claims_and_closes(client):
    assert leave_callback(client).json()["business_result"] == "saved"
    [case] = cases(client)
    assert (case["reason"], case["phone"]) == ("no_insurance", "+12125550111")
    assert act(client, case, "claim", ONE) == "claimed"
    assert act(client, case, "claim", TWO) == "already_claimed"
    assert act(client, case, "resolve", TWO, outcome="self_pay") == "already_claimed"
    assert act(client, case, "resolve", ONE, outcome="contacted") == "invalid_outcome"
    assert act(client, case, "release", TWO) == "released"
    assert act(client, case, "resolve", TWO, outcome="referred_official") == "resolved"
    assert act(client, case, "resolve", ONE, outcome="self_pay") == "already_resolved"
    assert cases(client) == []
    [closed] = cases(client, state="resolved")
    assert closed["resolved_by"] == "Support Two (demo)"
    assert [e["action"] for e in closed["history"]] == [
        "created", "claimed", "released", "resolved"]


def test_two_people_at_once_cannot_claim_the_same_case(client):
    leave_callback(client)
    [case] = cases(client)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda n: act(client, case, "claim", (ONE, TWO)[n % 2]), range(8)))
    winners = {(ONE, TWO)[n % 2]["X-Demo-User"] for n, r in enumerate(results) if r == "claimed"}
    assert len(winners) == 1


@pytest.mark.parametrize("who", ["demo-engineering", "demo-business"])
def test_other_roles_do_not_see_people_and_the_attempt_is_recorded(client, demo_database, who):
    headers = {"X-Demo-User": who}
    assert client.get("/api/console/cases", headers=headers).status_code == 403
    assert client.post("/api/console/patients/search", headers=headers, json={}).status_code == 403
    assert client.get("/api/console/cases").status_code == 401
    with psycopg.connect(demo_database) as c:
        rows = c.execute("select action from hb.access_log where result = 'denied'").fetchall()
    assert rows == [("list_cases",), ("list_patients",)]


def test_patient_list_and_record(client, demo_database):
    def search(**body):
        return client.post("/api/console/patients/search", headers=ONE, json=body).json()

    [found] = search(query_type="last_name", query="éjem")["data"]["patients"]
    assert (found["last_name"], found["coverage"]) == ("Ejemplo", "not_checked")
    assert "phone" not in found and "dob" not in found
    assert search(query_type="phone", query="(212) 555-0101")["business_result"] == "found"
    assert search(query_type="confirmation_number", query="NOPE")["business_result"] == "none"
    for name in ("open_cases", "provisional", "coverage_problem"):
        assert search(filter=name)["business_result"] == "none"

    url = f"/api/console/patients/{found['patient_id']}"
    record = client.get(url, headers=ONE).json()["data"]["patient"]
    assert record["policies"][0]["member_id_last4"] == "0001"
    assert "DH0001" not in str(record)
    with psycopg.connect(demo_database) as c:
        logged = c.execute(
            "select count(*) from hb.access_log where action = 'get_patient' and patient_id = %s",
            (found["patient_id"],)).fetchone()
    assert logged == (1,)


def test_a_record_is_not_shown_if_the_access_cannot_be_logged(client, demo_database):
    with psycopg.connect(demo_database) as c:
        c.execute("revoke insert on hb.access_log from hb_console")
    response = client.get(
        "/api/console/patients/00000000-0000-4000-8000-0000000000a1", headers=ONE)
    assert response.json()["technical_status"] == "unavailable"
    assert "Ejemplo" not in response.text


def test_provisional_appointment_is_confirmed_by_a_person(client, demo_database):
    with psycopg.connect(demo_database) as c:
        patient = "00000000-0000-4000-8000-0000000000a1"
        c.execute("insert into hb.conversation (call_ref, patient_id) values ('x', %s)", (patient,))
        appointment = c.execute(
            "insert into hb.appointment (patient_id, slot_id, provider_id, visit_type, during, "
            "provisional, call_ref, key) select %s, slot_id, provider_id, visit_type, during, true, "
            "'x', 'k' from hb.slot limit 1 returning appointment_id", (patient,)).fetchone()[0]
        c.execute("insert into hb.staff_case (type, reason, call_ref, language, appointment_id) "
                  "values ('provisional', 'coverage_unavailable', 'x', 'es', %s)", (appointment,))
    [case] = cases(client, type="provisional")
    assert act(client, case, "resolve", ONE, outcome="confirmed") == "resolved"
    with psycopg.connect(demo_database) as c:
        assert c.execute("select status, provisional from hb.appointment").fetchone() == ("booked", False)
        assert c.execute("select result, source from hb.coverage_check").fetchone() == ("active", "staff")


def test_with_the_database_down_callbacks_are_saved_and_support_sees_them(tmp_path):
    settings = Settings(
        environment="local", demo_access=True, db_port=1, outbox_path=tmp_path / "outbox")
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert leave_callback(client).json()["business_result"] == "saved"
        body = client.get("/api/console/cases", headers=ONE).json()
        assert body["data"]["sources"] == {"database": "unavailable", "callback_queue": "ok"}
        assert body["data"]["cases"][0]["waiting_for_database"] is True


def test_a_wrong_phone_is_rejected_without_repeating_it(client):
    response = leave_callback(client, phone="abcdefghijkl")
    assert response.status_code == 422 and "abcdefghijkl" not in response.text
