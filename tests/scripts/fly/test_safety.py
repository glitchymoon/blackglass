"""What the scripts may create and delete, how they clean up, and what they print."""

import json
import signal
import sys
from collections.abc import Callable
from types import FrameType
from typing import Any

import httpx2
import pytest
from tests.scripts.fly.standin import ORG_KEY, Request, Response, StandIn, command

from fly.api import ApiError, Redactor, Sprites
from fly.bench import PROBE
from fly.cli import main
from fly.run import PREFIX, ForeignNameError, Run


def fails_when(matches: Callable[[Request], bool], failure: BaseException | Response, times: int):
    """A hook that lets `times` matching requests through, then raises or answers."""
    seen = 0

    def hook(request: Request) -> Response | None:
        nonlocal seen
        if not matches(request):
            return None
        seen += 1
        if seen <= times:
            return None
        if isinstance(failure, BaseException):
            raise failure
        return failure

    return hook


def is_probe(request: Request) -> bool:
    return request.url.path.endswith("/exec") and PROBE in json.loads(request.content)["argv"]


def is_fork(request: Request) -> bool:
    return request.url.path.endswith("/fork")


@pytest.mark.parametrize("answer", ["n", "", EOFError()])
def test_nothing_is_created_without_a_yes(answer: str | BaseException) -> None:
    standin = StandIn()

    outcome = command(standin, "all", answer=answer)

    assert "at most two at a time" in outcome.output
    assert outcome.lines[-1] == "Nothing created."
    assert {request.method for request in standin.requests} == {"GET"}
    assert outcome.code == 2


def test_a_failed_check_is_unknown_and_leaves_nothing() -> None:
    standin = StandIn()
    broken = Response(500, json={"error": "boom"})
    standin.hook = fails_when(is_fork, broken, times=0)

    outcome = command(standin, "all", "--yes")

    assert "PASS    sealed:" not in outcome.output
    assert outcome.verdicts()["sealed"] == "UNKNOWN"
    # The later checks still run.
    assert outcome.verdicts()["speed"] == "UNKNOWN"
    assert standin.sprites == {}
    assert outcome.code == 2


@pytest.mark.parametrize("after", [0, 1, 2, 3])
def test_an_interrupt_leaves_nothing(after: int) -> None:
    standin = StandIn()
    standin.hook = fails_when(is_probe, KeyboardInterrupt(), times=after)

    outcome = command(standin, "all", "--yes")

    assert outcome.code == 130
    assert standin.created
    assert standin.sprites == {}
    assert standin.grants == {}
    assert outcome.lines[-1] == "Nothing from this run is left."


@pytest.mark.parametrize("path", ["/fork", "/services/http", "/start"])
def test_a_check_that_fails_part_way_does_not_spoil_the_next_ones(path: str) -> None:
    standin = StandIn()
    failures = [Response(500, json={"error": "boom"})]

    def fail_once_in_lifecycle(request: Request) -> Response | None:
        # The lifecycle check is the first to mint a token; fail the next matching call.
        minted = bool(standin.children)
        if minted and failures and request.url.path.endswith(path) and request.method != "GET":
            return failures.pop()
        return None

    standin.hook = fail_once_in_lifecycle

    outcome = command(standin, "all", "--yes")

    assert outcome.verdicts()["sleep"] == "PASS"
    assert outcome.verdicts()["speed"] == "PASS"
    assert "more than 2 Sprites" not in outcome.output
    assert standin.sprites == {}
    assert standin.peak == 2


def test_a_template_that_fails_to_build_still_leaves_room_for_the_speed_check() -> None:
    standin = StandIn()
    standin.hook = fails_when(is_probe, Response(500, json={"error": "boom"}), times=0)

    outcome = command(standin, "all", "--yes")

    assert outcome.verdicts()["sealed"] == "UNKNOWN"
    assert outcome.verdicts()["speed"] == "PASS"
    assert standin.sprites == {}


def test_an_error_page_instead_of_json_is_reported_with_its_status() -> None:
    standin = StandIn(hook=lambda request: Response(502, text="<html>Bad gateway</html>"))

    outcome = command(standin, "all", "--yes")

    assert "502 unreadable" in outcome.output
    assert outcome.code == 2


def test_an_interrupt_while_a_public_grant_is_open_removes_it() -> None:
    standin = StandIn()
    standin.hook = fails_when(
        lambda r: r.url.host.startswith("http--") and r.method == "POST", KeyboardInterrupt(), 0
    )

    outcome = command(standin, "reachable", "--yes")

    assert outcome.code == 130
    assert standin.grants == {}
    assert standin.sprites == {}


def test_an_interrupt_during_a_create_still_deletes_the_sprite() -> None:
    standin = StandIn()

    def create_then_interrupt(request: Request) -> Response | None:
        if request.method == "POST" and request.url.path == "/v1/sprites":
            standin.api(request)
            raise KeyboardInterrupt
        return None

    standin.hook = create_then_interrupt

    command(standin, "sealed", "--yes")

    assert standin.sprites == {}
    assert standin.deleted == standin.created


def test_being_killed_cleans_up_like_ctrl_c() -> None:
    standin = StandIn()
    before = signal.getsignal(signal.SIGTERM)

    def terminate(request: Request) -> Response | None:
        if is_probe(request):
            signal.raise_signal(signal.SIGTERM)
        return None

    standin.hook = terminate

    outcome = command(standin, "sealed", "--yes")

    assert outcome.code == 130
    assert standin.sprites == {}
    assert signal.getsignal(signal.SIGTERM) == before


def test_what_cannot_be_deleted_is_named() -> None:
    standin = StandIn()
    standin.hook = fails_when(
        lambda r: r.method == "DELETE" and r.url.path.endswith("-tpl"),
        Response(500, json={"error": "stuck"}),
        times=0,
    )

    outcome = command(standin, "sealed", "--yes")

    assert any(line.startswith("NOT REMOVED: Sprite blackglass-check-") for line in outcome.lines)
    assert outcome.code == 1


def test_sprites_from_elsewhere_are_never_touched() -> None:
    standin = StandIn()
    others = ["my-app", f"{PREFIX}aaaaaa-tpl"]
    for name in others:
        standin.add(name)

    outcome = command(standin, "all", "--yes")

    assert set(standin.sprites) == set(others)
    assert set(standin.deleted) == set(standin.created)
    assert f"delete them yourself: {PREFIX}aaaaaa-tpl" in outcome.output
    touched = {r.url.path.split("/")[3] for r in standin.requests if "/sprites/" in r.url.path}
    assert not touched & set(others)


@pytest.mark.parametrize("name", ["my-app", f"{PREFIX}aaaaaa-tpl", ""])
def test_refuses_to_delete_a_name_this_run_did_not_create(name: str) -> None:
    standin = StandIn()
    standin.add(name)
    with httpx2.Client(transport=httpx2.MockTransport(standin.handle)) as http:
        api = Sprites(http, ORG_KEY, Redactor(), standin.clock)
        run = Run(api, standin.clock, "bbbbbb")

        with pytest.raises(ForeignNameError):
            run.destroy(name)

    assert standin.requests == []


def test_a_name_that_already_exists_is_not_ours_to_delete() -> None:
    standin = StandIn()
    standin.add(f"{PREFIX}bbbbbb-tpl")
    with httpx2.Client(transport=httpx2.MockTransport(standin.handle)) as http:
        api = Sprites(http, ORG_KEY, Redactor(), standin.clock)
        run = Run(api, standin.clock, "bbbbbb")

        with pytest.raises(ApiError, match="already_exists"):
            run.create("tpl", {})
        [left] = run.cleanup()
        assert "left alone" in left

    assert standin.deleted == []


def test_a_refused_create_does_not_make_the_name_ours() -> None:
    standin = StandIn()

    def taken_meanwhile(request: Request) -> Response | None:
        if request.method == "POST" and request.url.path == "/v1/sprites":
            standin.add(json.loads(request.content)["name"])
            return Response(403, json={"error": "not allowed"})
        return None

    standin.hook = taken_meanwhile

    command(standin, "sealed", "--yes")

    assert len(standin.sprites) == 1
    assert standin.deleted == []


def test_a_refused_fork_does_not_lose_track_of_a_copy_that_is_still_there() -> None:
    standin = StandIn()
    with httpx2.Client(transport=httpx2.MockTransport(standin.handle)) as http:
        run = Run(Sprites(http, ORG_KEY, Redactor(), standin.clock), standin.clock, "bbbbbb")
        name = run.create("copy", {})
        standin.hook = lambda r: Response(409, json={}) if r.method == "POST" else None

        with pytest.raises(ApiError):
            run.create("copy", {})

        assert run.holds(name)
        assert run.cleanup() == []

    assert standin.sprites == {}


@pytest.mark.parametrize("delay", [20, 70, 400])
def test_a_template_that_appears_late_keeps_its_place(delay: int) -> None:
    standin = StandIn()
    due: list[tuple[float, str]] = []

    def hook(request: Request) -> Response | None:
        if due and standin.clock.now >= due[0][0]:
            standin.add(due.pop()[1])
        if request.method == "POST" and request.url.path == "/v1/sprites" and not standin.created:
            name = json.loads(request.content)["name"]
            standin.created.append(name)
            due.append((standin.clock.now + delay, name))
            raise httpx2.ReadTimeout("slow", request=request)
        return None

    standin.hook = hook

    outcome = command(standin, "all", "--yes")

    assert standin.peak <= 2
    if due:
        assert "NOT REMOVED: Sprite" in outcome.output
    else:
        assert standin.sprites == {}
        assert outcome.lines[-1] == "Nothing from this run is left."


@pytest.mark.parametrize("late_by", [0, 20])
def test_a_sprite_that_stays_in_deletion_is_named(late_by: int) -> None:
    standin = StandIn()

    def hook(request: Request) -> Response | None:
        if request.method == "POST" and request.url.path == "/v1/sprites":
            standin.api(request)
            raise KeyboardInterrupt
        for sprite in standin.sprites.values():
            sprite["status"] = "deleting"
        if standin.sprites and standin.clock.now < start + late_by:
            return Response(404, json={}) if "/sprites/" in request.url.path else None
        return Response(204) if request.method == "DELETE" else None

    standin.hook = hook
    start = standin.clock.now

    outcome = command(standin, "sealed", "--yes")

    assert standin.sprites
    assert "still being deleted" in outcome.output
    assert "Nothing from this run is left." not in outcome.output
    assert standin.clock.now - start < 200


def test_a_grant_that_could_not_be_deleted_is_tried_again() -> None:
    standin = StandIn()
    failures = [Response(500, json={"error": "boom"})] * 3

    def hook(request: Request) -> Response | None:
        grant = request.url.path.startswith("/v1/service-grants/")
        return failures.pop() if grant and failures else None

    standin.hook = hook

    outcome = command(standin, "reachable", "--yes")

    assert standin.grants == {}
    assert outcome.lines[-1] == "Nothing from this run is left."


def test_a_grant_that_already_exists_is_not_ours_to_delete() -> None:
    standin = StandIn()
    standin.grants[f"{PREFIX}bbbbbb-public"] = {"id": "someone else's"}
    with httpx2.Client(transport=httpx2.MockTransport(standin.handle)) as http:
        run = Run(Sprites(http, ORG_KEY, Redactor(), standin.clock), standin.clock, "bbbbbb")

        with pytest.raises(ApiError, match="already_exists"):
            run.grant("public", "http", "a", "b")
        [left] = run.cleanup()
        assert "left alone" in left

    assert len(standin.grants) == 1


def late(standin: StandIn, path: str, seconds: float) -> None:
    """Make the platform finish one create long after it was cut off."""
    waiting: list[tuple[float, Request]] = []

    def hook(request: Request) -> Response | None:
        if waiting and standin.clock.now >= waiting[0][0]:
            standin.api(waiting.pop()[1])
        if request.method == "POST" and request.url.path == path:
            waiting.append((standin.clock.now + seconds, request))
            raise KeyboardInterrupt
        return None

    standin.hook = hook


@pytest.mark.parametrize("path", ["/v1/sprites", "/v1/service-grants"])
def test_something_that_appears_during_cleanup_is_removed(path: str) -> None:
    standin = StandIn()
    late(standin, path, seconds=20)

    outcome = command(standin, "reachable", "--yes")

    assert standin.created
    assert standin.sprites == {}
    assert standin.grants == {}
    assert outcome.lines[-1] == "Nothing from this run is left."


@pytest.mark.parametrize("path", ["/v1/sprites", "/v1/service-grants"])
def test_something_that_may_still_appear_is_named(path: str) -> None:
    standin = StandIn()
    late(standin, path, seconds=10_000)

    outcome = command(standin, "reachable", "--yes")

    assert "never confirmed creating it" in outcome.output
    assert "Nothing from this run is left." not in outcome.output


@pytest.mark.parametrize("delay", [20, 70, 100])
def test_a_sprite_the_copy_made_late_is_removed_and_kept_its_place(delay: int) -> None:
    standin = StandIn()
    due: list[tuple[float, str]] = []

    def hook(request: Request) -> Response | None:
        if due and standin.clock.now >= due[0][0]:
            name = due.pop()[1]
            standin.created.append(name)
            standin.add(name)
        if b"sprite create" in request.content:
            command_line = json.loads(request.content)["argv"][2]
            due.append((standin.clock.now + delay, command_line.split()[3]))
            raise httpx2.ReadTimeout("slow", request=request)
        return None

    standin.hook = hook

    outcome = command(standin, "all", "--yes")

    assert "separate/control" not in outcome.verdicts()
    assert standin.sprites == {}
    assert standin.peak == 2
    assert any(name.endswith("-x") for name in standin.deleted)
    assert outcome.lines[-1] == "Nothing from this run is left."


def test_a_grant_that_was_not_clearly_deleted_is_not_forgotten() -> None:
    standin = StandIn()
    standin.hook = lambda r: (
        Response(200)
        if r.method == "DELETE" and r.url.path.startswith("/v1/service-grants")
        else None
    )

    outcome = command(standin, "reachable", "--yes")

    assert "NOT REMOVED: service grant" in outcome.output
    assert outcome.code != 0


def test_a_token_in_an_error_code_is_not_printed() -> None:
    standin = StandIn()
    standin.hook = lambda r: Response(500, json={"error": {"code": ORG_KEY, "message": "x"}})

    outcome = command(standin, "all", "--yes")

    assert "[token]" in outcome.output
    assert ORG_KEY not in outcome.output


def test_a_list_that_is_not_complete_stops_the_run() -> None:
    standin = StandIn(hook=lambda request: Response(200, json={"has_more": True, "sprites": []}))

    outcome = command(standin, "all", "--yes")

    assert "nothing was created" in outcome.output
    assert standin.created == []


def test_waits_when_the_api_says_it_is_busy() -> None:
    standin = StandIn()
    limited = Response(429, headers={"Retry-After": "30"}, json={"error": "rate_limited"})
    answers = [limited, limited]
    standin.hook = lambda r: answers.pop() if is_fork(r) and answers else None
    started = standin.clock.now

    outcome = command(standin, "sealed", "--yes")

    assert outcome.verdicts()["sealed"] == "PASS"
    assert standin.clock.now - started >= 60


def test_no_token_is_ever_printed_or_sent_to_a_sprite_url() -> None:
    standin = StandIn()

    def echo_tokens(request: Request) -> Response | None:
        # An API that repeats credentials back in its errors, ours and any other.
        if is_probe(request) or is_fork(request):
            sent = request.headers["Authorization"]
            message = f"refused {sent} and FlyV1 fm2_somebodyElse"
            return Response(500, json={"error": message})
        return None

    standin.hook = echo_tokens

    outcome = command(standin, "all", "--yes")

    assert "[token]" in outcome.output
    assert "fm2_" not in outcome.output
    command(standin := StandIn(), "reachable", "--yes")
    visits = [r for r in standin.requests if r.url.host.endswith("sprites.app")]
    assert visits
    assert not any(ORG_KEY in str(r.headers) for r in visits)


def test_a_wrong_token_creates_nothing() -> None:
    standin = StandIn()

    outcome = command(standin, "all", "--yes", key="fm2_wrong")

    assert "nothing was created" in outcome.output
    assert "fm2_wrong" not in outcome.output
    assert standin.created == []
    assert outcome.code == 2


def test_a_missing_token_is_explained() -> None:
    standin = StandIn()

    outcome = command(standin, "all", "--yes", key="")

    assert "SPRITES_TOKEN" in outcome.output
    assert standin.requests == []


def running(standin: StandIn, http: httpx2.Client) -> Run:
    return Run(Sprites(http, ORG_KEY, Redactor(), standin.clock), standin.clock, "bbbbbb")


@pytest.mark.parametrize("number", [signal.SIGHUP, signal.SIGINT])
def test_a_closed_terminal_does_not_stop_cleanup(number: signal.Signals) -> None:
    standin = StandIn()
    closed = False

    def hang_up(request: Request) -> Response | None:
        nonlocal closed
        if is_probe(request) and not closed:
            closed = True
            signal.raise_signal(number)
        return None

    def show(text: str) -> None:
        if closed:
            raise OSError(5, "Input/output error")

    standin.hook = hang_up

    outcome = command(standin, "sealed", "--yes", show=show)

    assert outcome.code == 130
    assert standin.created
    assert standin.sprites == {}


@pytest.mark.parametrize("number", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM])
def test_a_second_signal_does_not_stop_cleanup(number: signal.Signals) -> None:
    standin = StandIn()

    def again(request: Request) -> Response | None:
        if is_probe(request) or request.method == "DELETE":
            signal.raise_signal(number)
        return None

    standin.hook = again

    assert command(standin, "sealed", "--yes").code == 130
    assert standin.created
    assert standin.sprites == {}


@pytest.mark.parametrize(
    "answer", ["hangs", Response(429, headers={"Retry-After": "60"}), Response(429)]
)
def test_cleanup_ends_in_time_and_names_what_it_has(answer: str | Response) -> None:
    standin = StandIn()
    started = 0.0

    def misbehave(request: Request) -> Response | None:
        nonlocal started
        if started:
            if isinstance(answer, Response):
                return answer
            standin.clock.now += request.extensions["timeout"]["read"]
            raise httpx2.ReadTimeout("slow", request=request)
        if is_probe(request) and len(standin.sprites) == 2:
            started = standin.clock.now
            raise KeyboardInterrupt
        return None

    standin.hook = misbehave

    outcome = command(standin, "sealed", "--yes")

    assert standin.clock.now - started < 330
    before = next(line for line in outcome.lines if line.startswith("Cleaning up"))
    for name in standin.sprites:
        assert name in before
        assert f"NOT REMOVED: Sprite {name}" in outcome.output


def test_a_slow_deletion_is_waited_for() -> None:
    standin = StandIn()
    gone_at: dict[str, float] = {}

    def slowly(request: Request) -> Response | None:
        for name, when in list(gone_at.items()):
            if standin.clock.now >= when and name in standin.sprites:
                del standin.sprites[name]
        name = request.url.path.split("/")[-1]
        if request.method == "DELETE" and name in standin.sprites:
            gone_at.setdefault(name, standin.clock.now + 90)
            standin.sprites[name]["status"] = "deleting"
            return Response(204)
        return None

    standin.hook = slowly

    outcome = command(standin, "sealed", "--yes")

    assert standin.sprites == {}
    assert outcome.lines[-1] == "Nothing from this run is left."


def test_one_not_found_does_not_make_a_sprite_disappear() -> None:
    standin = StandIn()
    with httpx2.Client(transport=httpx2.MockTransport(standin.handle)) as http:
        run = running(standin, http)
        run.create("tpl", {})
        standin.hook = lambda r: Response(404, json={}) if r.method == "GET" else None

        assert run.cleanup() == []

    assert standin.sprites == {}


def test_a_name_can_be_ours_after_an_unanswered_create() -> None:
    standin = StandIn()

    def answer_lost(request: Request) -> Response | None:
        if request.method == "POST":
            standin.api(request)
            raise httpx2.ReadTimeout("slow", request=request)
        return None

    with httpx2.Client(transport=httpx2.MockTransport(standin.handle)) as http:
        run = running(standin, http)
        standin.hook = answer_lost
        with pytest.raises(ApiError, match="no_answer"):
            run.create("tpl", {})
        standin.hook = None
        with pytest.raises(ApiError, match="already_exists"):
            run.create("tpl", {})

        assert run.cleanup() == []

    assert standin.sprites == {}


@pytest.mark.parametrize("failure", [httpx2.ReadTimeout("slow"), Response(408, json={})])
def test_every_unanswered_create_is_counted(failure: Exception | Response) -> None:
    standin = StandIn()
    standin.hook = fails_when(lambda r: r.method == "POST", failure, times=0)
    with httpx2.Client(transport=httpx2.MockTransport(standin.handle)) as http:
        run = running(standin, http)
        for _ in range(2):
            with pytest.raises(ApiError):
                run.create("tpl", {})
        standin.hook = None
        name = run.name("tpl")
        standin.add(name)
        assert run.destroy(name)

        # The other one may still appear.
        assert run.holds(name)
        [left] = run.cleanup()

    assert "never confirmed" in left


@pytest.mark.parametrize("answer", [Response(200), Response(429, headers={"Retry-After": "Thu"})])
def test_an_odd_answer_does_not_end_the_run(answer: Response) -> None:
    standin = StandIn()
    standin.hook = fails_when(
        lambda r: r.method == "GET" and r.url.path.endswith("-copy"), answer, times=0
    )

    outcome = command(standin, "all", "--yes")

    assert "speed" in outcome.verdicts()
    assert "NOT REMOVED: Sprite" in outcome.output


@pytest.mark.parametrize("line", ["Interrupted.", "Cleaning up", "Nothing from"])
@pytest.mark.parametrize("number", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM])
def test_more_signals_at_any_moment_do_not_stop_cleanup(line: str, number: signal.Signals) -> None:
    standin = StandIn()
    shown: list[str] = []

    def hang_up(request: Request) -> Response | None:
        if is_probe(request):
            signal.raise_signal(signal.SIGHUP)
        return None

    def show(text: str) -> None:
        shown.append(text)
        if text.startswith(line):
            signal.raise_signal(number)

    standin.hook = hang_up

    assert command(standin, "sealed", "--yes", show=show).code == 130
    assert any(text.startswith(line) for text in shown)
    assert standin.created
    assert standin.sprites == {}


def test_a_signal_storm_does_not_stop_cleanup() -> None:
    """Signals between any two lines of the command line's own code."""
    standin = StandIn()
    started = False

    def storm(frame: FrameType, event: str, _argument: object) -> Any:
        if frame.f_code is not main.__code__:
            return None
        if started and event == "line" and signal.getsignal(signal.SIGHUP) != before:
            signal.raise_signal(signal.SIGHUP)
        return storm

    def hang_up(request: Request) -> Response | None:
        nonlocal started
        if is_probe(request):
            started = True
            signal.raise_signal(signal.SIGHUP)
        return None

    standin.hook = hang_up
    original = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    before = signal.SIG_IGN
    tracing = sys.gettrace()
    sys.settrace(storm)
    try:
        code = command(standin, "sealed", "--yes").code
    finally:
        sys.settrace(tracing)
        signal.signal(signal.SIGHUP, original)

    assert code == 130
    assert standin.created
    assert standin.sprites == {}
