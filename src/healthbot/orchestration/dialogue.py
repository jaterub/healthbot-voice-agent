"""Text conversation with a patient. Voice will replace this file, not the graph."""

import asyncio
import contextlib
import json
import re
import time
from collections.abc import Callable
from typing import Any, NoReturn
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from healthbot.contracts import Send, ToolPort

from .flow import GRAPH_VERSION, STEPS, allowed_steps
from .graph import READ_BACK, STEP_TIMEOUT_S, Request, build_graph
from .messages import day, moment, phone, text
from .model import VERDICTS, ChatModel, ModelError
from .prompt import system_prompt
from .records import ErrorType, NodeRecord, Run, RunEnd, RunLog, now, save
from .safety import Finding, check, is_clear_no, normalize

TURN_TIMEOUT_S = 15.0  # hypothesis agreed with reliability
SCREEN_TIMEOUT_S = 4.0  # whole check, repeat included (hypothesis, to measure with a real model)
MAX_MODEL_CALLS = 6  # per patient message
SPANISH = re.compile(r"\b(?:hola|buenas|quiero|quisiera|necesito|tengo|cita|soy|gracias|seguro|para|una)\b")
_CLAIMS_BOOKING = re.compile(
    r"\b(?:cita|reserva|visita)\b.{0,40}\b(?:confirmad|reservad|agendad)[ao]|\bh(?:e|emos) (?:reservado|agendado)"
    r"|\b(?:visit|appointment|booking)\b.{0,40}\b(?:booked|confirmed|scheduled)\b|\bi(?:ve| have)? (?:just )?booked\b"
)
_AFTER_REASON = {
    "no_insurance": "handoff_no_insurance", "third_party": "handoff_third_party_or_minor",
    "minor": "handoff_third_party_or_minor", "clinical_question": "handoff_clinical_question",
    "distress": "handoff_distress", "tool_down": "handoff_tool_down",
}
_AFTER_RESULT = {
    "unavailable": "handoff_tool_down", "unconfirmed": "handoff_tool_down", "needs_review": "handoff_needs_review",
}
_PRIVATE = ("first_name", "last_name", "name", "phone", "dob", "zip", "member_id")
_STATUS = {"emergency": "blocked", "callback": "handed_off", "resolved": "ok"}


class Session:
    def __init__(self, call_ref: str, dialogue: "TextDialogue", origin: str, use_case: str | None):
        self.call_ref, self.run_id = call_ref, str(uuid4())
        self.origin, self.use_case = origin, use_case
        self.lock = asyncio.Lock()
        self.language = "en"
        self.greeted = self.started = self.emergency = self.warned = False
        self.asked: str | None = None  # kind of emergency we have asked about
        self.booking_in_doubt = False
        self.turn = self.seq = 0
        self.agreed = False
        self.unsaved: list[tuple[int, str, str]] = []  # what was said before the patient agreed
        self.history: list[Any] = [SystemMessage(system_prompt())]
        self._d = dialogue

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    @property
    def config(self) -> dict[str, Any]:
        return {"configurable": {"thread_id": self.call_ref}}

    async def state(self) -> dict[str, Any]:
        return (await self._d.graph.aget_state(self.config)).values

    async def open_run(self) -> None:
        if not self.started:
            self.started = True
            await save(self._d.runs.start(
                Run(self.run_id, self.call_ref, self.origin, self.use_case, GRAPH_VERSION, now())
            ))

    async def record(self, turn: int, node: str, result: str | None, started: Any, clock: float, **values: Any) -> None:
        phase = (await self.state()).get("phase", "start")
        values = {"technical_status": "ok", **values}
        await save(self._d.runs.step(NodeRecord(
            run_id=self.run_id, seq=self.next_seq(), call_ref=self.call_ref, turn=turn, node=node,
            business_result=result, phase_from=phase, phase_to=phase, started_at=started,
            duration_ms=round((time.perf_counter() - clock) * 1000), **values,
        )))

    async def step(self, name: str, args: dict[str, Any], turn: int) -> dict[str, Any]:
        request = Request(name, args, self.call_ref, self.run_id, turn, self.next_seq())
        if name in ("enroll_patient", "request_callback") and args.get("permission", True) is True:
            await self._keep_private(args)
        final = await self._d.graph.ainvoke({"response": {}}, self.config, context=request)
        if name == "record_consent" and final["response"]["result"] == "granted":
            self.agreed = True
            for said in self.unsaved:
                await save(self._d.runs.message(self.run_id, self.call_ref, *said))
            self.unsaved.clear()
        return final["response"]

    async def _keep_private(self, args: dict[str, Any]) -> None:
        """Before the answer that repeats them is saved, so that it is never readable by everyone."""
        values = [str(args[name]).strip() for name in _PRIVATE if args.get(name)]
        with contextlib.suppress(ValueError, TypeError, KeyError):
            values.append(day(args["dob"], self.language))
        values += [part for value in values for part in re.split(r"[\s,]+", value) if len(part) > 2]
        if self.agreed and values:
            await save(self._d.runs.private(self.run_id, self.call_ref, sorted(set(values))))

    async def heard(self, turn: int, author: str, body: str) -> None:
        """Nothing that was said is saved unless the patient agrees to it."""
        if self.origin != "chat":
            return
        if self.agreed:
            await save(self._d.runs.message(self.run_id, self.call_ref, turn, author, body))
        else:
            self.unsaved.append((turn, author, body))

    def saving(self, turn: int, send: Send) -> Send:
        async def send_and_save(message: str) -> None:
            await send(message)
            await self.heard(turn, "assistant", message)

        return send_and_save


class TextDialogue:
    """Implements healthbot.contracts.Dialogue. Conversations live in this process: one replica only."""

    def __init__(
        self, tools: ToolPort, runs: RunLog, new_model: Callable[[], ChatModel], checkpointer: Any = None,
        step_timeout_s: float = STEP_TIMEOUT_S, turn_timeout_s: float = TURN_TIMEOUT_S,
    ):
        self.tools, self.runs, self.new_model = tools, runs, new_model
        self.graph = build_graph(tools, runs, checkpointer or InMemorySaver(), step_timeout_s)
        self.step_timeout_s, self.turn_timeout_s = step_timeout_s, turn_timeout_s
        self.sessions: dict[str, Session] = {}
        self._models: dict[str, ChatModel] = {}

    def session(self, call_ref: str, origin: str = "chat", use_case: str | None = None) -> Session:
        if call_ref not in self.sessions:
            self.sessions[call_ref] = Session(call_ref, self, origin, use_case)
            self._models[call_ref] = self.new_model()
        return self.sessions[call_ref]

    # -- What the service calls ------------------------------------------------

    async def turn(self, call_ref: str, text_in: str, send: Send) -> None:
        """Raises ModelError after telling the patient that the model is down."""
        s = self.session(call_ref)
        s.turn += 1
        turn, started, clock = s.turn, now(), time.perf_counter()
        send = s.saving(turn, send)
        await s.heard(turn, "patient", text_in)

        # Before waiting for anything: another message, the database or the model.
        self._choose_language(s, text_in)
        found = check(text_in, s.language)
        kind = found.kind if found and found.level == "emergency" else None
        if not kind and s.asked and not is_clear_no(text_in, s.asked):
            kind = s.asked
        asked_before, s.asked = s.asked, None
        if found and s.turn == 1:
            s.language = found.language
        if s.emergency:
            await send(text("repeat_short", s.language))
            return
        if kind:
            await self._emergency(s, kind, turn, send, started, clock)
            return

        async with s.lock:
            if s.emergency:  # it arrived while this message was waiting
                return
            await s.open_run()
            down = None
            if not found:
                try:
                    found = await self._screen(s, text_in)
                except ModelError as error:
                    down = error.kind
                if s.emergency:
                    return
                if found and found.level == "emergency":
                    await self._block(s, found.kind, turn, send, started, clock)
                    return
            if not s.greeted:
                s.greeted = True
                if s.origin != "chat":  # the chat page greets before the patient writes
                    await send(text("greeting", s.language))
            if found and not asked_before:
                s.asked = found.kind
                question = text("clarify" if found.kind == "medical" else "clarify_self_harm", s.language)
                await send(question)
                await s.record(turn, "emergency_check", "unclear", started, clock)
                s.history += [HumanMessage(text_in), AIMessage(question)]
                return
            if down:
                # Nobody has checked this message, so there is no conversation and nothing is saved or booked.
                await s.record(
                    turn, "emergency_check", None, started, clock, technical_status="unavailable", error_type=down
                )
                await self._model_down(s, down, send)
            await s.record(turn, "emergency_check", "clear", started, clock)
            await self._converse(s, text_in, turn, send)

    async def leave_message(self, call_ref: str, name: str, phone: str, permission: bool, send: Send) -> None:
        """Callback form. It needs no model, and works after an emergency or with the database down."""
        s = self.session(call_ref)
        async with s.lock:
            await s.open_run()
            args = {"permission": permission, "language": s.language, "name": name, "phone": phone,
                    "reason": "person_requested"}
            if not await self._say_result(s, await s.step("request_callback", args, s.turn), args, send):
                await self._say(s, "callback_failed", send)

    async def close(self, call_ref: str, expected: Callable[[str], bool] | None = None) -> str:
        """Ends the run and forgets the conversation. Returns the outcome."""
        s = self.sessions[call_ref]
        async with s.lock:
            outcome = (await s.state()).get("outcome", "abandoned")
            await save(self.runs.finish(RunEnd(
                s.run_id, now(), _STATUS.get(outcome, "failed"), outcome, expected(outcome) if expected else None
            )))
            await self.graph.checkpointer.adelete_thread(call_ref)
            del self.sessions[call_ref], self._models[call_ref]
        return outcome

    # -- Emergency -------------------------------------------------------------

    async def _screen(self, s: Session, text_in: str) -> Finding | None:
        """Second net, by meaning. The phrase list misses most emergencies."""
        said = next((m.text for m in reversed(s.history) if isinstance(m, AIMessage) and m.text), "")
        error = ModelError("model_timeout")
        try:
            async with asyncio.timeout(SCREEN_TIMEOUT_S):
                for _ in range(2):
                    try:
                        verdict = await self._models[s.call_ref].screen(said, text_in)
                        if verdict in VERDICTS:
                            found = VERDICTS[verdict]
                            return Finding(*found, s.language) if found else None
                        error = ModelError("model_invalid", retryable=True)
                    except ModelError as exc:
                        error = exc
                    except Exception:  # noqa: BLE001
                        error = ModelError("model_unavailable", retryable=True)
                    if not error.retryable:
                        break
        except TimeoutError:
            error = ModelError("model_timeout")
        raise error

    async def _block(self, s: Session, kind: str, turn: int, send: Send, started: Any, clock: float) -> None:
        """Emergency found by the screen: this message already holds the lock."""
        s.emergency = True
        await send(text("medical" if kind == "medical" else "self_harm", s.language))
        await s.record(turn, "emergency_check", "emergency", started, clock)
        await s.step("flag_emergency", {}, turn)

    async def _emergency(self, s: Session, kind: str, turn: int, send: Send, started: Any, clock: float) -> None:
        s.emergency = True  # stops a message in progress before its next step
        await send(text("medical" if kind == "medical" else "self_harm", s.language))
        if s.lock.locked():
            # Do not wait for a slow booking: mark it now. The graph repeats it below, harmlessly.
            try:
                async with asyncio.timeout(self.step_timeout_s):
                    await self.tools.call("flag_emergency", {}, s.call_ref)
            except Exception:  # noqa: BLE001, S110 - the graph tries again and records the failure
                pass
        async with s.lock:
            await s.open_run()
            await s.record(turn, "emergency_check", "emergency", started, clock)
            await s.step("flag_emergency", {}, turn)

    # -- Conversation with the model -------------------------------------------

    async def _converse(self, s: Session, text_in: str, turn: int, send: Send) -> None:
        s.history.append(HumanMessage(text_in))
        deadline, wrote = time.monotonic() + self.turn_timeout_s, False
        error: ErrorType = "model_invalid"  # it keeps asking for steps and never answers
        for _ in range(MAX_MODEL_CALLS):
            try:
                # Leave room for the step the model may ask for.
                reply = await self._ask_model(s, turn, deadline - self.step_timeout_s, may_retry=not wrote)
            except ModelError as exc:
                error = exc.kind
                break
            if s.emergency:
                return
            s.history.append(reply)
            if not reply.tool_calls:
                await self._say_reply(s, reply, send)
                return
            said = False
            for call in reply.tool_calls:
                if said or s.emergency:
                    s.history.append(ToolMessage('{"result": "not_run"}', tool_call_id=call["id"]))
                    continue
                name, args = call["name"], call["args"]
                if name == "flag_emergency":
                    s.history.append(ToolMessage('{"result": "flagged"}', tool_call_id=call["id"]))
                    s.emergency = True
                    await send(text("self_harm" if args.get("kind") == "self_harm" else "medical", s.language))
                    await s.step(name, {}, turn)
                    return
                response = await s.step(name, args, turn)
                wrote = wrote or (name in STEPS and STEPS[name].writes)
                s.history.append(ToolMessage(await self._for_model(s, response), tool_call_id=call["id"]))
                if not s.emergency:
                    said = await self._say_result(s, response, args, send)
            if said or s.emergency:
                return
        if not s.emergency:
            await self._model_down(s, error, send)

    async def _ask_model(self, s: Session, turn: int, deadline: float, may_retry: bool) -> AIMessage:
        model, started, clock = self._models[s.call_ref], now(), time.perf_counter()
        attempts, error, reply = 0, None, None
        while attempts < (2 if may_retry else 1):
            attempts += 1
            try:
                async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                    reply = await model.respond(s.history)
                if reply.invalid_tool_calls or not (reply.tool_calls or reply.text.strip()):
                    raise ModelError("model_invalid", retryable=True)
                error = None
                break
            except TimeoutError:
                error = ModelError("model_timeout")
            except ModelError as exc:
                error = exc
            except Exception:  # noqa: BLE001
                error = ModelError("model_unavailable", retryable=True)
            if not error.retryable:
                break
        usage = (reply.usage_metadata if reply else None) or {}
        await s.record(
            turn, "assistant", None if error else ("step" if reply.tool_calls else "reply"), started, clock,
            technical_status="unavailable" if error else "ok", attempts=attempts,
            error_type=error.kind if error else None, model=model.name,
            input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
        )
        if error:
            raise error
        return reply

    async def _for_model(self, s: Session, response: dict[str, Any]) -> str:
        phase = (await s.state()).get("phase", "start")
        return json.dumps(
            {"result": response["result"], "data": response["data"], "allowed_next": allowed_steps(phase)},
            ensure_ascii=False, default=str,
        )

    # -- What the patient reads ------------------------------------------------

    async def _say(self, s: Session, name: str, send: Send, **values: Any) -> None:
        message = text(name, s.language, **values)
        await send(message)
        s.history.append(AIMessage(message))

    async def _model_down(self, s: Session, kind: ErrorType, send: Send) -> NoReturn:
        """The notice, and then an error so that the page opens the callback form."""
        await self._say(s, "sys_model_down", send)
        raise ModelError(kind)

    async def _say_reply(self, s: Session, reply: AIMessage, send: Send) -> None:
        phase = (await s.state()).get("phase", "start")
        if phase != "booked" and _CLAIMS_BOOKING.search(normalize(reply.text)):
            await self._say(s, "booking_unconfirmed", send)
            return
        await send(reply.text)

    async def _say_result(self, s: Session, response: dict[str, Any], args: dict[str, Any], send: Send) -> bool:
        """Fixed text for a result, filled with values from the operation. False lets the model continue."""
        node, result, data = response["node"], response["result"], response["data"]

        async def say(name: str, **values: Any) -> None:
            await self._say(s, name, send, **values)

        if result == "emergency_blocked":
            s.emergency = True
            await say("server_blocked")
        elif node == "readback":
            details = {name: args[name] for name in READ_BACK}
            await say("readback", **{**details, "dob": day(args["dob"], s.language), "phone": phone(args["phone"])})
        elif node == "request_callback" and result == "invalid_arguments":
            return False  # the model asks for the detail again
        elif node == "request_callback":
            if result == "saved":
                doubt = s.booking_in_doubt
                await say("booking_unconfirmed_review" if doubt else "callback_saved", phone=phone(args["phone"]))
            else:
                await say("callback_denied" if result == "no_permission" else "callback_failed")
        elif node == "find_slots" and result == "found":
            times = "\n".join(f"{moment(x['start'], s.language)}, {x['provider']}" for x in data["slots"])
            await say("slots_offer", slots=times)
        elif node == "find_slots" and result == "none":
            await say("slots_none")
        elif node == "book_appointment" and result == "booked":
            await say("booked_provisional" if data.get("provisional") else "booked",
                      start=moment(data["start"], s.language), provider=data["provider"],
                      confirmation_number=data["confirmation_number"])
        elif node == "book_appointment" and result in ("unconfirmed", "unavailable"):
            s.booking_in_doubt = True
            await say("booking_unconfirmed")
            await say("callback_ask")
        elif node == "record_consent" and result == "refused":
            await say("consent_denied")
        elif node == "offer_callback":
            await say(_AFTER_REASON.get(response["reason"], "handoff_person_requested"))
            await say("callback_ask")
        elif node == "record_consent" and result == "unconfirmed":
            await say("handoff_tool_down")
            await say("callback_ask")
        elif node in STEPS and STEPS[node].results.get(result, "handoff") == "handoff":
            await say(_AFTER_RESULT.get(result, "handoff_insurance_problem"))
            await say("callback_ask")
        else:
            return False
        return True

    @staticmethod
    def _choose_language(s: Session, text_in: str) -> None:
        words = normalize(text_in)
        if words.strip(' ".!') in ("espanol", "en espanol"):
            s.language = "es"
        elif words.strip(' ".!') in ("english", "in english"):
            s.language = "en"
        elif s.turn == 1:
            s.language = "es" if SPANISH.search(words) else "en"
