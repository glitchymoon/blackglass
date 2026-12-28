"""Taking the demo down, against a stand-in for Fly.io. What stays costs money."""

import httpx2
import pytest
from tests.scripts.fly.standin import ORG_KEY, Request, Response, StandIn

import deploy
from fly.api import Redactor, Sprites


def deployment(standin: StandIn) -> deploy.Deployment:
    http = httpx2.Client(transport=httpx2.MockTransport(standin.handle))
    return deploy.Deployment(Sprites(http, ORG_KEY, Redactor(), standin.clock), standin.clock)


def deployed() -> StandIn:
    standin = StandIn()
    for name in ("bg-broker", "bg-v-template", "bg-v-s-1", "bg-v-s-2", "bg-other", "mine"):
        standin.add(name)
    return standin


def test_down_deletes_everything_of_ours_and_nothing_else() -> None:
    standin = deployed()

    deployment(standin).down()

    assert set(standin.sprites) == {"bg-other", "mine"}
    assert standin.deleted[0] == "bg-broker"


def test_down_finds_a_vault_that_appears_late() -> None:
    standin = deployed()

    def hook(request: Request) -> Response | None:
        if request.method == "DELETE" and request.url.path.endswith("bg-v-template"):
            standin.hook = None
            standin.add("bg-v-s-late")
        return None

    standin.hook = hook
    deployment(standin).down()

    assert set(standin.sprites) == {"bg-other", "mine"}


def test_one_that_cannot_be_deleted_is_named_and_does_not_save_the_others() -> None:
    standin = deployed()

    def hook(request: Request) -> Response | None:
        if request.method == "DELETE" and request.url.path.endswith("bg-v-s-1"):
            return Response(500, json={"error": "broken"})
        return None

    standin.hook = hook
    with pytest.raises(SystemExit, match="still costing money: bg-v-s-1"):
        deployment(standin).down()

    assert set(standin.sprites) == {"bg-v-s-1", "bg-other", "mine"}


@pytest.fixture
def no_box_settings(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("BROKER_BOX_API_URL", "BROKER_BOX_FOLDER_ID", "NO_BOX"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_up_refuses_to_start_a_broker_that_cannot_reach_box(
    no_box_settings: pytest.MonkeyPatch,
) -> None:
    no_box_settings.setenv("BROKER_BOX_API_URL", "http://sprite.internal/v1/gateway/box/c")
    with pytest.raises(SystemExit, match="BROKER_BOX_FOLDER_ID"):
        deploy.box_settings()


def test_up_takes_the_box_settings(no_box_settings: pytest.MonkeyPatch) -> None:
    no_box_settings.setenv("BROKER_BOX_API_URL", " http://sprite.internal/v1/gateway/box/c ")
    no_box_settings.setenv("BROKER_BOX_FOLDER_ID", "42")
    assert deploy.box_settings() == ("http://sprite.internal/v1/gateway/box/c", "42")


def test_a_demo_without_box_must_be_asked_for(no_box_settings: pytest.MonkeyPatch) -> None:
    no_box_settings.setenv("NO_BOX", "1")
    assert deploy.box_settings() == ("https://box.invalid", "0")
