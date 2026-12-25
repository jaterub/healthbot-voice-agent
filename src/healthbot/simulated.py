"""Stands in for the language model: no key, no cost, nothing leaves this computer.

It follows a fixed questionnaire and does not understand free text, emergencies included: only the
phrase list looks for them. The graph, the operations and the database are the real ones.
"""
import json
import re
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from healthbot.orchestration.dialogue import SPANISH
from healthbot.orchestration.graph import READ_BACK
from healthbot.orchestration.messages import MONTHS, text
from healthbot.orchestration.safety import normalize

YES = re.compile(r"(?:si|yes|ok|vale|claro|de acuerdo|correcto|sure|right|correct)\b")
NO = re.compile(r"no\b")
PERSON = re.compile(r"\b(?:una persona|a person|human|humano)\b")
PHONE = re.compile(r"\+?\d[\d\s().-]{8,}\d")
INTRO = re.compile(r"^\W*(?:(?:si|sí|yes|ok|vale|claro|soy|me llamo|i'?m|i am|my name is)\b\W*)+", re.IGNORECASE)
CHOICES = [r"1|primer[ao]?|first", r"2|segund[ao]|second", r"3|tercer[ao]?|third", r"4|cuart[ao]|fourth"]
NOTICE = {
    "es": "[Modelo simulado: conteste a cada pregunta con una respuesta corta]",
    "en": "[Simulated model: give each question a short answer]",
}
CHOOSE = {"es": "Conteste con el número del horario: 1, 2, 3 o 4.", "en": "Answer with the number of the time: 1, 2, 3 or 4."}


def _iso_date(words: str) -> str:
    """"January 15, 1990" or "15 de enero de 1990". Anything else stays as it is and is asked again."""
    plain = normalize(words)
    day, year = re.search(r"\b\d{1,2}\b", plain), re.search(r"\b\d{4}\b", plain)
    for months in MONTHS.values():
        for number, month in enumerate(months, 1):
            if day and year and re.search(rf"\b{month.lower()}\b", plain):
                return f"{year.group()}-{number:02}-{int(day.group()):02}"
    return words


class SimulatedModel:
    """One per conversation. Implements orchestration's ChatModel."""

    name = "simulated"

    def __init__(self) -> None:
        self._details: dict[str, str] = {}
        self._asked: str | None = None  # name of our last question
        self._step: str | None = None  # last step we asked for
        self._calls = 0
        self._language = "en"

    async def screen(self, said: str, patient: str) -> str:
        """It cannot judge meaning: without a real model, only the phrase list detects emergencies."""
        return "none"

    async def respond(self, messages: list[BaseMessage]) -> AIMessage:
        first = normalize(next(m for m in messages if isinstance(m, HumanMessage)).text)
        self._language = "es" if SPANISH.search(first) else "en"
        results = [json.loads(m.text) for m in messages if isinstance(m, ToolMessage)]
        last = results[-1] if results else {"result": None, "data": {}}

        if isinstance(messages[-1], ToolMessage):
            action = self._after_step(last)
        elif self._was_emergency_question(messages) and messages[-4].text:
            action = messages[-4].text  # the answer was not for us: ask again
        else:
            action = self._answer(messages[-1].text.strip(), last)

        if isinstance(action, str):
            return AIMessage(action)
        self._step, args = action
        self._calls += 1
        return AIMessage("", tool_calls=[{"name": self._step, "args": args, "id": f"call_{self._calls}"}])

    @staticmethod
    def _was_emergency_question(messages: list[BaseMessage]) -> bool:
        questions = {text(name, lang) for name in ("clarify", "clarify_self_harm") for lang in ("en", "es")}
        return len(messages) > 4 and messages[-2].text in questions and isinstance(messages[-4], AIMessage)

    def _ask(self, question: str) -> str:
        self._asked = question
        return text(question, self._language)

    def _after_step(self, last: dict[str, Any]) -> str | tuple[str, dict]:
        """Only for the results that the dialogue does not explain to the patient itself."""
        match last["result"]:
            case "granted":
                return self._ask("insurance_ask")
            case "active" | "coverage_pending" | "slot_taken":
                return "find_slots", {}
            case "not_found":
                self._details.pop("member_id")
                return self._ask("ask_member_id")
            case "invalid_arguments":
                for field in last["data"]["fields"]:
                    self._details.pop(field, None)
                return self._callback() if self._step == "request_callback" else self._enroll()
        return self._ask("closing")

    def _answer(self, words: str, last: dict[str, Any]) -> str | tuple[str, dict]:
        plain, result = normalize(words), last["result"]
        yes, no = YES.match(plain), NO.match(plain)

        if self._step == "request_callback" and result != "invalid_arguments":
            return self._ask("closing")
        if self._asked in ("callback_name", "callback_phone") or self._waits_for_person(last):
            return self._callback_answer(words, no)
        if PERSON.search(plain):
            return "offer_callback", {"reason": "person_requested"}
        if result == "booked":
            return self._ask("closing")

        if self._step is None:
            if self._asked != "consent_ask":
                return f"{NOTICE[self._language]}\n{self._ask('consent_ask')}"
            if yes or no:
                return "record_consent", {"granted": bool(yes)}
        elif self._asked == "insurance_ask":
            if no:
                return "offer_callback", {"reason": "no_insurance"}
            if yes:
                return self._enroll()
        elif result == "asked":  # the patient has just read their details
            if no:
                self._details.clear()
            if yes or no:
                return self._enroll()
        elif result == "none":
            return "offer_callback", {"reason": "other"}
        elif result == "found":
            for slot, choice in zip(last["data"]["slots"], CHOICES):
                if re.search(rf"\b(?:{choice})\b", plain):
                    return "book_appointment", {"slot_id": slot["slot_id"]}
            return CHOOSE[self._language]
        elif self._asked and self._asked.startswith("ask_"):
            field = self._asked.removeprefix("ask_")
            self._details[field] = _iso_date(words) if field == "dob" else words
            return self._enroll()
        return text("not_understood_1", self._language)

    def _enroll(self) -> str | tuple[str, dict]:
        for field in READ_BACK:
            if field not in self._details:
                return self._ask(f"ask_{field}")
        self._asked = None
        return "enroll_patient", {**self._details, "language": self._language}

    # Callback ---------------------------------------------------------------

    def _waits_for_person(self, last: dict[str, Any]) -> bool:
        """The dialogue has just asked for permission to save a message."""
        booking = {"record_consent", "enroll_patient", "find_slots"}
        return self._step == "offer_callback" or (
            last["result"] not in (None, "booked") and booking.isdisjoint(last["allowed_next"])
        ) or last["result"] == "unconfirmed"

    def _callback_answer(self, words: str, no: Any) -> str | tuple[str, dict]:
        if no and self._asked not in ("callback_name", "callback_phone"):
            return "request_callback", {
                "permission": False, "language": self._language, "name": "", "phone": ""}
        if phone := PHONE.search(words):
            self._details["phone"] = phone.group()
            words = words.replace(phone.group(), "")
        name = INTRO.sub("", words).strip(" ,.;")
        if name and not self._details.get("first_name"):
            self._details["first_name"] = name
        return self._callback()

    def _callback(self) -> str | tuple[str, dict]:
        name = f"{self._details.get('first_name', '')} {self._details.get('last_name', '')}".strip()
        for value, asked, question in (
            (name, "callback_name", "ask_first_name"),
            (self._details.get("phone"), "callback_phone", "ask_phone"),
        ):
            if not value:
                self._asked = asked
                return text(question, self._language)
        return "request_callback", {
            "permission": True, "language": self._language, "name": name, "phone": self._details["phone"]}
