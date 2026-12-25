"""E1 cases 1, 2, 9, 12 (by chat), 14 and 15: whole journeys, from the chat to the console."""
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest

from healthbot.main import create_app
from healthbot.orchestration.dialogue import TextDialogue
from healthbot.orchestration.model import ModelError

LUIS = {"language": "es", "name": "Luis Ficticio", "phone": "+12125550111"}


def as_read(phone: str) -> str:
    """+12125550111 is shown as (212) 555-0111."""
    return f"({phone[2:5]}) {phone[5:8]}-{phone[8:]}"


def test_the_service_starts_with_the_real_conversation(local_settings):
    assert isinstance(create_app(local_settings).state.dialogue, TextDialogue)


def test_01_a_new_insured_patient_gets_an_appointment(
    new_chat, records, staff, people, book_first_opening
):
    chat, patients, person = new_chat(), records.count("patient"), people.insured
    chat.write("Hola, quiero una cita", "¿Está de acuerdo?")
    chat.write("Sí", ("record_consent", {"granted": True}), "Dígame sus datos")

    [readback] = chat.write("Mis datos", ("enroll_patient", person))
    for detail in ("first_name", "last_name", "zip", "payer", "member_id"):
        assert person[detail] in readback
    assert as_read(person["phone"]) in readback
    assert "15 de enero de 1990" in readback
    assert records.count("patient") == patients, "Saved before the patient confirmed"

    chat.write("Todo bien", ("enroll_patient", person), ("find_slots", {"range": {}}))
    [confirmation] = chat.write("La primera", book_first_opening)

    [saved] = records.rows("SELECT confirmation_number FROM hb.appointment WHERE status = 'booked'")
    assert saved["confirmation_number"] in confirmation

    [found] = staff.one.post(
        "patients/search", query_type="last_name", query=person["last_name"]
    ).json()["data"]["patients"]
    assert (found["coverage"], bool(found["next_appointment"])) == ("active", True)
    record = staff.one.get(f"patients/{found['patient_id']}").json()["data"]["patient"]
    assert [a["confirmation_number"] for a in record["appointments"]] == [
        saved["confirmation_number"]]


def test_02_a_patient_without_insurance_becomes_a_case_that_someone_closes(
    new_chat, records, staff
):
    chat = new_chat()
    chat.write("Hola, quiero una cita", "¿Está de acuerdo?")
    chat.write("Sí", ("record_consent", {"granted": True}), "¿Tiene seguro?")
    chat.write("No tengo seguro", ("offer_callback", {"reason": "no_insurance"}))
    assert records.count("staff_case") == 0, "Saved before the patient gave permission"
    [answer] = chat.write("Sí, llámenme", ("request_callback", {"permission": True, **LUIS}))
    assert as_read(LUIS["phone"]) in answer

    [case] = staff.one.cases()
    assert (case["reason"], case["name"], case["phone"], case["language"]) == (
        "no_insurance", LUIS["name"], LUIS["phone"], "es")
    assert staff.one.act(case, "claim") == "claimed"
    assert staff.two.act(case, "release") == "released"
    assert staff.two.act(case, "claim") == "claimed"
    assert staff.two.act(case, "resolve", outcome="self_pay") == "resolved"

    assert staff.one.cases() == []
    [closed] = staff.one.cases(state="resolved")
    assert (closed["outcome"], closed["resolved_by"]) == ("self_pay", "Support Two (demo)")
    assert closed["resolved_at"]
    history = [(e["action"], e["by"]) for e in closed["history"]]
    assert history[1:] == [
        ("claimed", "Support One (demo)"), ("released", "Support Two (demo)"),
        ("claimed", "Support Two (demo)"), ("resolved", "Support Two (demo)")]
    assert all(e["at"] for e in closed["history"])


@pytest.mark.parametrize("change, reason", [
    ({"dob": "2015-01-15"}, "minor"), ({"payer": "Test Mutual"}, "payer_not_accepted"),
])
def test_02_a_promised_review_always_leaves_a_case(new_chat, staff, people, change, reason):
    """If the patient is told that a person will look at it, support must see a case."""
    person, chat = people.insured | change, new_chat()
    chat.write("Hola, quiero una cita", "¿Está de acuerdo?")
    chat.write("Sí", ("record_consent", {"granted": True}), "Dígame sus datos")
    chat.write("Mis datos", ("enroll_patient", person))
    replies = chat.write("Todo bien", ("enroll_patient", person))
    assert "¿Me permite guardar" in replies[-1]
    chat.write("Sí", ("request_callback", {"permission": True, **LUIS}))
    assert [(c["reason"], c["phone"]) for c in staff.one.cases()] == [(reason, LUIS["phone"])]


def test_02_a_wrong_detail_is_asked_again(new_chat, runs, people):
    """A zip code with four digits is a typing mistake, not a technical failure."""
    typo = people.insured | {"zip": "1000"}
    chat = new_chat()
    chat.write("Hola, quiero una cita", "¿Está de acuerdo?")
    chat.write("Sí", ("record_consent", {"granted": True}), "Dígame sus datos")
    chat.write("Mis datos", ("enroll_patient", typo))
    replies = chat.write("Todo bien", ("enroll_patient", typo), "¿Me repite el código postal?")
    assert replies == ["¿Me repite el código postal?"]


def test_09_engineering_and_logs_never_show_patient_data(
    new_chat, records, runs, staff, people, book_first_opening, caplog
):
    caplog.set_level(logging.DEBUG)
    person, chat = people.insured, new_chat()
    chat.until_openings(person)
    chat.write("La primera", book_first_opening)
    other = new_chat()
    other.write("Quiero que me llamen", ("offer_callback", {"reason": "person_requested"}))
    other.write("Sí", ("request_callback", {"permission": True, **LUIS}))
    [appointment] = records.rows("SELECT confirmation_number, patient_id FROM hb.appointment")
    [case] = staff.one.cases()

    private = [person["last_name"], person["phone"], person["phone"][2:], person["dob"],
               person["member_id"], LUIS["name"], LUIS["phone"], "Mis datos",
               appointment["confirmation_number"]]
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("healthbot"))
    assert runs.steps
    for visible in (repr(runs.runs), repr(runs.steps), ours):
        assert [word for word in private if word in visible] == []

    for user in (staff.engineering, staff.business):
        answers = [user.get("cases"), user.post("patients/search"),
                   user.get(f"patients/{appointment['patient_id']}"),
                   user.post(f"cases/{case['case_id']}/claim")]
        assert [a.status_code for a in answers] == [403] * 4
        assert not any(word in a.text for a in answers for word in private)


def test_09_the_saved_route_shows_no_patient_data(client, records, staff, people):
    """The service as it starts, with its own model and its own log in PostgreSQL."""
    ref = client.post("/api/chat/sessions").json()["call_ref"]
    person = people.insured
    details = [person["first_name"], person["last_name"], "15 de enero de 1990", person["zip"],
               person["phone"], person["payer"], person["member_id"]]
    for text in ("Hola, quiero una cita", "Sí", "Sí", *details, "Sí", "La primera"):
        client.post(f"/api/chat/sessions/{ref}/messages", json={"text": text})
    client.portal.call(client.app.state.run_log.flush)
    [booked] = records.rows("SELECT confirmation_number FROM hb.appointment")

    [run] = staff.engineering.get("use-cases/runs").json()["data"]["runs"]
    visible = staff.engineering.get(f"use-cases/runs/{run['run_id']}").text
    assert "book_appointment" in visible
    private = [person["last_name"], person["phone"][2:], person["dob"], "15 de enero",
               person["member_id"], booked["confirmation_number"]]
    assert [word for word in private if word in visible] == []
    assert staff.one.get("use-cases/runs").status_code == 403


def test_12_the_model_dies_right_after_booking(new_chat, records, people, book_first_opening):
    chat = new_chat()
    chat.until_openings(people.insured)
    [answer] = chat.write("La primera", book_first_opening)  # the model does nothing else
    chat.write("¿Quedó reservada?")
    [saved] = records.rows("SELECT confirmation_number FROM hb.appointment")
    assert saved["confirmation_number"] in answer


def test_13_the_database_goes_down_while_booking_by_chat(
    new_chat, records, staff, people, book_first_opening
):
    chat = new_chat()
    chat.until_openings(people.insured)
    records.outage(True)
    try:
        replies = " ".join(chat.write("La primera", book_first_opening))
        saved = chat.leave_message(permission=True, **LUIS)
    finally:
        records.outage(False)
    assert "No la dé por confirmada" in replies and "¿Me permite guardar" in replies
    assert saved["business_result"] == "saved"
    assert records.count("appointment") == 0
    assert LUIS["phone"] in [case["phone"] for case in staff.one.cases()]


def test_14_two_people_claim_the_same_case_at_once(new_chat, staff):
    new_chat().leave_message(permission=True, **LUIS)
    [case] = staff.one.cases()
    people = [staff.one, staff.two] * 4
    with ThreadPoolExecutor(len(people)) as pool:
        results = list(pool.map(lambda person: person.act(case, "claim"), people))
    winners = {id(person) for person, result in zip(people, results) if result == "claimed"}
    assert len(winners) == 1 and set(results) == {"claimed", "already_claimed"}


@pytest.mark.parametrize("when", ["from the start", "in the middle"])
def test_15_the_model_is_down(new_chat, staff, when):
    chat = new_chat()
    if when == "in the middle":
        chat.write("Hola, quiero una cita", "¿Está de acuerdo?")
    replies = chat.write("Hola, quiero una cita")
    assert "¿Quiere que le llame alguien de la clínica?" in replies[-1]
    assert "911" in replies[-1] and "988" in replies[-1]

    assert chat.leave_message(permission=True, **LUIS)["business_result"] == "saved"
    [case] = staff.one.cases()
    assert (case["name"], case["phone"]) == (LUIS["name"], LUIS["phone"])


def test_15_nothing_is_booked_if_nobody_checked_the_message(
    new_chat, records, people, book_first_opening
):
    chat = new_chat()
    chat.until_openings(people.insured)
    replies = chat.write(
        "La primera", book_first_opening, screen=ModelError("model_unavailable"))
    assert "911" in replies[-1] and "988" in replies[-1]
    assert records.count("appointment") == 0
