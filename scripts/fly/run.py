"""What one run of the checks has made on Fly.io, and the only code that deletes any of it."""

from .api import ApiError, Clock, Json, Sprites

PREFIX = "blackglass-check-"
# The Free plan allows three Sprites, and the user may have one of their own.
MAX_LIVE = 2
# How long cleanup keeps looking for something whose creation was never confirmed.
LATE_CHECKS = 12
LATE_SECONDS = 5


class ForeignNameError(Exception):
    """Refused to delete a Sprite that this run did not create."""


class Run:
    def __init__(self, api: Sprites, clock: Clock, run_id: str) -> None:
        self.label = f"{PREFIX}{run_id}"
        self._api = api
        self._clock = clock
        self._owned: set[str] = set()
        self._live: list[str] = []
        self._grants: dict[str, str] = {}
        # Names sent to Fly.io without a clear answer, so they may still appear.
        self._unsure: set[str] = set()
        self._unsure_grants: dict[str, str] = {}

    def name(self, role: str) -> str:
        return f"{self.label}-{role}"

    def claim(self, role: str) -> str:
        """Note a name before anything can create it, so that cleanup covers a half-made Sprite."""
        name = self.name(role)
        self._owned.add(name)
        if name not in self._live:
            self._live.append(name)
        return name

    def holds(self, name: str) -> bool:
        """Whether this run has a Sprite of this name, or may have one."""
        return name in self._live

    def expect(self, role: str) -> str:
        """Claim a name that something other than this run is about to try to create."""
        return self._claim_new(role)

    def settle(self, name: str) -> bool:
        """Wait to see whether an expected Sprite appears, delete it, and say whether it did."""
        for attempt in range(LATE_CHECKS):
            if attempt:
                self._clock.sleep(LATE_SECONDS)
            if self._api.get_sprite(name) is not None:
                self._unsure.discard(name)
                self.destroy(name)
                return True
        # Its place is free again, and cleanup still looks for it.
        self.absent(name)
        return False

    def never_made(self, name: str) -> None:
        self._unsure.discard(name)
        self.absent(name)

    def absent(self, name: str) -> None:
        """A claimed Sprite was not made. It stays ours, in case it appears late."""
        self._live.remove(name)

    def _failed(self, name: str, error: ApiError, *, first: bool) -> None:
        # Someone else can only hold a name that this run had not sent before.
        if error.code == "already_exists" and first:
            self._disown(name)
        elif error.certain and error.code != "already_exists":
            self.never_made(name)

    def _disown(self, name: str) -> None:
        self._owned.discard(name)
        self._unsure.discard(name)
        self._live.remove(name)

    def _claim_new(self, role: str) -> str:
        if len(self._live) >= MAX_LIVE:
            raise RuntimeError(f"a check tried to hold more than {MAX_LIVE} Sprites")
        name = self.claim(role)
        self._unsure.add(name)
        return name

    def create(self, role: str, body: Json) -> str:
        first = self.name(role) not in self._owned
        name = self._claim_new(role)
        try:
            sprite = self._api.create_sprite({"name": name, **body})
        except ApiError as error:
            self._failed(name, error, first=first)
            raise
        self._unsure.discard(name)
        if sprite.get("backend") == "sprites_1":
            raise ApiError(None, "sprites_1", "turn on Sprites 2 in the organization's settings")
        return name

    def fork(self, source: str, checkpoint: str, role: str, api: Sprites | None = None) -> str:
        first = self.name(role) not in self._owned
        name = self._claim_new(role)
        try:
            (api or self._api).fork(source, checkpoint, name)
        except ApiError as error:
            self._failed(name, error, first=first)
            raise
        self._unsure.discard(name)
        return name

    def destroy(self, name: str, api: Sprites | None = None) -> None:
        """Delete one Sprite of this run and wait until it is gone.

        Raises:
            ForeignNameError: if this run did not create the name.
        """
        if not name.startswith(PREFIX) or name not in self._owned:
            raise ForeignNameError(name)
        (api or self._api).delete_sprite(name)
        # Deletion finishes in the background and still counts against the plan until then.
        for _ in range(60):
            if self._api.get_sprite(name) is None:
                break
            self._clock.sleep(2)
        else:
            raise ApiError(None, "still_deleting", f"{name} is still there after two minutes")
        if name in self._live:
            self._live.remove(name)

    def grant(self, suffix: str, service: str, source: str, target: str) -> str:
        grant = self.name(suffix)
        self._grants[grant] = service
        self._unsure_grants[grant] = service
        try:
            self._api.create_grant(grant, service, source, target)
        except ApiError as error:
            if error.certain or error.code == "already_exists":
                del self._grants[grant], self._unsure_grants[grant]
            raise
        del self._unsure_grants[grant]
        return grant

    def ungrant(self, grant: str) -> None:
        self._api.delete_grant(grant, self._grants[grant])
        del self._grants[grant]

    def cleanup(self) -> list[str]:
        """Remove everything this run still has, and say what could not be removed."""
        problems: list[str] = []
        for grant in list(self._grants):
            try:
                existed = self._api.delete_grant(grant, self._grants.pop(grant))
                if existed:
                    self._unsure_grants.pop(grant, None)
            except Exception as error:  # carry on to the rest
                problems.append(f"service grant {grant} ({error})")
        for name in reversed(list(self._live)):
            try:
                self.destroy(name)
            except Exception as error:  # carry on to the rest
                problems.append(f"Sprite {name} ({error})")
        failure = self._sweep()
        for _ in range(LATE_CHECKS):
            if not failure and not self._unsure and not self._unsure_grants:
                break
            self._clock.sleep(LATE_SECONDS)
            failure = self._sweep()
        if failure:
            problems.append(f"could not confirm that nothing is left ({failure})")
        unseen = [f"Sprite {name}" for name in sorted(self._unsure)]
        unseen += [f"service grant {grant}" for grant in sorted(self._unsure_grants)]
        problems += [
            f"{what} (Fly.io never confirmed creating it and it has not appeared; look for it "
            "again later)"
            for what in unseen
        ]
        return problems

    def _sweep(self) -> str:
        """Delete what a create without a clear answer made after all, perhaps late.

        Returns what went wrong, or nothing.
        """
        failure = ""
        try:
            for sprite in self._api.list_sprites(self.label):
                name = str(sprite.get("name"))
                if name in self._owned:
                    self._unsure.discard(name)
                    if sprite.get("status") != "deleting":
                        self.destroy(name)
        except Exception as error:  # the grants still need a look
            failure = str(error)
        for grant, service in list(self._unsure_grants.items()):
            try:
                if self._api.delete_grant(grant, service):
                    del self._unsure_grants[grant]
            except Exception as error:  # carry on to the rest
                failure = str(error)
        return failure
