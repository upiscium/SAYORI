"""頼んだ用件 in `work` (every minute) and the watch for requests without a result.

`work` takes the requests that wait for the runner, has each done (ask.py), and delivers the
result to the inbox. A request that has waited too long is told to the owner by `ask-watch`,
which uses no model and is started on its own, so it still speaks when `work` is stuck.
(docs/ask/DESIGN.md, sections 6 and 7)
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from . import ask, claude_cli
from .claude_cli import ClaudeError
from .commands import Context
from .inbox import InboxError
from .notify import item_url
from .ntfy import NtfyError

MAX_PER_ROUND = 5
STALE_SECONDS = 300
STALE_MARK = "sayori-stale-notified"
STALE_TEXT = "頼んだ用件に、まだ結果がありません"
# What the owner is told at once (asking.md#A1, the owner's decision of 2026-12-21).
TELL = {"needs_answer": "聞いています", "needs_go": "GO 待ち"}
STATES = ("requested", "go_given", "undo_requested")
WHEN_NO_TOOLS = {"requested": "failed", "go_given": "failed", "undo_requested": "undo_failed"}

Sleep = Callable[[float], None]


def _requests(ctx: Context) -> list[dict[str, Any]]:
    try:
        return ctx.inbox.open_requests()
    except InboxError:
        # An inbox-api from before requests existed answers 404: nothing to do, not a failure.
        return []


def round_(ctx: Context, env: Mapping[str, str], sleep: Sleep | None = None) -> bool:
    """One round. True when everything that was tried was delivered."""
    ok = True
    for item in _requests(ctx)[:MAX_PER_ROUND]:
        ok &= _one(item, ctx, env, sleep)
    return ok


def _do(item: Mapping[str, Any], env: Mapping[str, str], sleep: Sleep | None) -> ask.Result:
    state = item["state"]
    retry: dict[str, Any] = {"sleep": sleep} if sleep else {}

    def once() -> ask.Result:
        if state == "requested":
            return ask.handle_requested(item, env, datetime.now(UTC))
        if state == "go_given":
            return ask.handle_go(item, env)
        return ask.handle_undo(item, env)

    try:
        return claude_cli.with_retry(once, **retry)
    except ClaudeError:
        # The session had no tools, so nothing was written.
        return ask.Result(WHEN_NO_TOOLS[state], ask.NOT_NOW)


def _one(
    item: Mapping[str, Any], ctx: Context, env: Mapping[str, str], sleep: Sleep | None
) -> bool:
    item_id, state = item.get("id"), item.get("state")
    if not isinstance(item_id, int) or state not in STATES:
        return True
    result = _do(item, env, sleep)
    try:
        applied = ctx.inbox.deliver_result(
            item_id, state, result.outcome, result.text, list(result.actions)
        )
        line = claude_cli.usage_line(result.usage) if result.usage else None
        if line:
            ctx.inbox.add_comment(item_id, f"利用量（頼んだ用件）：{line}")
    except InboxError as exc:
        print(f"work: inbox failed for request {item_id} ({exc})", file=ctx.err)
        return False
    late = "" if applied else " (the request had moved on)"
    print(f"work: request {item_id} {result.outcome}{late}", file=ctx.out)
    if applied and result.outcome in TELL:
        _tell(ctx, item, TELL[result.outcome])
    return True


def _tell(ctx: Context, item: Mapping[str, Any], message: str) -> None:
    try:
        ctx.ntfy.send(str(item.get("title") or ""), message, item_url(ctx.config, item["id"]))
    except NtfyError:
        print(f"work: could not notify about request {item['id']}", file=ctx.err)


def _told(item: Mapping[str, Any]) -> bool:
    """Was the owner already told that this wait is long? (Since the last time it was asked.)"""
    events = [e for e in item.get("events") or [] if isinstance(e, dict)]
    last = max(
        (i for i, e in enumerate(events) if e.get("type") in ("asked", "go", "undo")), default=-1
    )
    return any(
        e.get("type") == "comment" and e.get("body") == STALE_MARK for e in events[last + 1 :]
    )


def watch(ctx: Context) -> int:
    """`ask-watch`: tell the owner, once, about each request that still has no result."""
    try:
        stale = ctx.inbox.stale_requests(STALE_SECONDS)
    except InboxError as exc:
        print(f"ask-watch: inbox failed ({exc})", file=ctx.err)
        return 1
    code = 0
    for item in stale:
        if not isinstance(item.get("id"), int) or _told(item):
            continue
        try:
            url = item_url(ctx.config, item["id"])
            ctx.ntfy.send(str(item.get("title") or ""), STALE_TEXT, url)
            ctx.inbox.add_comment(item["id"], STALE_MARK)
            print(f"ask-watch: told about request {item['id']}", file=ctx.out)
        except (NtfyError, InboxError) as exc:
            print(f"ask-watch: request {item['id']} failed ({type(exc).__name__})", file=ctx.err)
            code = 1
    return code
