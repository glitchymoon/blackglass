"""Reads one file from one Box folder, through a Sprites connector. It only ever sends GET."""

import asyncio
import logging
import os
import ssl
from contextvars import ContextVar
from http import HTTPStatus
from pathlib import PurePosixPath
from typing import Final

import httpx2
from pydantic import BaseModel, Field

from broker.box.matching import best_match
from broker.box.settings import BoxSettings
from broker.interfaces import SourceDocument
from contracts import MAX_DOCUMENT_BYTES

# https://developer.box.com/guides/api-calls/allowing-domain-access
_DOWNLOAD_HOSTS: Final = frozenset({"dl.boxcloud.com", "public.boxcloud.com"})
_TEXT_SUFFIXES: Final = frozenset({".txt", ".md"})
_PAGE_SIZE: Final = 1000
_REQUEST_TIMEOUT: Final = 10.0
# Bounds a download that trickles in, and a listing that never ends.
_FETCH_DEADLINE: Final = 30.0

# The HTTP client logs request URLs, and its transport logs response headers. Either can carry
# Box's one-time download link, so both stay silent while this module is fetching.
_fetching: ContextVar[bool] = ContextVar("box_fetching", default=False)


def _outside_a_fetch(_record: logging.LogRecord) -> bool:
    return not _fetching.get()


for _name in ("httpx2", "httpcore2.connection", "httpcore2.http11"):
    logging.getLogger(_name).addFilter(_outside_a_fetch)


class BoxUnavailableError(Exception):
    """Box could not be read. The message never holds anything from the request or answer."""


class _Version(BaseModel):
    id: str = Field(pattern=r"^[0-9]+$")


class _Entry(BaseModel):
    type: str
    id: str = Field(pattern=r"^[0-9]+$")
    name: str
    size: int | None = None
    file_version: _Version | None = None


class _Page(BaseModel):
    entries: list[_Entry]
    next_marker: str | None = None


def _check_status(response: httpx2.Response) -> None:
    if response.status_code != HTTPStatus.OK:
        raise BoxUnavailableError(f"Box answered with status {response.status_code}.")


def _tls_context() -> ssl.SSLContext:
    context = httpx2.create_ssl_context(trust_env=False)
    # A Sprite with network rules needs Fly.io's own certificate, which it names here.
    if extra := os.environ.get("SSL_CERT_FILE"):
        context.load_verify_locations(extra)
    return context


class BoxSource:
    """The `DocumentSource` that reads the configured Box folder."""

    def __init__(
        self, settings: BoxSettings, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._tls = _tls_context()

    async def fetch(self, employee_id: str, description: str) -> SourceDocument | None:
        """Return the one clear match, or None. A match that is too large or not text is None.

        Raises:
            BoxUnavailableError: Box or its connector did not give a usable answer.
        """
        # `employee_id` picks nothing yet: in the demo the folder holds only made-up files that
        # every listed employee may read. Real files need each employee's own Box rights.
        silenced = _fetching.set(True)
        try:
            async with (
                asyncio.timeout(_FETCH_DEADLINE),
                # trust_env off: a proxy variable must not reroute the gateway call.
                httpx2.AsyncClient(
                    transport=self._transport,
                    timeout=_REQUEST_TIMEOUT,
                    trust_env=False,
                    verify=self._tls,
                ) as client,
            ):
                return await self._fetch(client, description)
        except (httpx2.HTTPError, httpx2.InvalidURL, TimeoutError, ValueError):
            pass
        finally:
            _fetching.reset(silenced)
        # Raised out here, because an error raised above would keep the caught one attached, and
        # that one carries URLs and parts of Box's answer.
        raise BoxUnavailableError("Box could not be read.")

    async def _fetch(self, client: httpx2.AsyncClient, description: str) -> SourceDocument | None:
        files = await self._list_files(client)
        index = best_match(description, [file.name for file in files])
        if index is None:
            return None

        file = files[index]
        # Checked after matching, so that another file is never returned in its place.
        if PurePosixPath(file.name).suffix.lower() not in _TEXT_SUFFIXES:
            return None
        if file.size is not None and file.size > MAX_DOCUMENT_BYTES:
            return None

        # An entry of type "file" always has a version. Without one, the file could change unseen.
        if file.file_version is None:
            raise BoxUnavailableError("Box gave no file version.")
        content = await self._download(client, file.id, file.file_version.id)
        return None if not content else SourceDocument(name=file.name, content=content)

    async def _list_files(self, client: httpx2.AsyncClient) -> list[_Entry]:
        url = f"{self._settings.api_url}/folders/{self._settings.folder_id}/items"
        # These are not all returned unless asked for.
        params = {"fields": "name,size,file_version", "limit": str(_PAGE_SIZE), "usemarker": "true"}
        files: list[_Entry] = []
        while True:
            response = await client.get(url, params=params)
            _check_status(response)
            page = _Page.model_validate_json(response.content)
            files += [entry for entry in page.entries if entry.type == "file"]
            if not page.next_marker:
                return files
            if page.next_marker == params.get("marker"):
                raise BoxUnavailableError("Box repeated a page.")
            params["marker"] = page.next_marker

    async def _download(
        self, client: httpx2.AsyncClient, file_id: str, version_id: str
    ) -> bytes | None:
        """Return the file's bytes, or None once they pass the size limit."""
        # The listed version, so that these are bytes the file had while it was in the folder.
        url = httpx2.URL(
            f"{self._settings.api_url}/files/{file_id}/content", params={"version": version_id}
        )
        response = await self._open(client, url)
        try:
            # Box answers 302 with a short-lived link. The connector may follow it or pass it on.
            if response.status_code == HTTPStatus.FOUND:
                target = httpx2.URL(response.headers.get("location", ""))
                if (
                    target.scheme != "https"
                    or target.host not in _DOWNLOAD_HOSTS
                    or target.port is not None
                    or target.userinfo
                ):
                    raise BoxUnavailableError("Box redirected to an unexpected address.")
                await response.aclose()
                # A new request, so nothing from the connector call goes along.
                response = await self._open(client, target)
            _check_status(response)
            if response.headers.get("content-encoding", "identity") != "identity":
                raise BoxUnavailableError("Box sent a compressed file.")

            content = bytearray()
            async for chunk in response.aiter_bytes():
                content += chunk
                if len(content) > MAX_DOCUMENT_BYTES:
                    return None
            return bytes(content)
        finally:
            await response.aclose()

    async def _open(self, client: httpx2.AsyncClient, url: httpx2.URL) -> httpx2.Response:
        # Uncompressed, so the size limit counts the bytes that actually arrive.
        request = client.build_request("GET", url, headers={"Accept-Encoding": "identity"})
        return await client.send(request, stream=True)
