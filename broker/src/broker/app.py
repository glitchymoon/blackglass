from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from fastapi import Depends, FastAPI

from broker.box import BoxSettings, BoxSource
from broker.errors import register_error_handlers
from broker.interfaces import DocumentSource, VaultClient
from broker.login import Ed25519TicketSigner, LoginSettings, PasswordLogin, create_login_router
from broker.mcp import HttpVaultClient, InMemorySessionStore, McpConnector, McpSettings
from broker.receipts import ReceiptSettings, SqliteReceiptStore, receipts_router
from broker.routers import health
from broker.settings import get_settings
from broker.vaults import SpriteVaultManager, VaultSettings, vault_lifespan

type Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


@dataclass(frozen=True)
class Services:
    """What the broker reaches over the network: Box, Fly.io and the vaults."""

    source: DocumentSource
    manager: SpriteVaultManager
    vaults: VaultClient


# `model_validate({})` reads the environment and `.env`, like a call without arguments does.
def real_services() -> Services:
    return Services(
        source=BoxSource(BoxSettings.model_validate({})),
        manager=SpriteVaultManager(VaultSettings.model_validate({})),
        vaults=HttpVaultClient(),
    )


def create_base_app(lifespan: Lifespan | None = None) -> FastAPI:
    """The broker without its parts."""
    app = FastAPI(
        title="Blackglass broker API",
        lifespan=lifespan,
        # Their pages load scripts from a public site, beside the login cookie.
        docs_url=None,
        redoc_url=None,
        # Lifespan scope: settings load once at startup, so bad configuration fails there.
        dependencies=[Depends(get_settings, scope="lifespan")],
        # FastAPI's error logs carry exception messages, and exporters send them elsewhere.
        telemetry={"logs": False, "auto_configure": False},
    )
    register_error_handlers(app)
    app.include_router(health.router)
    return app


def create_app(services: Services | None = None) -> FastAPI:
    """The whole broker. Run it as one process: sessions and logins live in its memory."""
    services = services or real_services()
    login = PasswordLogin(LoginSettings.model_validate({}).employees)
    signer = Ed25519TicketSigner()
    sessions = InMemorySessionStore()
    connector = McpConnector(
        McpSettings.model_validate({}),
        source=services.source,
        manager=services.manager,
        store=sessions,
        vaults=services.vaults,
        signer=signer,
        login=login,
    )
    receipts = SqliteReceiptStore(ReceiptSettings.model_validate({}).path)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        try:
            receipts.open()
            # The connector stops first, so that calls in flight end before the vaults go.
            async with (
                vault_lifespan(services.manager, sessions, services.vaults, receipts),
                connector.lifespan(),
            ):
                yield
        finally:
            receipts.close()

    app = create_base_app(lifespan)
    app.include_router(receipts_router(receipts, login))
    app.include_router(create_login_router(login, signer, sessions, receipts))
    app.router.routes.append(connector.route)
    return app
