from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


async def _reject_invalid_request(_request: Request, _error: Exception) -> JSONResponse:
    # FastAPI's default body repeats the rejected input, which may be document text or a secret.
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": "Request validation failed."},
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, _reject_invalid_request)
