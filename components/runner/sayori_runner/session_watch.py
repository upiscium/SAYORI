"""`session-watch`: tell the owner's phone which Claude Code sessions wait for an answer.

Every minute, without a model (docs/waiting/DESIGN.md, 4). Only the name of the session and of
its host go to ntfy: never what it asks.
"""

from datetime import datetime, timedelta
from typing import Any

from .commands import Context
from .inbox import InboxError
from .ntfy import NtfyError

# The owner may be about to answer: a short wait is no news.
WAIT = timedelta(minutes=3)
SILENT = timedelta(minutes=30)

TEXT = {
    "question": "質問に答えるのを待っています",
    "permission": "許可を待っています",
    "reply": "返事を待っています",
}
SILENT_TEXT = "30 分以上、セッションの様子が分かりません"


def _since(stamp: str, now: datetime) -> timedelta:
    return now - datetime.fromisoformat(stamp)


def _name(session: dict[str, Any]) -> str:
    return f"{session['name']}（{session['host']}）"


def watch(ctx: Context, now: datetime) -> int:
    try:
        seen = ctx.inbox.waiting_sessions()
    except InboxError as exc:
        if str(exc) == "status 404":  # an inbox-api from before the hosts' reports
            return 0
        print(f"session-watch: inbox failed ({exc})", file=ctx.err)
        return 1
    code = 0

    def told(title: str, text: str, link: str, sessions: list[Any], hosts: list[str]) -> None:
        """The mark comes after: better told twice than never."""
        nonlocal code
        try:
            ctx.ntfy.send(title, text, link)
            ctx.inbox.told_waiting(
                [{k: s[k] for k in ("host", "id", "since")} for s in sessions], hosts
            )
            print(
                f"session-watch: told about {len(sessions)} sessions, {len(hosts)} hosts",
                file=ctx.out,
            )
        except (NtfyError, InboxError) as exc:
            print(f"session-watch: failed ({type(exc).__name__})", file=ctx.err)
            code = 1

    inbox = f"{ctx.config.public_url}/"
    waits = [s for s in seen["waiting"] if not s["told"] and _since(s["since"], now) >= WAIT]
    if len(waits) == 1:
        # One tap opens the session itself, where the answer is given.
        told(_name(waits[0]), TEXT[waits[0]["state"]], waits[0]["url"] or inbox, waits, [])
    elif waits:
        lines = [f"{_name(s)}：{TEXT[s['state']]}" for s in waits]
        told(f"返事を待っているセッションが {len(waits)} 件", "\n".join(lines), inbox, waits, [])
    # `list_at` stops when the reports stop, and when the host cannot read its own list.
    silent = [
        h["host"]
        for h in seen["hosts"]
        if h["open"] and not h["told"] and h["list_at"] and _since(h["list_at"], now) >= SILENT
    ]
    if silent:
        told("、".join(silent), SILENT_TEXT, inbox, [], silent)
    return code
