import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Annotated, Final

from fastapi import APIRouter, Cookie, Depends, Form, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from vault.interfaces import AnswerPage, DrillResult, Leak, PageRenderer, ReviewPage, ReviewProblem
from vault.session.readable import readable
from vault.session.state import Answered, Ended, InReview, Session, State, run_slow

COOKIE: Final = "__Host-review"


def _review_page(
    review: InReview,
    csrf: str,
    text: str,
    leaks: Sequence[Leak] = (),
    problem: ReviewProblem | None = None,
) -> ReviewPage:
    # Clue offsets fit the masked text only.
    clues = review.clues if text == review.masked.text else replace(review.clues, findings=())
    return ReviewPage(
        text=text,
        task=review.document.task,
        hidden=review.masked.hidden,
        clues=clues,
        leaks=leaks,
        csrf=csrf,
        problem=problem,
        names_used_model=review.names_used_model,
    )


def _render(renderer: PageRenderer, state: State, csrf: str) -> str:
    match state:
        case InReview():
            return renderer.review(_review_page(state, csrf, state.masked.text))
        case Answered():
            return renderer.answer(
                AnswerPage(
                    original=readable(state.approved.review.document.original),
                    approved_text=state.approved.text,
                    answer=state.answer,
                    csrf=csrf,
                )
            )
        case Ended():
            return renderer.final(state.status)
        case _:
            return renderer.waiting(state.status, csrf)


def create_browser_router(session: Session, renderer: PageRenderer) -> APIRouter:
    csrf_by_cookie: dict[str, str] = {}

    async def require_entry(cookie: Annotated[str, Cookie(alias=COOKIE)] = "") -> str:
        """Return the CSRF token that belongs to this browser's cookie."""
        csrf = csrf_by_cookie.get(cookie)
        if csrf is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN)
        return csrf

    async def require_csrf(
        expected: Annotated[str, Depends(require_entry)], csrf: Annotated[str, Form()] = ""
    ) -> str:
        if not secrets.compare_digest(csrf.encode(), expected.encode()):
            raise HTTPException(status.HTTP_403_FORBIDDEN)
        return expected

    async def current_page(csrf: str) -> HTMLResponse:
        while True:
            state = session.state
            # Large documents render slowly. If the session moves on meanwhile, the page is stale.
            html = await run_slow(_render, renderer, state, csrf)
            if session.state is state:
                return HTMLResponse(html)

    async def or_current_page(csrf: str, decide: Callable[[], Awaitable[Response]]) -> Response:
        """Show where the session is now if it moved on before the employee's click."""
        try:
            return await decide()
        except HTTPException as refused:
            if refused.status_code != status.HTTP_409_CONFLICT:
                raise
        page = await current_page(csrf)
        page.status_code = status.HTTP_409_CONFLICT
        return page

    async def enter(ticket: Annotated[str, Form()] = "") -> RedirectResponse:
        """Exchange a single-use ticket for the review cookie."""
        if not session.accept_ticket(ticket):
            raise HTTPException(status.HTTP_403_FORBIDDEN)
        cookie = secrets.token_urlsafe(32)
        csrf_by_cookie[cookie] = secrets.token_urlsafe(32)
        response = RedirectResponse("/review", status.HTTP_303_SEE_OTHER)
        response.set_cookie(COOKIE, cookie, path="/", secure=True, httponly=True, samesite="lax")
        return response

    async def show(csrf: Annotated[str, Depends(require_entry)]) -> HTMLResponse:
        """Show the page for the current status."""
        return await current_page(csrf)

    async def approve(
        csrf: Annotated[str, Depends(require_csrf)], text: Annotated[str, Form()] = ""
    ) -> Response:
        """Release exactly this text to the AI, unless the leak check finds something in it."""
        # Browsers submit text boxes with CRLF line endings.
        submitted = text.replace("\r\n", "\n")
        shown = readable(submitted)

        async def decide() -> Response:
            review = session.require(InReview)
            leaks: Sequence[Leak] = ()
            if not shown.strip():
                problem = ReviewProblem.EMPTY
            elif shown != submitted:
                # On screen it may have looked different, so this click approved something else.
                problem = ReviewProblem.CHANGED
            else:
                problem = None
                leaks = await session.approve(shown)
                if not leaks:
                    return RedirectResponse("/review", status.HTTP_303_SEE_OTHER)
            page = _review_page(review, csrf, shown, leaks, problem)
            html = await run_slow(renderer.review, page)
            session.require_unchanged(review)
            return HTMLResponse(html, status.HTTP_422_UNPROCESSABLE_CONTENT)

        return await or_current_page(csrf, decide)

    async def reject(csrf: Annotated[str, Depends(require_csrf)]) -> Response:
        """End the session without releasing anything."""

        async def decide() -> Response:
            session.reject()
            return await current_page(csrf)

        return await or_current_page(csrf, decide)

    async def finish(csrf: Annotated[str, Depends(require_csrf)]) -> Response:
        """End the session after reading the answer."""

        async def decide() -> Response:
            session.finish()
            return await current_page(csrf)

        return await or_current_page(csrf, decide)

    async def drill() -> DrillResult:
        """Try to reach the internet from inside the vault, and report whether it was blocked."""
        return await session.run_drill()

    router = APIRouter(tags=["browser"])
    router.post("/enter", status_code=status.HTTP_303_SEE_OTHER, summary="Enter with a ticket")(
        enter
    )
    router.get("/review", response_class=HTMLResponse, summary="Show the current page")(show)
    router.post(
        "/review/approve", status_code=status.HTTP_303_SEE_OTHER, summary="Approve this text"
    )(approve)
    router.post("/review/reject", response_class=HTMLResponse, summary="Reject the document")(
        reject
    )
    router.post("/review/finish", response_class=HTMLResponse, summary="Finish the session")(finish)
    router.post(
        "/review/drill",
        status_code=status.HTTP_200_OK,
        dependencies=[Depends(require_csrf)],
        summary="Run the isolation drill",
    )(drill)
    return router
