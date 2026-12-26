from fastapi import Depends, FastAPI

from broker.errors import register_error_handlers
from broker.routers import health
from broker.settings import get_settings


def create_app() -> FastAPI:
    app = FastAPI(
        title="Blackglass broker API",
        # Lifespan scope: settings load once at startup, so bad configuration fails there.
        dependencies=[Depends(get_settings, scope="lifespan")],
        # FastAPI's error logs carry exception messages, and exporters send them elsewhere.
        telemetry={"logs": False, "auto_configure": False},
    )
    register_error_handlers(app)
    app.include_router(health.router)
    return app
