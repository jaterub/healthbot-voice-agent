import asyncio
import json
import logging
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from healthbot.contracts import InvalidArguments, ToolResult
from healthbot.data.operations import Language, Reason

router = APIRouter(prefix="/api/chat", tags=["chat"])
log = logging.getLogger(__name__)
_running: set[asyncio.Task] = set()


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=1_000)


@router.get("/info")
def info(request: Request) -> dict:
    """So that the page can say, before anybody writes, that no real model is answering."""
    return {"simulated": not request.app.state.settings.model}


@router.post("/sessions", status_code=201)
def start_session() -> dict:
    # The server creates the reference; neither the patient nor the model chooses it.
    return {"call_ref": str(uuid4())}


@router.post("/sessions/{call_ref}/messages")
async def send_message(
    call_ref: UUID, message: Message, request: Request
) -> StreamingResponse:
    """Answers with one JSON object per line, each as soon as it exists.

    That way the 911 notice reaches the patient before any operation is attempted.
    """
    events: asyncio.Queue[dict | None] = asyncio.Queue()
    request.app.state.last_message[str(call_ref)] = time.monotonic()

    async def send(text: str) -> None:
        await events.put({"message": text})

    async def turn() -> None:
        try:
            await request.app.state.dialogue.turn(str(call_ref), message.text, send)
        except Exception as error:
            # Only the type: the text of the error may contain patient data.
            log.error("turn failed call_ref=%s error=%s", call_ref, type(error).__name__)
            await events.put({"error": "unavailable"})
        finally:
            await events.put(None)

    # A separate task: closing the browser must not stop a booking halfway.
    task = asyncio.create_task(turn())
    _running.add(task)
    task.add_done_callback(_running.discard)

    async def lines():
        while (event := await events.get()) is not None:
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson")


@router.post("/sessions/{call_ref}/end", status_code=204)
async def end_session(call_ref: UUID, request: Request) -> None:
    """The patient starts over. A conversation left open is closed later on its own."""
    if request.app.state.last_message.pop(str(call_ref), None) is not None:
        await request.app.state.dialogue.close(str(call_ref))


class CallbackForm(BaseModel):
    permission: bool
    reason: Reason = "person_requested"
    language: Language
    name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=10, max_length=20)


@router.post("/sessions/{call_ref}/callback")
async def request_callback(
    call_ref: UUID, form: CallbackForm, request: Request
) -> ToolResult:
    """Leaves a message for a person without the model, and with the database down."""
    try:
        return await request.app.state.tools.call(
            "request_callback", form.model_dump() | {"missing": ["contact_only"]}, str(call_ref)
        )
    except InvalidArguments:
        raise HTTPException(422, "Invalid request") from None
