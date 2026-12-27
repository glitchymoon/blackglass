"""A stand-in for the Sprites API and Sprite URLs, behaving as docs/fly-checks.md says."""

import copy
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx2

from fly.bench import DENY_ALL, PAGE_MARK, PROBE, SPEED
from fly.cli import main
from fly.run import PREFIX

# Shaped like a real organization token, so redaction is tested on the real shape.
ORG_KEY = "fm2_not_a_real_key"
NET_ATTEMPTS = ("tcp", "address", "web", "dns", "public_dns")

Request = httpx2.Request
Response = httpx2.Response
Sprite = dict[str, Any]


def checkpointed(data: str) -> Response:
    """The answer to a checkpoint, as Fly.io really gives it."""
    lines = [{"type": "info", "data": data}, {"type": "complete", "data": "checkpoint created"}]
    return Response(200, text="\n".join(map(json.dumps, lines)))


def wanted_inside(request: Request) -> str:
    """The name of the Sprite that a command run inside a copy tries to create."""
    command_line = json.loads(request.content)["argv"][2]
    return json.loads(command_line.split("'")[1])["id"]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now


@dataclass
class StandIn:
    clock: FakeClock = field(default_factory=FakeClock)
    sprites: dict[str, Sprite] = field(default_factory=dict[str, Sprite])
    grants: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    # Each narrowed token and the limits it was given.
    children: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    requests: list[Request] = field(default_factory=list[Request])
    deleted: list[str] = field(default_factory=list[str])
    created: list[str] = field(default_factory=list[str])
    peak: int = 0

    # Knobs for how the platform behaves.
    dead_attempts: set[str] = field(default_factory=set[str])
    leaks: set[str] = field(default_factory=set[str])
    forks_inherit_rules: bool = True
    keeps_memory: bool = True
    connectors: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    org_connectors: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    unclear: set[str] = field(default_factory=set[str])
    model_finished: bool = True
    idle_status: str = ""
    keeps_prefix: bool = True
    lists_all: bool = False
    wake_seconds: float = 0
    clock_error: float = 0
    child_lacks: set[str] = field(default_factory=set[str])
    answer_seconds: float = 12.5
    hook: Callable[[Request], Response | None] | None = None

    def add(self, name: str, **fields: Any) -> Sprite:
        sprite: Sprite = {
            "name": name,
            "labels": [],
            "rules": [],
            "services": {},
            "config": {},
            "url_auth": "sprite",
            "status": "running",
            "used_at": self.clock.now,
            "start_id": 0,
        }
        sprite.update(fields)
        self.sprites[name] = sprite
        self.peak = max(self.peak, len(self.sprites))
        return sprite

    def handle(self, request: Request) -> Response:
        self.requests.append(request)
        if self.hook and (answer := self.hook(request)):
            return answer
        if request.url.host.endswith("sprites.app"):
            return self.visit(request)
        return self.api(request)

    def error(self, status: int, code: str, message: str) -> Response:
        return Response(status, json={"error": {"code": code, "message": message}})

    def api(self, request: Request) -> Response:
        method, path = request.method, request.url.path.removeprefix("/v1")
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        given = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if given != ORG_KEY and given not in self.children:
            return self.error(401, "unauthorized", f"bad token {given}")
        assert request.headers["Sprites-Api-Version"] == "2026-12-01"
        parts = path.strip("/").split("/")
        if given in self.children and (refused := self.refusal(given, method, parts, body)):
            return self.error(403, "forbidden", f"token does not allow this request: {refused}")

        if parts == ["tokens", "attenuate"]:
            child = f"fm2_standInChild{len(self.children)}"
            self.children[child] = body
            return Response(200, json={"token": child})
        if parts == ["oauth", "connections"]:
            return Response(200, json={"connections": self.org_connectors})
        if parts[0] == "service-grants":
            if method == "GET":
                return Response(200, json={"data": list(self.grants.values())})
            if method == "POST":
                if body["id"] in self.grants:
                    error = {"code": "already_exists", "message": "that grant exists"}
                    return Response(200, json={"type": "error", "error": error})
                self.grants[body["id"]] = body
                return Response(200, json={"type": "service_grant"} | body)
            if self.grants.pop(parts[2], None):
                return Response(200, json={"type": "service_grant_deleted"})
            error = {"code": "not_found", "message": "no such grant"}
            return Response(200, json={"type": "error", "error": error})
        if parts == ["sprites"]:
            if method == "POST":
                return self.create(body)
            prefix = request.url.params.get("prefix", "")
            if given in self.children and self.keeps_prefix and not self.lists_all:
                assert self.children[given]["name_prefix"].startswith(PREFIX)
                held = self.children[given]["name_prefix"]
            else:
                held = ""
            found = [
                self.public(s)
                for n, s in self.sprites.items()
                if n.startswith(prefix) and n.startswith(held)
            ]
            return Response(200, json={"sprites": found, "has_more": False})
        sprite = self.sprites.get(parts[1])
        if sprite is None:
            return self.not_found()
        return self.one(method, sprite, parts[2:], body)

    def refusal(self, token: str, method: str, parts: list[str], body: dict[str, Any]) -> str:
        """What a narrowed token may not do, or nothing."""
        limits = self.children[token]
        if parts == ["sprites"]:
            return "" if "read" not in self.child_lacks else "read"
        action = self.action_needed(method, parts)
        name = parts[1] if len(parts) > 1 else ""
        if self.keeps_prefix and not name.startswith(limits["name_prefix"]):
            return "sprite_name_prefix"
        allowed = limits["sprites"].get(name, limits["sprites"]["*"])
        if action not in allowed or action in self.child_lacks:
            return action
        if action == "fork" and "create" not in limits["sprites"]["*"]:
            return "create"
        return ""

    def action_needed(self, method: str, parts: list[str]) -> str:
        if parts[0] != "sprites" or len(parts) < 2:
            return "org_admin"
        rest = "/".join(parts[2:])
        if rest == "":
            return {"GET": "read", "DELETE": "destroy"}.get(method, "org_admin")
        if rest == "fork":
            return "fork"
        if rest == "start":
            return "start"
        if rest.startswith("services"):
            return "read" if method == "GET" else "services"
        if rest == "policy/network":
            return "read" if method == "GET" else "update"
        return "exec"

    def not_found(self) -> Response:
        return self.error(404, "not_found", "no such thing")

    def create(self, body: dict[str, Any]) -> Response:
        name = body["name"]
        if name in self.sprites:
            return self.error(409, "already_exists", "a Sprite with that name exists")
        self.created.append(name)
        sprite = self.add(name, labels=body.get("labels", []), services=body.get("services", {}))
        return Response(201, json=self.public(sprite))

    def public(self, sprite: Sprite) -> Sprite:
        name = sprite["name"]
        return {
            "name": name,
            "status": sprite["status"],
            "labels": sprite["labels"],
            "backend": "sprites_2",
            "url": f"https://{name}-abc12.sprites.app/",
        }

    def idle(self, sprite: Sprite) -> None:
        limit = sprite["config"].get("idle_timeout_ms", 30_000) / 1000
        if sprite["status"] == "running" and self.clock.now - sprite["used_at"] > limit:
            sprite["status"] = self.idle_status or ("suspended" if self.keeps_memory else "warm")

    def wake(self, sprite: Sprite) -> None:
        self.idle(sprite)
        if sprite["status"] != "running":
            self.clock.now += self.wake_seconds
        if sprite["status"] in ("warm", "error"):
            sprite["start_id"] += 1
        sprite["status"] = "running"
        sprite["used_at"] = self.clock.now

    def one(self, method: str, sprite: Sprite, rest: list[str], body: dict[str, Any]) -> Response:
        route = "/".join(rest)
        name = sprite["name"]
        if route == "":
            if method == "DELETE":
                self.deleted.append(name)
                del self.sprites[name]
                return Response(204)
            if method == "PUT":
                self.wake(sprite)
                sprite["config"] |= body.get("config", {})
                sprite["url_auth"] = body.get("url_settings", {}).get("auth", sprite["url_auth"])
            self.idle(sprite)
            return Response(200, json=self.public(sprite))
        if route == "checkpoint":
            return checkpointed("  ID: v1")
        if route == "fork":
            new = body["new_sprite_name"]
            self.created.append(new)
            self.add(
                new,
                labels=list(sprite["labels"]),
                rules=copy.deepcopy(sprite["rules"]) if self.forks_inherit_rules else [],
                services=copy.deepcopy(sprite["services"]),
                status="cold",
            )
            return Response(200, text='{"type": "fork"}\n')
        if route == "policy/network":
            if method == "GET":
                return Response(200, json={"rules": sprite["rules"]})
            sprite["rules"] = body.get("rules", [])
            return Response(200, json={"rules": sprite["rules"]})
        if route == "start":
            self.wake(sprite)
            return Response(200, text='{"type": "sprite_status"}\n{"type": "vm"}\n')
        if route.startswith("services/"):
            if method == "PUT":
                sprite["services"][rest[1]] = body
                return Response(200, json={"name": name})
            long_url = f"https://http--{name}--default--org.sprites.app/"
            data = {"runtime": {"ready": True}, "public_url": long_url}
            return Response(200, json={"data": data})
        if route == "discovery":
            matching = [
                grant
                for grant in self.grants.values()
                if set(grant["source"]["labels_all"]) <= set(sprite["labels"])
            ]
            return Response(200, json={"data": {"service_grants": matching}})
        return self.run_command(sprite, body["argv"])

    def run_command(self, sprite: Sprite, argv: list[str]) -> Response:
        self.wake(sprite)
        stdout = ""
        if argv[0] == "sh" and "policy network" in argv[2]:
            stdout = "403 network_policy_read_only"
        elif argv[0] == "sh" and "sprite create" in argv[2]:
            stdout = "Error: 403 forbidden"
        elif argv[0] == "python3" and argv[2] == PROBE:
            stdout = json.dumps(self.probe(sprite, argv[3], argv[4:]))
        elif argv[0] == "python3" and argv[2] == SPEED:
            stdout = json.dumps(
                {
                    "load_seconds": 9.0,
                    "answer_seconds": self.answer_seconds,
                    "prompt_tokens": 800,
                    "answer_tokens": 90,
                    "finish": "stop" if self.model_finished else "length",
                    "answered": self.model_finished,
                    "cpus": 8,
                    "avx512": True,
                }
            )
        events = [
            {"type": "exec_status"},
            {"type": "exec", "exit_status": 0, "stdout": stdout + "\n", "stderr": ""},
        ]
        return Response(200, text="".join(json.dumps(event) + "\n" for event in events))

    def probe(self, sprite: Sprite, mode: str, arguments: list[str]) -> dict[str, Any]:
        sealed = sprite["rules"] == DENY_ALL
        if mode == "net":
            return {
                name: {
                    "unclear": sealed and name in self.unclear,
                    "reached": name in self.leaks if sealed else name not in self.dead_attempts,
                    "detail": "detail",
                }
                for name in NET_ATTEMPTS
            }
        if mode == "get":
            if "gateway" in arguments[0]:
                listed = self.connectors if sealed else []
                return {"status": 200, "body": json.dumps({"connections": listed})}
            target = arguments[0].split("//http--")[1].split(".")[0]
            allowed = any(
                set(grant["source"]["labels_all"]) <= set(sprite["labels"])
                and set(grant["target"]["labels_all"]) <= set(self.sprites[target]["labels"])
                for grant in self.grants.values()
            )
            return {"status": 200, "body": PAGE_MARK} if allowed else {"status": None, "body": ""}
        env = sprite["services"]["http"]["process"].get("env", {})
        secret = env.get("VAULT_BROKER_TOKEN")
        return {
            "start_id": f"{sprite['name']}-{sprite['start_id']}",
            "now": self.clock.now + self.clock_error,
            "largest_wall_gap": 100.0,
            "largest_monotonic_gap": 2.0,
            "token_sha256": hashlib.sha256(secret.encode()).hexdigest() if secret else None,
        }

    def visit(self, request: Request) -> Response:
        host = request.url.host
        long_address = host.startswith("http--")
        for name, sprite in self.sprites.items():
            if long_address and host.startswith(f"http--{name}--"):
                open_to_all = any(
                    "sprite_public_internet" in grant["source"]["labels_all"]
                    and set(grant["target"]["labels_all"]) <= set(sprite["labels"])
                    for grant in self.grants.values()
                )
                break
            if not long_address and host.startswith(f"{name}-"):
                open_to_all = sprite["url_auth"] == "public"
                break
        else:
            return Response(404)
        if not open_to_all:
            return Response(302, headers={"Location": "https://fly.io/sign-in"})
        if request.method == "GET":
            return Response(200, text=PAGE_MARK)
        note = parse_qs(request.content.decode())["note"][0]
        given = request.headers.get("Authorization", "")
        bearer = hashlib.sha256(given.encode()).hexdigest() if given else "none"
        return Response(200, text=f"received note={note} bearer={bearer}")


@dataclass
class Outcome:
    code: int
    lines: list[str]

    @property
    def output(self) -> str:
        return "\n".join(self.lines)

    def verdicts(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for line in self.lines:
            verdict, _, rest = line.partition(" ")
            if verdict in {"PASS", "FAIL", "UNKNOWN"}:
                found[rest.strip().split(":")[0]] = verdict
        return found


def command(
    standin: StandIn,
    *arguments: str,
    answer: str | BaseException = "y",
    key: str = ORG_KEY,
    show: Callable[[str], None] | None = None,
) -> Outcome:
    """Run the real command line against the stand-in."""
    lines: list[str] = []

    def ask(question: str) -> str:
        lines.append(question)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    transport = httpx2.MockTransport(standin.handle)
    with httpx2.Client(transport=transport) as http, httpx2.Client(transport=transport) as public:
        code = main(
            arguments,
            environment={"SPRITES_TOKEN": key},
            http=http,
            public=public,
            clock=standin.clock,
            ask=ask,
            show=show or lines.append,
        )
    return Outcome(code, lines)
