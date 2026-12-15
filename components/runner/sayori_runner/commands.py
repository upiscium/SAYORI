"""The commands. Each runs once and returns the exit code (0 done, 1 failed)."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO

from .config import Config
from .inbox import InboxClient, InboxError, InboxUnreachable
from .notify import item_url, notify_item
from .ntfy import NtfyClient, NtfyError
from .slot import Run

# Takes the run, returns the digest body in Markdown.
Compose = Callable[[Run], str]

MISSED_BODY = "予定の時刻から 30 分たっても、まとめが受信箱に入りませんでした。"
UNREACHABLE_TITLE = "受信箱に繋がりません"


def placeholder_compose(run: Run) -> str:
    """The digest content until #4 builds the real one."""
    return "（まとめの中身は、まだ作っていません）"


@dataclass(frozen=True)
class Context:
    config: Config
    inbox: InboxClient
    ntfy: NtfyClient
    out: TextIO
    err: TextIO


def digest(run: Run, ctx: Context, compose: Compose = placeholder_compose) -> int:
    try:
        body = compose(run)
    except Exception as exc:
        # Only the exception's type: its message may carry what was being summarised.
        print(f"digest: compose failed ({type(exc).__name__})", file=ctx.err)
        return 1
    try:
        item, created = ctx.inbox.create_notice(run.digest_title, body, run.digest_key)
        _report_item("digest", item["id"], created, ctx)
        notify_item(item, ctx.config, ctx.inbox, ctx.ntfy, ctx.out)
    except InboxError as exc:
        print(f"digest: inbox failed ({exc})", file=ctx.err)
        return 1
    except NtfyError as exc:
        print(f"digest: ntfy failed ({exc})", file=ctx.err)
        return 1
    return 0


def watchdog(run: Run, ctx: Context) -> int:
    try:
        if ctx.inbox.get_by_key(run.digest_key) is not None:
            print("watchdog: digest present", file=ctx.out)
            return 0
        print("watchdog: digest missing", file=ctx.out)
        item, created = ctx.inbox.create_notice(run.missed_title, MISSED_BODY, run.missed_key)
        _report_item("watchdog", item["id"], created, ctx)
        notify_item(item, ctx.config, ctx.inbox, ctx.ntfy, ctx.out)
    except InboxUnreachable as exc:
        print(f"watchdog: inbox unreachable ({exc})", file=ctx.err)
        # No item can be made, so ntfy is the only way left to say that something is wrong.
        try:
            ctx.ntfy.send(UNREACHABLE_TITLE, f"{run.label}を確かめられませんでした")
            print("watchdog: sent inbox-unreachable alert", file=ctx.out)
        except NtfyError as ntfy_exc:
            print(f"watchdog: ntfy failed ({ntfy_exc})", file=ctx.err)
        return 1
    except InboxError as exc:
        print(f"watchdog: inbox failed ({exc})", file=ctx.err)
        return 1
    except NtfyError as exc:
        print(f"watchdog: ntfy failed ({exc})", file=ctx.err)
        return 1
    return 0


def notify(item_id: int, ctx: Context) -> int:
    """Send the notification for one item by hand. There is no internal route to read an item
    by ID, so `events` is not checked and the title is `項目 <ID>`."""
    try:
        ctx.ntfy.send(f"項目 {item_id}", "通知の確認", item_url(ctx.config, item_id))
        print(f"notify: sent item {item_id}", file=ctx.out)
        first = ctx.inbox.mark_notified(item_id)
        if not first:
            print(f"notify: item {item_id} was already marked notified", file=ctx.out)
    except NtfyError as exc:
        print(f"notify: ntfy failed ({exc})", file=ctx.err)
        return 1
    except InboxError as exc:
        print(f"notify: inbox failed ({exc})", file=ctx.err)
        return 1
    return 0


def _report_item(command: str, item_id: int, created: bool, ctx: Context) -> None:
    if created:
        print(f"{command}: created item {item_id}", file=ctx.out)
    else:
        print(f"{command}: item {item_id} already exists", file=ctx.out)
