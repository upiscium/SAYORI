"""Limit on failed logins, per source address. Kept in memory (a restart clears it)."""

import threading
from collections.abc import Callable
from dataclasses import dataclass

MAX_FAILURES = 5
BLOCK_SECONDS = 15 * 60
MAX_SOURCES = 4096


class Blocked(Exception):
    pass


@dataclass
class _Entry:
    failures: int = 0
    blocked_until: float | None = None


class LoginLimiter:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}

    def attempt(self, source: str, check: Callable[[], bool]) -> bool:
        """Run `check` (the passphrase comparison) and count its result.

        Raises `Blocked` without running `check` while the source is blocked. Attempts are
        run one at a time, so parallel requests cannot get more tries than the limit.
        """
        with self._lock:
            now = self._clock()
            entry = self._entries.get(source)
            if entry and entry.blocked_until is not None:
                if now < entry.blocked_until:
                    raise Blocked
                del self._entries[source]
                entry = None
            if check():
                self._entries.pop(source, None)
                return True
            if entry is None:
                self._make_room(now)
                entry = self._entries[source] = _Entry()
            entry.failures += 1
            if entry.failures >= MAX_FAILURES:
                entry.blocked_until = now + BLOCK_SECONDS
            return False

    def _make_room(self, now: float) -> None:
        if len(self._entries) < MAX_SOURCES:
            return
        for key, entry in list(self._entries.items()):
            if entry.blocked_until is not None and entry.blocked_until <= now:
                del self._entries[key]
        if len(self._entries) >= MAX_SOURCES:
            del self._entries[next(iter(self._entries))]
