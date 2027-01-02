import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg_pool import PoolTimeout
from starlette.middleware.trustedhost import TrustedHostMiddleware

from healthbot.api import calls, chat, console, use_cases
from healthbot.contracts import Dialogue, ToolPort
from healthbot.data.calls import Calls
from healthbot.data.console import Console
from healthbot.data.insurer import SimulatedInsurer
from healthbot.data.operations import PostgresTools
from healthbot.data.outbox import Outbox
from healthbot.data.runs import RunLog
from healthbot.db import Database
from healthbot.orchestration.dialogue import TextDialogue
from healthbot.orchestration.model import ChatModel, LangChainModel
from healthbot.settings import Settings
from healthbot.simulated import SimulatedModel


log = logging.getLogger(__name__)
IDLE_SECONDS = 15 * 60  # hypothesis agreed with reliability


async def _copy_pending(tools: PostgresTools) -> None:
    while True:
        try:
            await tools.copy_pending()
        except Exception as error:  # it must keep trying whatever happens
            log.error("pending copies failed error=%s", type(error).__name__)
        await asyncio.sleep(5)


async def _close_idle(app: FastAPI, idle_seconds: float) -> None:
    """Conversations live in memory: without this they would pile up, and look unfinished."""
    for call_ref, last in list(app.state.last_message.items()):
        if time.monotonic() - last >= idle_seconds:
            del app.state.last_message[call_ref]
            try:
                await app.state.dialogue.close(call_ref)
            except Exception as error:  # one conversation must not keep the rest open
                log.error("close failed call_ref=%s error=%s", call_ref, type(error).__name__)


async def _close_idle_forever(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(60)
        await _close_idle(app, IDLE_SECONDS)


def _new_model(settings: Settings) -> ChatModel:
    if not settings.model:
        return SimulatedModel()
    return LangChainModel(settings.model, max_tokens=2_000)


def create_app(
    settings: Settings | None = None,
    dialogue: Dialogue | None = None,
    tools: ToolPort | None = None,
) -> FastAPI:
    """Tests can replace the conversation or the operations. The service never does."""
    settings = settings or Settings()
    db = Database(settings)
    outbox = Outbox(settings.outbox_path)
    postgres_tools = PostgresTools(db, outbox, SimulatedInsurer(db))
    runs = RunLog(db, settings.keep_text)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.open()
        background = [
            asyncio.create_task(_copy_pending(postgres_tools)),
            asyncio.create_task(_close_idle_forever(app)),
        ]
        yield
        for task in background:
            task.cancel()
        try:
            async with asyncio.timeout(5):
                await _close_idle(app, 0)
                await runs.flush()
        except TimeoutError:
            log.error("some conversations were not closed")
        await db.close()

    app = FastAPI(title="HealthBot US (synthetic data only)", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.tools = tools or postgres_tools
    app.state.console = Console(db, outbox)
    app.state.calls = Calls(db)
    app.state.dialogue = dialogue or TextDialogue(
        app.state.tools, runs, lambda: _new_model(settings)
    )
    app.state.run_log = runs
    app.state.last_message = {}  # conversation -> when the patient last wrote

    if settings.demo_access:
        # Demo users have no password: refuse any address other than this computer.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # The default handler echoes the input, which may contain patient data.
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})

    @app.get("/health/live")
    async def live():
        """The process answers. A database outage must not restart the service."""
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready():
        try:
            migration = await app.state.db.applied_migration()
        except (OperationalError, PoolTimeout):
            return JSONResponse(status_code=503, content={"database": "unavailable"})
        return {"database": "ok", "migration": migration}

    app.include_router(chat.router)
    app.include_router(console.router)
    app.include_router(calls.router)
    app.include_router(use_cases.router)
    app.mount("/", StaticFiles(directory=Path(__file__).parent / "web/static", html=True))
    return app
