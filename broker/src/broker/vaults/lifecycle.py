import asyncio
import logging
import secrets
from collections.abc import AsyncGenerator, Awaitable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import monotonic, time
from typing import Final, Protocol
from uuid import UUID
from weakref import WeakValueDictionary

import httpx2

from broker.interfaces import ReceiptStore, Session, SessionStore, VaultAccess, VaultClient
from broker.vaults.settings import VaultSettings
from broker.vaults.sprites import PREFIX, Sprites, VaultLifecycleError, quiet_http
from contracts import Receipt, SessionStatus

_LOG = logging.getLogger(__name__)
_SWEEP_INTERVAL: Final = 3.0
_FINAL_GRACE: Final = 10.0
_MAX_AGE: Final = 35 * 60
_CREATE_TIMEOUT: Final = 100.0
# A vault waits up to 50 seconds for its clue model to load before it answers.
_READY_TIMEOUT: Final = 75.0
_CLEANUP_TIMEOUT: Final = 60.0
_SESSION_TIMEOUT: Final = 2.0
_INVENTORY_TIMEOUT: Final = 12.0
_SHUTDOWN_RECEIPTS_TIMEOUT: Final = 7.0
_FINAL: Final = frozenset(
    {SessionStatus.CLOSED, SessionStatus.REJECTED, SessionStatus.EXPIRED, SessionStatus.FAILED}
)
# What a status says for certain about a session whose receipt can no longer be read. The counts are
# then old, so none of these is final: the receipt page adds that later events are missing.
_PROVEN: Final = {
    SessionStatus.APPROVED: SessionStatus.APPROVED,
    SessionStatus.ANSWERED: SessionStatus.ANSWERED,
    SessionStatus.CLOSED: SessionStatus.ANSWERED,
}


class LifecycleClock(Protocol):
    def time(self) -> float: ...
    def monotonic(self) -> float: ...
    async def sleep(self, seconds: float, /) -> None: ...


class _SystemClock:
    time = staticmethod(time)
    monotonic = staticmethod(monotonic)
    sleep = staticmethod(asyncio.sleep)


@dataclass(frozen=True)
class _SpriteAccess(VaultAccess):
    base_url: str = field(repr=False)


@dataclass
class _Allocation:
    session_id: UUID
    started_at: float
    awaiting_store: bool = True


def _name(session_id: UUID) -> str:
    return PREFIX + session_id.hex[:16]


class _Fleet:
    def __init__(self, sprites: Sprites) -> None:
        self.sprites = sprites
        self.allocations: dict[str, _Allocation] = {}
        self.pending: set[str] = set()
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    async def delete(self, name: str) -> bool:
        self.pending.add(name)
        if await self.sprites.delete(name):
            self.forget(name)
            return True
        return False

    def forget(self, name: str) -> None:
        self.pending.discard(name)
        self.allocations.pop(name, None)


class SpriteVaultManager:
    def __init__(
        self,
        settings: VaultSettings,
        *,
        clock: LifecycleClock | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.clock: LifecycleClock = clock if clock is not None else _SystemClock()
        self.fleet = _Fleet(Sprites(settings, transport))
        self._boundary = asyncio.Lock()
        self._accepting = False

    def holds(self, session_id: UUID) -> bool:
        """Whether this session may still have a vault, even one whose creation failed."""
        name = _name(session_id)
        return name in self.fleet.allocations or name in self.fleet.pending

    async def startup(self) -> None:
        async with self._boundary:
            if not self._accepting:
                await self._clear()
                self._accepting = True

    async def shutdown(self) -> None:
        async with self._boundary:
            self._accepting = False
            try:
                async with asyncio.timeout(_CLEANUP_TIMEOUT):
                    await asyncio.gather(
                        *(self._wait_for_create(n) for n in self.fleet.allocations)
                    )
                    await self._clear()
            except (TimeoutError, VaultLifecycleError):
                _LOG.warning("Could not confirm every vault was removed during shutdown.")

    async def _wait_for_create(self, name: str) -> None:
        async with self.fleet.lock(name):
            pass

    async def _clear(self) -> None:
        deadline = self.clock.monotonic() + _CLEANUP_TIMEOUT
        try:
            async with asyncio.timeout(_CLEANUP_TIMEOUT):
                while self.clock.monotonic() < deadline:
                    names = self.fleet.pending | self.fleet.allocations.keys()
                    try:
                        names.update(await self.fleet.sprites.inventory())
                    except VaultLifecycleError:
                        # Even if inventory is unavailable, shutdown can still delete known vaults.
                        if not names:
                            raise
                    else:
                        if not names:
                            return
                    await asyncio.gather(
                        *(self._delete_leftover(name) for name in names), return_exceptions=True
                    )
                    await self.clock.sleep(1)
        except TimeoutError:
            pass
        raise VaultLifecycleError("Could not confirm that all leftover vaults were removed.")

    async def _delete_leftover(self, name: str) -> None:
        async with self.fleet.lock(name):
            await self.fleet.delete(name)

    async def create(self, session_id: UUID) -> VaultAccess:
        name = _name(session_id)
        async with self.fleet.lock(name):
            if not self._accepting:
                raise VaultLifecycleError("Vault startup cleanup has not completed.")
            if name in self.fleet.allocations or name in self.fleet.pending:
                raise VaultLifecycleError("That vault name is already in use.")
            self.fleet.allocations[name] = _Allocation(session_id, self.clock.monotonic())
            fork_attempted = False
            cancelled = False
            try:
                async with asyncio.timeout(_CREATE_TIMEOUT):
                    # Do not claim a name already present outside this allocation.
                    if await self.fleet.sprites.exists(name):
                        raise VaultLifecycleError("That vault name is already in use.")
                    fork_attempted = True
                    access = await self._provision(name)
                    if self._accepting:
                        return access
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                _LOG.debug("Vault provisioning did not complete.")
            if fork_attempted:
                self.fleet.allocations[name].awaiting_store = False
                await self._rollback(name)
            else:
                self.fleet.forget(name)
            if cancelled:
                raise asyncio.CancelledError
        raise VaultLifecycleError("Could not create a sealed vault.")

    async def _provision(self, name: str) -> VaultAccess:
        await self.fleet.sprites.fork(name)
        await self.fleet.sprites.verify_seal(name)
        token = secrets.token_urlsafe(32)
        await self.fleet.sprites.install_service(name, token)
        await self.fleet.sprites.start(name)
        deadline = self.clock.monotonic() + _READY_TIMEOUT
        async with asyncio.timeout(_READY_TIMEOUT):
            while self.clock.monotonic() < deadline:
                if origin := await self.fleet.sprites.ready_origin(name):
                    return _SpriteAccess(origin, token)
                await self.clock.sleep(1)
        raise VaultLifecycleError("The vault did not become ready.")

    async def _rollback(self, name: str) -> None:
        task = asyncio.create_task(self.fleet.delete(name))
        cancelled = False
        # Keep the name locked until this bounded attempt finishes, even on repeated cancellation.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except VaultLifecycleError:
                break
        if task.exception() is not None or not task.result():
            _LOG.warning("Vault creation cleanup will be retried.")
        if cancelled:
            raise asyncio.CancelledError

    async def destroy(self, session_id: UUID) -> None:
        name = _name(session_id)
        async with self.fleet.lock(name):
            allocation = self.fleet.allocations.get(name)
            if allocation is not None and allocation.session_id != session_id:
                raise VaultLifecycleError("That vault name belongs to another session.")
            # Sprites may still be deleting it. The watcher asks again until it is gone.
            await self.fleet.delete(name)


async def _bounded[T](operation: Awaitable[T]) -> T:
    with quiet_http():
        async with asyncio.timeout(_SESSION_TIMEOUT):
            return await operation


class VaultWatcher:
    def __init__(
        self,
        sessions: SessionStore,
        vault: VaultClient,
        receipts: ReceiptStore,
        manager: SpriteVaultManager,
        clock: LifecycleClock,
    ) -> None:
        self._sessions = sessions
        self._vault = vault
        self._receipts = receipts
        self._manager = manager
        self._clock = clock
        self._final_seen: dict[UUID, float] = {}
        # The latest from each vault, in case it cannot be read at the end.
        self._receipt_seen: dict[UUID, Receipt] = {}

    async def run(self) -> None:
        while True:
            await self.sweep()
            await self._clock.sleep(_SWEEP_INTERVAL)

    async def _session_ids(self) -> dict[str, UUID] | None:
        try:
            sessions = await _bounded(self._sessions.list_all())
            return {_name(session.session_id): session.session_id for session in sessions}
        except Exception:
            _LOG.warning("Could not list vault sessions.")
            return None

    async def _inventory(self) -> dict[str, float | None] | None:
        try:
            async with asyncio.timeout(_INVENTORY_TIMEOUT):
                return await self._manager.fleet.sprites.inventory()
        except Exception:
            _LOG.warning("Could not list Sprites vaults.")
            return None

    async def sweep(self) -> None:
        inventory, session_ids = await asyncio.gather(self._inventory(), self._session_ids())
        if session_ids is not None:
            open_ids = set(session_ids.values())
            for sid in (self._final_seen.keys() | self._receipt_seen.keys()) - open_ids:
                self._forget(sid)
        manager = self._manager
        names = set(inventory or ()) | set(session_ids or ()) | manager.fleet.pending
        names.update(manager.fleet.allocations)
        await asyncio.gather(
            *(
                self._visit(name, inventory, (session_ids or {}).get(name), session_ids is not None)
                for name in names
            )
        )

    async def _visit(
        self,
        name: str,
        inventory: dict[str, float | None] | None,
        listed_session: UUID | None,
        store_listed: bool,
    ) -> None:
        manager = self._manager
        lock = manager.fleet.lock(name)
        if lock.locked():
            return
        try:
            async with lock:
                allocation = manager.fleet.allocations.get(name)
                session_id = allocation.session_id if allocation else listed_session
                created_at = (inventory or {}).get(name)
                expired = (
                    self._clock.monotonic() - allocation.started_at >= _MAX_AGE
                    if allocation
                    else created_at is not None and self._clock.time() - created_at >= _MAX_AGE
                )
                if name in manager.fleet.pending or expired:
                    if session_id is not None:
                        if name in manager.fleet.pending:
                            # Again, in case it could not be saved before the first attempt.
                            await self._save_receipt(session_id)
                        else:
                            await self._keep_last_receipt(session_id)
                    if await manager.fleet.delete(name) and session_id is not None:
                        await self._remove(session_id)
                elif session_id is not None:
                    await self._visit_session(name, session_id, allocation, inventory)
                elif store_listed and inventory is not None and name in inventory:
                    await manager.fleet.delete(name)
        except Exception:
            _LOG.warning("Could not finish a vault watcher operation.")

    async def _visit_session(
        self,
        name: str,
        session_id: UUID,
        allocation: _Allocation | None,
        inventory: dict[str, float | None] | None,
    ) -> None:
        manager = self._manager
        session = await _bounded(self._sessions.get(session_id))
        if session is None:
            # Keep the handoff note through create's return until the watcher sees the stored
            # session. The allocation's 35-minute deadline still applies if the caller vanishes.
            if allocation is None or not allocation.awaiting_store:
                await manager.fleet.delete(name)
            return
        if allocation is not None:
            allocation.awaiting_store = False
        if (
            inventory is not None
            and name not in inventory
            and not await manager.fleet.sprites.exists(name)
        ):
            manager.fleet.forget(name)
            await self._save_receipt(session_id)
            await self._remove(session_id)
            return
        if await self._status(session) in _FINAL:
            self._final_seen.setdefault(session_id, self._clock.monotonic())

        final_at = self._final_seen.get(session_id)
        if final_at is None or self._clock.monotonic() - final_at < _FINAL_GRACE:
            return
        await self._save_receipt(session_id)
        if await manager.fleet.delete(name):
            await self._remove(session_id)

    async def _status(self, session: Session) -> SessionStatus | None:
        # The receipt carries the status, is small and, unlike a release, never waits behind the
        # AI tool's own calls to this vault.
        try:
            receipt = await _bounded(self._vault.receipt(session.vault))
        except Exception:
            _LOG.warning("Could not read a vault's receipt.")
        else:
            if (receipt.session_id, receipt.employee_id) == (
                session.session_id,
                session.employee_id,
            ):
                self._receipt_seen[session.session_id] = receipt
            return receipt.status
        try:
            status = (await _bounded(self._vault.release(session.vault))).status
        except Exception:
            _LOG.warning("Could not read a vault's status.")
            return None
        # An older receipt must not deny an approval that the vault has since reported. Any other
        # status proves nothing: a vault that crashed and started again says `preparing`.
        seen = self._receipt_seen.get(session.session_id)
        proven = _PROVEN.get(status)
        if seen is not None and seen.status not in _FINAL and proven is not None:
            self._receipt_seen[session.session_id] = seen.model_copy(update={"status": proven})
        return status

    async def _save_receipt(self, session_id: UUID) -> None:
        receipt = self._receipt_seen.get(session_id)
        if receipt is None:
            return
        try:
            await _bounded(self._receipts.save(receipt))
        except Exception:
            _LOG.warning("Could not keep a vault receipt.")

    async def _keep_last_receipt(self, session_id: UUID) -> None:
        """Save what the vault says now, or what it said last, before it is deleted early."""
        try:
            session = await _bounded(self._sessions.get(session_id))
        except Exception:
            session = None
        if session is not None:
            await self._status(session)
        await self._save_receipt(session_id)

    async def keep_open_receipts(self) -> None:
        """At shutdown: approved text may be out already, and its record must not go too."""
        session_ids = await self._session_ids() or {}
        await asyncio.gather(*map(self._keep_last_receipt, session_ids.values()))

    async def _remove(self, session_id: UUID) -> None:
        await _bounded(self._sessions.remove(session_id))
        self._forget(session_id)

    def _forget(self, session_id: UUID) -> None:
        self._final_seen.pop(session_id, None)
        self._receipt_seen.pop(session_id, None)


@asynccontextmanager
async def vault_lifespan(
    manager: SpriteVaultManager, sessions: SessionStore, vault: VaultClient, receipts: ReceiptStore
) -> AsyncGenerator[None]:
    await manager.startup()
    watcher = VaultWatcher(sessions, vault, receipts, manager, manager.clock)
    watching = asyncio.create_task(watcher.run())
    try:
        yield
    finally:
        watching.cancel()
        try:
            await asyncio.gather(watching, return_exceptions=True)
            async with asyncio.timeout(_SHUTDOWN_RECEIPTS_TIMEOUT):
                await watcher.keep_open_receipts()
        except TimeoutError:
            _LOG.warning("Could not keep every receipt during shutdown.")
        finally:
            await manager.shutdown()
