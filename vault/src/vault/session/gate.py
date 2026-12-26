from collections.abc import Callable
from datetime import datetime
from typing import Final, NamedTuple

from fastapi import APIRouter

from contracts import MAX_DOCUMENT_BYTES
from vault.interfaces import (
    ClueFinder,
    Engine,
    IsolationDrill,
    PageRenderer,
    TicketVerifierFactory,
)
from vault.session.broker_routes import create_broker_router
from vault.session.browser_routes import create_browser_router
from vault.session.responses import SealedResponses
from vault.session.settings import SessionSettings
from vault.session.state import Session

# Bodies are read before any token or cookie is checked. Masking and form encoding can each make a
# document several times longer, and Starlette's default of 1 MB per field would refuse those.
MAX_BODY_BYTES: Final = 10 * MAX_DOCUMENT_BYTES


class Gate(NamedTuple):
    router: APIRouter
    middleware: type[SealedResponses]


def create_gate(
    *,
    settings: SessionSettings,
    engine: Engine,
    clue_finder: ClueFinder,
    renderer: PageRenderer,
    drill: IsolationDrill,
    ticket_verifier: TicketVerifierFactory,
    clock: Callable[[], datetime],
) -> Gate:
    """Build the vault's one session and its routes. Its 30 minutes start now.

    The app must include the router, add the middleware and call `register_error_handlers`.
    """
    session = Session(
        engine=engine,
        clue_finder=clue_finder,
        drill=drill,
        ticket_verifier=ticket_verifier,
        clock=clock,
    )
    router = APIRouter(max_body_size=MAX_BODY_BYTES, form_limits={"max_part_size": MAX_BODY_BYTES})
    router.include_router(create_broker_router(session, settings))
    router.include_router(create_browser_router(session, renderer))
    return Gate(router, SealedResponses)
