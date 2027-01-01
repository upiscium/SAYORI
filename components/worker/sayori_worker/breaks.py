"""The breaks of an answer: right before a tool, and right after it (docs/talk/DESIGN.md, 4.6).

There the owner gets what is answered so far, and Claude gets what the owner wrote meanwhile. The
answer is never stopped for it, so no tool runs twice, and none that ran is told to Claude as one
that did not.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

READ_WITHIN = 150  # seconds: what comes later waits, so that this answer still ends in its time
HEARD_WITHIN = 3.0

NOT_RUN = "していません。その前に、本人が文を書きました。それを読んでから、まだ要るなら、もう一度使ってください。"
ADDED = """（返事の途中で、本人が書いた文です。前の文の続きか、直しか、別の用件です。ここまでに書いた返事は、もう本人に届いています。「しました」と返った道具は、もう一度使わないでください。）
"""


class Breaks:
    """One run of Claude. Its tools go through here, one at a time.

    `send`: give the owner what Claude wrote so far. `read`: give Claude what the owner wrote
    since then. Returns whether there is something it did not read yet: until it did, none of its
    tools runs, also none that it called at the same time as the last.
    """

    def __init__(
        self, send: Callable[[], Awaitable[None]], read: Callable[[], Awaitable[bool]]
    ) -> None:
        self._send, self._read = send, read
        self._one = asyncio.Lock()
        self._called: list[tuple[str, dict[str, Any]]] = []
        self._news = asyncio.Event()
        self.over = False  # the answer has ended: what Claude still calls does nothing

    def calls(self, name: str, given: dict[str, Any]) -> None:
        """Claude was heard to call a tool."""
        self._called.append((name, given))
        self._news.set()

    async def _heard(self, call: tuple[str, dict[str, Any]]) -> None:
        """The call itself comes another way than what Claude wrote, and may be the first to
        arrive. What was written before it has to be known by now."""
        try:
            async with asyncio.timeout(HEARD_WITHIN):
                while call not in self._called:
                    self._news.clear()
                    await self._news.wait()
        except TimeoutError:
            return
        self._called.remove(call)

    async def tool(
        self, name: str, given: dict[str, Any], run: Callable[[], Awaitable[Any]]
    ) -> Any:
        """Run a tool. None: it did not run, because the owner wrote something before it did."""
        async with self._one:
            await self._heard((name, dict(given)))
            if self.over:
                return None
            await self._send()
            if await self._read():
                return None
            out = await run()
            await self._read()
            return out
