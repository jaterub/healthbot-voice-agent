"""Interchangeable language model: a real one through LangChain, or a scripted one for tests."""

import inspect
import json
from collections.abc import Callable, Iterable
from typing import Any, Protocol

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from .graph import REASONS
from .prompt import SCREEN_PROMPT
from .records import ErrorType

TEXT = {"type": "string"}


def _tool(name: str, description: str, properties: dict[str, Any]) -> dict[str, Any]:
    schema = {
        "type": "object", "properties": properties, "required": list(properties), "additionalProperties": False
    }
    return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}


# The list never changes during a conversation; the graph rejects a step used out of order.
TOOLS = [
    _tool("record_consent", "Save the patient's answer about storing their details. Only after a clear yes or no.",
          {"granted": {"type": "boolean"}}),
    _tool("enroll_patient", "Register a new patient and check their insurance. The first call reads the details back "
          "to the patient. When they say everything is right, call it again with exactly the same values.",
          {"first_name": TEXT, "last_name": TEXT, "dob": {**TEXT, "description": "YYYY-MM-DD"}, "zip": TEXT,
           "phone": TEXT, "language": {"type": "string", "enum": ["en", "es"]}, "payer": TEXT, "member_id": TEXT}),
    _tool("find_slots", "Show free times for a first visit between two dates (YYYY-MM-DD).",
          {"range": {"type": "object", "properties": {"from": TEXT, "to": TEXT}, "required": ["from", "to"],
                     "additionalProperties": False}}),
    _tool("book_appointment", "Book the time the patient chose from the ones shown.", {"slot_id": TEXT}),
    _tool("offer_callback", "Use it when a person must help. The service explains why and asks for permission to "
          "save a message.", {"reason": {"type": "string", "enum": sorted(REASONS - {"possible_emergency"})}}),
    _tool("request_callback", "Save the message for the clinic after the patient gave or refused permission, with "
          "their name and phone.",
          {"permission": {"type": "boolean"}, "language": {"type": "string", "enum": ["en", "es"]},
           "name": TEXT, "phone": TEXT}),
    _tool("flag_emergency", "Report a possible emergency or risk of self-harm, for the patient or anyone else. When "
          "in doubt, report it.", {"kind": {"type": "string", "enum": ["medical", "self_harm"]}}),
]


class ModelError(Exception):
    def __init__(self, kind: ErrorType, retryable: bool = False):
        super().__init__(kind)
        self.kind: ErrorType = kind
        self.retryable = retryable


# Answer of the emergency screen -> level and kind of the finding.
VERDICTS = {
    "emergency": ("emergency", "medical"),
    "self_harm": ("emergency", "self_harm"),
    "unclear": ("unclear", "medical"),
    "unclear_self_harm": ("unclear", "self_harm"),
    "none": None,
}


class ChatModel(Protocol):
    name: str

    async def screen(self, said: str, patient: str) -> str:
        """One of VERDICTS for a patient message, apart from the conversation."""

    async def respond(self, messages: list[BaseMessage]) -> AIMessage: ...


class LangChainModel:
    """Any provider supported by init_chat_model, for example "anthropic:claude-haiku-5-5"."""

    def __init__(self, name: str, **options: Any):
        from langchain.chat_models import init_chat_model

        self.name = name
        # The dialogue owns the single retry, so the provider SDK must not add its own.
        self._screen = init_chat_model(name, max_retries=0, **options)
        self._model = self._screen.bind_tools(TOOLS)

    async def respond(self, messages: list[BaseMessage]) -> AIMessage:
        return await self._call(self._model, messages)

    async def screen(self, said: str, patient: str) -> str:
        content = json.dumps({"assistant": said, "patient": patient}, ensure_ascii=False)
        reply = await self._call(self._screen, [SystemMessage(SCREEN_PROMPT), HumanMessage(content)])
        return reply.text.strip().strip(".").lower()

    @staticmethod
    async def _call(model: Any, messages: list[BaseMessage]) -> AIMessage:
        try:
            return await model.ainvoke(messages)
        except Exception as error:
            status = getattr(error, "status_code", None)
            if status == 429:
                raise ModelError("model_rate_limit", retryable=True) from error
            if status is not None and 400 <= status < 500 and status not in (408, 409):
                # Key, permission, balance or a request the provider will never accept.
                raise ModelError("model_rejected") from error
            raise ModelError("model_unavailable", retryable=True) from error


Action = str | tuple[str, dict[str, Any]] | AIMessage | Exception | Callable[[list[BaseMessage]], Any]


class ScriptedModel:
    """Does exactly what each action says, including failing or misbehaving.

    An action is a text, a (step, args) pair, an AIMessage, an exception to raise, or a function (sync or
    async) that receives the messages and returns one of those. With no actions left, the model is down.
    """

    name = "scripted"

    def __init__(self, actions: Iterable[Action], screens: Iterable[str | Exception] = ()):
        self._actions = list(actions)
        self.screens = list(screens)  # answers of the emergency screen; afterwards, always "none"
        self.calls = 0

    async def screen(self, said: str, patient: str) -> str:
        verdict = self.screens.pop(0) if self.screens else "none"
        if isinstance(verdict, Exception):
            raise verdict
        return verdict

    async def respond(self, messages: list[BaseMessage]) -> AIMessage:
        self.calls += 1
        if not self._actions:
            raise ModelError("model_unavailable")
        action: Any = self._actions.pop(0)
        if callable(action):
            action = action(messages)
            if inspect.isawaitable(action):
                action = await action
        if isinstance(action, Exception):
            raise action
        if isinstance(action, tuple):
            step, args = action
            return AIMessage("", tool_calls=[{"name": step, "args": args, "id": f"call_{self.calls}"}])
        return action if isinstance(action, AIMessage) else AIMessage(action)
