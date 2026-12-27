"""Run the whole product on this computer, with stand-ins for Box and Fly.io.

Usage: `python scripts/demo.py [--files FOLDER]`. Everything else is the real code: the broker, and
one vault process per session. The vaults here are NOT sealed, so use made-up files only.
"""

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
from collections.abc import Generator, Mapping
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from ipaddress import IPv4Address
from pathlib import Path
from types import FrameType
from typing import Final
from uuid import UUID

import httpx2
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID
from pydantic import SecretStr

import dev
from broker.app import Services, create_app
from broker.box import BoxSettings, BoxSource
from broker.interfaces import VaultAccess
from broker.login.employees import Employee
from broker.login.hashing import hash_password, hash_token
from broker.mcp import HttpVaultClient
from broker.vaults import SpriteVaultManager, VaultSettings

ROOT: Final = Path(__file__).resolve().parents[1]
DEMO: Final = ROOT / "demo"
VAULT: Final = ROOT / "scripts" / "demo_vault.py"
NAME_MODEL: Final = Path.home() / ".cache" / "blackglass" / "name-model"
EMPLOYEE: Final = "employee-1"
_STOP_SECONDS: Final = 5
NO_MODEL: Final = """
Names will be found with simple rules only. Stop this and run `just name-model` once for the rest.
"""
STOP_SIGNALS: Final = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def make_certificate(folder: Path) -> tuple[Path, Path]:
    """Write a certificate for 127.0.0.1, because vault addresses must be HTTPS."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Blackglass demo vault")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), critical=False
        )
        # macOS refuses a server certificate that does not say it is one.
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_file, certificate_file = folder / "key.pem", folder / "certificate.pem"
    key_file.touch(mode=0o600)
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    certificate_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return key_file, certificate_file


class LocalBox:
    """Answers like the Box connector, from files on this computer."""

    def __init__(self, files: Mapping[str, Path]) -> None:
        self._files = list(files.items())

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        match request.url.path.split("/"):
            case [_, "folders", _, "items"]:
                entries = [
                    {
                        "type": "file",
                        "id": str(number),
                        "name": name,
                        "size": path.stat().st_size,
                        "file_version": {"id": "1"},
                    }
                    for number, (name, path) in enumerate(self._files)
                ]
                return httpx2.Response(HTTPStatus.OK, json={"entries": entries})
            case [_, "files", number, "content"]:
                content = self._files[int(number)][1].read_bytes()
                return httpx2.Response(HTTPStatus.OK, content=content)
            case _:
                return httpx2.Response(HTTPStatus.NOT_FOUND)


class LocalVault:
    """One vault process. Stands in for a Sprite, without its sealed network."""

    def __init__(self) -> None:
        self.created_at = datetime.now(UTC).isoformat()
        self.token = ""
        self.port = 0
        self.process: subprocess.Popen[bytes] | None = None

    def start(self, key: Path, certificate: Path) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        # Like a real vault, it gets none of the broker's settings.
        environment = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith("BROKER_") and name != "SSL_CERT_FILE"
        }
        self.process = subprocess.Popen(
            [sys.executable, str(VAULT), str(self.port), str(key), str(certificate)],
            stdin=subprocess.PIPE,
            env=environment | {"VAULT_BROKER_TOKEN": self.token},
            cwd=ROOT,
            # Ctrl-C goes to the broker only, which then removes its vaults in order.
            start_new_session=True,
        )

    async def is_ready(self, trust: ssl.SSLContext) -> bool:
        async with httpx2.AsyncClient(verify=trust, trust_env=False, timeout=1) as client:
            with contextlib.suppress(httpx2.HTTPError):
                response = await client.get(f"https://127.0.0.1:{self.port}/health")
                return response.status_code == HTTPStatus.OK
        return False

    def stop(self) -> None:
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            if self.process.stdin:
                self.process.stdin.close()


class LocalSprites:
    """Answers like the part of the Sprites API that the broker uses."""

    def __init__(self, key: Path, certificate: Path) -> None:
        self.vaults: dict[str, LocalVault] = {}
        self._key, self._certificate = key, certificate
        self._trust = ssl.create_default_context(cafile=str(certificate))

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        name, _, route = request.url.path.removeprefix("/v1/sprites").strip("/").partition("/")
        if not name:
            sprites = [{"name": n, "created_at": v.created_at} for n, v in self.vaults.items()]
            return httpx2.Response(HTTPStatus.OK, json={"sprites": sprites, "has_more": False})
        if route == "fork":
            self.vaults[json.loads(request.content)["new_sprite_name"]] = LocalVault()
            return httpx2.Response(HTTPStatus.OK, json={"type": "fork"})
        vault = self.vaults.get(name)
        if vault is None:
            return httpx2.Response(HTTPStatus.NOT_FOUND)
        match request.method, route:
            case "GET", "":
                return httpx2.Response(HTTPStatus.OK, json={"name": name})
            case "DELETE", "":
                await asyncio.to_thread(vault.stop)
                self.vaults.pop(name, None)
                return httpx2.Response(HTTPStatus.NO_CONTENT)
            case "GET", "policy/network":
                # Not true here, which the message at the start says.
                rules = [{"domain": "*", "action": "deny"}]
                return httpx2.Response(HTTPStatus.OK, json={"rules": rules})
            case "PUT", "services/http":
                vault.token = json.loads(request.content)["process"]["env"]["VAULT_BROKER_TOKEN"]
                return httpx2.Response(HTTPStatus.OK, json={"type": "sprite"})
            case "POST", "start":
                vault.start(self._key, self._certificate)
                return httpx2.Response(HTTPStatus.OK, json={"type": "vm"})
            case "GET", "services/http":
                service = {
                    "public_url": f"https://http--{name}--default--demo.sprites.app",
                    "runtime": {"ready": await vault.is_ready(self._trust)},
                }
                return httpx2.Response(HTTPStatus.OK, json={"data": service})
            case _:
                return httpx2.Response(HTTPStatus.NOT_FOUND)


class LocalVaultManager(SpriteVaultManager):
    """The real manager. It only swaps the address, which Fly.io alone could serve."""

    def __init__(self, sprites: LocalSprites) -> None:
        settings = VaultSettings(fly_token=SecretStr("not-used"), service_argv=("not-used",))
        super().__init__(settings, transport=httpx2.MockTransport(sprites.handle))
        self._sprites = sprites

    async def create(self, session_id: UUID) -> VaultAccess:
        access = await super().create(session_id)
        vault = next(v for v in self._sprites.vaults.values() if v.token == access.token)
        return VaultAccess(f"https://127.0.0.1:{vault.port}", access.token)


def find_files(folder: Path | None) -> dict[str, Path]:
    if folder is None:
        return {"Acme services contract.txt": DEMO / "contract.txt"}
    return {path.name: path for path in sorted(folder.iterdir()) if path.is_file()}


def local_services(folder: Path, files: Mapping[str, Path]) -> tuple[Services, LocalSprites]:
    """Set this process up to trust the vaults it starts, and build the stand-ins."""
    key, certificate = make_certificate(folder)
    os.environ["SSL_CERT_FILE"] = str(certificate)
    sprites = LocalSprites(key, certificate)
    box = BoxSource(
        BoxSettings(api_url="https://box.invalid", folder_id="0"),
        httpx2.MockTransport(LocalBox(files).handle),
    )
    return Services(box, LocalVaultManager(sprites), HttpVaultClient()), sprites


def leave(_number: int, _frame: FrameType | None) -> None:
    raise SystemExit(0)


def hang_up(_number: int, _frame: FrameType | None) -> None:
    signal.raise_signal(signal.SIGTERM)


class Server(uvicorn.Server):
    """Start it with the stop signals blocked.

    Before Uvicorn takes the signals over, one would raise `SystemExit` inside the event loop, which
    can then hang instead of stopping. A blocked signal waits, and Uvicorn stops in order.
    """

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        with super().capture_signals():
            signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
            yield


def main() -> None:
    parser = argparse.ArgumentParser(prog="just demo", description=__doc__)
    parser.add_argument("--files", type=Path, help="use the .txt and .md files in this folder")
    parser.add_argument("--port", type=int, help="where the broker listens")
    options = parser.parse_args()
    port = options.port or dev.default_port("broker", str(ROOT), dev.list_worktrees())
    password, token = secrets.token_urlsafe(12), secrets.token_urlsafe(32)
    employee = Employee(
        id=EMPLOYEE, password_hash=hash_password(password), mcp_token_hash=hash_token(token)
    )
    # Uvicorn stops in order on SIGTERM and then raises it again. Leaving instead of dying there
    # removes the folder below. A closed terminal sends SIGHUP, which gets the same treatment.
    signal.signal(signal.SIGTERM, leave)
    signal.signal(signal.SIGHUP, hang_up)
    has_page = options.files is None  # the page is about the sample
    files = find_files(options.files and options.files.resolve())
    with (
        tempfile.TemporaryDirectory(prefix="blackglass-demo-") as folder,
        # Away from any .env. Its settings are for a real broker, and empty ones are errors.
        contextlib.chdir(folder),
    ):
        url = f"http://localhost:{port}"
        os.environ.update(
            {
                "BROKER_LOGIN_EMPLOYEES": json.dumps([employee.model_dump()]),
                "BROKER_MCP_PUBLIC_URL": url,
                "BROKER_MCP_COMPANY_TERMS_FILE": str(DEMO / "company_terms.json"),
                "BROKER_MCP_ALLOWED_HOSTS": '["localhost:*", "127.0.0.1:*"]',
                # Vaults share one host name here, so a second one would take the first's cookie.
                "BROKER_MCP_MAX_SESSIONS_PER_EMPLOYEE": "1",
                "BROKER_DEMO_ENABLED": str(has_page),
                # Vaults are not sealed here, but nothing leaves this computer either.
                "BROKER_DEMO_UPLOAD_ENABLED": str(has_page),
                "BROKER_DEMO_ANSWER_FILE": str(DEMO / "answer.txt"),
                "BROKER_RECEIPTS_PATH": str(Path(folder) / "receipts.sqlite"),
            }
        )
        # Vaults get every setting that is not the broker's.
        if NAME_MODEL.is_dir():
            os.environ.setdefault("VAULT_NAMES_MODEL_FOLDER", str(NAME_MODEL))
        services, sprites = local_services(Path(folder), files)
        app = create_app(services)
        page = f"""
Open {url} in Chrome and press a button. No login or AI tool is needed.

Or use your own AI tool:
"""
        has_model = "VAULT_NAMES_MODEL_FOLDER" in os.environ
        print(
            f"""
Blackglass demo. Box and Fly.io are stand-ins, and vaults here are NOT sealed: use made-up files.
{page if has_page else ""}{"" if has_model else NO_MODEL}
1. Give your AI tool the connector, for example:
   claude mcp add --transport http blackglass {url}/mcp --header "Authorization: Bearer {token}"
2. Ask it, for example: "Use blackglass to get the Acme contract and list its risks."
3. Open the link it gives you, in Chrome. Log in as {EMPLOYEE} with the password {password}

Your browser will warn about the vault's home-made certificate. For this demo, continue.
This login works until you stop the demo with Ctrl-C.
""",
            flush=True,
        )
        try:
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                # An AI tool keeps its connection open, so a stop must not wait for it.
                timeout_graceful_shutdown=_STOP_SECONDS,
            )
            signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
            with contextlib.suppress(KeyboardInterrupt):
                Server(config).run()
        finally:
            # A second Ctrl-C skips the broker's own cleanup.
            for vault in sprites.vaults.values():
                vault.stop()


if __name__ == "__main__":
    main()
