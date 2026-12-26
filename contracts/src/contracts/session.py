from enum import StrEnum


class SessionStatus(StrEnum):
    """Lifecycle state of one review session."""

    PREPARING = "preparing"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    ANSWERED = "answered"
    CLOSED = "closed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    FAILED = "failed"
