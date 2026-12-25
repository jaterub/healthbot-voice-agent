"""LangGraph execution of the flow table. One invocation runs one step.

The request travels as runtime context, not as state, so checkpoints hold no patient data.
"""

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from healthbot.contracts import InvalidArguments, ToolPort, ToolResult

from .flow import DIALOGUE_NODES, STEPS, allowed_steps, next_phase
from .records import NodeRecord, RunLog, now, save

STEP_TIMEOUT_S = 4.0  # whole step, repeat included (hypothesis agreed with reliability)
SLOTS_SHOWN = 4

REASONS = frozenset(
    ["no_insurance", "third_party", "minor", "payer_not_accepted", "coverage_inactive", "coverage_not_found", "coverage_multiple", "coverage_unavailable", "possible_duplicate", "identity_failed", "person_requested", "clinical_question", "distress", "possible_emergency", "tool_down", "other"]
)
STOPS_BOOKING = {"no_insurance", "third_party", "minor"}
REASON_FOR_RESULT = {
    "inactive": "coverage_inactive",
    "not_found_twice": "coverage_not_found",
    "multiple": "coverage_multiple",
    "payer_not_accepted": "payer_not_accepted",
    "unconfirmed": "tool_down",
    "unavailable": "tool_down",
}
MISSING = {
    "start": ["identity", "coverage", "appointment"],
    "consented": ["coverage", "appointment"],
    "booked": ["contact_only"],
    "emergency": ["contact_only"],
}
READ_BACK = ("first_name", "last_name", "dob", "zip", "phone", "payer", "member_id")
OUTCOMES = ("emergency", "handed_off", "callback", "resolved", "abandoned")  # highest priority first


class CallState(TypedDict, total=False):
    phase: str
    offered: dict[str, int]  # slot_id -> turn in which the patient saw it
    readback: dict[str, Any]  # fingerprint of the details read back, and the turn
    tried: list[str]
    not_found: int
    reason: str
    outcome: str
    response: dict[str, Any]


@dataclass(frozen=True)
class Request:
    step: str
    args: dict[str, Any]
    call_ref: str
    run_id: str
    turn: int
    seq: int


def attempt_key(call_ref: str, step: str, args: dict[str, Any]) -> str:
    """Same request, same key; other data or slot, another key."""
    payload = json.dumps([call_ref, step, args], sort_keys=True, ensure_ascii=False)
    return str(uuid.uuid5(uuid.NAMESPACE_OID, payload))


def pick_slots(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A short list to read: first one per day, then others spread over the rest. One per time."""
    slots = list({str(slot["start"]): slot for slot in reversed(slots)}.values())[::-1]
    first_of_day = {str(slot["start"])[:10]: slot for slot in reversed(slots)}
    days = sorted(first_of_day.values(), key=lambda slot: str(slot["start"]))
    rest = [slot for slot in slots if slot not in days]
    wanted = min(SLOTS_SHOWN - len(days), len(rest))
    spread = [rest[(i + 1) * len(rest) // wanted - 1] for i in range(wanted)]
    return sorted((days + spread)[:SLOTS_SHOWN], key=lambda slot: str(slot["start"]))


def _complete(request: Request, state: CallState) -> dict[str, Any]:
    """Arguments of the operation, with everything the model must not decide."""
    args, phase = request.args, state.get("phase", "start")
    match request.step:
        case "record_consent":
            return {"kind": "data_use", "granted": args.get("granted") is True}
        case "find_slots":
            return {**args, "visit_type": "first"}
        case "request_callback":
            reason = "possible_emergency" if phase == "emergency" else state.get("reason") or args.get("reason")
            return {
                **args,
                "permission": args.get("permission") is True,
                "reason": reason if reason in REASONS else "other",
                "tried": state.get("tried") or ["none"],
                "missing": MISSING.get(phase, ["appointment"]),
            }
        case "enroll_patient" | "book_appointment":
            return {**args, "key": attempt_key(request.call_ref, request.step, args)}
        case _:
            return dict(args)


def unreadable(args: dict[str, Any]) -> list[str]:
    """Details that cannot be read back to the patient: missing, empty or, for the birth date, not a date."""
    wrong = [name for name in READ_BACK if not isinstance(args.get(name), str) or not args[name].strip()]
    if "dob" not in wrong:
        try:
            date.fromisoformat(args["dob"])
        except ValueError:
            wrong.append("dob")
    return wrong


def _objection(request: Request, state: CallState) -> tuple[str, str] | None:
    """Node and result when the step must not run yet."""
    if request.step not in allowed_steps(state.get("phase", "start")):
        return "step_rejected", "step_not_allowed"
    if request.step == "book_appointment":
        shown_in = state.get("offered", {}).get(request.args.get("slot_id"))
        if shown_in is None or shown_in >= request.turn:
            return "step_rejected", "slot_not_chosen"
    if request.step == "enroll_patient":
        if unreadable(request.args):
            return "step_rejected", "invalid_arguments"
        read = state.get("readback") or {}
        same = read.get("key") == attempt_key(request.call_ref, request.step, request.args)
        if not same or read["turn"] >= request.turn:
            return "readback", "asked"
    return None


def _outcome(current: str, result: str, phase: str) -> str:
    new = {"saved": "callback", "booked": "resolved"}.get(result, "abandoned")
    return min(current, "emergency" if phase == "emergency" else new, key=OUTCOMES.index)


async def _run(tools: ToolPort, request: Request, args: dict[str, Any], timeout_s: float):
    """One repeat at most, with the same key, inside a single deadline."""
    failed = ToolResult(technical_status="unconfirmed" if STEPS[request.step].writes else "unavailable")
    attempt, error = 0, None
    try:
        async with asyncio.timeout(timeout_s):
            for attempt in (1, 2):
                try:
                    result, error = await tools.call(request.step, args, request.call_ref), None
                except InvalidArguments as exc:
                    # Which fields are wrong, never their values: the model asks for them again.
                    fields = {"fields": list(exc.fields)}
                    result, error = ToolResult(
                        technical_status="ok", business_result="invalid_arguments", data=fields
                    ), None
                except Exception as exc:  # noqa: BLE001 - a failed operation must not end the conversation
                    result, error = failed, "connection" if isinstance(exc, ConnectionError) else "tool_error"
                if error is None and result.technical_status != "unconfirmed":
                    break
    except TimeoutError:
        result, error = failed, "timeout"
    return result, attempt, error


def build_graph(tools: ToolPort, runs: RunLog, checkpointer: Any, timeout_s: float = STEP_TIMEOUT_S):
    async def record(request: Request, node: str, phase: str, new_phase: str, **values: Any) -> None:
        await save(
            runs.step(
                NodeRecord(
                    run_id=request.run_id, seq=request.seq, call_ref=request.call_ref, turn=request.turn,
                    node=node, phase_from=phase, phase_to=new_phase, **values,
                )
            )
        )

    def make_node(name: str):
        step = STEPS[name]

        async def node(state: CallState, runtime: Runtime[Request]) -> CallState:
            request, phase = runtime.context, state.get("phase", "start")
            started, clock = now(), time.perf_counter()
            args, update = _complete(request, state), CallState()
            if step.local:
                result, attempts, error = ToolResult(technical_status="ok", business_result="offered"), 1, None
            else:
                result, attempts, error = await _run(tools, request, args, timeout_s)
            outcome = result.business_result or result.technical_status
            data = dict(result.data)
            # For the callback only: the model must not tell a patient "possible duplicate".
            case_reason = data.pop("reason", None)

            if name == "record_consent" and outcome == "saved":
                outcome = "granted" if args["granted"] else "refused"
            elif name == "enroll_patient":
                update["tried"] = ["enrollment", "coverage"]
                if outcome == "unavailable" and data.get("coverage") == "pending":
                    outcome = "coverage_pending"  # the insurer is down, not the database
                if outcome == "not_found":
                    update["not_found"] = state.get("not_found", 0) + 1
                    if update["not_found"] >= 2:
                        outcome = "not_found_twice"
            elif name == "find_slots" and outcome == "found":
                data["slots"] = pick_slots(data["slots"])
                update["offered"] = {slot["slot_id"]: request.turn for slot in data["slots"]}
            elif name == "book_appointment":
                update["tried"] = [*state.get("tried", []), "booking"]
                if outcome == "booked" and not data.get("confirmation_number"):
                    outcome = "unconfirmed"  # without a number there is no appointment
                if outcome == "slot_taken":
                    update["offered"] = {}
            elif name == "offer_callback":
                reason = args.get("reason")
                update["reason"] = reason if reason in REASONS else "other"
                outcome = "stop_booking" if reason in STOPS_BOOKING else "offered"

            new_phase = next_phase(name, outcome, phase)
            if new_phase == "handoff" and "reason" not in update:
                # The operation knows best why a person is needed.
                update["reason"] = case_reason if case_reason in REASONS else REASON_FOR_RESULT.get(outcome, "other")
            await record(
                request, name, phase, new_phase, technical_status=result.technical_status,
                business_result=outcome if result.technical_status == "ok" else None, started_at=started,
                duration_ms=round((time.perf_counter() - clock) * 1000), attempts=attempts, error_type=error,
            )
            return {
                **update,
                "phase": new_phase,
                "outcome": _outcome(state.get("outcome", "abandoned"), outcome, new_phase),
                "response": {"node": name, "result": outcome, "data": data, "reason": update.get("reason")},
            }

        return node

    async def objection(state: CallState, runtime: Runtime[Request]) -> CallState:
        request, phase = runtime.context, state.get("phase", "start")
        node, result = _objection(request, state)
        data = {"fields": unreadable(request.args)} if result == "invalid_arguments" else {}
        await record(request, node, phase, phase, technical_status="ok", business_result=result,
                     started_at=now(), duration_ms=0)
        update: CallState = {"response": {"node": node, "result": result, "data": data, "reason": None}}
        if node == "readback":
            update["readback"] = {
                "key": attempt_key(request.call_ref, request.step, request.args), "turn": request.turn
            }
        return update

    def route(state: CallState, runtime: Runtime[Request]) -> str:
        blocked = _objection(runtime.context, state)
        return blocked[0] if blocked else runtime.context.step

    builder = StateGraph(CallState, context_schema=Request)
    for name, step in STEPS.items():
        builder.add_node(name, make_node(name), metadata={"label": step.label, "kind": step.kind})
        builder.add_edge(name, END)
    for name in ("readback", "step_rejected"):
        label, kind, _ = DIALOGUE_NODES[name]
        builder.add_node(name, objection, metadata={"label": label, "kind": kind})
        builder.add_edge(name, END)
    builder.add_conditional_edges(START, route, [*STEPS, "readback", "step_rejected"])
    return builder.compile(checkpointer=checkpointer)
