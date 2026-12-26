"""The isolation drill: the two real attempts to get out that docs/contract.md lists.

Raw asyncio streams ignore proxy settings, so both attempts go direct.
"""

import asyncio
import ssl

from vault.interfaces import DrillResult

_LIMIT_SECONDS = 3
# Nothing that identifies the vault or the session, not even a User-Agent.
_REQUEST = b"GET / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n"


class NetworkDrill:
    """Satisfies `IsolationDrill`."""

    async def run(self) -> DrillResult:
        failed = await asyncio.gather(_failed("1.1.1.1"), _failed("example.com", _REQUEST))
        return DrillResult(blocked=all(failed))


async def _failed(host: str, request: bytes | None = None) -> bool:
    """True only if no connection was made. Whatever goes wrong later, traffic already got out."""
    connected = False
    try:
        async with asyncio.timeout(_LIMIT_SECONDS):
            # The delay tries the next address while a silent one is still pending.
            reader, writer = await asyncio.open_connection(host, 443, happy_eyeballs_delay=0.25)
            connected = True
            try:
                if request:
                    await writer.start_tls(ssl.create_default_context(), server_hostname=host)
                    writer.write(request)
                    await writer.drain()
                    await reader.readline()
            finally:
                # A clean TLS shutdown could outlast the limit.
                writer.transport.abort()
    except OSError:  # Includes timeouts, DNS failures and TLS errors.
        return not connected
    except Exception:
        # A fault of our own says nothing about the network, so it must not read as a block.
        return False
    return False
