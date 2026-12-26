"""The pages an employee sees. Every value passed in is untrusted text.

Serve the script and the stylesheet with `app.mount(STATIC_PATH, static_files)`.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Final

from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, PackageLoader, StrictUndefined

from contracts import PLACEHOLDER_PATTERN, SessionStatus, ValueKind
from vault.interfaces import AnswerPage, Finding, ReviewPage
from vault.pages.highlight import highlight

STATIC_PATH: Final = "/static"
static_files: Final = StaticFiles(directory=Path(__file__).parent / "static")

_KIND_NAMES: Final = {
    ValueKind.COMPANY: "Company",
    ValueKind.PERSON: "Person",
    ValueKind.AMOUNT: "Amount",
    ValueKind.EMAIL: "Email address",
    ValueKind.PHONE: "Phone number",
    ValueKind.SECRET: "Password or key",
}


class Pages:
    """Satisfies `PageRenderer`."""

    def __init__(self) -> None:
        self._templates = Environment(
            loader=PackageLoader("vault.pages"), autoescape=True, undefined=StrictUndefined
        )

    def waiting(self, status: SessionStatus, csrf: str) -> str:
        # Nothing on this page posts anything, so it has no use for the token.
        return self._render("waiting.html", status=status.value)

    def review(self, page: ReviewPage) -> str:
        placeholders = [
            (match.start(), match.end(), "hidden")
            for match in PLACEHOLDER_PATTERN.finditer(page.text)
            if match.group() in page.hidden
        ]
        clues = [(finding.start, finding.end, "clue") for finding in page.clues.findings]
        leaks = [(leak.start, leak.end, "leak") for leak in page.leaks]
        return self._render(
            "review.html",
            task=page.task,
            text=page.text,
            segments=highlight(page.text, placeholders + clues + leaks),
            hidden=[
                (placeholder, value.original, _KIND_NAMES[value.kind], value.reason.value)
                for placeholder, value in page.hidden.items()
            ],
            clues=_quoted(page.text, page.clues.findings),
            used_model=page.clues.used_model,
            leaks=[
                (quote, _KIND_NAMES[leak.kind], reason)
                for leak, (quote, reason) in zip(
                    page.leaks, _quoted(page.text, page.leaks), strict=True
                )
            ],
            csrf=page.csrf,
        )

    def answer(self, page: AnswerPage) -> str:
        answer = page.answer
        shown = [
            (match.start(), match.end(), "hidden")
            for match in PLACEHOLDER_PATTERN.finditer(page.approved_text)
        ]
        warnings = [(finding.start, finding.end, "warning") for finding in answer.warnings]
        return self._render(
            "answer.html",
            original=page.original,
            approved=highlight(page.approved_text, shown),
            answer=highlight(answer.text, warnings),
            warnings=_quoted(answer.text, answer.warnings),
            csrf=page.csrf,
        )

    def final(self, status: SessionStatus) -> str:
        return self._render("final.html", status=status.value)

    def _render(self, template: str, **values: object) -> str:
        html = self._templates.get_template(template).render(values, static=STATIC_PATH)
        # HTML cannot carry NUL, and UTF-8 cannot carry half a surrogate pair. Show a mark
        # for each instead of dropping it or failing to send the page.
        return html.replace("\0", "\ufffd").encode(errors="replace").decode()


def _quoted(text: str, findings: Sequence[Finding]) -> list[tuple[str, str]]:
    """What each finding points at, with its reason. Empty if its offsets fit nothing."""
    # A negative offset would count from the end of the text.
    return [
        (text[max(finding.start, 0) : max(finding.end, 0)], finding.reason.value)
        for finding in findings
    ]
