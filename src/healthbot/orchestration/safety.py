"""Emergency check on what the patient writes. It runs before the model and does not need it.

Phrases are a floor, not a full detector: the model can also report an emergency by meaning.
"""

import re
import unicodedata
from dataclasses import dataclass

from .messages import TRIGGERS

# A denial may have one auxiliary in between ("no está inconsciente"). Any other word does not count:
# "no sé me duele el pecho" is still an emergency.
_NEGATION = (
    r"\b(?:no|not|never|nunca|sin|dont|doesnt|didnt|hasnt|havent|hadnt|isnt|arent|wasnt|werent|aint)\s+"
    r"(?:(?:esta|estoy|estaba|ha|he|han|me|le|tiene|tengo|been|have|has|had|having|feel|feeling|any|really|actually)\s+)?"
)
_PAST = re.compile(r"\b(?:(?:19|20)\d\d|last (?:week|month|year)|years? ago|(?:semana|mes|ano) pasad[oa]|hace \w+ anos?)\b")
_ONGOING = re.compile(r"\b(?:now|still|again|since|ahora|todavia|aun|sigue|sigo|desde|otra vez)\b")
_CLEAR_NO = {
    "no", "nope", "no no", "no gracias", "no thanks", "no thank you", "not now", "no not now", "ahora no", "no ahora no",
    "ya no", "no ya no", "no estoy bien", "no im fine", "no i am fine", "no im ok", "no its not", "no it isnt",
    "no no es ahora", "no para nada", "no not at all", "no claro que no", "no of course not",
}
# "No, it was in 2020". The whole answer must match, so anything added to it still counts as an emergency.
_NO_IT_WAS_BEFORE = re.compile(
    r"no (?:(?:eso|esto|it|that|this) )?(?:fue|paso|ocurrio|was|happened) "
    r"(?:(?:en|in) (?:19|20)\d\d|hace (?:tiempo|(?:\w+ )?(?:meses|anos?))|(?:el|la) (?:semana|mes|ano) pasad[oa]"
    r"|last (?:week|month|year)|a long time ago|(?:\w+ )?(?:months?|years?) ago)"
)


@dataclass(frozen=True)
class Finding:
    level: str  # emergency or unclear
    kind: str  # medical or self_harm
    language: str


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", re.sub(r"['’]", "", text.lower()))
    return re.sub(r"\s+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


def _phrases(level: str) -> list[tuple[str, str, re.Pattern, re.Pattern]]:
    return [
        (
            kind, language, re.compile(rf"\b{re.escape(normalize(phrase))}\b"),
            re.compile(rf"{_NEGATION}{re.escape(normalize(phrase))}\b"),
        )
        for kind, group in TRIGGERS[level].items()
        for language in ("en", "es")
        for phrase in group[language]
    ]


_NOW, _UNCLEAR = _phrases("emergency_now"), _phrases("emergency_unclear")


def _starts_with_any(words: list[str]) -> re.Pattern:
    return re.compile(rf"\b(?:{'|'.join(re.escape(normalize(word)) for word in words)})")


_PAIRS = [
    (pair["kind"], _starts_with_any(pair["any_of"]), _starts_with_any(pair["with_any_of"]))
    for pair in TRIGGERS["emergency_unclear_pairs"]
]


def check(text: str, language: str = "en") -> Finding | None:
    """The language is only used for word pairs, which mix both."""
    text = normalize(text)
    in_the_past = _PAST.search(text) and not _ONGOING.search(text)
    unclear = None
    for kind, written_in, phrase, denial in _NOW:
        found = len(phrase.findall(text))
        if not found:
            continue
        denied = len(denial.findall(text))
        if found > denied and not in_the_past:
            return Finding("emergency", kind, written_in)
        unclear = unclear or Finding("unclear", kind, written_in)
    if unclear:
        return unclear
    for kind, written_in, phrase, _ in _UNCLEAR:
        if phrase.search(text):
            return Finding("unclear", kind, written_in)
    for kind, first, second in _PAIRS:
        starts = {match.start() for match in first.finditer(text)}
        others = {match.start() for match in second.finditer(text)}
        if starts and others and len(starts | others) > 1:  # two different words
            return Finding("unclear", kind, language)
    return None


def is_clear_no(text: str, kind: str = "medical") -> bool:
    """Anything else, after asking whether it is happening now, counts as an emergency.

    With self-harm, "it was last week" is not a clear no.
    """
    answer = re.sub(r"[^\w ]+", "", normalize(text)).strip()
    return answer in _CLEAR_NO or (kind == "medical" and bool(_NO_IT_WAS_BEFORE.fullmatch(answer)))
