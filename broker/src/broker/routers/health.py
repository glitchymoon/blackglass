from fastapi import APIRouter, status

from contracts import HealthResponse

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", status_code=status.HTTP_200_OK, summary="Check that the broker is up")
async def get_health() -> HealthResponse:
    """Report that the broker process is running and able to answer requests.

    \f
    Liveness only. It checks no dependencies, so a slow downstream service never
    makes a platform restart this one.
    """
    return HealthResponse(status="ok", service="broker")
