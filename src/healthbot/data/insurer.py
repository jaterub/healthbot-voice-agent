from datetime import date
from typing import Literal, Protocol

from healthbot.db import Database

Answer = Literal["active", "inactive", "not_found", "multiple", "unavailable"]


class Insurer(Protocol):
    source: str

    async def check(self, payer_id: str, member_id: str, last_name: str, dob: date) -> Answer: ...


class SimulatedInsurer:
    """Answers from an invented table. No real insurer is ever contacted."""

    source = "simulated"

    def __init__(self, db: Database):
        self._db = db

    async def check(self, payer_id: str, member_id: str, last_name: str, dob: date) -> Answer:
        async with self._db.transaction("hb_agent") as c:
            row = await (await c.execute(
                "select result from demo.payer_answer where payer_id = %s and member_id = %s "
                "and hb.norm(last_name) = hb.norm(%s) and dob = %s",
                (payer_id, member_id, last_name, dob),
            )).fetchone()
        return row["result"] if row else "not_found"
