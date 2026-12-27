"""Reads a visitor's own text from the upload form, in memory only."""

import logging
import re
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from enum import Enum
from typing import Final

import anyio
from fastapi import Request, status
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartParser
from starlette.requests import ClientDisconnect

from contracts import CompanyTerm, ValueKind

MAX_FILE_BYTES: Final = 100_000
MAX_NAMES: Final = 10
MAX_NAME_LENGTH: Final = 100
# For the names and the form's own lines. The whole stays far below the 1 MB from which the form
# parser would write a file to disk.
_FORM_BYTES: Final = 20_000
_MAX_BODY_BYTES: Final = MAX_FILE_BYTES + _FORM_BYTES
# A browser shows no page until it has sent everything, so a little more is read and thrown away.
_MAX_DISCARDED_BYTES: Final = 10_000_000
_READ_SECONDS: Final = 30
MAX_READS_AT_ONCE: Final = 10
"""Keeps many uploads at once from filling the memory that every open review depends on."""
# Text has none of these. Tabs, line breaks and page breaks are fine.
_BINARY: Final = re.compile(rb"[\x00-\x08\x0e-\x1f\x7f]")
_NAME_FIELDS: Final = {"people": ValueKind.PERSON, "companies": ValueKind.COMPANY}

# Its warnings quote characters of the form that it could not read.
logging.getLogger("python_multipart.multipart").addFilter(lambda _: False)


class Problem(Enum):
    """Why an upload was refused: the status, the heading and the text of the page."""

    TOO_LARGE = (
        status.HTTP_413_CONTENT_TOO_LARGE,
        "This file is too large",
        f"The demo takes text files of up to {MAX_FILE_BYTES // 1000} KB.",
    )
    TOO_SLOW = (
        status.HTTP_408_REQUEST_TIMEOUT,
        "The upload took too long",
        "Please try again, or use a smaller file.",
    )
    UNREADABLE = (
        status.HTTP_400_BAD_REQUEST,
        "The upload could not be read",
        "Please go back to the start and choose one file there.",
    )
    NO_FILE = (
        status.HTTP_400_BAD_REQUEST,
        "Choose a text file",
        "The demo takes one plain-text file whose name ends in .txt.",
    )
    EMPTY = (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "This file is empty",
        "Please choose a file with some text in it.",
    )
    NOT_TEXT = (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "This file is not plain text",
        "It holds data that is not text. Please save it as plain text in UTF-8, then try again.",
    )
    NOT_UTF8 = (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "This file is not UTF-8",
        "Please save it as plain text in UTF-8, then try again.",
    )
    BAD_NAMES = (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "Please check the names to hide",
        f"Give at most {MAX_NAMES} names in all, one on each line. Each needs 2 to "
        f"{MAX_NAME_LENGTH} characters, with at least one letter or digit.",
    )


@dataclass(frozen=True)
class Upload:
    content: bytes = field(repr=False)
    names: tuple[CompanyTerm, ...] = field(default=(), repr=False)


class _TooLargeError(Exception):
    pass


async def read_upload(request: Request, body: AsyncGenerator[bytes]) -> Upload | Problem:
    """Read and check the form in `body`, which is the request's own stream."""
    try:
        with anyio.fail_after(_READ_SECONDS):
            async with aclosing(_limited(body)) as limited:
                form = await MultiPartParser(
                    request.headers,
                    limited,
                    max_files=1,
                    max_fields=len(_NAME_FIELDS),
                    max_part_size=_FORM_BYTES,
                ).parse()
    except _TooLargeError:
        return Problem.TOO_LARGE
    except TimeoutError:
        return Problem.TOO_SLOW
    except Exception:
        # Whatever it was, its message may quote the form.
        return Problem.UNREADABLE
    try:
        return await _check(form)
    finally:
        await form.close()


async def discard(body: AsyncGenerator[bytes]) -> None:
    """Read what is left of a refused upload without keeping it, so that the browser gets a page."""
    size = 0
    try:
        with anyio.move_on_after(_READ_SECONDS):
            async for part in body:
                size += len(part)
                if size > _MAX_DISCARDED_BYTES:
                    return
    except ClientDisconnect:
        pass


async def _limited(body: AsyncGenerator[bytes]) -> AsyncGenerator[bytes]:
    # Counted here, because a chunked body does not say its size.
    size = 0
    async for part in body:
        size += len(part)
        if size > _MAX_BODY_BYTES:
            raise _TooLargeError
        yield part


async def _check(form: FormData) -> Upload | Problem:
    if len(form.multi_items()) != len(form):
        # Of a field sent twice only the last counts, and names must not get lost unnoticed.
        return Problem.UNREADABLE
    file = form.get("document")
    # The file's name is looked at here and goes no further.
    if not isinstance(file, UploadFile) or not (file.filename or "").lower().endswith(".txt"):
        return Problem.NO_FILE
    content = await file.read()
    if len(content) > MAX_FILE_BYTES:
        return Problem.TOO_LARGE
    if _BINARY.search(content):
        return Problem.NOT_TEXT
    try:
        # Some editors start a file with a mark that is not text.
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return Problem.NOT_UTF8
    # Invisible characters do not count: the vault drops them, and empty text cannot be approved.
    if not any(char.isprintable() and not char.isspace() for char in text):
        return Problem.EMPTY
    names = _names(form)
    return Problem.BAD_NAMES if names is None else Upload(content, names)


def _names(form: FormData) -> tuple[CompanyTerm, ...] | None:
    names: dict[str, CompanyTerm] = {}
    for name_field, kind in _NAME_FIELDS.items():
        listed = form.get(name_field, "")
        if not isinstance(listed, str):
            return None
        for line in listed.splitlines():
            if not (name := line.strip()):
                continue
            if not 2 <= len(name) <= MAX_NAME_LENGTH or not any(map(str.isalnum, name)):
                return None
            names.setdefault(name, CompanyTerm(value=name, kind=kind))
    return tuple(names.values()) if len(names) <= MAX_NAMES else None
