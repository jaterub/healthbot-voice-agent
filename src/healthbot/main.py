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
from healthbot.contracts import Dialogue
from healthbot.db import Database
from healthbot.settings import Settings
from healthbot.simulated import SimulatedDialogue


def create_app(
    settings: Settings | None = None, dialogue: Dialogue | None = None
) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await app.state.db.open()
        yield
        await app.state.db.close()

    app = FastAPI(title="HealthBot US (synthetic data only)", lifespan=lifespan)
    app.state.settings = settings
    app.state.db = Database(settings)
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
