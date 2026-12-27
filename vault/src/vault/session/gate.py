from collections.abc import Callable
from datetime import datetime
from typing import NamedTuple

from fastapi import APIRouter

from vault.interfaces import (
    ClueFinder,
    Engine,
    IsolationDrill,
    NameFinder,
    PageRenderer,
    TicketVerifierFactory,
)
from vault.session.broker_routes import create_broker_router
from vault.session.browser_routes import create_browser_router
from vault.session.responses import SealedResponses
from vault.session.settings import SessionSettings
from vault.session.state import MAX_BODY_BYTES, Session


class Gate(NamedTuple):
    router: APIRouter
    middleware: type[SealedResponses]


def create_gate(
    *,
    settings: SessionSettings,
    engine: Engine,
    name_finder: NameFinder,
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
        name_finder=name_finder,
        clue_finder=clue_finder,
        drill=drill,
        ticket_verifier=ticket_verifier,
        clock=clock,
    )
    # Starlette's default of 1 MB per form field would refuse a long approved text.
    router = APIRouter(max_body_size=MAX_BODY_BYTES, form_limits={"max_part_size": MAX_BODY_BYTES})
    router.include_router(create_broker_router(session, settings))
    router.include_router(create_browser_router(session, renderer))
    return Gate(router, SealedResponses)
