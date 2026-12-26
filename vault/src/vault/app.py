from fastapi import Depends, FastAPI

from vault.errors import register_error_handlers
from vault.routers import health
from vault.settings import get_settings


def create_app() -> FastAPI:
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
    return app
