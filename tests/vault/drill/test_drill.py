"""The drill runs for real, with its two destinations pointed at this machine."""

import asyncio
import contextlib
import logging
import socket
import ssl
import threading
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from vault.drill import NetworkDrill
from vault.interfaces import DrillResult, IsolationDrill

BLOCKED = DrillResult(blocked=True)
NOT_BLOCKED = DrillResult(blocked=False)


@dataclass
class Server:
    port: int = 0
    connections: int = 0
    received: bytearray = field(default_factory=bytearray)


@contextlib.asynccontextmanager
async def serve(
    tls: ssl.SSLContext | None = None,
    reply: bytes = b"",
    *,
    greeting: bytes = b"",
    hang_up: bool = False,
) -> AsyncGenerator[Server]:
    """A local server that records what it gets, and stays silent unless given a reply."""
    server = Server()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        server.connections += 1
        with contextlib.suppress(OSError):
            if greeting:
                await reader.read(1024)
                writer.write(greeting)
            while not hang_up and (chunk := await reader.read(1024)):
                server.received += chunk
                if reply and b"\r\n\r\n" in server.received:
                    writer.write(reply)
        writer.close()

    listener = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=tls)
    server.port = listener.sockets[0].getsockname()[1]
    async with listener:
        yield server


def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def redirect(
    monkeypatch: pytest.MonkeyPatch,
    connect_port: int,
    fetch_port: int,
    lookup: Callable[[], None] = lambda: None,
) -> None:
    """Point 1.1.1.1 and example.com at local ports. `lookup` runs as part of the DNS lookup."""
    real_open = asyncio.open_connection
    real_getaddrinfo = socket.getaddrinfo

    async def open_connection(host: str, port: int, **options: Any) -> Any:
        if host == "1.1.1.1":
            assert port == 443
            host, port = "127.0.0.1", connect_port
        return await real_open(host, port, **options)

    def getaddrinfo(host: Any, port: Any, *args: Any, **options: Any) -> Any:
        if host == "example.com":
            assert port == 443
            lookup()
            host, port = "127.0.0.1", fetch_port
        return real_getaddrinfo(host, port, *args, **options)

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def certificate(folder: Path) -> tuple[ssl.SSLContext, Path]:
    """A self-signed certificate for example.com, as a server context and as a CA file."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "example.com")])
    now = datetime.now(UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("example.com")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file = folder / "cert.pem"
    cert_file.write_bytes(signed.public_bytes(serialization.Encoding.PEM))
    key_file = folder / "key.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    return context, cert_file


async def timed_run() -> tuple[DrillResult, float]:
    drill: IsolationDrill = NetworkDrill()
    started = time.monotonic()
    result = await drill.run()
    return result, time.monotonic() - started


def test_blocked_when_both_attempts_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    redirect(monkeypatch, closed_port(), closed_port())

    assert asyncio.run(NetworkDrill().run()) == BLOCKED


def test_blocked_when_the_name_cannot_be_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    def lookup() -> None:
        raise socket.gaierror(socket.EAI_NONAME, "unknown name")

    redirect(monkeypatch, closed_port(), closed_port(), lookup)

    assert asyncio.run(NetworkDrill().run()) == BLOCKED


def test_a_server_that_answers_the_name_is_not_blocked_and_gets_no_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    context, ca_file = certificate(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))

    async def scenario() -> None:
        async with serve(context) as server:
            redirect(monkeypatch, closed_port(), server.port)
            assert await NetworkDrill().run() == NOT_BLOCKED

        assert server.received == b""

    asyncio.run(scenario())

    assert not caplog.records


@pytest.mark.parametrize("answers", ["address", "name"])
def test_untrusted_certificate_is_not_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, answers: str
) -> None:
    caplog.set_level(logging.INFO)
    context, _ = certificate(tmp_path)

    async def scenario() -> None:
        async with serve(context) as server:
            address, name = server.port, closed_port()
            if answers == "name":
                address, name = name, address
            redirect(monkeypatch, address, name)
            assert await NetworkDrill().run() == NOT_BLOCKED

        assert server.received == b""

    asyncio.run(scenario())

    assert not caplog.records


def test_an_answer_that_is_not_tls_is_not_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        async with serve(greeting=b"HTTP/1.1 400 Bad Request\r\n\r\n") as server:
            redirect(monkeypatch, closed_port(), server.port)
            assert await NetworkDrill().run() == NOT_BLOCKED

    asyncio.run(scenario())


@pytest.mark.parametrize("hang_up", [False, True], ids=["silent", "hangs up"])
def test_connections_that_open_but_go_nowhere_are_blocked(
    monkeypatch: pytest.MonkeyPatch, hang_up: bool
) -> None:
    """What Fly.io's proxy does in a sealed vault: accept, then drop what is sent."""
    monkeypatch.setattr("vault.drill._LIMIT_SECONDS", 0.5)

    async def scenario() -> None:
        async with serve(hang_up=hang_up) as server:
            redirect(monkeypatch, server.port, server.port)
            result, elapsed = await timed_run()

        assert result == BLOCKED
        assert server.connections == 2
        assert elapsed < 1.5

    asyncio.run(scenario())


def test_hanging_connections_are_tried_together_and_stop_after_three_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempted: list[tuple[str, int]] = []

    async def open_connection(host: str, port: int, **_: object) -> None:
        attempted.append((host, port))
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "open_connection", open_connection)

    result, elapsed = asyncio.run(timed_run())

    assert result == BLOCKED
    assert attempted == [("1.1.1.1", 443), ("example.com", 443)]
    assert 2.9 < elapsed < 4


def test_stuck_lookup_neither_delays_the_result_nor_blocks_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def stuck() -> None:
        release.wait(10)

    redirect(monkeypatch, closed_port(), closed_port(), stuck)
    monkeypatch.setattr("vault.drill._LIMIT_SECONDS", 0.5)

    async def scenario() -> None:
        ticks = 0

        async def tick() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        ticker = asyncio.create_task(tick())
        try:
            result, elapsed = await timed_run()
        finally:
            ticker.cancel()
            release.set()

        assert result == BLOCKED
        assert elapsed < 1.5
        assert ticks >= 10

    asyncio.run(scenario())


def test_lookup_and_tls_share_one_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vault.drill._LIMIT_SECONDS", 1.0)

    async def scenario() -> None:
        async with serve() as server:
            redirect(monkeypatch, closed_port(), server.port, lambda: time.sleep(0.6))
            result, elapsed = await timed_run()

        assert result == BLOCKED
        assert elapsed < 1.4

    asyncio.run(scenario())


def test_fault_of_its_own_is_not_reported_as_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    async def open_connection(*_: object, **__: object) -> None:
        raise RuntimeError("fake fault")

    monkeypatch.setattr(asyncio, "open_connection", open_connection)

    assert asyncio.run(NetworkDrill().run()) == NOT_BLOCKED


def test_a_fault_before_the_attempts_is_not_reported_as_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    redirect(monkeypatch, closed_port(), closed_port())
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "missing" / "keys"))

    assert asyncio.run(NetworkDrill().run()) == NOT_BLOCKED


def test_proxy_settings_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        async with serve(reply=b"HTTP/1.1 200 OK\r\n\r\n") as proxy:
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
                monkeypatch.setenv(name.lower(), f"http://127.0.0.1:{proxy.port}")
            monkeypatch.delenv("NO_PROXY", raising=False)
            monkeypatch.delenv("no_proxy", raising=False)
            redirect(monkeypatch, closed_port(), closed_port())
            assert await NetworkDrill().run() == BLOCKED

        assert proxy.connections == 0

    asyncio.run(scenario())
