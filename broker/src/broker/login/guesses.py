from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Final

_ATTEMPTS: Final = 5
WINDOW_SECONDS: Final = 60


@dataclass
class _Window:
    ends_at: float
    attempts: int = 0


class GuessLimiter:
    """Allows five attempts a minute for each key. A refused attempt does not extend the minute."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._windows: dict[Hashable, _Window] = {}

    def allow(self, key: Hashable) -> bool:
        """Count the attempt before it is checked, so that parallel guesses all count."""
        now = self._clock()
        self._windows = {k: w for k, w in self._windows.items() if now < w.ends_at}
        window = self._windows.setdefault(key, _Window(now + WINDOW_SECONDS))
        if window.attempts >= _ATTEMPTS:
            return False
        window.attempts += 1
        return True

    def forget(self, key: Hashable) -> None:
        self._windows.pop(key, None)
