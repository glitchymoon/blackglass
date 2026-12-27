"""What one run of the checks has made on Fly.io, and the only code that deletes any of it."""

from collections import Counter

from .api import ApiError, Clock, Json, Sprites

PREFIX = "blackglass-check-"
# The Free plan allows three Sprites, and the user may have one of their own.
MAX_LIVE = 2
# How often to look for something whose creation was never confirmed, and for how long to wait
# until a deletion is done.
LATE_CHECKS = 12
GONE_CHECKS = 24
WAIT_SECONDS = 5
CLEANUP_SECONDS = 300


class ForeignNameError(Exception):
    """Refused to delete a Sprite that this run did not create."""


class Run:
    def __init__(self, api: Sprites, clock: Clock, run_id: str) -> None:
        self.label = f"{PREFIX}{run_id}"
        self._api = api
        self._clock = clock
        # A Sprite takes one place while it is there or may still appear, and only then is its
        # name ours to delete.
        self._there: set[str] = set()
        # How many creates of each name never got a clear answer.
        self._unsure: Counter[str] = Counter()
        self._grants: dict[str, str] = {}
        self._unsure_grants: set[str] = set()
        # Names that Fly.io said were taken before this run could use them.
        self._foreign: list[str] = []

    def name(self, role: str) -> str:
        return f"{self.label}-{role}"

    def _held(self) -> set[str]:
        return self._there | set(+self._unsure)

    def holds(self, name: str) -> bool:
        """Whether this run has a Sprite of this name, or may have one."""
        return name in self._held()

    def expect(self, role: str) -> str:
        """Hold a place for a Sprite before anything can create it, so that cleanup covers it."""
        name = self.name(role)
        if not self.holds(name) and len(self._held()) >= MAX_LIVE:
            raise RuntimeError(
                f"this could make more than {MAX_LIVE} Sprites, counting any that may still appear"
            )
        self._unsure[name] += 1
        return name

    def refused(self, name: str) -> None:
        """Forget one expected create that surely made nothing."""
        self._unsure[name] -= 1

    def _made(self, name: str) -> None:
        self._unsure[name] -= 1
        self._there.add(name)

    def _failed(self, name: str, error: ApiError) -> None:
        if error.code == "already_exists":
            self.refused(name)
            if self._unsure[name] and name not in self._there:
                # An earlier create of ours, which never got a clear answer, made it after all.
                self._made(name)
            elif not self.holds(name):
                self._foreign.append(f"Sprite {name}")
        elif error.certain:
            self.refused(name)

    def create(self, role: str, body: Json) -> str:
        name = self.expect(role)
        try:
            sprite = self._api.create_sprite({"name": name, **body})
        except ApiError as error:
            self._failed(name, error)
            raise
        self._made(name)
        if sprite.get("backend") == "sprites_1":
            raise ApiError(None, "sprites_1", "turn on Sprites 2 in the organization's settings")
        return name

    def fork(self, source: str, checkpoint: str, role: str, api: Sprites | None = None) -> str:
        name = self.expect(role)
        try:
            (api or self._api).fork(source, checkpoint, name)
        except ApiError as error:
            self._failed(name, error)
            raise
        self._made(name)
        return name

    def _look(self, name: str) -> Json | None:
        """Read one of our Sprites, and note whether it is there."""
        sprite = self._api.get_sprite(name)
        if sprite is None:
            self._there.discard(name)
        elif name not in self._there:
            self._made(name)
        return sprite

    def _delete(self, name: str, api: Sprites) -> bool:
        """Ask to delete one of our Sprites if it is there, and say whether it was."""
        known = name in self._there
        sprite = self._look(name)
        if sprite is None and not known:
            return False
        # One "not found" about a Sprite we made could be an answer from before it was made.
        self._there.add(name)
        if sprite is None or sprite.get("status") != "deleting":
            api.delete_sprite(name)
        return True

    def destroy(self, name: str, api: Sprites | None = None) -> bool:
        """Delete one Sprite of this run, wait until it is gone, and say whether it was there.

        One that may still appear is waited for. If it does not, it keeps its place.

        Raises:
            ForeignNameError: if this run did not create the name.
        """
        if not name.startswith(PREFIX) or not self.holds(name):
            raise ForeignNameError(name)
        found = self._delete(name, api or self._api)
        for _ in range(LATE_CHECKS if self._unsure[name] else 0):
            if found:
                break
            self._clock.sleep(WAIT_SECONDS)
            found = self._delete(name, api or self._api)
        if not found:
            return False
        # Deletion finishes in the background and still counts against the plan until then.
        for _ in range(GONE_CHECKS):
            if self._look(name) is None:
                return True
            self._clock.sleep(WAIT_SECONDS)
        raise ApiError(None, "still_deleting", f"{name} is still there after two minutes")

    def grant(self, suffix: str, service: str, source: str, target: str) -> str:
        grant = self.name(suffix)
        self._grants[grant] = service
        self._unsure_grants.add(grant)
        try:
            self._api.create_grant(grant, service, source, target)
        except ApiError as error:
            if error.certain or error.code == "already_exists":
                del self._grants[grant]
                self._unsure_grants.discard(grant)
            if error.code == "already_exists":
                self._foreign.append(f"service grant {grant}")
            raise
        self._unsure_grants.discard(grant)
        return grant

    def ungrant(self, grant: str) -> None:
        self._api.delete_grant(grant, self._grants[grant])
        del self._grants[grant]

    def left(self) -> list[str]:
        """The names of everything this run has made, or may have."""
        return sorted(self._grants) + sorted(self._held())

    def cleanup(self) -> list[str]:
        """Remove everything this run still has, and say what could not be removed."""
        end = self._api.hurry(CLEANUP_SECONDS)
        failures = self._sweep()
        for attempt in range(GONE_CHECKS):
            unseen_only = (
                not failures and not self._there and set(self._grants) == (self._unsure_grants)
            )
            nothing = not self._held() and not self._grants
            if unseen_only and (nothing or attempt >= LATE_CHECKS):
                break
            if self._clock.monotonic() + WAIT_SECONDS >= end:
                break
            self._clock.sleep(WAIT_SECONDS)
            failures = self._sweep()
        unseen = "Fly.io never confirmed creating it and it has not appeared; look for it later"
        left = {f"service grant {grant}": unseen for grant in self._grants}
        left |= {f"Sprite {name}": unseen for name in sorted(self._held())}
        left |= {f"Sprite {name}": "it is still being deleted" for name in sorted(self._there)}
        left |= failures
        left |= dict.fromkeys(self._foreign, "the name was already taken, so it was left alone")
        return [f"{what} ({why})" for what, why in left.items()]

    def _sweep(self) -> dict[str, str]:
        """Delete whatever of this run is there by now, perhaps late. Returns what went wrong."""
        failures: dict[str, str] = {}
        # Grants first, because one may hold a page open to the internet.
        for grant, service in list(self._grants.items()):
            try:
                if self._api.delete_grant(grant, service) or grant not in self._unsure_grants:
                    del self._grants[grant]
                    self._unsure_grants.discard(grant)
            except Exception as error:  # carry on to the rest
                failures[f"service grant {grant}"] = str(error)
        for name in sorted(self._held()):
            try:
                if self._delete(name, self._api):
                    self._look(name)
            except Exception as error:  # carry on to the rest
                failures[f"Sprite {name}"] = str(error)
        return failures
