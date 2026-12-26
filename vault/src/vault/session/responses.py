import logging
from typing import Final

from fastapi import status
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

PAGE_POLICY: Final = (
    "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)

logger = logging.getLogger(__name__)


class SealedResponses:
    """Middleware that keeps document text out of caches and logs, on every route of the vault.

    The page policy goes on every response, so that no page or error shown as one can miss it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        # No vault route takes a query. Uvicorn's access log reads this same dict when the response
        # starts, so a ticket put in the URL by mistake is not logged.
        scope["query_string"] = b""
        started = False

        async def send_sealed(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["Content-Security-Policy"] = PAGE_POLICY
            await send(message)

        try:
            await self._app(scope, receive, send_sealed)
        except Exception as error:
            # Uvicorn would log the message and traceback, which may hold document text.
            logger.error("A request failed: %s", type(error).__name__)
            if not started:
                response = JSONResponse(
                    {"detail": "Internal Server Error"},
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )
                await response(scope, receive, send_sealed)
