"""The Box source against a stand-in Box behind a mock transport."""

import asyncio
import gzip
import itertools
import logging
import traceback
from collections.abc import AsyncIterator

import httpx2
import pytest
from tests.fakes import samples

from broker.box import BoxSettings, BoxSource, BoxUnavailableError, source
from broker.box.matching import best_match
from broker.interfaces import DocumentSource, SourceDocument
from contracts import MAX_DOCUMENT_BYTES

API = "http://sprite.internal/v1/gateway/box/conn_test/2.0"
FOLDER = "4242"
DOWNLOAD_LINK = "https://dl.boxcloud.com/d/1/one-time-secret/download"
DEMO = samples.read("contract.txt").encode()
DESCRIPTION = "The latest client contract"
PRIVATE_DESCRIPTION = "the zebra contract"


class FakeBox:
    """A folder of files. Set the hooks to make it misbehave."""

    def __init__(self, files: dict[str, bytes], *, page_size: int = 100) -> None:
        self.files = files
        self.page_size = page_size
        self.listed_sizes: dict[str, int] = {}
        self.extra_entries: list[dict[str, object]] = []
        self.listing: httpx2.Response | None = None
        self.download: httpx2.Response | None = None
        self.redirect_to: str | None = None
        self.requests: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.url.host in {"dl.boxcloud.com", "public.boxcloud.com"}:
            return self.download or httpx2.Response(200, content=next(iter(self.files.values())))
        path = request.url.path.removeprefix(httpx2.URL(API).path)
        if path == f"/folders/{FOLDER}/items":
            return self.listing or self._page(request)
        if self.redirect_to is not None:
            return httpx2.Response(302, headers={"Location": self.redirect_to})
        if self.download is not None:
            return self.download
        file_id = int(path.removeprefix("/files/").removesuffix("/content"))
        return httpx2.Response(200, content=list(self.files.values())[file_id - 1])

    def _page(self, request: httpx2.Request) -> httpx2.Response:
        entries: list[dict[str, object]] = [
            {
                "type": "file",
                "id": str(number),
                "name": name,
                "size": self.listed_sizes.get(name, len(content)),
                "file_version": {"type": "file_version", "id": f"70{number}"},
            }
            for number, (name, content) in enumerate(self.files.items(), start=1)
        ]
        entries += self.extra_entries
        start = int(request.url.params.get("marker", "0"))
        end = start + self.page_size
        marker = str(end) if end < len(entries) else ""
        return httpx2.Response(200, json={"entries": entries[start:end], "next_marker": marker})

    @property
    def downloads(self) -> list[httpx2.Request]:
        return [r for r in self.requests if not r.url.path.endswith("/items")]


def fetch(
    box: FakeBox | httpx2.MockTransport, description: str = DESCRIPTION
) -> SourceDocument | None:
    transport = box if isinstance(box, httpx2.MockTransport) else httpx2.MockTransport(box.handle)
    box_source: DocumentSource = BoxSource(BoxSettings(api_url=API, folder_id=FOLDER), transport)
    return asyncio.run(box_source.fetch("employee-1", description))


def test_bytes_arrive_unchanged() -> None:
    content = b"\xff\xfe\x00not UTF-8\r\n" + DEMO
    box = FakeBox({"contract.txt": content})

    document = fetch(box)

    assert document == SourceDocument(name="contract.txt", content=content)


@pytest.mark.parametrize(
    "description",
    [DESCRIPTION, "Please summarize our CONTRACT", "find the contract document"],
)
def test_finds_the_only_contract(description: str) -> None:
    box = FakeBox({"contract.txt": DEMO, "client list.txt": b"x", "holiday plan.txt": b"y"})

    document = fetch(box, description)

    assert document is not None
    assert document.content == DEMO


@pytest.mark.parametrize(
    ("description", "name"),
    [
        ("Acme Corp services agreement", "Acme_Corp-Services Agreement.TXT"),
        ("the caf\u00e9 lease", "Cafe\u0301 lease.md"),
    ],
)
def test_ignores_case_separators_extension_and_accent_form(description: str, name: str) -> None:
    box = FakeBox({name: DEMO, "Acme minutes.txt": b"x"})

    document = fetch(box, description)

    assert document is not None
    assert document.name == name


@pytest.mark.parametrize(
    "files",
    [
        {},
        {"holiday plan.txt": b"x"},
        {"contract 2025.txt": b"x", "contract 2026.txt": b"y"},
        {"contract.txt": b"x", "contract.pdf": b"y"},
    ],
    ids=["empty folder", "no match", "two equal matches", "equal match of another type"],
)
def test_no_clear_match_gives_none(files: dict[str, bytes]) -> None:
    box = FakeBox(files)

    assert fetch(box) is None
    assert not box.downloads


def test_a_long_list_of_names_matches_nothing() -> None:
    guesses = " ".join(f"name{number}" for number in range(20))

    assert best_match(f"Acme contract {guesses}", ["Acme contract.txt"]) is None
    assert best_match("The Acme contract, before Monday's meeting", ["Acme contract.txt"]) == 0


@pytest.mark.parametrize("description", ["", "the latest document", "txt"])
def test_common_words_and_extensions_match_nothing(description: str) -> None:
    box = FakeBox({"latest document.txt": b"x"})

    assert fetch(box, description) is None


def test_folders_and_web_links_are_not_files() -> None:
    box = FakeBox({"holiday plan.txt": b"x"})
    box.extra_entries = [
        {"type": "folder", "id": "90", "name": "contract"},
        {"type": "web_link", "id": "91", "name": "contract.txt"},
    ]

    assert fetch(box) is None


def test_lists_only_the_configured_folder() -> None:
    box = FakeBox({"contract.txt": DEMO})

    fetch(box)

    listing = box.requests[0].url
    assert listing.path == f"/v1/gateway/box/conn_test/2.0/folders/{FOLDER}/items"
    assert listing.params["usemarker"] == "true"
    assert listing.params["fields"] == "name,size,file_version"


def test_follows_paging() -> None:
    files = {f"note {number}.txt": b"x" for number in range(5)}
    box = FakeBox({**files, "contract.txt": DEMO}, page_size=2)
    box.redirect_to = DOWNLOAD_LINK
    box.download = httpx2.Response(200, content=DEMO)

    document = fetch(box)

    assert document is not None
    assert document.name == "contract.txt"
    assert [r.url.params.get("marker") for r in box.requests[:3]] == [None, "2", "4"]
    assert box.downloads[0].url.path.endswith("/files/6/content")
    assert box.downloads[0].url.params["version"] == "706"


def test_sees_an_equal_match_on_a_later_page() -> None:
    box = FakeBox({"contract a.txt": b"x", "contract b.txt": b"y"}, page_size=1)

    assert fetch(box) is None


def test_listed_size_over_the_limit_is_refused_without_downloading() -> None:
    box = FakeBox({"contract.txt": DEMO})
    box.listed_sizes["contract.txt"] = MAX_DOCUMENT_BYTES + 1

    assert fetch(box) is None
    assert not box.downloads


@pytest.mark.parametrize("redirected", [False, True])
def test_download_over_the_limit_is_cut_off(redirected: bool) -> None:
    sent: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        for number in range(100):
            sent.append(number)
            yield b"x" * 100_000

    box = FakeBox({"contract.txt": DEMO})
    box.download = httpx2.Response(200, content=chunks())
    box.redirect_to = DOWNLOAD_LINK if redirected else None

    assert fetch(box) is None
    assert len(sent) == 11


def test_download_at_the_limit_is_allowed() -> None:
    content = b"x" * MAX_DOCUMENT_BYTES

    document = fetch(FakeBox({"contract.txt": content}))

    assert document is not None
    assert document.content == content


@pytest.mark.parametrize("name", ["contract.pdf", "contract.docx", "contract"])
def test_wrong_file_type_is_refused(name: str) -> None:
    box = FakeBox({name: DEMO})

    assert fetch(box) is None
    assert not box.downloads


@pytest.mark.parametrize("host", ["dl.boxcloud.com", "public.boxcloud.com"])
def test_follows_a_redirect_to_box_without_passing_anything_on(host: str) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        response = box.handle(request)
        response.headers["Set-Cookie"] = "session=gateway-secret"
        return response

    box = FakeBox({"contract.txt": DEMO})
    box.redirect_to = f"https://{host}/d/1/token/download"

    document = fetch(httpx2.MockTransport(handle))

    assert document is not None
    assert document.content == DEMO
    followed = box.requests[-1]
    assert str(followed.url) == box.redirect_to
    assert "authorization" not in followed.headers
    assert "cookie" not in followed.headers


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example/file",
        "https://dl.boxcloud.com.evil.example/file",
        "https://evil.boxcloud.com.example/file",
        "http://dl.boxcloud.com/file",
        "https://dl.boxcloud.com:8443/file",
        "https://user:password@dl.boxcloud.com/file",
        "/2.0/files/99/content",
        "https://[",
        "",
    ],
)
def test_redirect_elsewhere_is_refused(location: str) -> None:
    box = FakeBox({"contract.txt": DEMO})
    box.redirect_to = location

    with pytest.raises(BoxUnavailableError):
        fetch(box)

    assert {r.url.host for r in box.requests} == {"sprite.internal"}


def test_second_redirect_is_refused() -> None:
    box = FakeBox({"contract.txt": DEMO})
    box.redirect_to = DOWNLOAD_LINK
    box.download = httpx2.Response(302, headers={"Location": DOWNLOAD_LINK})

    with pytest.raises(BoxUnavailableError):
        fetch(box)

    assert len(box.downloads) == 2


@pytest.mark.parametrize("status", [202, 401, 403, 404, 429, 500])
@pytest.mark.parametrize("step", ["listing", "download", "redirected download"])
def test_error_statuses_give_the_safe_error(status: int, step: str) -> None:
    box = FakeBox({"contract.txt": DEMO})
    error = httpx2.Response(status, json={"message": "contract.txt is secret"})
    if step == "listing":
        box.listing = error
    else:
        box.download = error
        box.redirect_to = DOWNLOAD_LINK if step == "redirected download" else None

    with pytest.raises(BoxUnavailableError) as raised:
        fetch(box)

    assert str(raised.value) == f"Box answered with status {status}."


@pytest.mark.parametrize(
    "error", [httpx2.ConnectTimeout, httpx2.ReadTimeout, httpx2.ConnectError, httpx2.ReadError]
)
def test_transport_errors_give_the_safe_error(error: type[httpx2.TransportError]) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        raise error(f"failed for {request.url}", request=request)

    with pytest.raises(BoxUnavailableError) as raised:
        fetch(httpx2.MockTransport(handle))

    assert str(raised.value) == "Box could not be read."


def test_every_request_has_a_timeout() -> None:
    box = FakeBox({"contract.txt": DEMO})
    box.redirect_to = DOWNLOAD_LINK

    fetch(box)

    for request in box.requests:
        assert set(request.extensions["timeout"].values()) == {10.0}


def test_the_whole_fetch_has_a_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    markers = itertools.count(1)

    async def endless(_request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(0.01)
        marker = str(next(markers))
        return httpx2.Response(200, json={"entries": [], "next_marker": marker})

    monkeypatch.setattr(source, "_FETCH_DEADLINE", 0.05)

    with pytest.raises(BoxUnavailableError):
        fetch(httpx2.MockTransport(endless))


def test_a_repeated_page_stops_the_listing() -> None:
    box = FakeBox({})
    box.listing = httpx2.Response(200, json={"entries": [], "next_marker": "again"})

    with pytest.raises(BoxUnavailableError):
        fetch(box)

    assert len(box.requests) == 2


def test_a_compressed_download_is_refused() -> None:
    box = FakeBox({"contract.txt": DEMO})
    box.download = httpx2.Response(
        200, content=gzip.compress(DEMO), headers={"Content-Encoding": "gzip"}
    )

    with pytest.raises(BoxUnavailableError):
        fetch(box)


def test_an_empty_file_is_refused() -> None:
    assert fetch(FakeBox({"contract.txt": b""})) is None


@pytest.mark.parametrize(
    ("description", "found"),
    [
        ("Globex contract", False),
        ("Acme contract", True),
        ("the Acme services contract, to list the main risks", True),
    ],
)
def test_never_returns_another_companys_file(description: str, found: bool) -> None:
    box = FakeBox({"Acme services contract.txt": DEMO})

    assert (fetch(box, description) is not None) == found


@pytest.mark.parametrize(
    "listing",
    [
        b"contract.txt is not JSON",
        b'{"entries": [{"type": "file", "name": "contract.txt"}]}',
        b'{"entries": [{"type": "file", "id": "../../secret", "name": "contract.txt"}]}',
    ],
)
def test_unreadable_listing_gives_the_safe_error(listing: bytes) -> None:
    box = FakeBox({})
    box.listing = httpx2.Response(200, content=listing)

    with pytest.raises(BoxUnavailableError) as raised:
        fetch(box)

    assert "contract" not in "".join(traceback.format_exception(raised.value))
    assert not box.downloads


@pytest.mark.parametrize("failure", [None, "listing", "download", "redirect", "timeout"])
def test_nothing_sensitive_is_logged_or_raised(
    failure: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        # The real transport logs response headers, and with them the download link.
        logging.getLogger("httpcore2.http11").debug("Location: %s", DOWNLOAD_LINK)
        if failure == "timeout" and request.url.host == "dl.boxcloud.com":
            raise httpx2.ReadTimeout(f"timed out on {request.url}", request=request)
        return box.handle(request)

    box = FakeBox({"Zebra contract.txt": b"document-body-secret"})
    box.redirect_to = "https://evil.example/leak" if failure == "redirect" else DOWNLOAD_LINK
    if failure == "listing":
        box.listing = httpx2.Response(500, text="response-body-secret")
    if failure == "download":
        box.download = httpx2.Response(500, text="response-body-secret")

    caplog.set_level(logging.DEBUG)
    output = ""
    try:
        fetch(httpx2.MockTransport(handle), PRIVATE_DESCRIPTION)
    except BoxUnavailableError as error:
        output = "".join(traceback.format_exception(error))
        # Error reporters follow this even when a traceback hides it.
        output += repr(error.__context__)

    assert bool(output) == (failure is not None)
    output += caplog.text
    for secret in ("ebra", "-secret", "boxcloud", "evil", "sprite.internal", FOLDER):
        assert secret not in output


def test_other_clients_keep_their_logs(caplog: pytest.LogCaptureFixture) -> None:
    async def other_client() -> None:
        transport = httpx2.MockTransport(lambda _: httpx2.Response(200))
        async with httpx2.AsyncClient(transport=transport) as client:
            await client.get("http://vault.test/release")

    caplog.set_level(logging.INFO)
    fetch(FakeBox({"contract.txt": DEMO}))
    asyncio.run(other_client())

    assert "vault.test" in caplog.text
    assert "sprite.internal" not in caplog.text


def test_only_get_requests_are_sent() -> None:
    box = FakeBox({"contract.txt": DEMO, "note.txt": b"x"}, page_size=1)
    box.redirect_to = DOWNLOAD_LINK

    fetch(box)

    assert len(box.requests) == 4
    assert {r.method for r in box.requests} == {"GET"}
    assert not any("authorization" in r.headers for r in box.requests)
