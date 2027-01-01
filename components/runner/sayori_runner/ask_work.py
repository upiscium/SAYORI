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
UNUSED = "後から書いた文が、入っていません"
STATES = ("requested", "go_given", "undo_requested")
WHEN_NO_TOOLS = {"requested": "failed", "go_given": "failed", "undo_requested": "undo_failed"}

Sleep = Callable[[float], None]


# Written to the request before the model is started. If it is still there at the next round
# (the run died, or its result could not be delivered), nobody knows what was written to the
# calendar: the owner is told to look, and nothing is tried again. A second try could enter
# the same event twice.
STARTED = "sayori-ask-started"
# Written before a result after which the owner has to look first: nothing the owner writes in the
# talk goes on from it by itself. (Both marks are read by inbox-api, service.py)
UNSURE = "sayori-ask-unsure"


def _requests(ctx: Context) -> tuple[list[dict[str, Any]], bool]:
    try:
        return ctx.inbox.open_requests(), True
    except InboxError as exc:
        if str(exc) == "status 404":
            # An inbox-api from before requests existed: nothing to do, not a failure.
            return [], True
        print(f"work: inbox failed for requests ({exc})", file=ctx.err)
        return [], False


def round_(ctx: Context, env: Mapping[str, str], sleep: Sleep | None = None) -> bool:
    """One round. True when everything that was tried was delivered."""
    waiting, ok = _requests(ctx)
    for item in waiting[:MAX_PER_ROUND]:
        ok &= _one(item, ctx, env, sleep)
    return ok


def _since_asked(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The records after the last time the owner asked for something on this request."""
    events = [e for e in item.get("events") or [] if isinstance(e, dict)]
    last = max(
        (i for i, e in enumerate(events) if e.get("type") in ("asked", "go", "undo")), default=-1
    )
    return events[last + 1 :]


def _marked(item: Mapping[str, Any], mark: str) -> bool:
    return any(e.get("type") == "comment" and e.get("body") == mark for e in _since_asked(item))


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
    try:
        if _marked(item, STARTED):
            _deliver(ctx, item, ask.Result(WHEN_NO_TOOLS[state], ask.UNKNOWN))
            print(f"work: request {item_id} had an unknown outcome", file=ctx.err)
            return False
        # Here the request is closed: what the owner wrote up to now is read, and what comes
        # from now on waits in the inbox for the result.
        now = ctx.inbox.add_comment(item_id, STARTED)
        if state == "requested" and now and isinstance(now.get("events"), list):
            item = {**item, "events": now["events"]}
    except InboxError as exc:
        print(f"work: inbox failed for request {item_id} ({exc})", file=ctx.err)
        return False
    try:
        result = _do(item, env, sleep)
    except Exception as exc:  # anything else: the calendar may or may not have been touched
        print(f"work: request {item_id} failed ({type(exc).__name__})", file=ctx.err)
        result = ask.Result(WHEN_NO_TOOLS[state], ask.UNKNOWN)
    try:
        applied = _deliver(ctx, item, result)
        line = claude_cli.usage_line(result.usage) if result.usage else None
        if line:
            ctx.inbox.add_comment(item_id, f"利用量（頼んだ用件）：{line}")
    except InboxError as exc:
        # The mark stays: the next round tells the owner that the outcome is unknown.
        print(f"work: inbox failed for request {item_id} ({exc})", file=ctx.err)
        return False
    late = "" if applied else " (the request had moved on)"
    print(f"work: request {item_id} {result.outcome}{late}", file=ctx.out)
    return True


def _deliver(ctx: Context, item: Mapping[str, Any], result: ask.Result) -> str:
    """Deliver a result, and tell the owner when it needs a look at once."""
    if ask.unsure(result.text):
        ctx.inbox.add_comment(item["id"], UNSURE)
    applied = ctx.inbox.deliver_result(
        item["id"], item["state"], result.outcome, result.text, list(result.actions)
    )
    news = [TELL[result.outcome]] if result.outcome in TELL else []
    if applied == "again":
        news = []  # the question has its answer already
    elif applied == "unused":
        news.append(UNUSED)
    if applied and news:
        _tell(ctx, item, "。".join(news))
    return applied


def _tell(ctx: Context, item: Mapping[str, Any], message: str) -> None:
    try:
        ctx.ntfy.send(str(item.get("title") or ""), message, item_url(ctx.config, item["id"]))
    except NtfyError:
        print(f"work: could not notify about request {item['id']}", file=ctx.err)


def watch(ctx: Context) -> int:
    """`ask-watch`: tell the owner, once, about each request that still has no result."""
    try:
        stale = ctx.inbox.stale_requests(STALE_SECONDS)
    except InboxError as exc:
        if str(exc) == "status 404":
            return 0  # an inbox-api from before requests existed
        print(f"ask-watch: inbox failed ({exc})", file=ctx.err)
        return 1
    code = 0
    for item in stale:
        if not isinstance(item.get("id"), int) or _marked(item, STALE_MARK):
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
