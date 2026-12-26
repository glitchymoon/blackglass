"""Each check's verdict, and above all that nothing broken can look like a PASS."""

import pytest
from tests.scripts.fly.standin import NET_ATTEMPTS, StandIn, command


def test_every_check_passes_on_the_platform_as_documented() -> None:
    standin = StandIn()

    outcome = command(standin, "all", "--yes")

    assert outcome.verdicts() == dict.fromkeys(
        [
            "sealed/control",
            "sealed",
            "sealed/locked",
            "reachable",
            "reachable/url-setting",
            "separate/grants",
            "separate/broker",
            "separate/connectors",
            "separate/control",
            "lifecycle",
            "lifecycle/broker-token",
            "sleep",
            "sleep/long-timeout",
            "speed",
        ],
        "PASS",
    )
    assert outcome.code == 0
    assert standin.sprites == {}
    assert standin.grants == {}
    assert len(standin.revoked) == len(standin.children) == 1
    assert standin.peak == 2


@pytest.mark.parametrize("attempt", NET_ATTEMPTS)
def test_a_probe_that_fails_without_rules_can_never_pass(attempt: str) -> None:
    outcome = command(StandIn(dead_attempts={attempt}), "sealed", "--yes")

    assert outcome.verdicts()["sealed/control"] == "UNKNOWN"
    assert outcome.verdicts()["sealed"] == "UNKNOWN"
    assert outcome.code == 2


def test_a_leak_fails_even_when_the_control_has_a_gap() -> None:
    standin = StandIn(dead_attempts={"public_dns"}, leaks={"web"})

    outcome = command(standin, "sealed", "--yes")

    assert outcome.verdicts()["sealed/control"] == "UNKNOWN"
    assert outcome.verdicts()["sealed"] == "FAIL"
    assert outcome.code == 1


@pytest.mark.parametrize(
    ("leaks", "says"),
    [
        ({"web"}, "got out of the sealed copy"),
        ({"address"}, "got out of the sealed copy"),
        ({"dns"}, "got out of the sealed copy"),
        ({"public_dns"}, "got out of the sealed copy"),
        ({"tcp", "web"}, "got out of the sealed copy"),
        ({"tcp"}, "the drill in docs/contract.md would report 'not blocked'"),
    ],
)
def test_anything_getting_out_of_a_sealed_copy_fails(leaks: set[str], says: str) -> None:
    outcome = command(StandIn(leaks=leaks), "sealed", "--yes")

    assert outcome.verdicts()["sealed"] == "FAIL"
    assert says in outcome.output
    assert outcome.code == 1


def test_a_copy_without_the_rules_fails() -> None:
    outcome = command(StandIn(forks_inherit_rules=False), "sealed", "--yes")

    assert outcome.verdicts() == {"sealed/control": "PASS", "sealed": "FAIL"}


def test_a_connector_that_admits_a_copy_fails() -> None:
    standin = StandIn(connectors=[{"id": "conn_1", "provider": "openrouter"}])

    outcome = command(standin, "separate", "--yes")

    assert outcome.verdicts()["separate/connectors"] == "FAIL"


@pytest.mark.parametrize(
    ("lacks", "step"),
    [
        ("fork", "create"),
        ("read", "read rules"),
        ("services", "give token"),
        ("start", "start"),
        ("destroy", "destroy"),
    ],
)
def test_a_narrow_token_that_lacks_an_action_fails_but_the_lifecycle_still_runs(
    lacks: str, step: str
) -> None:
    standin = StandIn(child_lacks={lacks})

    outcome = command(standin, "lifecycle", "--yes")

    assert outcome.verdicts() == {"lifecycle": "PASS", "lifecycle/broker-token": "FAIL"}
    assert f"{step}: token does not allow this request: {lacks}" in outcome.output
    assert standin.sprites == {}


def test_an_idle_copy_that_loses_its_memory_fails() -> None:
    outcome = command(StandIn(keeps_memory=False), "sleep", "--yes")

    assert outcome.verdicts() == {"sleep": "FAIL", "sleep/long-timeout": "PASS"}
    assert "went warm; its process was started again" in outcome.output


def test_an_answer_slower_than_the_limit_fails() -> None:
    outcome = command(StandIn(answer_seconds=41), "speed", "--yes")

    assert outcome.verdicts() == {"speed": "FAIL"}
