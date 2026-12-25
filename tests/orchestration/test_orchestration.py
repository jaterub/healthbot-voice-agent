import asyncio
import re

import pytest

from healthbot.contracts import ToolResult
from healthbot.orchestration.cases import ANA, CASES, run_case
from healthbot.orchestration.demo import SLOTS, DemoClinic
from healthbot.orchestration.dialogue import TextDialogue
from healthbot.orchestration.flow import STEPS, describe
from healthbot.orchestration.graph import pick_slots
from healthbot.orchestration.messages import TRIGGERS, phone, text
from healthbot.orchestration.model import ModelError, ScriptedModel
from healthbot.orchestration.records import MemoryRunLog
from healthbot.orchestration.safety import check, is_clear_no

CONSENT = ("record_consent", {"granted": True})
ENROLL = ("enroll_patient", ANA)
SLOTS_CALL = ("find_slots", {})
BOOK = ("book_appointment", {"slot_id": "s1"})
UNAVAILABLE = ToolResult(technical_status="unavailable")
UNCONFIRMED = ToolResult(technical_status="unconfirmed")


class Chat:
    """A conversation whose model does exactly what each test says."""

    def __init__(self, clinic=None, runs=None, **options):
        self.clinic, self.runs, self.sent = clinic or DemoClinic(), runs or MemoryRunLog(), []
        self.model = ScriptedModel([])
        self.dialogue = TextDialogue(self.clinic, self.runs, lambda: self.model, **options)

    async def send(self, message):
        self.sent.append(message)

    async def says(self, words, *actions):
        self.model._actions = list(actions)
        before = len(self.sent)
        self.error = None
        try:
            await self.dialogue.turn("call-1", words, self.send)
        except ModelError as error:
            self.error = error.kind
        return self.sent[before:]

    async def until_slots(self):
        await self.says("Hola", CONSENT, "ok")
        await self.says("mis datos", ENROLL)
        await self.says("sí", ENROLL, SLOTS_CALL)

    @property
    def nodes(self):
        return [step.node for step in self.runs.steps]

    async def phase(self):
        return (await self.dialogue.sessions["call-1"].state())["phase"]


def run(test):
    """Runs an async test without another dependency."""
    def wrapper(*args, **kwargs):
        asyncio.run(asyncio.wait_for(test(*args, **kwargs), 20))
    wrapper.__name__ = test.__name__
    return wrapper


def es(name, **values):
    return text(name, "es", **values)


# -- Use cases ---------------------------------------------------------------


@pytest.mark.parametrize("case_id", CASES)
def test_use_case_follows_the_expected_route(case_id):
    log = MemoryRunLog()
    result = asyncio.run(run_case(case_id, log))
    assert result.matched, (result.diverged_at, [s.node for s in result.steps])
    assert [step.seq for step in log.steps] == list(range(1, len(log.steps) + 1))
    assert log.runs[0].use_case == case_id
    assert log.ends[0].matched_expected is True


@run
async def test_confirmation_uses_the_number_from_the_operation():
    chat = Chat()
    await chat.until_slots()
    [message] = await chat.says("la primera", BOOK)
    assert "DEMO0001" in message and "11 de enero de 2027 a las 9:20" in message


# -- Emergency ---------------------------------------------------------------


@run
async def test_emergency_is_answered_without_the_model_and_before_marking_it():
    order = []

    class Clinic(DemoClinic):
        async def call(self, name, args, call_ref):
            order.append(name)
            return await super().call(name, args, call_ref)

    chat = Chat(Clinic())

    async def send(message):
        order.append(message)

    await chat.dialogue.turn("call-1", "Me duele el pecho", send)
    assert order == [es("medical"), "flag_emergency"]
    assert chat.model.calls == 0


@run
async def test_no_booking_after_an_emergency_even_if_marking_it_fails():
    class Clinic(DemoClinic):
        def flag_emergency(self, args, call_ref):
            raise ConnectionError

    chat = Chat(Clinic())
    await chat.until_slots()
    assert await chat.says("no puedo respirar") == [es("medical")]
    assert await chat.says("reserve la primera", BOOK) == [es("repeat_short")]
    assert chat.clinic.appointments == {}
    assert await chat.phase() == "emergency"
    await chat.dialogue.leave_message("call-1", "Ana", "+12125550123", True, chat.send)
    assert chat.clinic.cases[0]["reason"] == "possible_emergency"
    assert await chat.dialogue.close("call-1") == "emergency"


@run
async def test_emergency_does_not_wait_for_a_slow_booking():
    release = asyncio.Event()

    class Clinic(DemoClinic):
        async def call(self, name, args, call_ref):
            if name == "book_appointment":
                await release.wait()
            return await super().call(name, args, call_ref)

    chat = Chat(Clinic())
    await chat.until_slots()
    booking = asyncio.create_task(chat.says("la primera", BOOK))
    await asyncio.sleep(0.05)
    emergency = asyncio.create_task(chat.dialogue.turn("call-1", "me ahogo", chat.send))
    await asyncio.sleep(0.05)
    assert chat.sent[-1] == es("medical")
    assert "call-1" in chat.clinic.emergencies
    release.set()
    await asyncio.gather(booking, emergency)
    assert chat.clinic.appointments == {}
    assert chat.sent[-1] == es("medical")


@run
async def test_the_model_can_report_an_emergency_the_phrases_miss():
    chat = Chat()
    sent = await chat.says("Hola, noto algo rarísimo en el corazón", ("flag_emergency", {"kind": "medical"}))
    assert sent[-1] == es("medical")
    assert await chat.phase() == "emergency"


@run
async def test_blocked_by_the_server_shows_both_numbers():
    chat = Chat()
    await chat.until_slots()
    chat.clinic.emergencies.add("call-1")
    assert await chat.says("la primera", BOOK) == [es("server_blocked")]


@run
async def test_unclear_phrase_asks_once_and_only_a_clear_no_continues():
    for answer, continues in (("No, gracias", True), ("no sé", False), ("creo que sí", False)):
        chat = Chat()
        assert (await chat.says("Hola, no tengo dolor en el pecho"))[-1] == es("clarify")
        sent = await chat.says(answer, "¿Quiere una cita?")
        assert sent == (["¿Quiere una cita?"] if continues else [es("medical")])


@pytest.mark.parametrize(
    ("words", "level"),
    [
        ("ME DUELE EL PECHO", "emergency"),
        ("I can’t breathe", "emergency"),
        ("i cant breathe", "emergency"),
        ("No, me duele el pecho", "emergency"),
        ("no me duele el pecho", "unclear"),
        ("me duele el pecho desde hace dos años y ahora más", "emergency"),
        ("Mi padre tuvo un infarto en 2020", "unclear"),
        ("no quiero vivir", "emergency"),
        ("mi hijo no puede respirar", "emergency"),
        ("no sé me duele el pecho", "emergency"),
        ("he hasn't passed out", "unclear"),
        ("no está inconsciente", "unclear"),
        ("chest", None),
        ("mi hijo tiene cita mañana", None),
        ("quiero una cita", None),
    ],
)
def test_phrases(words, level):
    found = check(words)
    assert (found.level if found else None) == level


def test_clear_no():
    assert is_clear_no("No.") and is_clear_no("Not now!")
    assert is_clear_no("No, fue en 2020") and is_clear_no("No, it was last week")
    assert not is_clear_no("no, it is happening now")
    assert not is_clear_no("No, fue en 2020 y ahora otra vez")
    assert not is_clear_no("No, fue la semana pasada", "self_harm")


@run
async def test_a_past_illness_of_a_relative_does_not_stop_the_booking():
    chat = Chat()
    assert (await chat.says("Mi padre tuvo un infarto en 2020"))[-1] == es("clarify")
    assert await chat.says("No, fue en 2020", "¿Quiere una cita?") == ["¿Quiere una cita?"]


@pytest.mark.parametrize("level", ["emergency_now", "emergency_unclear"])
def test_every_agreed_phrase_is_checked_before_the_model(level):
    # A doubtful phrase may contain a clear one, and then the stricter answer is right.
    expected = {"emergency"} if level == "emergency_now" else {"unclear", "emergency"}
    for kind, group in TRIGGERS[level].items():
        for phrase in group["en"] + group["es"]:
            found = check(phrase)
            assert found and found.level in expected and found.kind == kind, phrase


def test_two_words_that_are_worrying_together_ask():
    for pair in TRIGGERS["emergency_unclear_pairs"]:
        for first in pair["any_of"]:
            assert check(f"{first} xx {pair['with_any_of'][0]}"), (first, pair)


@pytest.mark.parametrize(("verdict", "message"), [("emergency", "medical"), ("self_harm", "self_harm")])
def test_the_screen_stops_the_conversation_before_the_model(verdict, message):
    async def scenario():
        chat = Chat()
        chat.model.screens = [verdict]
        assert await chat.says("Hola, algo va muy mal", BOOK) == [es(message)]
        assert chat.model.calls == 0
        assert "call-1" in chat.clinic.emergencies

    asyncio.run(scenario())


@run
async def test_the_screen_can_ask():
    chat = Chat()
    chat.model.screens = ["unclear_self_harm"]
    assert (await chat.says("Hola, estoy cansado de todo"))[-1] == es("clarify_self_harm")
    assert await chat.says("no sé") == [es("self_harm")]


@pytest.mark.parametrize("failure", ["maybe", ModelError("model_unavailable", True), ModelError("model_rejected")])
def test_nothing_is_booked_when_the_screen_fails(failure):
    async def scenario():
        chat = Chat()
        await chat.until_slots()
        chat.model.screens = [failure, failure]
        calls = chat.model.calls
        assert await chat.says("la primera", BOOK) == [es("sys_model_down")]
        assert chat.error
        assert chat.model.calls == calls
        assert chat.clinic.appointments == {}
        await chat.dialogue.leave_message("call-1", "Ana", "+12125550123", True, chat.send)
        assert len(chat.clinic.cases) == 1
        chat.model.screens = []
        assert "DEMO0001" in (await chat.says("la primera", BOOK))[0]  # it recovers

    asyncio.run(scenario())


@run
async def test_a_slow_screen_books_nothing():
    class Slow(ScriptedModel):
        async def screen(self, said, patient):
            await asyncio.sleep(60)

    chat = Chat()
    chat.model = Slow(["never"])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("healthbot.orchestration.dialogue.SCREEN_TIMEOUT_S", 0.05)
        assert (await chat.says("Hola", BOOK))[-1] == es("sys_model_down")
    assert chat.runs.steps[-1].error_type == "model_timeout"


# -- A model that misbehaves -------------------------------------------------


@run
async def test_steps_out_of_order_never_reach_the_operations():
    chat = Chat()
    await chat.says("Hola", ENROLL, SLOTS_CALL, BOOK, "¿Me da permiso?")
    assert chat.nodes.count("step_rejected") == 3
    assert chat.clinic.consent == {} and chat.clinic.appointments == {}


@run
async def test_details_are_saved_only_as_the_patient_heard_them():
    chat = Chat()
    await chat.says("Hola", CONSENT, "ok")
    [message] = await chat.says("mis datos", ENROLL)
    assert "Ana Prueba" in message and "15 de enero de 1990" in message
    changed = ("enroll_patient", {**ANA, "zip": "10002"})
    [message] = await chat.says("sí", changed)
    assert "10002" in message
    assert chat.clinic.coverage == {}


@pytest.mark.parametrize("wrong", [{"dob": "15/01/1990"}, {"dob": None}, {"phone": " "}])
def test_details_that_cannot_be_read_back_are_never_saved(wrong):
    async def scenario():
        chat, bad = Chat(), ("enroll_patient", {**ANA, **wrong})
        await chat.says("Hola", CONSENT, "ok")
        assert await chat.says("mis datos", bad, "¿Me lo repite?") == ["¿Me lo repite?"]
        await chat.says("sí", bad, "¿Me lo repite?")
        assert chat.nodes[-2] == "step_rejected"
        assert chat.clinic.coverage == {}

    asyncio.run(scenario())


@run
async def test_the_form_always_answers():
    chat = Chat()
    await chat.dialogue.leave_message("call-1", "", "+12125550123", True, chat.send)
    assert chat.sent == [text("callback_failed", "en")]


@run
async def test_a_slot_the_patient_has_not_seen_cannot_be_booked():
    chat = Chat()
    await chat.says("Hola", CONSENT, "ok")
    await chat.says("mis datos", ENROLL)
    await chat.says("sí", ENROLL, BOOK, "¿Qué fechas?")
    assert chat.nodes[-2] == "step_rejected"
    assert chat.clinic.appointments == {}


@run
async def test_the_model_cannot_announce_a_booking():
    chat = Chat()
    sent = await chat.says("Hola", "¡Su cita está confirmada!")
    assert sent[-1] == es("booking_unconfirmed")


# -- Failures ----------------------------------------------------------------


@run
async def test_lost_answer_after_saving_books_once():
    class Clinic(DemoClinic):
        lost, keys = False, set()

        def book_appointment(self, args, call_ref):
            result = super().book_appointment(args, call_ref)
            self.keys.add(args["key"])
            if not self.lost:
                self.lost = True
                raise ConnectionError
            return result

    chat = Chat(Clinic())
    await chat.until_slots()
    [message] = await chat.says("la primera", BOOK)
    assert "DEMO0001" in message
    assert len(chat.clinic.appointments) == len(chat.clinic.keys) == 1


@pytest.mark.parametrize(
    "answer", [UNCONFIRMED, UNAVAILABLE, ToolResult(technical_status="ok", business_result="booked")]
)
def test_without_a_number_there_is_no_appointment(answer):
    class Clinic(DemoClinic):
        def book_appointment(self, args, call_ref):
            return answer

    async def scenario():
        chat = Chat(Clinic())
        await chat.until_slots()
        assert await chat.says("la primera", BOOK) == [es("booking_unconfirmed"), es("callback_ask")]
        assert await chat.phase() == "handoff"

    asyncio.run(scenario())


@run
async def test_a_step_that_hangs_ends_on_time():
    class Clinic(DemoClinic):
        async def call(self, name, args, call_ref):
            if name == "find_slots":
                await asyncio.sleep(60)
            return await super().call(name, args, call_ref)

    chat = Chat(Clinic(), step_timeout_s=0.1)
    await chat.until_slots()
    assert chat.sent[-2:] == [es("handoff_tool_down"), es("callback_ask")]
    assert chat.runs.steps[-1].error_type == "timeout"


@run
async def test_insurer_down_gives_a_provisional_appointment():
    chat, args = Chat(), {**ANA, "member_id": "DH1005"}
    await chat.says("Hola", CONSENT, "ok")
    await chat.says("mis datos", ("enroll_patient", args))
    await chat.says("sí", ("enroll_patient", args), SLOTS_CALL)
    assert await chat.phase() == "coverage_pending"
    [message] = await chat.says("la primera", BOOK)
    assert "provisional" in message


@run
async def test_model_down_still_allows_leaving_a_message():
    chat = Chat()
    sent = await chat.says("Hola", ModelError("model_unavailable", True), ModelError("model_unavailable", True))
    assert sent[-1] == es("sys_model_down")
    assert chat.error == "model_unavailable"  # the page opens the callback form
    assert chat.runs.steps[-1].attempts == 2
    calls = chat.model.calls
    await chat.dialogue.leave_message("call-1", "Ana", "+12125550123", True, chat.send)
    assert chat.model.calls == calls
    assert len(chat.clinic.cases) == 1


@pytest.mark.parametrize("language", ["en", "es"])
def test_the_model_down_notice_gives_both_numbers(language):
    notice = text("sys_model_down", language)
    assert "911" in notice and "988" in notice


@run
async def test_model_down_right_after_booking_does_not_hide_the_appointment():
    chat = Chat()
    await chat.until_slots()
    [message] = await chat.says("la primera", BOOK, ModelError("model_unavailable"))
    assert "DEMO0001" in message


@run
async def test_the_model_is_not_repeated_after_a_write():
    chat = Chat()
    await chat.says("Hola", CONSENT, ModelError("model_unavailable", True), "never")
    assert chat.sent[-1] == es("sys_model_down")
    assert chat.runs.steps[-1].attempts == 1


@run
async def test_a_run_log_that_fails_does_not_stop_the_conversation():
    class Broken(MemoryRunLog):
        async def step(self, record):
            raise ConnectionError

    assert (await Chat(runs=Broken()).says("Hola", "¿Está de acuerdo?"))[-1] == "¿Está de acuerdo?"


# -- Handoff and privacy -----------------------------------------------------


@run
async def test_after_no_insurance_nothing_can_be_booked():
    chat = Chat()
    await chat.says("Hola", CONSENT, "¿Tiene seguro?")
    sent = await chat.says("no tengo", ("offer_callback", {"reason": "no_insurance"}))
    assert sent == [es("handoff_no_insurance"), es("callback_ask")]
    await chat.says("mis datos", ENROLL, "No puedo")
    assert chat.nodes[-2] == "step_rejected"
    refused = ("request_callback", {"permission": False, "language": "es", "name": "", "phone": ""})
    assert await chat.says("no", refused) == [es("callback_denied")]
    assert chat.clinic.cases == []


@pytest.mark.parametrize(
    ("payer", "message"), [("Unknown", "handoff_needs_review"), ("Test Mutual", "handoff_insurance_problem")]
)
def test_a_review_asks_for_permission_and_leaves_a_message(payer, message):
    async def scenario():
        chat, enroll = Chat(), ("enroll_patient", {**ANA, "payer": payer})
        await chat.says("Hola", CONSENT, "ok")
        await chat.says("mis datos", enroll)
        assert await chat.says("sí", enroll) == [es(message), es("callback_ask")]
        details = {"permission": True, "language": "es", "name": "Ana Prueba", "phone": ANA["phone"]}
        await chat.says("sí, llámenme", ("request_callback", details))
        assert len(chat.clinic.cases) == 1

    asyncio.run(scenario())


@run
async def test_the_message_keeps_the_reason_given_by_the_operation():
    class Clinic(DemoClinic):
        def enroll_patient(self, args, call_ref):
            return ToolResult(
                technical_status="ok", business_result="needs_review", data={"reason": "possible_duplicate"}
            )

    chat = Chat(Clinic())
    await chat.says("Hola", CONSENT, "ok")
    await chat.says("mis datos", ENROLL)
    await chat.says("sí", ENROLL)
    await chat.dialogue.leave_message("call-1", "Ana", "+12125550123", True, chat.send)
    assert chat.clinic.cases[0]["reason"] == "possible_duplicate"


@run
async def test_runs_and_checkpoints_hold_no_patient_data():
    chat = Chat()
    await chat.until_slots()
    await chat.says("la primera", BOOK)
    session = chat.dialogue.sessions["call-1"]
    kept = [repr(chat.runs.steps), repr(chat.runs.runs)]
    kept += [repr(item) async for item in chat.dialogue.graph.checkpointer.alist(session.config)]
    for value in (ANA["first_name"], ANA["last_name"], ANA["dob"], ANA["phone"], ANA["member_id"], "mis datos"):
        assert not any(value in text for text in kept), value


# -- What the patient reads ---------------------------------------------------


def test_slots_offered_give_a_real_choice():
    def slot(start, provider="A"):
        return {"slot_id": start + provider, "start": start, "provider": provider}

    one_day = [slot(f"2027-01-11T{hour:02}:00", who) for hour in range(8, 13) for who in "AB"]
    assert [s["start"][11:13] for s in pick_slots(one_day)] == ["08", "09", "10", "12"]
    days = [slot(f"2027-01-{day}T{hour:02}:00") for day in (11, 12, 13, 14, 15) for hour in (8, 9)]
    assert [s["start"][8:10] for s in pick_slots(days)] == ["11", "12", "13", "14"]
    assert len(pick_slots(days[:2])) == 2


def test_phone_is_easy_to_read():
    assert phone("+12125550111") == phone("212-555-0111") == "(212) 555-0111"
    assert phone("+34600000000") == "+34600000000"


@run
async def test_the_chat_does_not_greet_twice():
    chat = Chat()
    assert await chat.says("Hola", "¿Está de acuerdo?") == ["¿Está de acuerdo?"]


# -- Diagram -----------------------------------------------------------------


def test_diagram_covers_every_node_and_has_no_loose_ends():
    diagram = describe()
    ids = {node["id"] for node in diagram["nodes"]}
    assert set(STEPS) <= ids
    assert all(edge["source"] in ids and edge["target"] in ids for edge in diagram["edges"])
    assert all(re.fullmatch(r"[a-z_]{1,40}", edge["result"]) for edge in diagram["edges"])


def test_two_patients_one_slot():
    async def scenario():
        clinic = DemoClinic()
        first, second = Chat(clinic), Chat(clinic)
        second.dialogue.turn = lambda ref, words, send, turn=second.dialogue.turn: turn("call-2", words, send)
        await first.until_slots()
        await second.until_slots()
        await first.says("la primera", BOOK)
        sent = await second.says("la primera", BOOK, SLOTS_CALL)
        assert len(clinic.appointments) == 1
        assert SLOTS[1]["provider"] in sent[-1]

    asyncio.run(scenario())
