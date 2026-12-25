"""Emergency check on what the patient writes. It runs before the model and does not need it.

Phrases are a floor, not a full detector: the model can also report an emergency by meaning.
"""

import re
import unicodedata
from dataclasses import dataclass

from .messages import TRIGGERS

_NEGATION = r"\b(?:no|not|never|nunca|sin|dont|doesnt|didnt)\s+"
_PAST = re.compile(r"\b(?:(?:19|20)\d\d|last (?:week|month|year)|years? ago|(?:semana|mes|ano) pasad[oa]|hace \w+ anos?)\b")
_ONGOING = re.compile(r"\b(?:now|still|again|since|ahora|todavia|aun|sigue|sigo|desde|otra vez)\b")
_CLEAR_NO = {
    "no", "nope", "no no", "no gracias", "no thanks", "no thank you", "not now", "no not now", "ahora no", "no ahora no",
    "ya no", "no ya no", "no estoy bien", "no im fine", "no i am fine", "no im ok", "no its not", "no it isnt",
    "no no es ahora", "no fue hace tiempo", "no fue hace anos", "no it was years ago", "no it was a long time ago",
    "no para nada", "no not at all", "no claro que no", "no of course not",
}


@dataclass(frozen=True)
class Finding:
    level: str  # emergency or unclear
    kind: str  # medical or self_harm
    language: str


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", re.sub(r"['’]", "", text.lower()))
    return re.sub(r"\s+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


def _phrases(level: str) -> list[tuple[str, str, str]]:
    return [
        (kind, language, normalize(phrase))
        for kind, group in TRIGGERS[level].items()
        for language in ("en", "es")
        for phrase in group[language]
    ]


_NOW, _UNCLEAR = _phrases("emergency_now"), _phrases("emergency_unclear")


def check(text: str) -> Finding | None:
    text = normalize(text)
    in_the_past = _PAST.search(text) and not _ONGOING.search(text)
    unclear = None
    for kind, language, phrase in _NOW:
        found = len(re.findall(rf"\b{re.escape(phrase)}\b", text))
        if not found:
            continue
        denied = len(re.findall(rf"{_NEGATION}{re.escape(phrase)}\b", text))
        if found > denied and not in_the_past:
            return Finding("emergency", kind, language)
        unclear = unclear or Finding("unclear", kind, language)
    if unclear:
        return unclear
    for kind, language, phrase in _UNCLEAR:
        if re.search(rf"\b{re.escape(phrase)}\b", text):
            return Finding("unclear", kind, language)
    return None


def is_clear_no(text: str) -> bool:
    """Anything else, after asking whether it is happening now, counts as an emergency."""
    return re.sub(r"[^\w ]+", "", normalize(text)).strip() in _CLEAR_NO
