"""Each check's verdict, and above all that nothing broken can look like a PASS."""

import json

import pytest
from tests.scripts.fly.standin import NET_ATTEMPTS, Request, Response, StandIn, command

from fly.bench import GATEWAY_URL, VAULT_LABEL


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
            "separate/vaults",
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
    assert len(standin.children) == 1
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


def test_an_unclear_reply_is_not_a_pass() -> None:
    outcome = command(StandIn(unclear={"public_dns"}), "sealed", "--yes")

    assert outcome.verdicts()["sealed"] == "UNKNOWN"


@pytest.mark.parametrize(
    "policy",
    [
        {"allow_all": True},
        {"name_prefix": "bg-"},
        {"name_prefix": "bg-v-s-00"},
        {"sprite_labels": [VAULT_LABEL]},
        {"name_prefix": "bg-v-", "sprite_labels": [VAULT_LABEL]},
    ],
)
def test_a_connector_that_admits_a_real_vault_fails(policy: dict[str, object]) -> None:
    standin = StandIn(org_connectors=[{"id": "conn_1", "access_policy": policy}])

    outcome = command(standin, "separate", "--yes")

    assert outcome.verdicts()["separate/vaults"] == "FAIL"


@pytest.mark.parametrize(
    "policy",
    [{}, {"name_prefix": "bg-broker"}, {"sprite_labels": ["broker"]}, {"allow_all": False}],
)
def test_a_connector_for_the_broker_alone_passes(policy: dict[str, object]) -> None:
    standin = StandIn(org_connectors=[{"id": "conn_1", "access_policy": policy}])

    outcome = command(standin, "separate", "--yes")

    assert outcome.verdicts()["separate/vaults"] == "PASS"


@pytest.mark.parametrize(
    ("source", "verdict"),
    [([VAULT_LABEL], "FAIL"), (["sprite_public_internet"], "PASS")],
)
def test_a_grant_from_a_real_vault_fails(source: list[str], verdict: str) -> None:
    grant = {
        "id": "g",
        "service_name": "http",
        "source": {"labels_all": source},
        "target": {"labels_all": [VAULT_LABEL]},
    }

    outcome = command(StandIn(grants={"g": grant}), "separate", "--yes")

    assert outcome.verdicts()["separate/vaults"] == verdict


def test_a_gateway_that_does_not_answer_is_not_a_pass() -> None:
    def hook(request: Request) -> Response | None:
        if GATEWAY_URL.encode() not in request.content:
            return None
        event = {"type": "exec", "exit_status": 0, "stdout": '{"status": 500, "body": ""}'}
        return Response(200, json=event)

    outcome = command(StandIn(hook=hook), "separate", "--yes")

    assert outcome.verdicts()["separate/connectors"] == "UNKNOWN"


def test_a_page_that_was_already_open_proves_nothing() -> None:
    standin = StandIn()

    def open_everything(request: Request) -> Response | None:
        for sprite in standin.sprites.values():
            sprite["url_auth"] = "public"
        return None

    standin.hook = open_everything

    outcome = command(standin, "reachable", "--yes")

    assert outcome.verdicts()["reachable/url-setting"] == "UNKNOWN"


def test_a_start_that_never_finished_is_not_a_pass() -> None:
    def hook(request: Request) -> Response | None:
        if request.url.path.endswith("/start"):
            return Response(200, json={"type": "sprite_status"})
        return None

    outcome = command(StandIn(hook=hook), "lifecycle", "--yes")

    assert outcome.verdicts() == {"lifecycle": "UNKNOWN"}
    assert "incomplete" in outcome.output


def test_a_narrow_token_that_reaches_past_its_prefix_fails() -> None:
    standin = StandIn(keeps_prefix=False)
    standin.add("blackglass-check-outside")

    outcome = command(standin, "lifecycle", "--yes")

    assert outcome.verdicts()["lifecycle/broker-token"] == "FAIL"


def test_a_sprite_in_an_error_state_is_not_asleep() -> None:
    outcome = command(StandIn(idle_status="error"), "sleep", "--yes")

    assert outcome.verdicts() == {"sleep": "UNKNOWN"}


def test_a_cut_off_answer_is_not_a_pass() -> None:
    outcome = command(StandIn(model_finished=False), "speed", "--yes")

    assert outcome.verdicts() == {"speed": "UNKNOWN"}


@pytest.mark.parametrize("check", ["sleep", "speed", "separate"])
def test_no_other_check_passes_on_an_unsealed_copy(check: str) -> None:
    outcome = command(StandIn(forks_inherit_rules=False), check, "--yes")

    assert outcome.verdicts() == {check: "FAIL"}


def test_an_existing_vault_with_more_labels_is_checked_too() -> None:
    grant = {
        "id": "g",
        "service_name": "http",
        "source": {"labels_all": ["monitoring"]},
        "target": {"labels_all": ["collector"]},
    }
    standin = StandIn(grants={"g": grant})
    standin.add("bg-v-s-0123456789abcdef", labels=[VAULT_LABEL, "monitoring"])

    outcome = command(standin, "separate", "--yes")

    assert outcome.verdicts()["separate/vaults"] == "FAIL"
    assert "bg-v-s-0123456789abcdef" in standin.sprites


def test_a_narrow_token_that_lists_other_sprites_fails() -> None:
    standin = StandIn(lists_all=True)
    standin.add("my-app")

    outcome = command(standin, "lifecycle", "--yes")

    assert outcome.verdicts()["lifecycle/broker-token"] == "FAIL"


def test_a_page_that_only_failed_before_was_not_private() -> None:
    answers = [Response(503)]
    standin = StandIn()
    standin.hook = lambda r: answers.pop() if answers and "sprites.app" in r.url.host else None

    outcome = command(standin, "reachable", "--yes")

    assert outcome.verdicts()["reachable"] == "UNKNOWN"


@pytest.mark.parametrize(
    ("wake", "error", "verdict"),
    [(20, 0, "UNKNOWN"), (2, 0, "PASS"), (0, -10, "FAIL"), (0, 10, "FAIL")],
)
def test_a_slow_wake_cannot_hide_a_wrong_clock(wake: float, error: float, verdict: str) -> None:
    outcome = command(StandIn(wake_seconds=wake, clock_error=error), "sleep", "--yes")

    assert outcome.verdicts()["sleep"] == verdict


@pytest.mark.parametrize("data", ["Preparing checkpoint", "Preparing checkpoint ID: v1", ""])
def test_a_checkpoint_that_only_started_is_not_used(data: str) -> None:
    def hook(request: Request) -> Response | None:
        if request.url.path.endswith("/checkpoint"):
            return Response(200, json={"type": "info", "data": data})
        return None

    outcome = command(StandIn(hook=hook), "sealed", "--yes")

    assert outcome.verdicts() == {"sealed": "UNKNOWN"}


def test_a_checkpoint_with_a_longer_id_is_not_ours() -> None:
    def hook(request: Request) -> Response | None:
        if request.url.path.endswith("/checkpoint"):
            return Response(200, json={"type": "info", "data": "ID: v1-other"})
        return None

    outcome = command(StandIn(hook=hook), "sealed", "--yes")

    assert outcome.verdicts() == {"sealed": "UNKNOWN"}


def test_a_connector_for_vaults_with_a_label_only_the_template_has_fails() -> None:
    policy = {"name_prefix": "bg-v-s-", "sprite_labels": ["team-legal"]}
    standin = StandIn(org_connectors=[{"id": "conn_1", "access_policy": policy}])
    standin.add("bg-v-template", labels=[VAULT_LABEL, "team-legal"])

    outcome = command(standin, "separate", "--yes")

    assert outcome.verdicts()["separate/vaults"] == "FAIL"


def test_the_labels_of_another_sprite_say_nothing_about_vaults() -> None:
    policy = {"name_prefix": "bg-v-s-", "sprite_labels": ["monitoring"]}
    grant = {"id": "g", "source": {"labels_all": ["monitoring"]}}
    connector = {"id": "conn_1", "access_policy": policy}
    standin = StandIn(org_connectors=[connector], grants={"g": grant})
    standin.add("bg-v-metrics", labels=["monitoring"])

    outcome = command(standin, "separate", "--yes")

    assert outcome.verdicts()["separate/vaults"] == "PASS"


def test_a_name_that_only_starts_like_this_run_is_outside_the_narrow_token() -> None:
    standin = StandIn(lists_all=True)

    def hook(request: Request) -> Response | None:
        if standin.children and standin.created:
            label = standin.created[0].rsplit("-", 1)[0]
            if f"{label}0-app" not in standin.sprites:
                standin.add(f"{label}0-app")
        return None

    standin.hook = hook

    outcome = command(standin, "lifecycle", "--yes")

    assert outcome.verdicts()["lifecycle/broker-token"] == "FAIL"


def test_a_refusal_that_made_a_sprite_after_all_fails() -> None:
    standin = StandIn()

    def hook(request: Request) -> Response | None:
        if b"sprite create" in request.content:
            standin.add(json.loads(request.content)["argv"][2].split()[3])
        return None

    standin.hook = hook

    outcome = command(standin, "separate", "--yes")

    assert outcome.verdicts()["separate/control"] == "FAIL"
    assert standin.sprites == {}
