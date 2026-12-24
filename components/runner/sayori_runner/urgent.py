"""`urgent`: mail that should not wait for the next digest (docs/urgent/DESIGN.md).

Started every 30 minutes in working hours. It sorts the unread mail of the last hour or so
(one Haiku start) and, for what is urgent and not yet in the inbox, makes the item at once
(with a reply draft when a reply is needed) and notifies.
"""

import json
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import claude_cli, gmail_triage, render
from .claude_cli import ClaudeError
from .commands import Context
from .inbox import InboxError
from .notify import notify_item
from .ntfy import NtfyError
from .slot import JST

# More than twice the interval: a run that was late or failed loses nothing. What was already
# made is found by its key and left alone, so the overlap costs no second item or notification.
WINDOW = timedelta(minutes=70)
MARK = "【急ぎ】"

# One failure is made good by the next round (the windows overlap); two in a row leave about
# an hour of urgent mail unseen, and the owner must not take the silence for "nothing urgent".
FAILURES_FILE = "urgent-failures.json"
FAILED_AFTER = 2
FAILED_TITLE = "急ぎのメールを確かめられていません"
FAILED_BODY = (
    "急ぎのメールの確認が、2 回以上続けて失敗しています。直るまで、急ぎのメールの通知は届きません。"
    "急ぎの連絡が無いか、Gmail を直接確かめてください。"
    "原因は、ホストの sayori-urgent の記録にあります。"
)


def failures_file(env: Mapping[str, str]) -> Path | None:
    """Next to the CLI's cache (`SAYORI_CACHE_DIR`, else `~/.cache/sayori`)."""
    path = claude_cli.cache_file(env)
    return path.parent / FAILURES_FILE if path else None


def _count_failure(env: Mapping[str, str]) -> int | None:
    """Add one to the failures in a row. None when the count could not be read or written."""
    path = failures_file(env)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {"failures": 0}
    except (OSError, ValueError):
        return None
    count = data.get("failures") if isinstance(data, dict) else None
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        return None
    count += 1
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"failures": count}), encoding="utf-8")
    except OSError:
        return None
    return count


def _reset_failures(env: Mapping[str, str]) -> None:
    path = failures_file(env)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _tell_failed(ctx: Context, env: Mapping[str, str], now: datetime) -> None:
    """Once a day at most (the key and `notified`), while the failures go on."""
    count = _count_failure(env)
    if count is not None and count < FAILED_AFTER:
        return
    key = f"urgent-failed:{now.astimezone(JST).date().isoformat()}"
    try:
        item, _ = ctx.inbox.create_notice(FAILED_TITLE, FAILED_BODY, key)
        notify_item(item, ctx.config, ctx.inbox, ctx.ntfy, ctx.out)
    except InboxError as exc:
        print(f"urgent: inbox failed ({exc})", file=ctx.err)
    except NtfyError as exc:
        print(f"urgent: ntfy failed ({exc})", file=ctx.err)


def urgent(
    ctx: Context,
    env: Mapping[str, str],
    now: datetime,
    sleep: Callable[[float], None] | None = None,
) -> int:
    retry: dict[str, Any] = {"sleep": sleep} if sleep else {}
    since = int((now - WINDOW).timestamp())
    try:
        triage = claude_cli.with_retry(
            lambda: gmail_triage.run(
                since, env=env, extra_criteria=gmail_triage.default_extra_criteria(env)
            ),
            **retry,
        )
    except ClaudeError as error:
        print(f"urgent: gmail failed ({error.kind})", file=ctx.err)
        _tell_failed(ctx, env, now)
        return 1
    _reset_failures(env)
    picked = [t for t in triage.threads if t.urgent and t.category != "drop"]
    usage = triage.usage
    try:
        fresh = tuple(t for t in picked if ctx.inbox.get_by_key(f"gmail:{t.thread_id}") is None)
        made = 0
        if fresh:
            # Drafts only for what is new: an urgent mail that needs a reply waits for GO.
            only = gmail_triage.Triage(threads=fresh, truncated=False, usage={})
            drafts = gmail_triage.write_drafts(only, env, **retry)
            usage = claude_cli.add_usage(usage, drafts.usage)
            result = gmail_triage.to_result(only, drafts)
            for entry in (*result.action, *result.info):
                fields = {"source": "gmail", "source_ref": render.safe_url(entry.url)}
                title, text = MARK + render.entry_title(entry), render.item_body(entry)
                if entry.draft:
                    item, created = ctx.inbox.create_approval(
                        title, text, entry.draft, entry.dedupe_key, **fields
                    )
                else:
                    item, created = ctx.inbox.create_notice(title, text, entry.dedupe_key, **fields)
                made += created
                notify_item(item, ctx.config, ctx.inbox, ctx.ntfy, ctx.out)
    except InboxError as exc:
        print(f"urgent: inbox failed ({exc})", file=ctx.err)
        return 1
    except NtfyError as exc:
        print(f"urgent: ntfy failed ({exc})", file=ctx.err)
        return 1
    seen = f"{len(triage.threads)} unread, {len(picked)} urgent, {made} new"
    line = claude_cli.usage_line(usage)
    print(f"urgent: {seen}" + (f" | {line}" if line else ""), file=ctx.out)
    return 0
