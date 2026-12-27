"""The conversation as a table: what is allowed in each phase and where each result leads.

The graph executes this table and the console draws it, so they cannot disagree.
"""

import hashlib
import json
from dataclasses import dataclass

PHASES = {
    "start": "Inicio",
    "consented": "Con consentimiento",
    "eligible": "Cobertura confirmada",
    "coverage_pending": "Cobertura pendiente",
    "booked": "Cita reservada",
    "handoff": "Necesita una persona",
    "emergency": "Emergencia",
}
STAY = "="
NOT_EMERGENCY = tuple(phase for phase in PHASES if phase != "emergency")


@dataclass(frozen=True)
class Step:
    label: str
    kind: str  # tool, rule, human or safety
    description: str
    allowed_in: tuple[str, ...]
    results: dict[str, str]  # result -> next phase
    writes: bool = False
    local: bool = False  # decided by the graph, without calling an operation


STEPS: dict[str, Step] = {
    "record_consent": Step(
        "Consentimiento", "tool", "Guarda si el paciente acepta que se guarden sus datos.",
        ("start",),
        {"granted": "consented", "refused": "handoff", "unconfirmed": STAY, "unavailable": "handoff"},
        writes=True,
    ),
    "enroll_patient": Step(
        "Alta y cobertura", "tool", "Da de alta al paciente nuevo y comprueba su póliza.",
        ("consented",),
        {
            "active": "eligible",
            "coverage_pending": "coverage_pending",
            "unavailable": "handoff",
            "invalid_arguments": STAY,
            "not_found": "consented",
            "not_found_twice": "handoff",
            "inactive": "handoff",
            "multiple": "handoff",
            "payer_not_accepted": "handoff",
            "needs_review": "handoff",
            "no_consent": "handoff",
            "unconfirmed": "handoff",
            "emergency_blocked": "emergency",
        },
        writes=True,
    ),
    "find_slots": Step(
        "Buscar huecos", "tool", "Consulta los huecos libres para una primera visita.",
        ("eligible", "coverage_pending"),
        {"found": STAY, "none": STAY, "invalid_arguments": STAY, "unavailable": "handoff"},
    ),
    "book_appointment": Step(
        "Reservar cita", "tool", "Reserva un hueco que el paciente ya ha visto.",
        ("eligible", "coverage_pending"),
        {
            "booked": "booked",
            "slot_taken": STAY,
            "coverage_not_ok": "handoff",
            "payer_not_accepted": "handoff",
            "not_verified": "handoff",
            "key_conflict": "handoff",
            "unconfirmed": "handoff",
            "unavailable": "handoff",
            "emergency_blocked": "emergency",
        },
        writes=True,
    ),
    "offer_callback": Step(
        "Derivar a una persona", "rule", "Explica por qué hace falta una persona y pide permiso.",
        NOT_EMERGENCY,
        {"stop_booking": "handoff", "offered": STAY},
        local=True,
    ),
    "request_callback": Step(
        "Persona", "human", "Crea un caso para que una persona llame al paciente.",
        tuple(PHASES),
        {"saved": STAY, "no_permission": STAY, "invalid_arguments": STAY, "unconfirmed": STAY, "unavailable": STAY},
        writes=True,
    ),
    "flag_emergency": Step(
        "Marcar emergencia", "safety", "Bloquea altas y reservas en esta conversación.",
        tuple(PHASES),
        {"flagged": "emergency", "unconfirmed": "emergency", "unavailable": "emergency"},
        writes=True,
    ),
}
DIALOGUE_NODES = {
    "emergency_check": ("Control de emergencia", "safety", "Revisa cada mensaje antes que el modelo."),
    "assistant": ("Asistente", "conversation", "El modelo entiende al paciente y pide el paso siguiente."),
    "readback": ("Lectura de datos", "rule", "El paciente confirma sus datos antes de guardarlos."),
    "step_rejected": ("Paso no permitido", "rule", "El grafo rechaza un paso fuera de orden."),
}


def allowed_steps(phase: str) -> list[str]:
    return [name for name, step in STEPS.items() if phase in step.allowed_in]


def next_phase(step: str, result: str, phase: str) -> str:
    """An unknown result goes to a person, never on to the next step."""
    if phase == "emergency":  # it cannot be undone within the conversation
        return phase
    target = STEPS[step].results.get(result, "handoff")
    return phase if target == STAY else target


def describe() -> dict[str, list[dict[str, str]]]:
    """Nodes and edges for the console diagram."""
    nodes = [
        {"id": f"phase:{phase}", "label": label, "kind": "phase", "description": ""}
        for phase, label in PHASES.items()
    ]
    nodes += [
        {"id": name, "label": label, "kind": kind, "description": text}
        for name, (label, kind, text) in DIALOGUE_NODES.items()
    ]
    nodes += [
        {"id": name, "label": step.label, "kind": step.kind, "description": step.description}
        for name, step in STEPS.items()
    ]
    edges = [
        {"source": "emergency_check", "target": "flag_emergency", "result": "emergency"},
        {"source": "emergency_check", "target": "assistant", "result": "clear"},
        {"source": "assistant", "target": "step_rejected", "result": "step_not_allowed"},
        {"source": "assistant", "target": "readback", "result": "asked"},
    ]
    for name, step in STEPS.items():
        edges += [{"source": f"phase:{p}", "target": name, "result": "allowed"} for p in step.allowed_in]
        for result, target in step.results.items():
            # "Same phase" is drawn as a return to each phase the step can start from.
            targets = step.allowed_in if target == STAY else (target,)
            edges += [{"source": name, "target": f"phase:{t}", "result": result} for t in targets]
    return {"nodes": nodes, "edges": edges}


GRAPH_VERSION = hashlib.sha256(json.dumps(describe(), sort_keys=True).encode()).hexdigest()[:8]
