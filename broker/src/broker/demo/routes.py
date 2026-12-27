import hashlib
import re
import secrets
from pathlib import Path
from typing import Annotated, Final

from fastapi import APIRouter, Cookie, Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from broker.demo.trials import Refusal, Stage, Trials
from broker.login import PasswordLogin
from broker.login.employees import VISITOR_PREFIX, is_visitor
from broker.login.guesses import WINDOW_SECONDS
from broker.login.pages import Pages
from broker.login.routes import go_to, require_own_page, set_cookie
from broker.login.service import SESSION_COOKIE, SESSION_SECONDS

VISITOR_COOKIE: Final = "__Host-visitor"
_VISITOR_KEY: Final = re.compile(r"[A-Za-z0-9_-]{43}")

_render: Final = Pages(Path(__file__).parent / "templates").render
_REFUSALS: Final = {
    Refusal.FULL: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Someone else is trying it",
        "Only a few people can try the sample at once. Please try again in a few minutes. If "
        "someone left without finishing, their place becomes free within 35 minutes.",
    ),
    Refusal.STILL_ENDING: (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Your last review is being cleared away",
        "Its vault is being deleted. Please try again in a few seconds.",
    ),
    Refusal.TOO_OFTEN: (
        status.HTTP_429_TOO_MANY_REQUESTS,
        "Too many starts",
        "Please wait a minute, then try again.",
    ),
}

home_without_demo: Final = APIRouter(tags=["demo"])


@home_without_demo.get(
    "/", status_code=status.HTTP_303_SEE_OTHER, summary="Go on to the login page"
)
async def redirect_home() -> RedirectResponse:
    """Lead to the login page, because the demo is off."""
    return go_to("/login")


def _visitor_id(key: str) -> str:
    # Hashed, because the ID is on the visitor's receipt and the key lets its holder be them.
    return VISITOR_PREFIX + hashlib.sha256(key.encode()).hexdigest()[:32]


def _notice(status_code: int, heading: str, text: str) -> HTMLResponse:
    return _render("notice.html", status_code=status_code, heading=heading, text=text)


def create_demo_router(trials: Trials, login: PasswordLogin) -> APIRouter:
    async def home(
        request: Request, visitor_key: Annotated[str, Cookie(alias=VISITOR_COOKIE)] = ""
    ) -> Response:
        """Explain Blackglass, and offer the sample or the way back to a review."""
        person = login.current(request)
        found = await trials.find(person) if person else None
        stage, trial = found or (None, None)
        response = _render(
            "home.html",
            employee_id=None if person is None or is_visitor(person) else person,
            stage=stage.name if stage else None,
            session_id=str(trial.session_id) if trial else None,
        )
        # Set before the start, so that both halves of a double click come from one visitor.
        if not _VISITOR_KEY.fullmatch(visitor_key):
            set_cookie(response, VISITOR_COOKIE, secrets.token_urlsafe(32), SESSION_SECONDS)
        return response

    async def start(
        request: Request, visitor_key: Annotated[str, Cookie(alias=VISITOR_COOKIE)] = ""
    ) -> Response:
        """Open a review of the sample for this browser, or return to the one it has."""
        person = login.current(request)
        logged_in = person is not None
        if person is None:
            if not _VISITOR_KEY.fullmatch(visitor_key):
                return _notice(
                    status.HTTP_400_BAD_REQUEST,
                    "Your browser sent no cookie",
                    "The sample needs one, to show your review to nobody else. Allow cookies for "
                    "this site, then go back to the start.",
                )
            person = _visitor_id(visitor_key)
        address = request.client.host if request.client else ""
        refusal = await trials.start(person, address, logged_in=logged_in)
        if refusal is not None:
            response = _notice(*_REFUSALS[refusal])
            if refusal is Refusal.TOO_OFTEN:
                response.headers["Retry-After"] = str(WINDOW_SECONDS)
            return response
        response = go_to("/demo")
        if not logged_in:
            set_cookie(response, SESSION_COOKIE, login.sign_in_visitor(person), SESSION_SECONDS)
        return response

    async def wait(request: Request) -> Response:
        """Show that the vault is being started, then go on to the review."""
        person = login.current(request)
        found = await trials.find(person) if person else None
        if found is None:
            return go_to("/")
        stage, trial = found
        if stage is Stage.OPENING:
            return _render("wait.html")
        if stage is not Stage.FAILED:
            return go_to(f"/sessions/{trial.session_id}")
        if trial.too_many_open:
            return _notice(
                status.HTTP_409_CONFLICT,
                "You have too many open reviews",
                "Finish or reject one of them, then try the sample again.",
            )
        return _notice(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The sample could not be opened",
            "Nothing was sent anywhere. Please try again in a moment.",
        )

    router = APIRouter(tags=["demo"])
    router.get("/", response_class=HTMLResponse, summary="Show the start page")(home)
    router.post(
        "/demo",
        status_code=status.HTTP_303_SEE_OTHER,
        dependencies=[Depends(require_own_page)],
        summary="Try the sample",
    )(start)
    router.get("/demo", response_class=HTMLResponse, summary="Wait for the review to open")(wait)
    return router
