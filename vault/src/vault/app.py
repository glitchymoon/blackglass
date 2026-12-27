from datetime import UTC, datetime

from fastapi import Depends, FastAPI

from vault.clues import ClueSettings, LocalClueFinder
from vault.drill import NetworkDrill
from vault.engine import MaskingEngine
from vault.errors import register_error_handlers
from vault.names import LocalNameFinder, NameSettings
from vault.pages import STATIC_PATH, Pages, static_files
from vault.routers import health
from vault.session import SessionSettings, create_gate
from vault.settings import get_settings
from vault.tickets import create_ticket_verifier


def create_app() -> FastAPI:
    """One vault for one session, whose 30 minutes start now."""
    gate = create_gate(
        settings=SessionSettings.model_validate({}),
        engine=MaskingEngine(),
        name_finder=LocalNameFinder(NameSettings()),
        clue_finder=LocalClueFinder(ClueSettings()),
        renderer=Pages(),
        drill=NetworkDrill(),
        ticket_verifier=create_ticket_verifier,
        clock=lambda: datetime.now(UTC),
    )
    app = FastAPI(
        title="Blackglass vault API",
        # The docs pages load scripts from a public CDN into the browser that shows documents.
        docs_url=None,
        redoc_url=None,
        # Lifespan scope: settings load once at startup, so bad configuration fails there.
        dependencies=[Depends(get_settings, scope="lifespan")],
        # The vault sends nothing out, and error logs could carry document text.
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
    )
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(gate.router)
    app.mount(STATIC_PATH, static_files)
    # Last, so that it covers every route and file.
    app.add_middleware(gate.middleware)
    return app
