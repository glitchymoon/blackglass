"""Put the demo on Fly.io Sprites, or take all of it down.

Usage: `SPRITES_TOKEN=... python scripts/deploy.py up|down|status`. The token needs the whole
organization. `up` replaces what an earlier `up` made. See docs/deploy.md.
"""

import hashlib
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
from fly.api import ApiError, Clock, Json, Redactor, Sprites
from fly.bench import DENY_ALL, denies_all
from fly.checks import INSTALL_LLAMA, INSTALL_MODEL, LLAMA_BUILD, MODEL_FILE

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
# Made by `just name-model`. Without it, vaults look for names with rules only.
NAME_MODEL: Final = Path(
    os.environ.get("NAME_MODEL_FOLDER") or Path.home() / ".cache" / "blackglass" / "name-model"
)
# The vault listens on PORT, so the clue model takes the next one.
CLUE_PORT: Final = "8081"
SPRITE_HOME: Final = "/home/sprite"
# Starts the clue model, then the vault. The model loads while the employee reads the review page.
_START: Final = f"""#!/bin/sh
set -eu
cd {SPRITE_HOME}
if [ -f {MODEL_FILE} ]; then
  ./llama-{LLAMA_BUILD}/llama-server --model {MODEL_FILE} --host 127.0.0.1 --port {CLUE_PORT} \\
    -c 8192 >/dev/null 2>&1 &
  # Up to 50 seconds, so that the first clue check can use it. Then the vault starts anyway.
  for _ in $(seq 50); do
    curl -fs http://127.0.0.1:{CLUE_PORT}/health >/dev/null 2>&1 && break
    sleep 1
  done
fi
export VAULT_CLUE_PORT={CLUE_PORT}
if [ -d {HOME}/name-model ]; then export VAULT_NAMES_MODEL_FOLDER={HOME}/name-model; fi
exec "$@"
"""
# The longest a deployment can work without a new `up`.
_TOKEN_SECONDS: Final = 7 * 24 * 60 * 60
_DELETE_ROUNDS: Final = 60
# Small enough to upload before the Sprites API times out.
_PIECE_BYTES: Final = 32 * 1024 * 1024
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
    def __init__(self, api: Sprites, clock: Clock) -> None:
        self._api = api
        self._clock = clock

    def sprites(self) -> dict[str, str]:
        """The status of everything of ours, vaults included."""
        found = {str(s.get("name")): str(s.get("status")) for s in self._api.list_sprites("bg-")}
        return {n: s for n, s in sorted(found.items()) if n == BROKER or n.startswith(VAULTS)}

    def down(self) -> None:
        """Delete it all, and return only once none is left.

        One Sprite that cannot be deleted does not save the others.
        """
        problem = ""
        for _ in range(_DELETE_ROUNDS):
            left = self.sprites()
            if not left:
                # Last, because vaults without it cannot be opened, but still cost money.
                self._api.delete_grant(GRANT, SERVICE)
                return
            # The broker goes first, because it could still start a vault.
            for name in [BROKER] if BROKER in left else left:
                if left[name] == "deleting":
                    continue
                try:
                    self._api.delete_sprite(name)
                except ApiError as error:
                    problem = f" Its last answer: {error}."
            self._clock.sleep(2)
        left = ", ".join(self.sprites())
        raise SystemExit(
            f"NOT deleted, and still costing money: {left}.{problem} Run `down` again, or delete "
            "them in the Fly.io dashboard."
        )

    def _install(self, name: str, folder: Path) -> None:
        self._api.exec(name, ["mkdir", "-p", HOME])
        files = [str(path) for path in sorted(folder.iterdir())]
        run("flyctl", "sprites", "file", "push", "--sprite", name, *files, f"{HOME}/")
        result = self._api.exec(name, ["sh", "-c", _INSTALL], 300)
        if result.exit_status:
            raise SystemExit(f"Installing on {name} failed: {result.stderr[-1500:]}")

    def make_template(self, *, models: bool) -> None:
        print("building the vault template", flush=True)
        # The clue model needs about 3 GB of memory while it runs.
        ram = 6 if models else 2
        config = {"idle_timeout_ms": 40 * 60 * 1000, "max_cpus": 4, "max_ram_gb": ram}
        self._api.create_sprite({"name": TEMPLATE, "labels": [LABEL], "config": config})
        with tempfile.TemporaryDirectory() as folder:
            build("vault", Path(folder))
            # Run with /bin/sh: an uploaded file is not executable.
            (Path(folder) / "start.sh").write_text(_START)
            self._install(TEMPLATE, Path(folder))
        if models:
            self._install_models()
        self._api.checkpoint(TEMPLATE, "v1")
        # After the install, which needs the internet. Every copy gets these rules.
        self._api.set_rules(TEMPLATE, DENY_ALL)
        if not denies_all(self._api.get_rules(TEMPLATE)):
            raise SystemExit("The template is not sealed.")
        self._api.stop(TEMPLATE)
        # Lets browsers open vaults. Nothing may ever have a vault as its source.
        self._api.create_grant(GRANT, SERVICE, "sprite_public_internet", LABEL)

    def _install_models(self) -> None:
        """Install both models while the template still has the internet. The clue model is 3 GB."""
        if NAME_MODEL.is_dir():
            print("copying the name model", flush=True)
            self._push_large(NAME_MODEL, f"{HOME}/name-model")
        else:
            print(f"No name model at {NAME_MODEL}: run `just name-model` for it.", flush=True)
        for script, what in ((INSTALL_LLAMA, "llama.cpp"), (INSTALL_MODEL, "the clue model")):
            print(f"installing {what}", flush=True)
            result = self._api.exec(TEMPLATE, ["sh", "-c", script], 600)
            if result.exit_status:
                raise SystemExit(f"Installing {what} failed: {result.stderr[-1500:]}")

    def _push_large(self, folder: Path, target: str) -> None:
        """Copy a folder in pieces, because one upload of a few hundred MB times out."""
        with tempfile.TemporaryDirectory() as pieces:
            joins: list[str] = []
            for path in sorted(folder.iterdir()):
                data = path.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                names: list[str] = []
                for number, start in enumerate(range(0, len(data), _PIECE_BYTES)):
                    name = f"{path.name}.{number:04d}"
                    (Path(pieces) / name).write_bytes(data[start : start + _PIECE_BYTES])
                    names.append(name)
                part_list = " ".join(names)
                joins.append(
                    f"cat {part_list} > {target}/{path.name} && rm {part_list} && "
                    f"echo '{digest}  {target}/{path.name}' | sha256sum -c --quiet"
                )
            self._api.exec(TEMPLATE, ["mkdir", "-p", f"{target}/.pieces"])
            for piece in sorted(Path(pieces).iterdir()):
                run(
                    "flyctl",
                    "sprites",
                    "file",
                    "push",
                    "--sprite",
                    TEMPLATE,
                    str(piece),
                    f"{target}/.pieces/",
                )
            script = (
                f"set -eu\ncd {target}/.pieces\n" + "\n".join(joins) + f"\nrmdir {target}/.pieces\n"
            )
            result = self._api.exec(TEMPLATE, ["sh", "-c", script], 300)
            if result.exit_status:
                raise SystemExit(f"Joining {folder.name} failed: {result.stderr[-1500:]}")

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
            "BROKER_VAULTS_SERVICE_ARGV": json.dumps(
                ["/bin/sh", f"{HOME}/start.sh", *serve("vault")]
            ),
            "BROKER_DEMO_ENABLED": "true",
            # docs/fly-checks.md: vaults are sealed.
            "BROKER_DEMO_UPLOAD_ENABLED": "true",
            "BROKER_DEMO_ANSWER_FILE": f"{HOME}/answer.txt",
        }
        with tempfile.TemporaryDirectory() as folder:
            build("broker", Path(folder))
            # John Smith is left off the public list, so the name model must find him itself.
            terms = (ROOT / "demo" / "company_terms_public.json").read_bytes()
            (Path(folder) / "company_terms.json").write_bytes(terms)
            (Path(folder) / "answer.txt").write_bytes((ROOT / "demo" / "answer.txt").read_bytes())
            self._install(BROKER, Path(folder))
        process = {"argv": serve("broker"), "env": settings}
        endpoint = {"port": int(PORT), "protocol": "http"}
        definition: Json = {"endpoint": endpoint, "process": process, "restart": "always"}
        self._api.put_service(BROKER, SERVICE, definition)
        self._api.start(BROKER)
        LOGIN_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOGIN_FILE.touch(mode=0o600)
        LOGIN_FILE.chmod(0o600)  # an old file keeps its own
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


def box_settings() -> tuple[str, str]:
    """The Box connector's address and folder. Without them only uploads work, so ask for that."""
    box_url = os.environ.get("BROKER_BOX_API_URL", "").strip()
    folder = os.environ.get("BROKER_BOX_FOLDER_ID", "").strip()
    if box_url and folder:
        return box_url, folder
    if os.environ.get("NO_BOX") == "1":
        print("NO_BOX=1: no Box connector. Uploads work, the sample button and MCP fetches do not.")
        return "https://box.invalid", "0"
    sys.exit(
        "Set BROKER_BOX_API_URL and BROKER_BOX_FOLDER_ID first, or the broker starts but cannot"
        " fetch any document. For a demo with uploads only, set NO_BOX=1. See docs/deploy.md."
    )


def main(action: str) -> None:
    token = os.environ.get("SPRITES_TOKEN")
    if not token:
        sys.exit("Set SPRITES_TOKEN first. See docs/deploy.md.")
    # flyctl reads this one.
    os.environ["SPRITE_TOKEN"] = token
    with httpx2.Client() as http:
        deployment = Deployment(Sprites(http, token, Redactor(), time), time)
        try:
            if action == "up":
                box_url, folder = box_settings()
                deployment.down()
                deployment.make_template(models=os.environ.get("NO_MODELS") != "1")
                url = deployment.make_broker(box_url, folder)
                wait_until_up(url)
                print(f"\nThe demo is at {url}\nThe employee's login is in {LOGIN_FILE}")
            elif action == "down":
                deployment.down()
            print("On Fly.io now:", ", ".join(deployment.sprites()) or "nothing of ours")
        except ApiError as error:
            sys.exit(f"Fly.io refused: {error}")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("up", "down", "status"):
        sys.exit("usage: deploy.py up|down|status")
    main(sys.argv[1])
