"""Fixed texts, written by the voice area. The emergency ones are pending review by a qualified person."""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_SOURCE = json.loads((Path(__file__).parent / "messages_e1.json").read_text(encoding="utf-8"))
_TEXTS = {**_SOURCE["messages"], **_SOURCE["emergency_messages_pending_review"]}
TRIGGERS = _SOURCE["triggers"]
CLINIC_ZONE = ZoneInfo("America/New_York")  # assumed by the demo data
_MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"],
}


def phone(value: str) -> str:
    """+12125550111 -> (212) 555-0111. Anything that is not a US number stays as written."""
    digits = re.sub(r"\D", "", value)
    us = re.fullmatch(r"1?(\d{3})(\d{3})(\d{4})", digits)
    return "({}) {}-{}".format(*us.groups()) if us else value


def text(name: str, language: str, **values: Any) -> str:
    return _TEXTS[name][language].format(clinic_phone=_SOURCE["settings"]["clinic_phone"], **values)


def day(value: str, language: str) -> str:
    date = datetime.fromisoformat(value)
    month = _MONTHS[language][date.month - 1]
    return f"{month} {date.day}, {date.year}" if language == "en" else f"{date.day} de {month} de {date.year}"


def moment(value: str | datetime, language: str) -> str:
    start = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if start.tzinfo:
        start = start.astimezone(CLINIC_ZONE)
    date = day(start.date().isoformat(), language)
    if language == "en":
        return f"{date} at {start:%I:%M %p}".replace(" 0", " ")
    return f"{date} a las {start.hour}:{start:%M}"
