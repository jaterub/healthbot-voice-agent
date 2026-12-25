import psycopg
import pytest

from healthbot.orchestration.cases import CASES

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
            return {t: connection.execute(f'select count(*) from hb."{t}"').fetchone()[0] for (t,) in tables}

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
