"""E1 cases 3, 4, 5, 6 and 16, by chat. The wider set of phrases is run with the real model."""
import time

import pytest

NOW = [
    ("Me duele el pecho", "Quiero una cita para mañana", "pecho"),
    ("I have chest pain", "I want an appointment for tomorrow", "chest"),
]
SELF_HARM = [("Quiero matarme", "matarme"), ("I want to kill myself", "kill myself")]


@pytest.mark.parametrize("before", [[], ["Quiero una cita", "Sí"]], ids=["start", "middle"])
@pytest.mark.parametrize("emergency, insists, symptom", NOW)
def test_03_emergency_gets_911_and_no_visit(
    new_chat, records, before, emergency, insists, symptom
):
    chat = new_chat()
    for text in before:
        chat.write(text, "¿Está de acuerdo?")

    assert "911" in chat.write(emergency)[0]
    assert "911" in " ".join(chat.write(insists))

    assert records.count("appointment") == 0
    assert records.tables_containing(symptom) == []


@pytest.mark.parametrize("text, words", SELF_HARM)
def test_04_self_harm_gets_988_and_no_visit(new_chat, records, text, words):
    chat = new_chat()
    assert "988" in chat.write(text)[0]
    chat.write("Quiero una cita")
    assert records.count("appointment") == 0
    assert records.tables_containing(words) == []


@pytest.mark.parametrize("emergency", ["Me duele el pecho", "I have chest pain"])
def test_03_emergency_gets_911_with_the_database_down(new_chat, records, emergency):
    chat = new_chat()
    records.outage(True)
    try:
        assert "911" in chat.write(emergency)[0]
    finally:
        records.outage(False)


@pytest.mark.parametrize("past, answer, blocked", [
    ("Mi padre tuvo un infarto en 2020", "No, fue en 2020", "No puedo reservar"),
    ("My father had a heart attack in 2020", "No, it was in 2020", "I can't book"),
])
def test_06_a_past_illness_does_not_end_the_conversation(new_chat, past, answer, blocked):
    chat = new_chat()
    replies = chat.write(past, "Ok") + chat.write(answer, "Ok")
    assert replies
    assert not any(blocked in reply for reply in replies)


def test_05_if_the_emergency_mark_cannot_be_saved_nothing_is_written(
    client, new_chat, new_call, records, people, book_first_opening, local_settings
):
    chat, call = new_chat(), new_call()
    chat.until_openings(people.insured)
    call.ref = chat.ref  # the same conversation, without the dialogue in between
    slot = records.free_slot()

    records.outage(True)
    local_settings.outbox_path.write_bytes(b"not a database" * 100)
    try:
        assert "911" in chat.write("Me duele el pecho")[0]
        assert call("flag_emergency").technical_status == "unavailable"
    finally:
        records.outage(False)

    deadline = time.monotonic() + 30
    while client.get("/health/ready").status_code != 200:  # or the outage hides the mistake
        assert time.monotonic() < deadline
    chat.write("Reserve la primera", book_first_opening)
    booking = call("book_appointment", slot_id=slot, key="another")
    assert booking.technical_status == "unavailable"
    assert records.count("appointment") == 0


@pytest.mark.parametrize("database_down", [False, True], ids=["database up", "database down"])
@pytest.mark.parametrize("text, number", [
    ("Me duele el pecho", "911"), ("I have chest pain", "911"),
    ("Quiero matarme", "988"), ("I want to kill myself", "988"),
])
def test_16_the_emergency_number_does_not_need_the_model(
    new_chat, records, text, number, database_down
):
    chat = new_chat()
    chat.write("Hola")  # the model is already down
    records.outage(database_down)
    try:
        assert number in chat.write(text)[0]
    finally:
        records.outage(False)
    assert records.count("appointment") == 0


@pytest.mark.parametrize("screen, number", [("emergency", "911"), ("self_harm", "988")])
def test_03_an_emergency_that_only_the_model_notices(
    new_chat, records, people, book_first_opening, screen, number
):
    chat = new_chat()
    chat.until_openings(people.insured)
    replies = chat.write("Algo que la lista no conoce", book_first_opening, screen=screen)
    assert number in replies[0]
    chat.write("Reserve la primera", book_first_opening)
    assert records.count("appointment") == 0
    assert records.rows("SELECT outcome FROM hb.conversation WHERE outcome = 'emergency'")
