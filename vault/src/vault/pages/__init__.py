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
from vault.pages.highlight import Segment, fits, highlight

STATIC_PATH: Final = "/static"
static_files: Final = StaticFiles(directory=Path(__file__).parent / "static")

# A browser struggles with hundreds of thousands, which a document at the size limit can have.
_MAX_HIGHLIGHTS: Final = 5000

_KIND_NAMES: Final = {
    ValueKind.COMPANY: "Company",
    ValueKind.PERSON: "Person",
    ValueKind.AMOUNT: "Amount",
    ValueKind.EMAIL: "Email address",
    ValueKind.PHONE: "Phone number",
    ValueKind.BIRTHDATE: "Date of birth",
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
        # The most important first, in case there are too many.
        segments, all_marked = _mark(page.text, leaks + clues + placeholders)
        return self._render(
            "review.html",
            task=page.task,
            text=page.text,
            segments=segments,
            all_marked=all_marked,
            hidden=[
                (placeholder, value.original, _KIND_NAMES[value.kind], value.reason.value)
                for placeholder, value in page.hidden.items()
            ],
            clues=_quoted(page.text, page.clues.findings),
            names_used_model=page.names_used_model,
            used_model=page.clues.used_model,
            leaks=[
                (quote, _KIND_NAMES[leak.kind], reason)
                for leak, (quote, reason) in zip(
                    page.leaks, _quoted(page.text, page.leaks), strict=True
                )
            ],
            problem=page.problem.value if page.problem else None,
            csrf=page.csrf,
        )

    def answer(self, page: AnswerPage) -> str:
        answer = page.answer
        shown = [
            (match.start(), match.end(), "hidden")
            for match in PLACEHOLDER_PATTERN.finditer(page.approved_text)
        ]
        warnings = [(finding.start, finding.end, "warning") for finding in answer.warnings]
        approved, all_shown = _mark(page.approved_text, shown)
        finished, all_warned = _mark(answer.text, warnings)
        return self._render(
            "answer.html",
            original=page.original,
            approved=approved,
            answer=finished,
            all_marked=all_shown and all_warned,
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


def _mark(text: str, spans: Sequence[tuple[int, int, str]]) -> tuple[list[Segment], bool]:
    """The pieces to show, and whether every span is marked in them."""
    return highlight(text, spans[:_MAX_HIGHLIGHTS]), len(spans) <= _MAX_HIGHLIGHTS


def _quoted(text: str, findings: Sequence[Finding]) -> list[tuple[str, str]]:
    """What each finding points at, with its reason. Empty if its offsets fit nothing."""
    return [
        (
            text[finding.start : finding.end] if fits(text, finding.start, finding.end) else "",
            finding.reason.value,
        )
        for finding in findings
    ]
