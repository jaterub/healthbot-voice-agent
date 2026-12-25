import psycopg
import pytest
from fastapi.testclient import TestClient

from healthbot.main import create_app
from healthbot.orchestration.cases import CASES
from healthbot.settings import Settings

URL = "/api/console/use-cases"
ENGINEER = {"X-Demo-User": "demo-engineering"}


def test_catalogue_and_diagram_name_the_same_nodes(client):
    body = client.get(URL, headers=ENGINEER).json()
    assert [case["id"] for case in body["cases"]] == list(CASES)
    nodes = {node["id"] for node in body["diagram"]["nodes"]}
    assert {node for case in body["cases"] for node in case["expected_nodes"]} <= nodes
    assert {end for edge in body["diagram"]["edges"] for end in (edge["source"], edge["target"])} <= nodes


@pytest.mark.parametrize("case_id", CASES)
def test_each_case_follows_its_expected_route(client, case_id):
    response = client.post(f"{URL}/{case_id}/runs", headers=ENGINEER)
    assert response.status_code == 201
    body = response.json()
    assert (body["matched"], body["diverged_at"]) == (True, None)
    assert [step["node"] for step in body["steps"]] == list(CASES[case_id].expected_nodes)


def test_a_test_run_leaves_clients_appointments_and_cases_untouched(client, demo_database):
    def rows():
        with psycopg.connect(demo_database) as connection:
            tables = connection.execute(
                "select table_name from information_schema.tables where table_schema = 'hb' and table_type = 'BASE TABLE'"
            ).fetchall()
            return {t: connection.execute(f'select count(*) from hb."{t}"').fetchone()[0] for (t,) in tables if t not in ("run", "run_step")}

    before = rows()
    assert before
    for case_id in CASES:
        assert client.post(f"{URL}/{case_id}/runs", headers=ENGINEER).status_code == 201
    assert rows() == before


def test_only_engineering_can_see_or_run_cases(client):
    for user, status in (("demo-support-1", 403), ("demo-business", 403), ("nobody", 401)):
        headers = {"X-Demo-User": user}
        assert client.get(URL, headers=headers).status_code == status
        assert client.post(f"{URL}/new_patient_booked/runs", headers=headers).status_code == status


def test_unknown_case(client):
    assert client.post(f"{URL}/nothing/runs", headers=ENGINEER).status_code == 404


def test_a_test_run_is_saved_and_can_be_opened(client):
    run_id = client.post(f"{URL}/no_insurance_callback/runs", headers=ENGINEER).json()["run_id"]
    [saved] = client.get(f"{URL}/runs", headers=ENGINEER).json()["data"]["runs"]
    assert (saved["run_id"], saved["origin"], saved["matched_expected"], saved["incomplete"]) == (
        run_id, "test", True, False)
    opened = client.get(f"{URL}/runs/{run_id}", headers=ENGINEER)
    assert [step["node"] for step in opened.json()["data"]["run"]["steps"]] == list(
        CASES["no_insurance_callback"].expected_nodes)
    assert "Luis" not in opened.text and "2125550124" not in opened.text


def test_the_history_is_only_for_engineering(client):
    for path in ("runs", "runs/00000000-0000-4000-8000-000000000000"):
        assert client.get(f"{URL}/{path}", headers={"X-Demo-User": "demo-support-1"}).status_code == 403


def test_without_a_database_the_case_still_runs_and_the_history_says_so():
    settings = Settings(environment="local", demo_access=True, db_port=1)
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert client.post(f"{URL}/no_insurance_callback/runs", headers=ENGINEER).json()["matched"]
        assert client.get(f"{URL}/runs", headers=ENGINEER).json()["technical_status"] == "unavailable"
