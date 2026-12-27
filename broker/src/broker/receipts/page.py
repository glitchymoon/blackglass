"""Words a receipt for someone who has never heard of Blackglass."""

from datetime import UTC
from typing import Final

from jinja2 import Environment, PackageLoader, StrictUndefined

from broker.login.employees import is_visitor
from contracts import Receipt, SessionStatus, ValueKind

_STATUSES: Final = {
    SessionStatus.PREPARING: ("Being prepared", "The document was still being hidden and checked."),
    SessionStatus.IN_REVIEW: (
        "Waiting for review",
        "The employee had not yet approved or rejected the text.",
    ),
    SessionStatus.APPROVED: (
        "Approved",
        "The employee approved the text. No answer from the AI had arrived yet.",
    ),
    SessionStatus.ANSWERED: (
        "Answered",
        "The AI answered. The employee had not yet finished the session.",
    ),
    SessionStatus.CLOSED: ("Finished", "The AI answered and the employee closed the session."),
    SessionStatus.REJECTED: (
        "Rejected by the employee",
        "The employee looked at the text and chose not to send it.",
    ),
    SessionStatus.EXPIRED: ("Expired", "The session reached its 30-minute time limit."),
    SessionStatus.FAILED: ("Failed", "The document could not be prepared."),
}

# A session can only reach these through an approval.
_AFTER_APPROVAL: Final = frozenset(
    {SessionStatus.APPROVED, SessionStatus.ANSWERED, SessionStatus.CLOSED}
)
_FINAL: Final = frozenset(
    {SessionStatus.CLOSED, SessionStatus.REJECTED, SessionStatus.EXPIRED, SessionStatus.FAILED}
)

_KINDS: Final = {
    ValueKind.COMPANY: "Company names",
    ValueKind.PERSON: "People's names",
    ValueKind.AMOUNT: "Amounts of money",
    ValueKind.EMAIL: "Email addresses",
    ValueKind.PHONE: "Phone numbers",
    ValueKind.BIRTHDATE: "Dates of birth",
    ValueKind.SECRET: "Passwords and keys",
}

_TEMPLATES: Final = Environment(
    loader=PackageLoader("broker.receipts"), autoescape=True, undefined=StrictUndefined
)


def render(receipt: Receipt) -> str:
    """Return the complete HTML page for one receipt."""
    headline, detail = _STATUSES[receipt.status]
    final = receipt.status in _FINAL
    released = receipt.approved_at is not None or receipt.status in _AFTER_APPROVAL

    try:
        moment = receipt.approved_at and receipt.approved_at.astimezone(UTC)
    except OverflowError:
        # The time comes from the vault, and can be too close to year 1 or 9999 to convert.
        moment = None
    if moment is not None:
        approved = f"{moment.day} {moment:%B %Y at %H:%M} UTC"
    else:
        approved = (
            "Time not recorded" if released else "Never approved" if final else "Not recorded"
        )

    if receipt.drill_blocked is None:
        drill = "Not run"
    elif receipt.drill_blocked:
        drill = "Passed: the vault could not reach the internet"
    else:
        drill = "Failed: the vault could reach the internet"

    return _TEMPLATES.get_template("receipt.html").render(
        receipt=receipt,
        visitor=is_visitor(receipt.employee_id),
        headline=headline,
        detail=detail,
        released=released,
        final=final,
        approved=approved,
        drill=drill,
        hidden=[
            (label, receipt.hidden_values[kind])
            for kind, label in _KINDS.items()
            if kind in receipt.hidden_values
        ],
    )
