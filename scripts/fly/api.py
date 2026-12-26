"""The Sprites 2 API calls the checks use. Sources are linked in docs/fly-checks.md."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

import httpx2

BASE_URL = "https://api.sprites.dev"
# Without this header the API answers as Sprites 1, with different shapes.
VERSION_HEADERS = {"Sprites-Api-Version": "2026-12-01"}
TOKEN_SHAPE = re.compile(r"(fm\d_|FlyV1\s+)[\w+/=,.-]+")
BUSY_CODES = {"fork_source_busy", "name_being_deleted", "storage_busy"}
ATTEMPTS = 6

Json = dict[str, Any]


class Clock(Protocol):
    def sleep(self, seconds: float, /) -> None: ...

    def time(self) -> float: ...

    def monotonic(self) -> float: ...


class Redactor:
    """Blank out every known token, and anything shaped like one, before text is shown."""

    def __init__(self) -> None:
        self._secrets: set[str] = set()

    def add(self, secret: str) -> None:
        self._secrets.add(secret)

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "[token]")
        return TOKEN_SHAPE.sub("[token]", text)


class ApiError(Exception):
    def __init__(self, status: int | None, code: str, message: str) -> None:
        super().__init__(f"{status or 'stream'} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message

    @property
    def denied(self) -> bool:
        """Whether the token, not the request, was refused."""
        return self.status in (401, 403) or "does not allow" in self.message


@dataclass(frozen=True)
class ExecResult:
    exit_status: int
    stdout: str
    stderr: str


def parse_events(text: str) -> list[Json]:
    """Read a JSON body, or a stream with one JSON object on each line."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return cast("list[Json]", value) if isinstance(value, list) else [cast("Json", value)]


class Sprites:
    def __init__(self, http: httpx2.Client, token: str, redact: Redactor, clock: Clock) -> None:
        redact.add(token)
        self._http = http
        self._headers = {"Authorization": f"Bearer {token}", **VERSION_HEADERS}
        self._redact = redact
        self._clock = clock

    def _error(self, status: int | None, body: Json) -> ApiError:
        detail = body.get("error")
        if isinstance(detail, dict):
            code, message = cast("Json", detail).get("code"), cast("Json", detail).get("message")
        else:
            code, message = body.get("code"), detail or body.get("message")
        return ApiError(status, str(code or "error"), self._redact(str(message or "no message")))

    def call(
        self,
        method: str,
        path: str,
        *,
        body: Json | None = None,
        params: dict[str, str] | None = None,
        timeout: float = 120,
    ) -> list[Json]:
        """Send one request, waiting and retrying when the API says it is busy.

        Raises:
            ApiError: for an error status, an error line in a stream, or no usable answer.
        """
        for attempt in range(1, ATTEMPTS + 1):
            try:
                response = self._http.request(
                    method,
                    f"{BASE_URL}/v1{path}",
                    headers=self._headers,
                    json=body,
                    params=params,
                    timeout=timeout,
                )
            except httpx2.HTTPError as error:
                raise ApiError(None, "no_answer", type(error).__name__) from None
            try:
                events = parse_events(response.text) if response.text.strip() else []
            except ValueError:
                # A proxy's error page, not the API.
                raise ApiError(response.status_code, "unreadable", "not JSON") from None
            failure = None
            if response.status_code >= 400:
                failure = self._error(response.status_code, events[0] if events else {})
            else:
                for event in events:
                    if event.get("type") == "error":
                        failure = self._error(None, event)
            if failure is None:
                return events
            busy = failure.status == 429 or failure.code in BUSY_CODES
            if not busy or attempt == ATTEMPTS:
                raise failure
            self._clock.sleep(min(float(response.headers.get("Retry-After", "5")), 60))
        raise AssertionError("unreachable: the last attempt returns or raises")

    def list_sprites(self, prefix: str = "") -> list[Json]:
        found: list[Json] = []
        params = {"max_results": "500"} | ({"prefix": prefix} if prefix else {})
        while True:
            page = self.call("GET", "/sprites", params=params)[0]
            found += page.get("sprites", [])
            token = page.get("next_continuation_token")
            if not page.get("has_more") or not token:
                return found
            params["continuation_token"] = str(token)

    def create_sprite(self, body: Json) -> Json:
        return self.call("POST", "/sprites", body=body, timeout=600)[-1]

    def get_sprite(self, name: str) -> Json | None:
        try:
            return self.call("GET", f"/sprites/{name}")[0]
        except ApiError as error:
            if error.status == 404:
                return None
            raise

    def delete_sprite(self, name: str) -> None:
        try:
            self.call("DELETE", f"/sprites/{name}")
        except ApiError as error:
            if error.status != 404:
                raise

    def update_sprite(self, name: str, body: Json) -> None:
        self.call("PUT", f"/sprites/{name}", body=body)

    def start(self, name: str) -> None:
        self.call("POST", f"/sprites/{name}/start", timeout=300)

    def checkpoint(self, name: str, checkpoint: str) -> None:
        self.call("POST", f"/sprites/{name}/checkpoint", body={"id": checkpoint}, timeout=600)

    def fork(self, source: str, checkpoint: str, name: str) -> None:
        body = {"id": checkpoint, "new_sprite_name": name}
        self.call("POST", f"/sprites/{source}/fork", body=body, timeout=600)

    def get_rules(self, name: str) -> list[Json]:
        return self.call("GET", f"/sprites/{name}/policy/network")[0].get("rules") or []

    def set_rules(self, name: str, rules: list[Json]) -> None:
        self.call("POST", f"/sprites/{name}/policy/network", body={"rules": rules}, timeout=300)

    def remove_rules(self, name: str) -> None:
        self.call("DELETE", f"/sprites/{name}/policy/network", timeout=300)

    def exec(self, name: str, argv: Sequence[str], seconds: int = 60) -> ExecResult:
        body = {"argv": list(argv), "timeout_ms": seconds * 1000, "stream": False}
        events = self.call("POST", f"/sprites/{name}/exec", body=body, timeout=seconds + 60)
        for event in events:
            if event.get("type") == "exec":
                return ExecResult(
                    int(event.get("exit_status", -1)),
                    str(event.get("stdout", "")),
                    self._redact(str(event.get("stderr", ""))),
                )
        raise ApiError(None, "no_result", "the command ended without an exit status")

    def put_service(self, name: str, service: str, definition: Json) -> None:
        self.call("PUT", f"/sprites/{name}/services/{service}", body=definition)

    def get_service(self, name: str, service: str) -> Json:
        answer = self.call("GET", f"/sprites/{name}/services/{service}")[0]
        return answer.get("data", answer)

    def discovery(self, name: str) -> Json:
        answer = self.call("GET", f"/sprites/{name}/discovery")[0]
        return answer.get("data", answer)

    def create_grant(self, grant: str, service: str, source: str, target: str) -> None:
        body = {
            "id": grant,
            "service_name": service,
            "source": {"labels_all": [source]},
            "target": {"labels_all": [target]},
        }
        self.call("POST", "/service-grants", body=body)

    def delete_grant(self, grant: str, service: str) -> None:
        try:
            self.call("DELETE", f"/service-grants/{service}/{grant}")
        except ApiError as error:
            if error.status != 404:
                raise

    def mint_token(self, body: Json) -> tuple[str, str]:
        """Return the new child token and its ID. The token is redacted from then on."""
        answer = self.call("POST", "/tokens", body=body)[0]
        token = str(answer["token"])
        self._redact.add(token)
        return token, str(answer["id"])

    def revoke_token(self, token_id: str) -> None:
        self.call("DELETE", f"/tokens/{token_id}")
