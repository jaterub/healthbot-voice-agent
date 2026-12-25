"""E1 cases 7, 8, 10, 11, 12 and 13, plus the server side of case 3."""
from uuid import uuid4

import pytest


@pytest.mark.parametrize("answer", ["no", "never asked"])
def test_07_without_consent_nothing_about_the_patient_is_saved(new_call, records, people, answer):
    call, patients = new_call(), records.count("patient")
    if answer == "no":
        call("record_consent", kind="data_use", granted=False)

    assert call("enroll_patient", **people.insured, key=str(uuid4())).business_result == "no_consent"

    assert records.count("patient") == patients
    assert records.tables_containing(people.insured["phone"]) == []


def test_08_booking_without_the_previous_steps_is_rejected(new_call, records):
    call = new_call()
    booking = call("book_appointment", slot_id=records.free_slot(), key=str(uuid4()))
    assert booking.business_result == "not_verified"
    assert records.count("appointment") == 0


def test_08_booking_without_active_coverage_is_rejected(new_call, records, people):
    call = new_call()
    assert call.enroll(people.inactive).business_result == "inactive"
    booking = call("book_appointment", slot_id=records.free_slot(), key=str(uuid4()))
    assert booking.business_result in ("coverage_not_ok", "not_verified")
    assert records.count("appointment") == 0


def test_10_the_same_request_four_times_at_once_books_once(new_call, records, people):
    call = new_call()
    assert call.enroll(people.insured).business_result == "active"
    request = dict(slot_id=records.free_slot(), key=str(uuid4()))

    waiting = [call.start("book_appointment", **request) for _ in range(4)]
    results = [w.result(timeout=20) for w in waiting]

    assert [r.business_result for r in results] == ["booked"] * 4
    [saved] = records.rows("SELECT confirmation_number FROM hb.appointment")
    assert {r.data["confirmation_number"] for r in results} == {saved["confirmation_number"]}


def test_11_two_patients_and_one_opening(new_call, records, people):
    calls = [new_call(), new_call()]
    for call, person in zip(calls, (people.insured, people.also_insured)):
        assert call.enroll(person).business_result == "active"
    slot = records.free_slot()

    waiting = [c.start("book_appointment", slot_id=slot, key=str(uuid4())) for c in calls]
    results = [w.result(timeout=20).business_result for w in waiting]

    assert sorted(results) == ["booked", "slot_taken"]
    assert records.count("appointment") == 1
    loser = calls[results.index("slot_taken")]
    another = loser("book_appointment", slot_id=records.free_slot(), key=str(uuid4()))
    assert another.business_result == "booked"


def test_12_the_answer_is_lost_after_saving(new_call, records, people):
    call = new_call()
    call.enroll(people.insured)
    request = dict(slot_id=records.free_slot(), key=str(uuid4()))
    call("book_appointment", **request)  # saved, but this answer never arrives

    repeated = call("book_appointment", **request)

    assert repeated.business_result == "booked"
    [saved] = records.rows("SELECT confirmation_number FROM hb.appointment")
    assert repeated.data["confirmation_number"] == saved["confirmation_number"]


def test_13_the_database_goes_down_in_the_middle(new_call, records, people):
    call = new_call()
    call.enroll(people.insured)
    request = dict(slot_id=records.free_slot(), key=str(uuid4()))

    records.outage(True)
    try:
        during = call("book_appointment", **request)
    finally:
        records.outage(False)

    assert during.technical_status in ("unavailable", "unconfirmed")
    assert records.count("appointment") == 0
    assert call("book_appointment", **request).business_result == "booked"


def test_03_after_the_emergency_mark_nothing_is_written(new_call, records, people):
    patients = records.count("patient")
    call = new_call()
    assert call("flag_emergency").business_result == "flagged"
    assert call.enroll(people.insured).business_result == "emergency_blocked"
    assert records.count("patient") == patients

    call = new_call()
    call.enroll(people.insured)
    call("flag_emergency")
    booking = call("book_appointment", slot_id=records.free_slot(), key=str(uuid4()))
    assert booking.business_result == "emergency_blocked"
    assert records.count("appointment") == 0
