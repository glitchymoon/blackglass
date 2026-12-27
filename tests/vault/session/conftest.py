import time
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.fakes import samples
from tests.fakes.broker import FakeBroker
from tests.vault.session.standins import (
    BROKER,
    Clock,
    Employee,
    HookedEngine,
    Pause,
    StandInClueFinder,
    StandInDrill,
    StandInNameFinder,
    StandInRenderer,
    create_vault_app,
    open_client,
)

from contracts import ReleaseResponse, SessionStatus


@dataclass
class Vault:
    app: FastAPI
    client: TestClient
    broker: FakeBroker
    clock: Clock
    engine: HookedEngine
    clue_finder: StandInClueFinder
    renderer: StandInRenderer
    drill: StandInDrill
    name_finder: StandInNameFinder

    def ingest(self) -> int:
        body = self.broker.ingest_request().model_dump(mode="json")
        return self.client.post("/ingest", json=body, headers=BROKER).status_code

    def release(self) -> ReleaseResponse:
        response = self.client.get("/release", headers=BROKER)
        assert response.status_code == 200
        return ReleaseResponse.model_validate_json(response.content)

    def answer(self, text: str | None = None) -> int:
        body = {"answer": samples.read("answer.txt") if text is None else text}
        return self.client.post("/answer", json=body, headers=BROKER).status_code

    def wait_until(self, status: SessionStatus) -> None:
        deadline = time.monotonic() + 5
        while (current := self.release().status) is not status:
            assert time.monotonic() < deadline, f"still {current}"
            time.sleep(0.005)

    def enter(self) -> Employee:
        return Employee(self.client, self.broker)

    def reach(self, status: SessionStatus) -> Employee:
        """Walk an empty vault through its normal life up to `status`."""
        masking = Pause()

        def fail_once_entered() -> None:
            masking()
            raise RuntimeError(samples.read("contract.txt"))

        if status is SessionStatus.FAILED:
            self.engine.before["mask"] = fail_once_entered
        assert self.ingest() == 202
        employee = self.enter()
        if status is SessionStatus.FAILED:
            masking.resume.set()
            self.wait_until(status)
            return employee
        self.wait_until(SessionStatus.IN_REVIEW)
        if status is SessionStatus.REJECTED:
            assert employee.post("reject")[0] == 200
        if status in {SessionStatus.APPROVED, SessionStatus.ANSWERED, SessionStatus.CLOSED}:
            assert employee.post("approve", text=samples.read("approved.txt"))[0] == 303
        if status in {SessionStatus.ANSWERED, SessionStatus.CLOSED}:
            assert self.answer() == 204
        if status is SessionStatus.CLOSED:
            assert employee.post("finish")[0] == 200
        assert self.release().status is status
        return employee


@pytest.fixture
def vault() -> Iterator[Vault]:
    clock, engine, clue_finder = Clock(), HookedEngine(), StandInClueFinder()
    renderer, drill = StandInRenderer(), StandInDrill()
    name_finder = StandInNameFinder()
    app = create_vault_app(
        name_finder=name_finder,
        clock=clock,
        engine=engine,
        clue_finder=clue_finder,
        renderer=renderer,
        drill=drill,
    )
    with open_client(app) as client:
        yield Vault(
            app, client, FakeBroker(), clock, engine, clue_finder, renderer, drill, name_finder
        )
