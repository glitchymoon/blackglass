"""What one run of the checks has made on Fly.io, and the only code that deletes any of it."""

from .api import ApiError, Clock, Json, Sprites

PREFIX = "blackglass-check-"
# The Free plan allows three Sprites, and the user may have one of their own.
MAX_LIVE = 2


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
        self._tokens: list[str] = []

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

    def absent(self, name: str) -> None:
        """A claimed Sprite was not made. It stays ours, in case it appears late."""
        self._live.remove(name)

    def _disown(self, name: str) -> None:
        self._owned.discard(name)
        self._live.remove(name)

    def _claim_new(self, role: str) -> str:
        if len(self._live) >= MAX_LIVE:
            raise RuntimeError(f"a check tried to hold more than {MAX_LIVE} Sprites")
        return self.claim(role)

    def create(self, role: str, body: Json) -> str:
        name = self._claim_new(role)
        try:
            sprite = self._api.create_sprite({"name": name, **body})
        except ApiError as error:
            if error.code == "already_exists":
                self._disown(name)
            raise
        if sprite.get("backend") == "sprites_1":
            raise ApiError(None, "sprites_1", "turn on Sprites 2 in the organization's settings")
        return name

    def fork(self, source: str, checkpoint: str, role: str, api: Sprites | None = None) -> str:
        name = self._claim_new(role)
        try:
            (api or self._api).fork(source, checkpoint, name)
        except ApiError as error:
            if error.code == "already_exists":
                self._disown(name)
            elif error.denied:
                self.absent(name)
            raise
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
        self._api.create_grant(grant, service, source, target)
        return grant

    def ungrant(self, grant: str) -> None:
        self._api.delete_grant(grant, self._grants[grant])
        del self._grants[grant]

    def mint(self, body: Json) -> str:
        token, token_id = self._api.mint_token(body)
        self._tokens.append(token_id)
        return token

    def revoke_tokens(self) -> None:
        while self._tokens:
            self._api.revoke_token(self._tokens[-1])
            self._tokens.pop()

    def cleanup(self) -> list[str]:
        """Remove everything this run still has, and say what could not be removed."""
        problems: list[str] = []
        for grant in list(self._grants):
            try:
                self.ungrant(grant)
            except Exception as error:  # carry on to the rest
                problems.append(f"service grant {grant} ({error})")
        try:
            self.revoke_tokens()
        except Exception as error:  # carry on to the rest
            problems.append(f"a child token, which expires within 15 minutes ({error})")
        for name in reversed(list(self._live)):
            try:
                self.destroy(name)
            except Exception as error:  # carry on to the rest
                problems.append(f"Sprite {name} ({error})")
        # A create cut off by Ctrl-C can finish after the delete above found nothing.
        try:
            for sprite in self._api.list_sprites(self.label):
                name = str(sprite.get("name"))
                if name in self._owned and sprite.get("status") != "deleting":
                    self.destroy(name)
        except Exception as error:  # carry on to the rest
            problems.append(f"could not confirm that nothing is left ({error})")
        return problems
