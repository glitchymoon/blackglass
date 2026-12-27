"""The isolation drill: the two real attempts to get out that docs/contract.md lists.

Raw asyncio streams ignore proxy settings, so both attempts go direct.
"""

import asyncio
import ssl

from vault.interfaces import DrillResult

_LIMIT_SECONDS = 3


class NetworkDrill:
    """Satisfies `IsolationDrill`."""

    async def run(self) -> DrillResult:
        failed = await asyncio.gather(_failed("1.1.1.1"), _failed("example.com"))
        return DrillResult(blocked=all(failed))


async def _failed(host: str) -> bool:
    """True only if no server answered.

    An open connection proves nothing: Fly.io's own proxy accepts it, then drops what is sent. A TLS
    handshake needs an answer. It sends only the host's name, and nothing about the vault.
    """
    try:
        context = ssl.create_default_context()
    except OSError:  # A fault of our own, which must not read as a block.
        return False
    try:
        async with asyncio.timeout(_LIMIT_SECONDS):
            # The delay tries the next address while a silent one is still pending.
            _, writer = await asyncio.open_connection(
                host, 443, ssl=context, happy_eyeballs_delay=0.25
            )
            # A clean TLS shutdown could outlast the limit.
            writer.transport.abort()
    except ssl.SSLEOFError:
        return True
    except ssl.SSLError:  # Such as a certificate we do not trust: something did answer.
        return False
    except OSError:  # Includes timeouts, DNS failures and dropped connections.
        return True
    except Exception:
        # A fault of our own says nothing about the network, so it must not read as a block.
        return False
    return False
