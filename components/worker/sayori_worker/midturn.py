"""What the owner writes while Claude answers (docs/talk/DESIGN.md, 4.6).

The answer is stopped, and Claude writes it again with what was added. It is not stopped while a
tool works, nor before Claude heard what the tool said: Claude would then be told that the tool
did not run, though it did, and would do the same thing twice. So nothing is added in that time,
and once something is added, no tool starts until the next answer.
"""

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

ASK_SECONDS = 1.0
STOP_AT_MOST = 3  # answers in one turn
STOP_WITHIN = 150  # seconds: what comes later waits, so that this answer still ends in its time

NOT_RUN = "していません。本人が文を足したので、いったん止めました。"
AGAIN = """（返事の途中で、本人が文を足しました。書きかけの返事は、消えました。足された文は、前の文の続きか、直しか、別の用件です。前の文と合わせて、返事を始めから書いてください（印も、始めから付けます）。「しました」と返った道具は、もう一度使わないでください。）
"""


class Midturn:
    """One turn of Claude, and what is added to it."""

    def __init__(
        self, ask: Callable[[], Awaitable[list[Any]]], stop: Callable[[], Awaitable[Any]]
    ) -> None:
        self._ask, self._stop = ask, stop
        self._began = time.monotonic()
        self._heard = False
        self._called = 0  # tools that began since Claude was last heard to write
        self._working = 0  # and those that have not ended
        self._stopping = asyncio.Lock()
        self._taken = asyncio.Event()
        self._closed = False  # between two answers: a tool of the one before may still come
        self.added: list[Any] = []  # and not yet given to Claude: its answer is not one to keep

    def writes(self) -> None:
        """Claude begins to write: what the tools before it said has reached it."""
        self._heard, self._closed, self._called = True, False, 0

    async def tool(self, run: Callable[[], Awaitable[Any]]) -> Any:
        """Run a tool. None: it may not start any more."""
        if self.added or self._closed:
            return None
        self._called += 1
        self._working += 1
        try:
            return await run()
        finally:
            self._working -= 1

    async def take(self) -> list[Any]:
        """What was added, for the next answer."""
        async with self._stopping:  # a stop on its way must not reach the next answer
            added, self.added, self._closed = self.added, [], True
            self._taken.set()
            return added

    async def watch(self, more: Callable[[], bool]) -> None:
        """Ask for more, and stop the answer when there is. Runs beside it until it is cancelled.

        `more`: whether the turn can still take something on.
        """

        def free() -> bool:
            return self._heard and not (self._called or self._working) and more()

        stops = 0
        while stops < STOP_AT_MOST and time.monotonic() - self._began < STOP_WITHIN:
            # A tool may begin while it asks. What came then is not kept here, and waits again
            # when the turn ends.
            if free() and (added := await self._ask()) and free():
                self.added = added
                stops += 1
                self._taken.clear()
                async with self._stopping:
                    try:
                        await self._stop()
                    except Exception as exc:  # noqa: BLE001 — it ends in its own time then
                        why = type(exc).__name__
                        print(f"sayori-worker: not stopped ({why})", file=sys.stderr)
                await self._taken.wait()
            await asyncio.sleep(ASK_SECONDS)
