import re
from pathlib import Path
from typing import Final

from fastapi import status
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ASSETS: Final = Path(__file__).parent / "assets"

_TEMPLATES: Final = Path(__file__).parent / "templates"

# Nothing in this can end the policy it is put in, or start another source.
_HTTPS_ORIGIN: Final = re.compile(r"(https://[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?)/?")


def vault_origin(base_url: str) -> str:
    """Return the origin of a vault's address, for use in a header and a form.

    Raises:
        ValueError: The address is anything but `https://host` or `https://host:port`.
    """
    match = _HTTPS_ORIGIN.fullmatch(base_url)
    if match is None:
        raise ValueError("the vault's address is not an HTTPS origin")
    return match[1]


class Pages:
    """Renders the templates in one folder, which can build on the login pages' `base.html`."""

    def __init__(self, folder: Path) -> None:
        self._templates = Environment(
            loader=FileSystemLoader([folder, _TEMPLATES]),
            autoescape=True,
            undefined=StrictUndefined,
        )

    def render(
        self,
        template: str,
        *,
        status_code: int = status.HTTP_200_OK,
        form_action: str = "'self'",
        **values: str | None,
    ) -> HTMLResponse:
        policy = (
            "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
            f"form-action {form_action}; base-uri 'none'; frame-ancestors 'none'"
        )
        return HTMLResponse(
            self._templates.get_template(template).render(values),
            status_code,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": policy,
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )


render: Final = Pages(_TEMPLATES).render
