import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg_pool import PoolTimeout
from starlette.middleware.trustedhost import TrustedHostMiddleware

from healthbot.api import chat, console, use_cases
from healthbot.contracts import Dialogue, ToolPort
from healthbot.data.console import Console
from healthbot.data.insurer import SimulatedInsurer
from healthbot.data.operations import PostgresTools
from healthbot.data.outbox import Outbox
from healthbot.data.runs import RunLog
from healthbot.db import Database
from healthbot.settings import Settings
from healthbot.simulated import SimulatedDialogue


log = logging.getLogger(__name__)


async def _copy_pending(tools: PostgresTools) -> None:
    while True:
        try:
            await tools.copy_pending()
        except Exception as error:  # it must keep trying whatever happens
            log.error("pending copies failed error=%s", type(error).__name__)
        await asyncio.sleep(5)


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

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.open()
        copying = asyncio.create_task(_copy_pending(postgres_tools))
        yield
        copying.cancel()
        with contextlib.suppress(TimeoutError):  # save what is left, without delaying the stop
            async with asyncio.timeout(2):
                await app.state.run_log.flush()
        await db.close()

    app = FastAPI(title="HealthBot US (synthetic data only)", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.tools = tools or postgres_tools
    app.state.console = Console(db, outbox)
    app.state.run_log = RunLog(db)
    app.state.dialogue = dialogue or SimulatedDialogue()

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
    app.include_router(use_cases.router)
    app.mount("/", StaticFiles(directory=Path(__file__).parent / "web/static", html=True))
    return app
