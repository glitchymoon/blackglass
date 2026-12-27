"""Put the demo on Fly.io Sprites, or take all of it down.

Usage: `SPRITES_TOKEN=... python scripts/deploy.py up|down|status`. The token needs the whole
organization. `up` replaces what an earlier `up` made. See docs/deploy.md.
"""

import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Final

import httpx2

from broker.login.employees import Employee
from broker.login.hashing import hash_password, hash_token
from fly.api import ApiError, Json, Redactor, Sprites
from fly.bench import DENY_ALL, denies_all

ROOT: Final = Path(__file__).resolve().parents[1]
BROKER: Final = "bg-broker"
TEMPLATE: Final = "bg-v-template"
VAULTS: Final = "bg-v-"
LABEL: Final = "blackglass-vault"
GRANT: Final = "vault-public"
SERVICE: Final = "http"
HOME: Final = "/home/sprite/app"
PORT: Final = "8080"
EMPLOYEE: Final = "employee-1"
LOGIN_FILE: Final = Path.home() / ".config" / "blackglass" / "demo-login.txt"
# The longest a deployment can work without a new `up`.
_TOKEN_SECONDS: Final = 7 * 24 * 60 * 60
_INSTALL: Final = f"""set -eu
cd {HOME}
uv venv --quiet --python 3.12 .venv
uv pip install --quiet --require-hashes -r requirements.txt
uv pip install --quiet --no-deps *.whl
rm -f *.whl requirements.txt
"""


def serve(app: str) -> list[str]:
    """The command of a service. It logs no requests: their paths hold session IDs."""
    return [
        f"{HOME}/.venv/bin/python",
        *("-m", "uvicorn", f"{app}.app:create_app", "--factory", "--app-dir", HOME),
        *("--host", "0.0.0.0", "--port", PORT),  # noqa: S104 - only Fly's proxy can reach it
        *("--no-access-log", "--log-level", "warning", "--timeout-graceful-shutdown", "5"),
    ]


def run(*command: str) -> None:
    subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.DEVNULL)


def build(app: str, folder: Path) -> None:
    """Write the app, the contracts it shares and the exact versions of all it needs."""
    for package in (app, "contracts"):
        run("uv", "build", "--quiet", "--wheel", "--package", package, "--out-dir", str(folder))
    (folder / ".gitignore").unlink(missing_ok=True)
    run(
        *("uv", "export", "--quiet", "--frozen", "--package", app, "--no-dev"),
        *("--no-emit-workspace", "--output-file", str(folder / "requirements.txt")),
    )


class Deployment:
    def __init__(self, api: Sprites) -> None:
        self._api = api

    def names(self) -> list[str]:
        """Everything of ours, vaults included."""
        found = [str(sprite.get("name")) for sprite in self._api.list_sprites("bg-")]
        return sorted(name for name in found if name == BROKER or name.startswith(VAULTS))

    def down(self) -> None:
        """Delete it all, and return only once none is left.

        The broker goes first, because it could still start a vault.
        """
        self._delete([name for name in self.names() if name == BROKER])
        self._delete(self.names())
        self._api.delete_grant(GRANT, SERVICE)

    def _delete(self, names: list[str]) -> None:
        for name in names:
            print(f"deleting {name}", flush=True)
            self._api.delete_sprite(name)
        for _ in range(60):
            if not any(self._api.get_sprite(name) for name in names):
                return
            time.sleep(2)
        raise SystemExit("Fly.io has not finished deleting everything. Run `down` again.")

    def _install(self, name: str, folder: Path) -> None:
        self._api.exec(name, ["mkdir", "-p", HOME])
        files = [str(path) for path in sorted(folder.iterdir())]
        run("flyctl", "sprites", "file", "push", "--sprite", name, *files, f"{HOME}/")
        result = self._api.exec(name, ["sh", "-c", _INSTALL], 300)
        if result.exit_status:
            raise SystemExit(f"Installing on {name} failed: {result.stderr[-1500:]}")

    def make_template(self) -> None:
        print("building the vault template", flush=True)
        config = {"idle_timeout_ms": 40 * 60 * 1000, "max_cpus": 2, "max_ram_gb": 2}
        self._api.create_sprite({"name": TEMPLATE, "labels": [LABEL], "config": config})
        with tempfile.TemporaryDirectory() as folder:
            build("vault", Path(folder))
            self._install(TEMPLATE, Path(folder))
        self._api.checkpoint(TEMPLATE, "v1")
        # After the install, which needs the internet. Every copy gets these rules.
        self._api.set_rules(TEMPLATE, DENY_ALL)
        if not denies_all(self._api.get_rules(TEMPLATE)):
            raise SystemExit("The template is not sealed.")
        self._api.stop(TEMPLATE)
        # Lets browsers open vaults. Nothing may ever have a vault as its source.
        self._api.create_grant(GRANT, SERVICE, "sprite_public_internet", LABEL)

    def make_broker(self, box_url: str, box_folder: str) -> str:
        print("building the broker", flush=True)
        config = {"auto_idle": False, "max_cpus": 2, "max_ram_gb": 2}
        self._api.create_sprite({"name": BROKER, "config": config})
        self._api.update_sprite(BROKER, {"url_settings": {"auth": "public"}})
        url = str((self._api.get_sprite(BROKER) or {})["url"])
        password, token = secrets.token_urlsafe(12), secrets.token_urlsafe(32)
        employee = Employee(
            id=EMPLOYEE, password_hash=hash_password(password), mcp_token_hash=hash_token(token)
        )
        settings = {
            "BROKER_LOGIN_EMPLOYEES": json.dumps([employee.model_dump()]),
            "BROKER_MCP_PUBLIC_URL": url,
            "BROKER_MCP_ALLOWED_HOSTS": json.dumps([httpx2.URL(url).host]),
            "BROKER_MCP_COMPANY_TERMS_FILE": f"{HOME}/company_terms.json",
            "BROKER_RECEIPTS_PATH": f"{HOME}/receipts.sqlite",
            "BROKER_BOX_API_URL": box_url,
            "BROKER_BOX_FOLDER_ID": box_folder,
            "BROKER_VAULTS_FLY_TOKEN": self._api.narrow_token(broker_token()),
            "BROKER_VAULTS_SERVICE_ARGV": json.dumps(serve("vault")),
            "BROKER_DEMO_ENABLED": "true",
            # docs/fly-checks.md: vaults are sealed.
            "BROKER_DEMO_UPLOAD_ENABLED": "true",
            "BROKER_DEMO_ANSWER_FILE": f"{HOME}/answer.txt",
        }
        with tempfile.TemporaryDirectory() as folder:
            build("broker", Path(folder))
            for name in ("company_terms.json", "answer.txt"):
                (Path(folder) / name).write_bytes((ROOT / "demo" / name).read_bytes())
            self._install(BROKER, Path(folder))
        process = {"argv": serve("broker"), "env": settings}
        endpoint = {"port": int(PORT), "protocol": "http"}
        definition: Json = {"endpoint": endpoint, "process": process, "restart": "always"}
        self._api.put_service(BROKER, SERVICE, definition)
        self._api.start(BROKER)
        LOGIN_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOGIN_FILE.touch(mode=0o600)
        LOGIN_FILE.write_text(
            f"{url}/login\nemployee ID: {EMPLOYEE}\npassword: {password}\n\n"
            f"MCP address: {url}/mcp\nMCP token: {token}\n"
        )
        return url


def broker_token() -> Json:
    """The narrowest token that can run the life of a vault. See docs/fly-checks.md."""
    return {
        "description": "blackglass broker",
        "ttl": _TOKEN_SECONDS,
        "name_prefix": VAULTS,
        "sprites": {
            TEMPLATE: ["read", "fork"],
            "*": ["read", "create", "start", "destroy", "services"],
        },
    }


def wait_until_up(url: str) -> None:
    for _ in range(60):
        try:
            if httpx2.get(f"{url}/health", timeout=10).status_code == 200:
                return
        except httpx2.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit(f"{BROKER} does not answer. See: flyctl sprites logs --sprite {BROKER}")


def main(action: str) -> None:
    token = os.environ.get("SPRITES_TOKEN")
    if not token:
        sys.exit("Set SPRITES_TOKEN first. See docs/deploy.md.")
    with httpx2.Client() as http:
        deployment = Deployment(Sprites(http, token, Redactor(), time))
        try:
            if action == "up":
                deployment.down()
                deployment.make_template()
                url = deployment.make_broker(
                    os.environ.get("BROKER_BOX_API_URL") or "https://box.invalid",
                    os.environ.get("BROKER_BOX_FOLDER_ID") or "0",
                )
                wait_until_up(url)
                print(f"\nThe demo is at {url}\nThe employee's login is in {LOGIN_FILE}")
            elif action == "down":
                deployment.down()
            print("On Fly.io now:", ", ".join(deployment.names()) or "nothing of ours")
        except ApiError as error:
            sys.exit(f"Fly.io refused: {error}")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("up", "down", "status"):
        sys.exit("usage: deploy.py up|down|status")
    main(sys.argv[1])
