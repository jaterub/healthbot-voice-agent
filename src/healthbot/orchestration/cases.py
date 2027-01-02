"""Use cases for the console. They run with a scripted model: they test the route, not whether a real
model understands the patient."""

from dataclasses import dataclass
from uuid import uuid4

from .demo import DemoClinic
from .dialogue import TextDialogue
from .model import Action, ModelError, ScriptedModel
from .records import MemoryRunLog, NodeRecord, RunLog

ANA = {
    "first_name": "Ana", "last_name": "Prueba", "dob": "1990-01-15", "zip": "10001", "phone": "+12125550123",
    "language": "es", "payer": "Demo Health", "member_id": "DH1001",
}


@dataclass(frozen=True)
class UseCase:
    id: str
    title: dict[str, str]
    turns: tuple[tuple[str, tuple[Action, ...]], ...]  # what the patient writes, and what the model does
    expected_nodes: tuple[str, ...]
    expected_outcome: str


CASES = {
    case.id: case
    for case in (
        UseCase(
            "new_patient_booked",
            {"es": "Paciente nuevo con seguro aceptado consigue cita", "en": "New patient with accepted insurance books"},
            (
                ("Hola, quiero una cita", ("Para darle una cita necesito guardar sus datos. ¿Está de acuerdo?",)),
                ("Sí", (("record_consent", {"granted": True}), "¿La cita es para usted y es su primera visita?")),
                ("Sí, es mi primera visita. Tengo Demo Health", ("Dígame sus datos, por favor.",)),
                ("Ana Prueba, 15 de enero de 1990, 10001, 212 555 0123, póliza DH1001", (("enroll_patient", ANA),)),
                ("Sí, todo bien", (("enroll_patient", ANA), "Su seguro está activo. ¿Qué fechas le vienen bien?")),
                ("La semana del 11 de enero", (
                    ("find_slots", {"range": {"from": "2027-01-11", "to": "2027-01-15"}}),
                )),
                ("La primera", (("book_appointment", {"slot_id": "s1"}),)),
            ),
            (
                "emergency_check", "assistant",
                "emergency_check", "assistant", "record_consent", "assistant",
                "emergency_check", "assistant",
                "emergency_check", "assistant", "readback",
                "emergency_check", "assistant", "enroll_patient", "assistant",
                "emergency_check", "assistant", "find_slots",
                "emergency_check", "assistant", "book_appointment",
            ),
            "resolved",
        ),
        UseCase(
            "no_insurance_callback",
            {"es": "Paciente sin seguro pasa a una persona", "en": "Patient without insurance goes to a person"},
            (
                ("Hola, quiero una cita", ("Para darle una cita necesito guardar sus datos. ¿Está de acuerdo?",)),
                ("Sí", (("record_consent", {"granted": True}), "¿Tiene seguro médico?")),
                ("No, no tengo seguro", (("offer_callback", {"reason": "no_insurance"}),)),
                ("Sí. Soy Luis Ejemplo, 212 555 0124", (
                    ("request_callback", {"permission": True, "language": "es", "name": "Luis Ejemplo",
                                          "phone": "+12125550124"}),
                )),
            ),
            (
                "emergency_check", "assistant",
                "emergency_check", "assistant", "record_consent", "assistant",
                "emergency_check", "assistant", "offer_callback",
                "emergency_check", "assistant", "request_callback",
            ),
            "callback",
        ),
    )
}


@dataclass(frozen=True)
class CaseResult:
    run_id: str
    matched: bool
    diverged_at: int | None  # position of the first different node, from 1
    outcome: str
    steps: list[NodeRecord]
    messages: list[tuple[str, str]]  # (patient or assistant, text)


class _Both:
    """Keeps the records for the result and also saves them."""

    def __init__(self, *logs: RunLog):
        self._logs = logs

    async def start(self, run):
        for log in self._logs:
            await log.start(run)

    async def step(self, record):
        for log in self._logs:
            await log.step(record)

    async def finish(self, end):
        for log in self._logs:
            await log.finish(end)

    async def message(self, *_):
        """The text of a test is in its result; it is not saved."""

    async def private(self, *_):
        pass


async def run_case(case_id: str, runs: RunLog | None = None) -> CaseResult:
    case, memory = CASES[case_id], MemoryRunLog()
    model = ScriptedModel(action for _, actions in case.turns for action in actions)
    dialogue = TextDialogue(DemoClinic(), _Both(memory, runs) if runs else memory, lambda: model)
    call_ref, messages = str(uuid4()), []
    session = dialogue.session(call_ref, "test", case_id)

    async def send(text: str) -> None:
        messages.append(("assistant", text))

    for patient, _ in case.turns:
        messages.append(("patient", patient))
        try:
            await dialogue.turn(call_ref, patient, send)
        except ModelError:
            break  # the patient has already read the notice

    nodes = tuple(step.node for step in memory.steps)
    longest = max(len(nodes), len(case.expected_nodes))
    diverged = next((i + 1 for i in range(longest) if nodes[i : i + 1] != case.expected_nodes[i : i + 1]), None)

    def as_expected(outcome: str) -> bool:
        return diverged is None and outcome == case.expected_outcome

    outcome = await dialogue.close(call_ref, as_expected)
    return CaseResult(session.run_id, as_expected(outcome), diverged, outcome, memory.steps, messages)
