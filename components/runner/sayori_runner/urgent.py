"""`urgent`: mail that should not wait for the next digest (docs/urgent/DESIGN.md).

Started every 30 minutes in working hours. It sorts the unread mail of the last hour or so
(one Haiku start) and, for what is urgent and not yet in the inbox, makes the item at once
(with a reply draft when a reply is needed) and notifies.
"""

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from . import claude_cli, gmail_triage, render
from .claude_cli import ClaudeError
from .commands import Context
from .inbox import InboxError
from .notify import notify_item
from .ntfy import NtfyError

# More than twice the interval: a run that was late or failed loses nothing. What was already
# made is found by its key and left alone, so the overlap costs no second item or notification.
WINDOW = timedelta(minutes=70)
MARK = "【急ぎ】"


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
        return 1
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
