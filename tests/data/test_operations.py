"""Operations against a real PostgreSQL. They check what is left in the database."""
import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import psycopg
import pytest

from healthbot.contracts import InvalidArguments
from healthbot.data.insurer import SimulatedInsurer
from healthbot.data.operations import PostgresTools
from healthbot.data.outbox import Outbox
from healthbot.db import Database
from healthbot.settings import Settings


class World:
    def __init__(self, url, db, outbox, insurer):
        self.url, self.db, self.outbox = url, db, outbox
        self.tools = PostgresTools(db, outbox, insurer)

    def count(self, sql, *args):
        with psycopg.connect(self.url) as c:
            return c.execute(f"select count(*) from {sql}", args).fetchone()[0]

    async def call(self, ref, operation, /, **args):
        result = await self.tools.call(operation, args, ref)
        return result.business_result or result.technical_status, result.data

    async def enroll(self, ref, consent=True, **changes):
        if consent:
            await self.call(ref, "record_consent", kind="data_use", granted=True)
        person = {
            "first_name": "Ana", "last_name": "Prueba", "dob": "1990-01-15", "zip": "10001",
            "phone": "(212) 555-0110", "language": "es", "payer": "Demo Health",
            "member_id": "dh-1001", "key": str(uuid4()),
        }
        return await self.call(ref, "enroll_patient", **person | changes)

    async def slot(self, ref="look"):
        return (await self.call(ref, "find_slots", visit_type="first"))[1]["slots"][0]["slot_id"]

    async def book(self, ref, slot, key=None):
        return await self.call(ref, "book_appointment", slot_id=slot, key=key or str(uuid4()))


SAMPLE = {"first_name": "Leo", "last_name": "Sample", "dob": "1984-07-22",
          "payer": "sample care", "member_id": "SC1002"}
OUTAGE = {"first_name": "Eva", "last_name": "Caída", "dob": "1995-09-12", "member_id": "DH1005"}


@pytest.fixture
def world(demo_database, tmp_path):
    @asynccontextmanager
    async def opened(insurer=None, **settings):
        db = Database(Settings(**settings))
        await db.open()
        try:
            yield World(demo_database, db, Outbox(tmp_path / "outbox"),
                        insurer or SimulatedInsurer(db))
        finally:
            await db.close()

    return opened


def scenario(test):
    def run(world):
        asyncio.run(test(world))

    run.__name__, run.__doc__ = test.__name__, test.__doc__
    return run


@scenario
async def test_new_insured_patient_gets_a_confirmation_number(world):
    async with world() as w:
        assert (await w.enroll("a"))[0] == "active"
        result, data = await w.book("a", await w.slot())
        assert result == "booked" and len(data["confirmation_number"]) == 8
        assert data["provisional"] is False
        assert w.count("hb.conversation where outcome = 'resolved'") == 1


@scenario
async def test_without_consent_nothing_about_the_person_is_saved(world):
    async with world() as w:
        assert (await w.enroll("a", consent=False))[0] == "no_consent"
        await w.call("b", "record_consent", kind="data_use", granted=False)
        assert (await w.enroll("b", consent=False))[0] == "no_consent"
        assert w.count("hb.patient") == 1  # only the demo one
        assert w.count("hb.enrollment") == 0


@scenario
async def test_nobody_books_by_skipping_steps(world):
    async with world() as w:
        assert (await w.book("a", await w.slot()))[0] == "not_verified"
        assert w.count("hb.appointment") == 0


@pytest.mark.parametrize("changes, expected, reason", [
    ({"last_name": "Inactiva", "dob": "1979-11-02", "member_id": "DH1003"}, "inactive", "coverage_inactive"),
    ({"last_name": "Double", "dob": "1968-05-30", "payer": "Sample Care",
      "member_id": "SC1004"}, "multiple", "coverage_multiple"),
    ({"member_id": "DH9999"}, "not_found", "coverage_not_found"),
    ({"payer": "Test Mutual"}, "payer_not_accepted", "payer_not_accepted"),
    ({"payer": "Unknown Insurance"}, "needs_review", "other"),
    ({"dob": "2015-01-15"}, "needs_review", "minor"),
    ({"first_name": "rosa", "last_name": "EJEMPLO", "dob": "1975-03-09", "zip": "99999",
      "member_id": "DH7777"}, "needs_review", "possible_duplicate"),
])
def test_other_coverage_results_do_not_enroll_or_book(world, changes, expected, reason):
    async def run():
        async with world() as w:
            result, data = await w.enroll("a", **changes)
            assert result == expected and data == {"reason": reason}
            assert w.count("hb.patient") == 1
            assert w.count("hb.staff_case") == 0  # it needs the patient's permission
            assert (await w.book("a", await w.slot()))[0] == "not_verified"

    asyncio.run(run())


@scenario
async def test_silent_insurer_gives_a_provisional_appointment_and_a_case(world):
    async with world() as w:
        assert await w.enroll("a", **OUTAGE) == ("unavailable", {"coverage": "pending"})
        result, data = await w.book("a", await w.slot())
        assert result == "booked" and data["provisional"] is True
        assert w.count("hb.staff_case where type = 'provisional' and appointment_id is not null") == 1


@scenario
async def test_the_same_request_four_times_at_once_leaves_one_appointment(world):
    async with world() as w:
        await w.enroll("a")
        slot, key = await w.slot(), str(uuid4())
        results = await asyncio.gather(*(w.book("a", slot, key) for _ in range(4)))
        assert [r for r, _ in results] == ["booked"] * 4
        assert len({d["confirmation_number"] for _, d in results}) == 1
        assert w.count("hb.appointment") == 1
        assert (await w.book("a", await w.slot(), key))[0] == "key_conflict"


@scenario
async def test_two_patients_for_one_slot(world):
    async with world() as w:
        await w.enroll("a")
        assert (await w.enroll("b", **SAMPLE))[0] == "active"
        slot = await w.slot()
        results = await asyncio.gather(w.book("a", slot), w.book("b", slot))
        assert sorted(r for r, _ in results) == ["booked", "slot_taken"]
        assert w.count("hb.appointment") == 1


@scenario
async def test_the_same_enrollment_twice_at_once_gives_the_same_answer(world):
    async with world() as w:
        results = await asyncio.gather(*(w.enroll("a", key="k") for _ in range(3)))
        assert {r for r, _ in results} == {"active"}
        assert w.count("hb.patient") == 2 and w.count("hb.staff_case") == 0


@scenario
async def test_an_emergency_blocks_the_conversation_and_opens_an_urgent_case(world):
    async with world() as w:
        await w.enroll("a")
        assert (await w.call("a", "flag_emergency"))[0] == "flagged"
        assert (await w.call("a", "flag_emergency"))[0] == "flagged"
        assert (await w.book("a", await w.slot()))[0] == "emergency_blocked"
        assert (await w.enroll("a"))[0] == "emergency_blocked"
        assert w.count("hb.appointment") == 0
        assert w.count("hb.staff_case where priority = 'urgent'") == 1


@scenario
async def test_an_emergency_during_the_insurer_check_stops_the_enrollment(world):
    class Slow:
        source = "simulated"

        async def check(self, *_):
            await flag()
            return "active"

    async with world(insurer=Slow()) as w:
        async def flag():
            await w.call("a", "flag_emergency")  # does not wait for the enrollment

        assert (await w.enroll("a"))[0] == "emergency_blocked"
        assert w.count("hb.patient") == 1


@scenario
async def test_with_the_database_down_the_mark_and_the_callback_survive(world):
    callback = {"permission": True, "reason": "tool_down", "language": "es", "name": "Ana Prueba",
                "phone": "2125550110", "tried": ["booking", "chest pain"], "missing": []}
    async with world(db_port=1) as down:
        assert (await down.call("a", "flag_emergency"))[0] == "flagged"
        assert (await down.call("b", "request_callback", **callback))[0] == "saved"
        assert (await down.book("c", str(uuid4())))[0] == "unavailable"
    async with world() as w:
        await w.enroll("a")
        assert w.count("hb.staff_case") == 0
        assert (await w.book("a", await w.slot()))[0] == "emergency_blocked"
        await w.tools.copy_pending()
        await w.tools.copy_pending()
        assert w.count("hb.staff_case where type = 'callback' and tried = array['booking']") == 1
        assert w.count("hb.staff_case where reason = 'possible_emergency'") == 1
        assert await w.outbox.callbacks() == []


@scenario
async def test_if_the_emergency_mark_cannot_be_read_nothing_is_written(world):
    async with world() as w:
        await w.enroll("a")
        slot = await w.slot()
        w.outbox._path = w.outbox._path / "missing" / "outbox"
        assert (await w.book("a", slot))[0] == "unavailable"
        assert w.count("hb.appointment") == 0
        # The database still keeps the mark and the callback.
        assert (await w.call("a", "flag_emergency"))[0] == "flagged"


@scenario
async def test_a_lost_answer_is_unconfirmed_and_repeating_it_is_safe(world):
    async with world() as w:
        await w.enroll("a")
        slot, original = await w.slot(), w.db.transaction

        @asynccontextmanager
        async def commit_then_cut(role):
            async with original(role) as c:
                yield c
            raise psycopg.OperationalError("connection lost")

        w.db.transaction = commit_then_cut
        assert (await w.book("a", slot, "k"))[0] == "unconfirmed"
        w.db.transaction = original
        assert w.count("hb.appointment") == 1
        assert (await w.book("a", slot, "k"))[0] == "booked"
        assert w.count("hb.appointment") == 1


@scenario
async def test_no_callback_is_saved_without_permission(world):
    async with world() as w:
        result = await w.call("a", "request_callback", permission=False, reason="no_insurance",
                              language="en", name="Ana", phone="2125550110")
        assert result[0] == "no_permission"
        assert w.count("hb.staff_case") == 0 and await w.outbox.callbacks() == []


@scenario
async def test_wrong_arguments_are_named_without_their_values(world):
    async with world() as w:
        with pytest.raises(InvalidArguments) as error:
            await w.enroll("a", phone="my secret", dob="yesterday")
        assert error.value.fields == ("dob", "phone")
        assert error.value.__cause__ is None and error.value.__context__ is None


FORM = {"permission": True, "reason": "person_requested", "language": "es", "name": "Ana"}


@scenario
async def test_a_corrected_phone_is_another_case(world):
    async with world() as w:
        for phone in ("2125550110", "2125550119", "2125550119"):
            assert (await w.call("a", "request_callback", **FORM, phone=phone))[0] == "saved"
        assert w.count("hb.staff_case") == 2


@scenario
async def test_a_callback_that_nobody_could_answer_is_refused(world):
    async with world() as w:
        for wrong, field in [({}, "phone"), ({"phone": "2125550110", "name": "A\x00na"}, "name")]:
            with pytest.raises(InvalidArguments) as error:
                await w.call("a", "request_callback", **FORM | wrong)
            assert error.value.fields == (field,)
        refused = FORM | {"permission": False, "name": "", "phone": ""}
        assert (await w.call("a", "request_callback", **refused))[0] == "no_permission"


@scenario
async def test_a_callback_the_database_rejects_does_not_hold_back_the_rest(world):
    async with world() as w:
        good = {"case_id": str(uuid4()), "call_ref": "b", "reason": "other", "name": "Ana",
                "phone": "+12125550110", "language": "es", "tried": [], "missing": []}
        await w.outbox.add_callback(good | {"case_id": str(uuid4()), "call_ref": "a", "name": "A\x00"})
        await w.outbox.add_callback(good)
        await w.tools.copy_pending()
        assert w.count("hb.staff_case") == 1
        assert len(await w.outbox.callbacks()) == 1


@scenario
async def test_only_times_between_two_hours_and_sixty_days_ahead(world):
    async with world() as w:
        await w.enroll("a")
        with psycopg.connect(w.url) as c:
            soon, late = (c.execute(
                "insert into hb.slot (provider_id, visit_type, during) select provider_id, 'first', "
                "tstzrange(now() + %s::interval, now() + %s::interval + interval '40 minutes') "
                "from hb.provider limit 1 returning slot_id::text", (ahead, ahead),
            ).fetchone()[0] for ahead in ("20 minutes", "90 days"))
        found = (await w.call("a", "find_slots", visit_type="first"))[1]["slots"]
        assert found and soon not in [slot["slot_id"] for slot in found]
        assert (await w.book("a", soon))[0] == (await w.book("a", late))[0] == "slot_taken"


@scenario
async def test_the_key_of_a_cancelled_appointment_does_not_say_booked(world):
    async with world() as w:
        await w.enroll("a")
        slot = await w.slot()
        assert (await w.book("a", slot, "k"))[0] == "booked"
        with psycopg.connect(w.url) as c:
            c.execute("update hb.appointment set status = 'cancelled'")
        assert (await w.book("a", slot, "k"))[0] == "key_conflict"


@scenario
async def test_a_future_birth_date_is_a_mistake_not_a_minor(world):
    async with world() as w:
        with pytest.raises(InvalidArguments) as error:
            await w.enroll("a", dob="2090-01-15")
        assert error.value.fields == ("dob",)


@scenario
async def test_a_callback_after_an_emergency_is_urgent(world):
    async with world() as w:
        await w.call("a", "flag_emergency")
        assert (await w.call("a", "request_callback", **FORM, phone="2125550110"))[0] == "saved"
        assert w.count("hb.staff_case where type = 'callback' and reason = 'possible_emergency'") == 1


@scenario
async def test_openings_are_spread_over_several_days(world):
    async with world() as w:
        slots = (await w.call("a", "find_slots", visit_type="first"))[1]["slots"]
        starts = [slot["start"] for slot in slots]
        assert starts == sorted(starts) and len({start[:10] for start in starts}) == 5
