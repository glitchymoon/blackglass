import asyncio
import logging

import httpx2
import pytest
from tests.broker.vaults.support import BODY, NAME, ORIGIN, OTHER, OTHER_NAME, SID, Harness

from broker.vaults import VaultLifecycleError, lifecycle, vault_lifespan
from contracts import Receipt, SessionStatus

_FOREIGN_NAMES = [
    "bg-v-template",
    "bg-v-s-01234567",
    "bg-v-s-0123456789ab4deF",
    NAME + "0",
    NAME + "\n",
    "../" + NAME,
    "another-sprite",
]


@pytest.mark.parametrize(
    "status",
    [SessionStatus.CLOSED, SessionStatus.REJECTED, SessionStatus.EXPIRED, SessionStatus.FAILED],
)
def test_final_grace_and_cleanup_order(status: SessionStatus) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        await h.watcher.sweep()
        h.vault.status = status
        await h.watcher.sweep()
        h.clock.advance(9.999)
        await h.watcher.sweep()
        assert not h.fly.events
        assert SID in h.sessions.data
        assert NAME in h.fly.records
        h.clock.advance(0.001)
        await h.watcher.sweep()

        assert h.fly.events == ["save", "delete", "remove"]
        assert h.receipts.data[SID].status == status
        assert len(h.vault.calls) == 4
        assert not h.vault.release_calls
        assert not h.fly.records
        assert not h.sessions.data

    asyncio.run(scenario())


@pytest.mark.parametrize("problem", ["wrong session", "wrong employee", "unreadable", "unsavable"])
def test_bad_or_unavailable_receipt_still_destroys(
    problem: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        access = await h.open_session()
        h.vault.status = SessionStatus.CLOSED
        if problem == "wrong session":
            h.vault.receipt_id = OTHER
        elif problem == "wrong employee":
            h.vault.receipt_employee = "employee-2"
        elif problem == "unreadable":
            h.vault.receipt_unavailable = True
        else:
            h.receipts.unavailable = True

        await h.watcher.sweep()
        h.clock.advance(10)
        await h.watcher.sweep()

        assert not h.receipts.data
        assert not h.fly.records
        assert not h.sessions.data
        assert ("save" in h.fly.events) == (problem == "unsavable")
        assert h.fly.events[-2:] == ["delete", "remove"]
        for sensitive in (ORIGIN, access.token, BODY):
            assert sensitive not in caplog.text

    asyncio.run(scenario())


@pytest.mark.parametrize("store_session", [True, False])
def test_35_minute_cap_including_abandoned_handoff(store_session: bool) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        if store_session:
            await h.open_session()
        else:
            await h.manager.create(SID)
        h.clock.advance(2099)
        await h.watcher.sweep()
        assert NAME in h.fly.records
        h.clock.advance(1)
        await h.watcher.sweep()
        assert not h.fly.records
        assert not h.sessions.data

    asyncio.run(scenario())


@pytest.mark.parametrize("unreadable", ["nothing", "receipt", "both"])
def test_the_age_limit_keeps_the_latest_receipt(unreadable: str) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        h.vault.status = SessionStatus.IN_REVIEW
        await h.watcher.sweep()
        h.vault.status = SessionStatus.APPROVED
        h.vault.receipt_unavailable = unreadable != "nothing"
        h.vault.release_unavailable = unreadable == "both"
        h.clock.advance(2100)
        await h.watcher.sweep()
        assert h.fly.events == ["save", "delete", "remove"]
        latest = SessionStatus.IN_REVIEW if unreadable == "both" else SessionStatus.APPROVED
        assert h.receipts.data[SID].status == latest

    asyncio.run(scenario())


@pytest.mark.parametrize("remembered", SessionStatus)
@pytest.mark.parametrize("later", SessionStatus)
def test_a_later_status_only_adds_a_proven_approval_to_an_old_receipt(
    remembered: SessionStatus, later: SessionStatus
) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        h.vault.status = remembered
        await h.watcher.sweep()
        h.vault.receipt_unavailable = True
        h.vault.status = later
        await h.watcher.sweep()
        h.clock.advance(35 * 60)
        await h.watcher.sweep()

        final = {"closed", "rejected", "expired", "failed"}
        proof = {"approved": "approved", "answered": "answered", "closed": "answered"}
        expected = remembered if remembered in final else proof.get(later, remembered)
        assert h.receipts.data[SID].status == expected
        assert not h.fly.records
        assert not h.sessions.data

    asyncio.run(scenario())


def test_an_approval_seen_only_in_a_release_is_not_lost_when_the_vault_expires() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        h.vault.status = SessionStatus.IN_REVIEW
        await h.watcher.sweep()
        h.vault.receipt_unavailable = True
        for status in (SessionStatus.APPROVED, SessionStatus.EXPIRED):
            h.vault.status = status
            await h.watcher.sweep()
        h.clock.advance(10)
        await h.watcher.sweep()
        assert h.receipts.data[SID].status == SessionStatus.APPROVED
        assert not h.fly.records

    asyncio.run(scenario())


def test_a_vault_that_disappears_leaves_its_last_receipt() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        h.vault.status = SessionStatus.APPROVED
        await h.watcher.sweep()
        h.fly.records.clear()
        await h.watcher.sweep()
        assert h.receipts.data[SID].status == SessionStatus.APPROVED
        assert not h.sessions.data

    asyncio.run(scenario())


def test_a_receipt_is_saved_again_when_the_vault_is_still_there() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        h.vault.status = SessionStatus.CLOSED
        await h.watcher.sweep()
        h.clock.advance(10)
        h.receipts.unavailable = True
        h.fly.failed_deletes = 1
        await h.watcher.sweep()
        assert SID in h.sessions.data
        h.receipts.unavailable = False
        await h.watcher.sweep()
        assert h.receipts.data[SID].status == SessionStatus.CLOSED
        assert not h.sessions.data

    asyncio.run(scenario())


def test_a_stuck_receipt_store_does_not_hold_up_deletion_at_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(lifecycle, "_SHUTDOWN_RECEIPTS_TIMEOUT", 0.05)
        h = Harness()

        async def stuck(_receipt: Receipt) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(h.receipts, "save", stuck)
        async with asyncio.timeout(1):
            async with vault_lifespan(h.manager, h.sessions, h.vault, h.receipts):
                await h.open_session()
        assert not h.fly.records

    asyncio.run(scenario())


def test_a_final_session_keeps_the_receipt_read_before_the_vault_froze() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        h.vault.status = SessionStatus.CLOSED
        await h.watcher.sweep()
        h.vault.receipt_unavailable = True
        h.clock.advance(10)
        await h.watcher.sweep()
        assert h.receipts.data[SID].status == SessionStatus.CLOSED
        assert not h.fly.records

    asyncio.run(scenario())


@pytest.mark.parametrize("problem", [None, "unreadable", "unsavable"])
def test_stopping_the_broker_keeps_receipts_of_open_sessions(problem: str | None) -> None:
    async def scenario() -> None:
        h = Harness()
        async with vault_lifespan(h.manager, h.sessions, h.vault, h.receipts):
            await h.open_session()
            h.vault.status = SessionStatus.APPROVED
            h.vault.receipt_unavailable = problem == "unreadable"
            h.receipts.unavailable = problem == "unsavable"
        assert not h.fly.records
        if problem is None:
            assert h.receipts.data[SID].status == SessionStatus.APPROVED
            assert h.fly.events.index("save") < h.fly.events.index("delete")

    asyncio.run(scenario())


def test_inventory_age_limit_applies_when_session_store_is_down() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.add(NAME, age=2099)
        h.sessions.unavailable = True
        await h.watcher.sweep()
        assert NAME in h.fly.records
        h.clock.advance(1)
        await h.watcher.sweep()
        assert not h.fly.records

    asyncio.run(scenario())


def test_create_and_handoff_are_protected_and_store_observation_clears_note() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        forked, resume = asyncio.Event(), asyncio.Event()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == "fork":
                forked.set()
                await resume.wait()
            return response

        h.fly.hook = reply
        creating = asyncio.create_task(h.open_session())
        await forked.wait()
        await h.watcher.sweep()
        assert NAME in h.fly.records
        assert not h.fly.deleted
        resume.set()
        await creating

        await h.watcher.sweep()
        await h.sessions.remove(SID)
        await h.watcher.sweep()
        assert h.fly.deleted == [NAME]
        assert not h.fly.records

    asyncio.run(scenario())


def test_destroy_waits_for_create_on_the_same_name() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        paused, resume = asyncio.Event(), asyncio.Event()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == "rules":
                paused.set()
                await resume.wait()
            return response

        h.fly.hook = reply
        creating = asyncio.create_task(h.open_session())
        await paused.wait()
        deleting = asyncio.create_task(h.manager.destroy(SID))
        await asyncio.sleep(0)
        assert h.fly.calls[-1] == "rules"
        resume.set()
        await asyncio.gather(creating, deleting)
        assert h.fly.calls[-4:] == ["start", "ready", "delete", "get"]
        await h.watcher.sweep()
        assert not h.sessions.data

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["explicit", "rollback", "final"])
def test_failed_delete_is_retried_even_if_inventory_fails(mode: str) -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.failed_deletes = 1
        if mode == "rollback":
            h.fly.public_url = "https://elsewhere.invalid/"
            with pytest.raises(VaultLifecycleError):
                await h.manager.create(SID)
        else:
            await h.open_session()
            if mode == "explicit":
                with pytest.raises(VaultLifecycleError):
                    await h.manager.destroy(SID)
            else:
                h.vault.status = SessionStatus.REJECTED
                await h.watcher.sweep()
                h.clock.advance(10)
                await h.watcher.sweep()

        assert h.fly.deleted == [NAME]
        assert NAME in h.fly.records
        if mode != "rollback":
            assert SID in h.sessions.data

        h.fly.list_down = True
        await h.watcher.sweep()
        assert h.fly.deleted == [NAME, NAME]
        assert not h.fly.records
        assert not h.sessions.data
        if mode == "final":
            assert h.fly.events.count("save") == 2

    asyncio.run(scenario())


def test_list_omission_does_not_remove_session_until_get_confirms() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == "list":
                return httpx2.Response(200, json={"sprites": [], "next_continuation_token": None})
            return response

        h.fly.hook = reply
        await h.watcher.sweep()
        assert SID in h.sessions.data
        assert len(h.vault.calls) == 1
        del h.fly.records[NAME]
        await h.watcher.sweep()
        assert SID not in h.sessions.data
        assert not h.fly.deleted

    asyncio.run(scenario())


def test_session_stays_until_background_deletion_finishes() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        await h.open_session()
        h.vault.status = SessionStatus.REJECTED
        h.fly.delayed_deletes = 1
        await h.watcher.sweep()
        h.clock.advance(10)
        await h.watcher.sweep()
        assert SID in h.sessions.data
        assert NAME in h.fly.records
        assert h.fly.events == ["save", "delete"]
        await h.watcher.sweep()
        assert h.fly.events == ["save", "delete", "save", "delete", "remove"]
        assert not h.sessions.data
        assert not h.fly.records

    asyncio.run(scenario())


def test_orphans_and_case_sensitive_names_across_pages() -> None:
    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.fly.page_size = 2
        for name in [*_FOREIGN_NAMES, NAME, OTHER_NAME]:
            h.fly.add(name)
        await h.watcher.sweep()
        pages = [
            req.url.params.get("continuation_token")
            for op, req in h.fly.requests[1:]
            if op == "list"
        ]
        assert pages == [None, "2", "4", "6", "8"]
        assert set(h.fly.deleted) == {NAME, OTHER_NAME}
        assert set(h.fly.records) == set(_FOREIGN_NAMES)

    asyncio.run(scenario())


def test_hanging_vault_does_not_hold_up_other_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("broker.vaults.lifecycle._SESSION_TIMEOUT", 0.0)

    async def scenario() -> None:
        h = Harness()
        await h.manager.startup()
        h.vault.hang = await h.open_session()
        other = await h.open_session(OTHER)
        h.vault.status = SessionStatus.CLOSED
        h.vault.receipt_id = OTHER

        await h.watcher.sweep()
        assert h.vault.hanging.is_set()
        assert other in h.vault.calls
        h.clock.advance(10)
        await h.watcher.sweep()
        assert h.fly.deleted == [OTHER_NAME]
        assert other in h.vault.polled_during_hang or h.vault.calls[:2] == [
            other,
            h.vault.hang,
        ]
        assert OTHER in h.receipts.data
        assert SID in h.sessions.data

    asyncio.run(scenario())


def test_lifespan_waits_for_leftovers_and_cleans_up_at_shutdown() -> None:
    async def scenario() -> None:
        h = Harness()
        h.fly.add(NAME)
        h.fly.add("bg-v-template")
        h.fly.failed_deletes = 1
        h.fly.delayed_deletes = 1
        async with vault_lifespan(h.manager, h.sessions, h.vault, h.receipts):
            assert h.fly.deleted == [NAME, NAME, NAME]
            assert set(h.fly.records) == {"bg-v-template"}
            await h.open_session(OTHER)
        assert set(h.fly.records) == {"bg-v-template"}
        assert h.fly.deleted[-1] == OTHER_NAME

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure", ["list down", "delete down", "permanently deleting", "bad page"]
)
def test_startup_fails_closed(failure: str) -> None:
    async def scenario() -> None:
        h = Harness()
        h.fly.add(NAME)
        if failure == "list down":
            h.fly.list_down = True
        elif failure == "delete down":
            h.fly.failed_deletes = 100
        elif failure == "permanently deleting":
            h.fly.delayed_deletes = 100
        else:

            async def reply(
                op: str, _: httpx2.Request, response: httpx2.Response
            ) -> httpx2.Response:
                if op == "list":
                    return httpx2.Response(
                        200,
                        json={"sprites": [], "has_more": True, "next_continuation_token": "same"},
                    )
                return response

            h.fly.hook = reply
        with pytest.raises(VaultLifecycleError):
            async with vault_lifespan(h.manager, h.sessions, h.vault, h.receipts):
                pytest.fail("startup accepted requests with an unconfirmed inventory")
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(OTHER)
        assert NAME in h.fly.records
        assert "fork" not in h.fly.calls

    asyncio.run(scenario())


def test_create_cannot_overlap_startup_cleanup() -> None:
    async def scenario() -> None:
        h = Harness()
        h.fly.add(NAME)
        paused, resume = asyncio.Event(), asyncio.Event()

        async def reply(op: str, _: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
            if op == "list":
                paused.set()
                await resume.wait()
            return response

        h.fly.hook = reply
        startup = asyncio.create_task(h.manager.startup())
        await paused.wait()
        with pytest.raises(VaultLifecycleError):
            await h.manager.create(SID)
        assert "fork" not in h.fly.calls
        resume.set()
        await startup
        await h.open_session()
        await h.manager.startup()
        assert NAME in h.fly.records
        assert h.fly.deleted == [NAME]

    asyncio.run(scenario())
