from importlib.resources import files
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse

from broker.interfaces import EmployeeLogin, ReceiptStore
from broker.login.service import ask_visitor_to_log_in
from broker.receipts.page import render

_NO_STORE: Final = {"Cache-Control": "no-store"}
_PAGE_HEADERS: Final = {
    **_NO_STORE,
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def receipts_router(store: ReceiptStore, login: EmployeeLogin) -> APIRouter:
    """Build the `/receipts` routes over the app's one store and one login."""
    stylesheet = files("broker.receipts").joinpath("receipt.css").read_bytes()

    async def get_stylesheet() -> Response:
        """Return the stylesheet of the receipt page. It needs no login."""
        return Response(stylesheet, media_type="text/css", headers=_NO_STORE)

    async def show_receipt(
        request: Request, session_id: str, employee_id: Annotated[str, Depends(login.require)]
    ) -> HTMLResponse:
        """Show the receipt of one session to the employee it names.

        Anyone else gets the same answer as for a session that has no receipt.
        """
        # Parsed here: a UUID path type would answer a malformed ID with 422, not 404.
        try:
            key = UUID(session_id)
        except ValueError:
            key = None
        receipt = None if key is None else await store.get(key)
        if receipt is None or receipt.employee_id != employee_id:
            ask_visitor_to_log_in(request, employee_id)
            raise HTTPException(status.HTTP_404_NOT_FOUND, headers=_NO_STORE)
        return HTMLResponse(render(receipt), headers=_PAGE_HEADERS)

    router = APIRouter(prefix="/receipts", tags=["receipts"])
    # Before the session route, which would otherwise take this path.
    router.add_api_route(
        "/receipt.css",
        get_stylesheet,
        status_code=status.HTTP_200_OK,
        response_class=Response,
        summary="Get the receipt page's stylesheet",
    )
    router.add_api_route(
        "/{session_id}",
        show_receipt,
        status_code=status.HTTP_200_OK,
        response_class=HTMLResponse,
        summary="Read the receipt of one session",
    )
    return router
