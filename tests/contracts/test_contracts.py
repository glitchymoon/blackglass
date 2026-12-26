import pytest
from pydantic import ValidationError

from contracts import HealthResponse, SessionStatus


def test_session_status_wire_values() -> None:
    # Both services depend on these exact strings, so changing one must be deliberate.
    assert [status.value for status in SessionStatus] == [
        "preparing",
        "in_review",
        "approved",
        "answered",
        "closed",
        "rejected",
        "expired",
        "failed",
    ]


def test_health_response_rejects_unknown_service() -> None:
    with pytest.raises(ValidationError):
        HealthResponse.model_validate({"status": "ok", "service": "other"})
