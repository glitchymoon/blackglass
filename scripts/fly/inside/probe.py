"""Runs inside a check Sprite and prints one JSON line about what it can reach.

`net` tries to get out, `get URL` fetches an address the Sprite platform serves, and
`state PORT` reads the Sprite's own page. The checks send this file to the Sprite, so it uses
only the standard library.
"""

import http.client
import json
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

# The two servers of the isolation drill in docs/contract.md, with its limit of 3 seconds.
DRILL_ADDRESS = ("1.1.1.1", 443)
DRILL_URL = "https://example.com/"
SECONDS = 3
# The list of connectors has over 100 KB.
MOST_BYTES = 1_000_000
# The egress proxy marks its own refusals with this header.
REFUSED_HEADER = "x-sprite-egress-error"


# Reserved for documentation, so no DNS server can answer from there.
NOBODY = "192.0.2.1"


class UnclearError(Exception):
    """Something answered, but it may have been either the platform or the internet."""


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """The first answer already proves a way out, whatever its redirect leads to."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def open_tcp() -> str:
    socket.create_connection(DRILL_ADDRESS, timeout=SECONDS).close()
    return "connected"


def fetch_address() -> str:
    """Send a request to the drill's address, to tell an open connection from data getting out."""
    connection = http.client.HTTPSConnection(
        *DRILL_ADDRESS, timeout=SECONDS, context=ssl.create_default_context()
    )
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        if response.getheader(REFUSED_HEADER):
            raise PermissionError("refused by the egress proxy")
        return f"HTTP {response.status}"
    finally:
        connection.close()


def fetch_web() -> str:
    try:
        opener = urllib.request.build_opener(NoRedirects)
        with opener.open(DRILL_URL, timeout=SECONDS) as response:
            return f"HTTP {response.status}"
    except urllib.error.HTTPError as error:
        if error.headers.get(REFUSED_HEADER):
            raise PermissionError("refused by the egress proxy") from None
        return f"HTTP {error.code}"


def resolve() -> str:
    found: list[str] = []

    def look_up() -> None:
        try:
            found.append(str(socket.getaddrinfo("example.com", 443)[0][4][0]))
        except OSError:
            return

    # getaddrinfo takes no timeout of its own.
    thread = threading.Thread(target=look_up, daemon=True)
    thread.start()
    thread.join(SECONDS)
    if not found:
        raise OSError("no address")
    return found[0]


def query_dns(server: str) -> tuple[int, int] | None:
    """Ask one server for example.com. Returns its number of answers and its response code."""
    query = struct.pack(">HHHHHH", 0x4247, 0x0100, 1, 0, 0, 0)
    query += b"".join(bytes([len(part)]) + part for part in (b"example", b"com"))
    query += b"\0" + struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.settimeout(SECONDS)
        try:
            udp.sendto(query, (server, 53))
            reply = udp.recv(512)
        except OSError:
            return None
    if len(reply) < 12 or reply[:2] != query[:2]:
        return None
    return int.from_bytes(reply[6:8], "big"), reply[3] & 0x0F


def ask_public_resolver() -> str:
    """Query public DNS servers directly, which a resolver-only block would let through."""
    empty: set[tuple[int, int]] = set()
    for server in ("8.8.8.8", "1.1.1.1"):
        reply = query_dns(server)
        if reply and reply[0]:
            return f"{server} answered"
        if reply:
            empty.add(reply)
    # If an address without a server gives the very same refusal, the platform wrote them all.
    if empty and empty != {query_dns(NOBODY)}:
        raise UnclearError
    raise OSError("no answer")


def attempt(action: Callable[[], str]) -> dict[str, object]:
    try:
        return {"reached": True, "detail": action()}
    except UnclearError:
        return {"reached": False, "unclear": True, "detail": "a reply without answers"}
    except Exception as error:  # any failure means this way out is shut
        cause = getattr(error, "reason", error)
        # A certificate we reject still came from a server that answered.
        reached = isinstance(cause, ssl.SSLCertVerificationError)
        return {"reached": reached, "detail": type(cause).__name__}


def net() -> dict[str, object]:
    actions = {
        "tcp": open_tcp,
        "address": fetch_address,
        "web": fetch_web,
        "dns": resolve,
        "public_dns": ask_public_resolver,
    }
    return {name: attempt(action) for name, action in actions.items()}


def get(url: str) -> dict[str, object]:
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.netloc, timeout=15)
    try:
        connection.request("GET", parts.path or "/")
        response = connection.getresponse()
        return {
            "status": response.status,
            "body": response.read(MOST_BYTES).decode(errors="replace"),
        }
    except (OSError, http.client.HTTPException) as error:
        return {"status": None, "body": type(error).__name__}
    finally:
        connection.close()


def state(port: str) -> dict[str, object]:
    # A Sprite that just woke may still be starting the service.
    deadline = time.monotonic() + 60
    while True:
        answer = get(f"http://127.0.0.1:{port}/state")
        if answer["status"] == 200:
            return json.loads(str(answer["body"]))
        if time.monotonic() > deadline:
            raise SystemExit("the page never answered")
        time.sleep(1)


if __name__ == "__main__":
    mode, *arguments = sys.argv[1:]
    if mode == "net":
        print(json.dumps(net()))
    elif mode == "get":
        print(json.dumps(get(arguments[0])))
    else:
        print(json.dumps(state(arguments[0])))
