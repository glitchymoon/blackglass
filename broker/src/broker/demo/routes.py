import asyncio
import hashlib
import re
import secrets
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Annotated, Final

from fastapi import APIRouter, Cookie, Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from broker.demo.trials import Refusal, Stage, Trials
from broker.demo.upload import (
    MAX_FILE_BYTES,
    MAX_NAMES,
    MAX_READS_AT_ONCE,
    Problem,
    discard,
    read_upload,
)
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
        "Only a few people can try this at once. Please try again in a few minutes. If "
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

_NO_COOKIE: Final = (
    status.HTTP_400_BAD_REQUEST,
    "Your browser sent no cookie",
    "The demo needs one, to show your review to nobody else. Allow cookies for this site, then go "
    "back to the start.",
)

_BUSY: Final = (
    status.HTTP_503_SERVICE_UNAVAILABLE,
    "Too many uploads right now",
    "Please try again in a minute, or try the sample.",
)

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


def _address(request: Request) -> str:
    return request.client.host if request.client else ""


def _notice(status_code: int, heading: str, text: str) -> HTMLResponse:
    return _render("notice.html", status_code=status_code, heading=heading, text=text)


def _refused(refusal: Refusal) -> HTMLResponse:
    response = _notice(*_REFUSALS[refusal])
    if refusal is Refusal.TOO_OFTEN:
        response.headers["Retry-After"] = str(WINDOW_SECONDS)
    return response


def create_demo_router(
    trials: Trials, login: PasswordLogin, *, takes_uploads: bool = False
) -> APIRouter:
    def who(request: Request, visitor_key: str) -> tuple[str, bool] | None:
        """Return the person and whether they are logged in, or None without a cookie."""
        if (person := login.current(request)) is not None:
            return person, True
        return (_visitor_id(visitor_key), False) if _VISITOR_KEY.fullmatch(visitor_key) else None

    def started(person: str, *, logged_in: bool) -> Response:
        response = go_to("/demo")
        if not logged_in:
            set_cookie(response, SESSION_COOKIE, login.sign_in_visitor(person), SESSION_SECONDS)
        return response

    reads = asyncio.Semaphore(MAX_READS_AT_ONCE)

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
            upload_limit=f"{MAX_FILE_BYTES // 1000} KB" if takes_uploads else None,
            max_names=str(MAX_NAMES),
        )
        # Set before the start, so that both halves of a double click come from one visitor.
        if not _VISITOR_KEY.fullmatch(visitor_key):
            set_cookie(response, VISITOR_COOKIE, secrets.token_urlsafe(32), SESSION_SECONDS)
        return response

    async def start(
        request: Request, visitor_key: Annotated[str, Cookie(alias=VISITOR_COOKIE)] = ""
    ) -> Response:
        """Open a review of the sample for this browser, or return to the one it has."""
        found = who(request, visitor_key)
        if found is None:
            return _notice(*_NO_COOKIE)
        person, logged_in = found
        refusal = await trials.start(person, _address(request), logged_in=logged_in)
        return _refused(refusal) if refusal else started(person, logged_in=logged_in)

    async def upload(
        request: Request, visitor_key: Annotated[str, Cookie(alias=VISITOR_COOKIE)] = ""
    ) -> Response:
        """Open a review of the visitor's own text, or return to the one they have."""
        body = request.stream()
        response = await take_upload(request, body, visitor_key)
        await discard(body)
        return response

    async def take_upload(
        request: Request, body: AsyncGenerator[bytes], visitor_key: str
    ) -> Response:
        found = who(request, visitor_key)
        if found is None:
            return _notice(*_NO_COOKIE)
        person, logged_in = found
        if refusal := await trials.admit_upload(person, _address(request)):
            return _refused(refusal)
        # Nothing awaits between these two lines, so none can wait here with its file.
        if reads.locked():
            return _notice(*_BUSY)
        async with reads:
            read = await read_upload(request, body)
        if isinstance(read, Problem):
            return _notice(*read.value)
        # Asked again, because someone else may have taken the last place while the file came in.
        if refusal := await trials.start_upload(person, read):
            return _refused(refusal)
        return started(person, logged_in=logged_in)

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
                "Finish or reject one of them, then try again.",
            )
        if trial.is_upload:
            return _notice(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Your text could not be opened",
                "It was deleted, and no AI saw it. Please try again in a moment.",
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
    if takes_uploads:
        router.post(
            "/demo/upload",
            status_code=status.HTTP_303_SEE_OTHER,
            dependencies=[Depends(require_own_page)],
            summary="Try your own text",
        )(upload)
    router.get("/demo", response_class=HTMLResponse, summary="Wait for the review to open")(wait)
    return router
