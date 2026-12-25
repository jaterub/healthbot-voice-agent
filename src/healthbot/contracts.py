from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol

from pydantic import BaseModel, model_validator


class ToolResult(BaseModel):
    """Envelope shared by every operation in the v2 data contracts.

    An outage is a technical status, never a business result: a database that is
    down must not look like "policy not found".
    """

    technical_status: Literal["ok", "unavailable", "unconfirmed"]
    business_result: str | None = None
    data: dict[str, Any] = {}

    @model_validator(mode="after")
    def business_result_only_when_ok(self):
        if (self.technical_status == "ok") != (self.business_result is not None):
            raise ValueError("business_result is required when ok, and empty otherwise")
        return self


class InvalidArguments(Exception):
    """Names of the wrong fields, never their values."""

    def __init__(self, *fields: str):
        super().__init__("invalid arguments")
        self.fields = fields


class ToolPort(Protocol):
    """How a conversation reaches the operations. Tests use one in memory."""

    async def call(self, name: str, args: dict[str, Any], call_ref: str) -> ToolResult: ...


# Delivers one message to the patient right away, before the turn has finished.
Send = Callable[[str], Awaitable[None]]


class Dialogue(Protocol):
    """Turns what the patient writes into replies. Voice will replace only this part.

    It must look for emergencies before waiting for anything: a database, a model
    or the previous message of the same conversation.
    """

    async def turn(self, call_ref: str, text: str, send: Send) -> None: ...

    async def close(self, call_ref: str) -> object:
        """Forgets a conversation that has ended."""
