import asyncio
import json
import logging
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/chat", tags=["chat"])
log = logging.getLogger(__name__)
_running: set[asyncio.Task] = set()


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=1_000)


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
