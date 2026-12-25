"""`worker-watch`: tell the owner's phone what the workers wait for, and how they ended.

Every minute, without a model (docs/worker/DESIGN.md, 5). It runs apart from what resumes the
workers, so it can also say that this has stopped. Only the title of the task goes to ntfy: never
a question, an operation or a result.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from .commands import Context
from .inbox import InboxError
from .notify import already_notified, item_url
from .ntfy import NtfyError

# The owner may be answering in the main session right now.
QUIET = timedelta(seconds=60)
STUCK = timedelta(minutes=5)
# Older ends are no news: they are from before this command, or from while the host was off.
RECENT = timedelta(hours=24)

LATE_MARK = "sayori-worker-late-told"
STUCK_MARK = "sayori-worker-stuck-told"
ASK_TEXT = {"needs_answer": "聞いています", "awaiting_go": "許可を待っています"}
END_TEXT = {"done": "済みました", "failed": "できませんでした"}
LATE_TEXT = "予約した確認が抜けています"
START_MARK = "sayori-worker-start-told"
START_TEXT = "頼んだ作業が始まっていません"
STUCK_TEXT = "答えた後、作業役が続きを始めていません"


def _age(item: dict[str, Any], field: str, now: datetime) -> timedelta:
    return now - datetime.fromisoformat(item[field])


def _marked(item: dict[str, Any], mark: str) -> bool:
    return any(e.get("type") == "comment" and e.get("body") == mark for e in item["events"])


def watch(ctx: Context, now: datetime) -> int:
    code = 0

    def told(item: dict[str, Any], task_id: int, title: str, text: str, mark: str | None) -> None:
        """Once for an item. The mark comes after: better told twice than never."""
        nonlocal code
        try:
            record = ctx.inbox.get_item(item["id"])
            if already_notified(record) if mark is None else _marked(record, mark):
                return
            ctx.ntfy.send(title, text, item_url(ctx.config, task_id))
            if mark is None:
                ctx.inbox.mark_notified(item["id"])
            else:
                ctx.inbox.add_comment(item["id"], mark)
            print(f"worker-watch: told about item {item['id']}", file=ctx.out)
        except (NtfyError, InboxError) as exc:
            print(f"worker-watch: item {item['id']} failed ({type(exc).__name__})", file=ctx.err)
            code = 1

    def each(path: str, tell: Callable[[dict[str, Any]], None]) -> None:
        nonlocal code
        try:
            items = ctx.inbox.worker_items(path)
        except InboxError as exc:
            if str(exc) != "status 404":  # an inbox-api from before the workers
                print(f"worker-watch: inbox failed ({exc})", file=ctx.err)
                code = 1
            return
        for item in items:
            tell(item)

    def open_ask(ask: dict[str, Any]) -> None:
        if _age(ask, "created_at", now) >= QUIET:
            told(ask, ask["id"], ask["worker"]["task_title"], ASK_TEXT[ask["state"]], None)

    def answered(ask: dict[str, Any]) -> None:
        if _age(ask, "updated_at", now) >= STUCK:
            told(ask, ask["id"], ask["worker"]["task_title"], STUCK_TEXT, STUCK_MARK)

    def requested(task: dict[str, Any]) -> None:
        if _age(task, "created_at", now) >= STUCK:
            told(task, task["id"], task["title"], START_TEXT, START_MARK)

    def active(task: dict[str, Any]) -> None:
        if task["worker"].get("check_late"):
            # Once for each check, so by the last one the task has.
            mark = f"{LATE_MARK}-{task['worker']['checks'][-1]['id']}"
            told(task, task["id"], task["title"], LATE_TEXT, mark)

    def ended(task: dict[str, Any]) -> None:
        if task["archived_at"] is None and _age(task, "updated_at", now) < RECENT:
            told(task, task["id"], task["title"], END_TEXT[task["state"]], None)

    each("asks?state=open", open_ask)
    each("asks?state=answered", answered)
    each("tasks?state=requested", requested)
    each("tasks?state=active", active)
    each("tasks?state=failed", ended)
    each("tasks?state=done", ended)
    return code
