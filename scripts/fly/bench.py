"""What the checks share: results, the template Sprite and copies of it."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx2

from .api import ApiError, Clock, Json, Redactor, Sprites
from .run import Run

HERE = Path(__file__).parent
SERVER = (HERE / "inside" / "server.py").read_text()
PROBE = (HERE / "inside" / "probe.py").read_text()
SPEED = (HERE / "inside" / "speed.py").read_text()

# What part 6 gives real vaults. See docs/fly-checks.md.
VAULT_LABEL = "blackglass-vault"
NAMESPACE = "bg-v-"
TEMPLATE = f"{NAMESPACE}template"
VAULT_PREFIX = f"{NAMESPACE}s-"
DENY_ALL: list[Json] = [{"domain": "*", "action": "deny"}]
PORT = 8080
SERVICE: Json = {
    "endpoint": {"port": PORT, "protocol": "http"},
    "process": {"argv": ["python3", "-c", SERVER]},
    "restart": "always",
}
PAGE_MARK = "<h1>blackglass-check</h1>"
GATEWAY_URL = "http://sprite.internal/v1/gateway/list"

Verdict = Literal["PASS", "FAIL", "UNKNOWN"]


@dataclass(frozen=True)
class Result:
    name: str
    verdict: Verdict
    reason: str


@dataclass(frozen=True)
class Template:
    name: str
    # What the probe said before any rules: the control for later blocks.
    control: Json


class Bench:
    """The Sprites the checks share: one template, and at most one copy of it."""

    def __init__(
        self,
        run: Run,
        api: Sprites,
        public: httpx2.Client,
        clock: Clock,
        redact: Redactor,
        connect: Callable[[str], Sprites],
        say: Callable[[str], None],
    ) -> None:
        self.run = run
        self.api = api
        self.public = public
        self.clock = clock
        self.redact = redact
        self.connect = connect
        self.say = say
        self.results: list[Result] = []
        self._template: Template | None = None
        self._template_error: Exception | None = None
        self._copy: str | None = None

    def report(self, name: str, verdict: Verdict, reason: str) -> None:
        result = Result(name, verdict, self.redact(" ".join(reason.split())))
        self.results.append(result)
        self.say(f"{result.verdict:<7} {result.name}: {result.reason}")

    def inside(self, sprite: str, script: str, *arguments: str, seconds: int = 90) -> Json:
        """Run one of the inside scripts and return the JSON it printed last."""
        done = self.api.exec(sprite, ["python3", "-c", script, *arguments], seconds)
        lines = done.stdout.strip().splitlines()
        if done.exit_status != 0 or not lines:
            raise ApiError(
                None,
                "script_failed",
                f"exit {done.exit_status} in {sprite}: {done.stderr.strip()[-400:]}",
            )
        return json.loads(lines[-1])

    def wait_ready(self, sprite: str, api: Sprites | None = None) -> None:
        for _ in range(90):
            if (api or self.api).get_service(sprite, "http").get("runtime", {}).get("ready"):
                return
            self.clock.sleep(1)
        raise ApiError(None, "not_ready", f"the page in {sprite} never started listening")

    def template(self) -> Template:
        """Build the template once: a page, then the control probe, then the rules."""
        if self._template_error:
            raise self._template_error
        if self._template:
            return self._template
        try:
            name = self.run.create(
                "tpl", {"labels": [self.run.label], "services": {"http": SERVICE}}
            )
            self.wait_ready(name)
            control = self.inside(name, PROBE, "net")
            self.api.checkpoint(name, "v1")
            self.api.set_rules(name, DENY_ALL)
        except Exception as error:
            self._template_error = error
            raise
        self._template = Template(name, control)
        return self._template

    def copy(self) -> str:
        """Fork a fresh copy of the template, dropping the previous one first."""
        template = self.template()
        self.drop_copy()
        return self.fork_copy(template.name)

    def fork_copy(self, source: str, api: Sprites | None = None) -> str:
        # Noted first, so that a fork that fails half-way is still dropped.
        self._copy = self.run.name("copy")
        self.run.fork(source, "v1", "copy", api)
        return self._copy

    def drop_copy(self, api: Sprites | None = None) -> None:
        # A fork that was refused or never sent holds nothing.
        if self._copy and self.run.holds(self._copy):
            self.run.destroy(self._copy, api)
        self._copy = None

    def release(self) -> None:
        """Destroy the shared Sprites, for a check that needs the room."""
        self.drop_copy()
        self.drop_template()

    def drop_template(self) -> None:
        # Also a template that failed half-way, which still takes its place.
        template = self.run.name("tpl")
        if self.run.holds(template):
            self.run.destroy(template)
        self._template = None


def sealed_copy(bench: Bench) -> tuple[str, bool]:
    """A started copy, and whether it arrived with the deny-everything rules."""
    copy = bench.copy()
    rules = bench.api.get_rules(copy)
    bench.api.start(copy)
    bench.wait_ready(copy)
    return copy, denies_all(rules)


def denies_all(rules: list[Json]) -> bool:
    return [(rule.get("domain"), rule.get("action")) for rule in rules] == [("*", "deny")]
