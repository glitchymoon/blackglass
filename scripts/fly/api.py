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
# The longest wait for one answer during cleanup.
HURRY_SECONDS = 15
# The line that ends a stream when the work was really done.
STARTED = {"sprite_resumed", "vm"}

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

    @property
    def certain(self) -> bool:
        """Whether the request surely changed nothing, rather than losing track of it."""
        # 408 says that waiting ended, not what became of the request.
        return self.status is not None and 400 <= self.status < 500 and self.status != 408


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


def retry_after(header: str) -> int:
    """Seconds to wait. The header can also be a date, which is treated as missing."""
    return min(int(header), 60) if header.isdecimal() else 5


class Sprites:
    def __init__(self, http: httpx2.Client, token: str, redact: Redactor, clock: Clock) -> None:
        redact.add(token)
        self._http = http
        self._headers = {"Authorization": f"Bearer {token}", **VERSION_HEADERS}
        self._redact = redact
        self._clock = clock
        self._give_up_at: float | None = None

    def hurry(self, seconds: float) -> float:
        """Finish or fail every request from now on within these seconds. Returns their end."""
        self._give_up_at = self._clock.monotonic() + seconds
        return self._give_up_at

    def _time_left(self) -> float:
        if self._give_up_at is None:
            return float("inf")
        return self._give_up_at - self._clock.monotonic()

    def _error(self, status: int | None, body: Json) -> ApiError:
        detail = body.get("error")
        if isinstance(detail, dict):
            code, message = cast("Json", detail).get("code"), cast("Json", detail).get("message")
        else:
            code, message = body.get("code"), detail or body.get("message")
        return ApiError(
            status,
            self._redact(str(code or "error")),
            self._redact(str(message or "no message")),
        )

    def call(
        self,
        method: str,
        path: str,
        *,
        body: Json | None = None,
        params: dict[str, str] | None = None,
        timeout: float = 120,
        ends_with: set[str] | None = None,
    ) -> list[Json]:
        """Send one request, waiting and retrying when the API says it is busy.

        Raises:
            ApiError: for an error status, an error line in a stream, a stream that stops
                before one of the `ends_with` lines, or no usable answer.
        """
        for attempt in range(1, ATTEMPTS + 1):
            left = self._time_left()
            if left <= 0:
                raise ApiError(None, "no_time", "there was no time left to ask")
            if left < float("inf"):
                timeout = min(timeout, HURRY_SECONDS, left)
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
            if not 200 <= response.status_code < 300:
                failure = self._error(response.status_code, events[0] if events else {})
            else:
                for event in events:
                    if event.get("type") == "error":
                        failure = self._error(None, event)
            if failure is None and ends_with:
                last = str(events[-1].get("type")) if events else "nothing"
                if last not in ends_with:
                    failure = ApiError(None, "incomplete", f"the answer ended with {last}")
            if failure is None:
                if not events and method == "GET":
                    raise ApiError(None, "incomplete", "the answer was empty")
                return events
            busy = failure.status == 429 or failure.code in BUSY_CODES
            if not busy or attempt == ATTEMPTS:
                raise failure
            wait = retry_after(response.headers.get("Retry-After", ""))
            if wait >= self._time_left():
                raise failure
            self._clock.sleep(wait)
        raise AssertionError("unreachable: the last attempt returns or raises")

    def list_sprites(self, prefix: str = "") -> list[Json]:
        found: list[Json] = []
        params = {"max_results": "500"} | ({"prefix": prefix} if prefix else {})
        while True:
            page = self.call("GET", "/sprites", params=params)[0]
            sprites, token = page.get("sprites"), page.get("next_continuation_token")
            if not isinstance(sprites, list) or (page.get("has_more") and not token):
                raise ApiError(None, "incomplete", "the list of Sprites is not complete")
            found += cast("list[Json]", sprites)
            if not page.get("has_more"):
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
        self.call("POST", f"/sprites/{name}/start", timeout=300, ends_with=STARTED)

    def stop(self, name: str) -> None:
        self.call("POST", f"/sprites/{name}/stop", timeout=300)

    def checkpoint(self, name: str, checkpoint: str) -> None:
        body = {"id": checkpoint}
        path = f"/sprites/{name}/checkpoint"
        events = self.call("POST", path, body=body, timeout=600, ends_with={"complete"})
        # Progress lines are of the same type. Only the one that counts is "  ID: v1" and no more.
        if not any(str(event.get("data")).split() == ["ID:", checkpoint] for event in events):
            raise ApiError(None, "incomplete", "the answer did not name the checkpoint")

    def fork(self, source: str, checkpoint: str, name: str) -> None:
        body = {"id": checkpoint, "new_sprite_name": name}
        path = f"/sprites/{source}/fork"
        self.call("POST", path, body=body, timeout=600, ends_with={"fork"})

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

    def list_grants(self) -> list[Json]:
        found: list[Json] = []
        params: dict[str, str] = {}
        while True:
            page = self.call("GET", "/service-grants", params=params)[0]
            grants = page.get("data")
            if not isinstance(grants, list):
                raise ApiError(None, "incomplete", "the list of service grants is missing")
            found += cast("list[Json]", grants)
            token = cast("Json", page.get("pagination") or {}).get("next_page_token")
            if not token:
                return found
            params["page_token"] = str(token)

    def list_connectors(self) -> list[Json]:
        found = self.call("GET", "/oauth/connections")[0].get("connections")
        if not isinstance(found, list):
            raise ApiError(None, "incomplete", "the list of connectors is missing")
        return cast("list[Json]", found)

    def create_grant(self, grant: str, service: str, source: str, target: str) -> None:
        body = {
            "id": grant,
            "service_name": service,
            "source": {"labels_all": [source]},
            "target": {"labels_all": [target]},
        }
        self.call("POST", "/service-grants", body=body, ends_with={"service_grant"})

    def delete_grant(self, grant: str, service: str) -> bool:
        """Delete a grant, and say whether it was there."""
        try:
            path = f"/service-grants/{service}/{grant}"
            self.call("DELETE", path, ends_with={"service_grant_deleted"})
        except ApiError as error:
            if error.status != 404 and error.code != "not_found":
                raise
            return False
        return True

    def narrow_token(self, body: Json) -> str:
        """Return a weaker copy of this token. Fly.io stores nothing, so none can be left behind."""
        token = str(self.call("POST", "/tokens/attenuate", body=body)[0]["token"])
        self._redact.add(token)
        return token
