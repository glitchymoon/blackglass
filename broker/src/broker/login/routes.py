from typing import Annotated, Final, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from broker.interfaces import ReceiptStore, SessionStore, TicketSigner
from broker.login.employees import is_visitor
from broker.login.guesses import WINDOW_SECONDS
from broker.login.hashing import MAX_PASSWORD_LENGTH
from broker.login.pages import ASSETS, render, vault_origin
from broker.login.service import (
    SESSION_COOKIE,
    SESSION_SECONDS,
    PasswordLogin,
    TooManyAttemptsError,
    ask_visitor_to_log_in,
    safe_next,
)

KNOWN_BROWSER_COOKIE: Final = "__Host-known-browser"
_KNOWN_BROWSER_SECONDS: Final = 90 * 24 * 60 * 60
# Bodies are read before anything else is checked, and these forms are tiny.
_MAX_BODY_BYTES: Final = 8 * 1024


async def require_own_page(
    site: Annotated[str, Header(alias="Sec-Fetch-Site", include_in_schema=False)] = "",
) -> None:
    """Refuse a form posted from any other site.

    Browsers set this header themselves. `Origin` would not do: the pages' `no-referrer` policy
    turns it into `null`.
    """
    if site != "same-origin":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Open this Blackglass page in an up-to-date browser and try again.",
        )


def go_to(path: str) -> RedirectResponse:
    return RedirectResponse(path, status.HTTP_303_SEE_OTHER, headers={"Cache-Control": "no-store"})


def set_cookie(response: Response, name: str, value: str, seconds: int) -> None:
    response.set_cookie(
        name, value, max_age=seconds, path="/", secure=True, httponly=True, samesite="lax"
    )


def _create_form_router(login: PasswordLogin) -> APIRouter:
    async def show(
        request: Request, next_page: Annotated[str, Query(alias="next")] = ""
    ) -> Response:
        """Show the login form, or who is logged in."""
        next_path = safe_next(next_page)
        employee_id = login.current(request)
        # A visitor of the demo may be an employee who still has to log in.
        if employee_id is None or is_visitor(employee_id):
            return render("login.html", next=next_path, problem=None)
        if next_path:
            return go_to(next_path)
        return render("signed_in.html", employee_id=employee_id)

    async def sign_in(
        request: Request,
        employee_id: Annotated[str, Form()] = "",
        password: Annotated[str, Form(max_length=MAX_PASSWORD_LENGTH)] = "",
        next_page: Annotated[str, Form(alias="next")] = "",
        known_browser: Annotated[str, Cookie(alias=KNOWN_BROWSER_COOKIE)] = "",
    ) -> Response:
        """Check the password, then continue to the page the employee came for."""
        next_path = safe_next(next_page)
        try:
            signed_in = await login.sign_in(
                employee_id,
                password,
                known_browser=known_browser,
                address=request.client.host if request.client else "",
            )
        except TooManyAttemptsError:
            response = render(
                "login.html",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                next=next_path,
                problem="Too many attempts. Wait a minute, then try again.",
            )
            response.headers["Retry-After"] = str(WINDOW_SECONDS)
            return response
        if signed_in is None:
            return render(
                "login.html",
                status_code=status.HTTP_401_UNAUTHORIZED,
                next=next_path,
                problem="That employee ID and password do not match.",
            )
        # Only one login per browser: the one it had until now ends.
        login.sign_out(request)
        response = go_to(next_path or "/login")
        set_cookie(response, SESSION_COOKIE, signed_in.session, SESSION_SECONDS)
        set_cookie(response, KNOWN_BROWSER_COOKIE, signed_in.known_browser, _KNOWN_BROWSER_SECONDS)
        return response

    async def sign_out(request: Request) -> Response:
        """End this browser's login."""
        login.sign_out(request)
        response = go_to("/login")
        response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return response

    async def asset(name: Literal["enter.js", "page.css"]) -> FileResponse:
        """Return the pages' own script or style."""
        return FileResponse(ASSETS / name, headers={"X-Content-Type-Options": "nosniff"})

    router = APIRouter(prefix="/login", tags=["login"], max_body_size=_MAX_BODY_BYTES)
    router.get("", response_class=HTMLResponse, summary="Show the login page")(show)
    router.post(
        "",
        status_code=status.HTTP_303_SEE_OTHER,
        dependencies=[Depends(require_own_page)],
        summary="Log in",
    )(sign_in)
    router.post(
        "/end",
        status_code=status.HTTP_303_SEE_OTHER,
        dependencies=[Depends(require_own_page)],
        summary="Log out",
    )(sign_out)
    router.get("/assets/{name}", response_class=FileResponse, summary="Get a script or style")(
        asset
    )
    return router


def _create_session_router(
    login: PasswordLogin, signer: TicketSigner, sessions: SessionStore, receipts: ReceiptStore
) -> APIRouter:
    async def enter(
        request: Request, session_id: str, employee_id: Annotated[str, Depends(login.require)]
    ) -> Response:
        """Send the employee on to the vault of this session, or to its receipt once it is over."""
        # Not a `UUID` parameter, because a malformed ID must look like any other unknown one.
        try:
            wanted = UUID(session_id)
        except ValueError:
            return _not_found()
        # In this order, because a receipt is saved before its session is removed. Both are always
        # read, so that the time taken does not tell someone else's session from a missing one.
        session = await sessions.get(wanted)
        receipt = await receipts.get(wanted)
        if session is not None and session.employee_id == employee_id:
            origin = vault_origin(session.vault.base_url)
            return render(
                "enter.html", form_action=origin, origin=origin, ticket=signer.sign(session)
            )
        if receipt is not None and receipt.employee_id == employee_id:
            return go_to(f"/receipts/{wanted}")
        ask_visitor_to_log_in(request, employee_id)
        return _not_found()

    router = APIRouter(prefix="/sessions", tags=["sessions"])
    router.get("/{session_id}", response_class=HTMLResponse, summary="Open a review")(enter)
    return router


def _not_found() -> HTMLResponse:
    return render("not_found.html", status_code=status.HTTP_404_NOT_FOUND)


def create_login_router(
    login: PasswordLogin, signer: TicketSigner, sessions: SessionStore, receipts: ReceiptStore
) -> APIRouter:
    """Build `/login` and `/sessions/<session_id>`.

    The app must also call `register_error_handlers`, or a refused form would repeat its input.
    """
    router = APIRouter()
    router.include_router(_create_form_router(login))
    router.include_router(_create_session_router(login, signer, sessions, receipts))
    return router
