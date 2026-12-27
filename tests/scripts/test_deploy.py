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
