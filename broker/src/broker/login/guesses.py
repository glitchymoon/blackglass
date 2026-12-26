from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Final

WINDOW_SECONDS: Final = 60
# Everyone can send attempts, so what is remembered about them has to stay small.
_MAX_KEYS: Final = 1000


@dataclass
class _Window:
    ends_at: float
    attempts: int = 0


class GuessLimiter:
    """Allows some attempts a minute for each key. A refused attempt does not extend the minute."""

    def __init__(self, attempts: int, clock: Callable[[], float]) -> None:
        self._attempts = attempts
        self._clock = clock
        self._windows: dict[Hashable, _Window] = {}

    def allow(self, key: Hashable) -> bool:
        """Count the attempt before it is checked, so that parallel guesses all count."""
        now = self._clock()
        self._windows = {k: w for k, w in self._windows.items() if now < w.ends_at}
        if key not in self._windows and len(self._windows) >= _MAX_KEYS:
            # Forget the oldest. Refusing the new one would let strangers lock everybody out.
            del self._windows[next(iter(self._windows))]
        window = self._windows.setdefault(key, _Window(now + WINDOW_SECONDS))
        if window.attempts >= self._attempts:
            return False
        window.attempts += 1
        return True

    def forget(self, key: Hashable) -> None:
        self._windows.pop(key, None)
