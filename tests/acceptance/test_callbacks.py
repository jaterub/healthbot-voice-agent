"""E1 case 2, the promise behind it: if we say that a person will call, a person can."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from healthbot.contracts import InvalidArguments

FORM = {"permission": True, "reason": "person_requested", "language": "es"}


def test_02_a_callback_without_a_phone_is_not_promised(new_call, staff):
    call = new_call()
    try:
        result = call("request_callback", **FORM, name="Luis Ficticio").business_result
    except InvalidArguments:
        result = "invalid_arguments"
    assert result != "saved"
    assert staff.one.cases() == []


def test_02_a_corrected_phone_reaches_the_console(new_call, staff):
    call = new_call()
    for phone in ("+12125550111", "+12125550199"):
        assert call("request_callback", **FORM, name="Luis", phone=phone).business_result == "saved"
    assert "+12125550199" in [case["phone"] for case in staff.one.cases()]


def test_02_one_callback_that_cannot_be_copied_does_not_hold_the_others(
    client, new_call, records, staff
):
    tools = client.app.state.tools
    # PostgreSQL cannot store the character zero, so the first one never gets in. The operation
    # refuses it since then, so here it is put in the queue directly.
    client.portal.call(tools._outbox.add_callback, {
        "case_id": str(uuid4()), "call_ref": "bad", "reason": "person_requested", "name": "Luis\0",
        "phone": "+12125550111", "language": "es", "tried": [], "missing": []})
    records.outage(True)
    try:
        new_call()("request_callback", **FORM, name="Eva", phone="+12125550112")
    finally:
        records.outage(False)
    for _ in range(3):
        client.portal.call(tools.copy_pending)
    saved = [case["phone"] for case in staff.one.cases() if not case.get("waiting_for_database")]
    assert "+12125550112" in saved


def test_01_openings_respect_the_booking_window(new_call, records):
    """From 2 hours to 60 days ahead."""
    now = datetime.now(UTC)
    records.rows("DELETE FROM hb.slot RETURNING 1")
    for ahead in (timedelta(hours=1), timedelta(days=30), timedelta(days=70)):
        records.rows("""
            INSERT INTO hb.slot (provider_id, visit_type, during)
            SELECT min(provider_id), 'first', tstzrange(%s, %s) FROM hb.provider RETURNING 1""",
            now + ahead, now + ahead + timedelta(minutes=40))
    days = {"from": now.date().isoformat(), "to": (now + timedelta(days=90)).date().isoformat()}
    slots = new_call()("find_slots", visit_type="first", range=days).data["slots"]
    starts = [datetime.fromisoformat(slot["start"]) - now for slot in slots]
    assert [round(start / timedelta(days=1)) for start in starts] == [30]
