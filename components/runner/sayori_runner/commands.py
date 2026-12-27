"""The commands. Each runs once and returns the exit code (0 done, 1 failed)."""

from dataclasses import dataclass
from datetime import datetime
from typing import TextIO

from . import decisions, render, state
from .collect import Collectors, Result, TwoStep, failed
from .config import Config
from .inbox import InboxClient, InboxError, InboxUnreachable
from .notify import item_url, notify_item
from .ntfy import NtfyClient, NtfyError
from .slot import Run

DIGEST_PREFIX = "digest:"
MISSED_BODY = "予定の時刻から 30 分たっても、まとめが受信箱に入りませんでした。"
UNREACHABLE_TITLE = "受信箱に繋がりません"


@dataclass(frozen=True)
class Context:
    config: Config
    inbox: InboxClient
    ntfy: NtfyClient
    out: TextIO
    err: TextIO


def _decide(
    decide: decisions.Decide,
    results: dict[str, Result],
    shown: decisions.Shown,
    ctx: Context,
    now: datetime,
) -> decisions.Block | None:
    """今日決めること. Whatever goes wrong there, the digest itself is made."""
    try:
        block = decide(results, shown, now)
    except Exception as exc:
        # Only the exception's type: its message may carry what was being read.
        print(f"digest: decisions failed ({type(exc).__name__})", file=ctx.err)
        return None
    print(f"digest: decisions ok ({len(block.covered)} covered)", file=ctx.out)
    if block.trouble:
        print(f"digest: decisions {block.trouble}", file=ctx.err)
    return block


def digest(
    run: Run,
    ctx: Context,
    collectors: Collectors,
    started: datetime,
    decide: decisions.Decide | None = None,
) -> int:
    """Collect, make the single items (not notified), then the digest item, and notify.

    `started` is when this run began collecting: a source that succeeds is collected up to it.
    `decide` makes 今日決めること (docs/briefing/DESIGN.md); None leaves the digest as it was.
    """
    try:
        latest = ctx.inbox.latest(DIGEST_PREFIX)
        previous = state.cursors(latest, started, collectors)
    except InboxError as exc:
        print(f"digest: inbox failed ({exc})", file=ctx.err)
        return 1
    # Requests that wait for 澪 are all put first, so their answers are waited for together.
    for source, collect in collectors.items():
        if isinstance(collect, TwoStep):
            collect.start(previous.get(source, started - state.DEFAULT_BACK))
    results = {}
    for source, collect in collectors.items():
        since = previous.get(source, started - state.DEFAULT_BACK)
        try:
            result = collect(since)
        except Exception as exc:
            # Only the exception's type: its message may carry what was being collected.
            result = failed(type(exc).__name__)
        results[source] = result
        if result.ok:
            counts = f"{len(result.action)} action, {len(result.info)} info"
            print(f"digest: {source} ok ({counts})", file=ctx.out)
        else:
            print(f"digest: {source} failed ({result.error or 'no reason given'})", file=ctx.err)
    good = {source: result for source, result in results.items() if result.ok}
    if not good:
        print("digest: nothing could be collected", file=ctx.err)
        return 1
    shown = state.shown(latest)  # a run without 今日決めること hands it on as it is
    block = _decide(decide, results, shown, ctx, started) if decide else None
    body = render.digest_body(results, block)
    # A source that failed keeps its previous time, so its part comes with the next digest.
    times = previous | {source: started for source in good}
    usage = {s: render.one_line(r.usage) for s, r in good.items() if r.usage}
    if block is not None:
        shown = block.shown
        if block.usage:
            usage["decisions"] = block.usage
    recorded = True
    try:
        made = 0
        for source, result in good.items():
            for entry in result.action:
                fields = {"source": source, "source_ref": render.safe_url(entry.url)}
                title, text = render.entry_title(entry), render.item_body(entry)
                if entry.draft:
                    _, created = ctx.inbox.create_approval(
                        title, text, entry.draft, entry.dedupe_key, **fields
                    )
                else:
                    _, created = ctx.inbox.create_notice(title, text, entry.dedupe_key, **fields)
                made += created
        print(f"digest: created {made} items", file=ctx.out)
        item, created = ctx.inbox.create_notice(run.digest_title, body, run.digest_key)
        _report_item("digest", item["id"], created, ctx)
        if created:
            try:
                ctx.inbox.add_comment(item["id"], state.line(times, usage, shown))
                print(f"digest: recorded state on item {item['id']}", file=ctx.out)
            except InboxError as exc:
                # The item stays. The next run collects again from the record before this one.
                print(f"digest: could not record state ({exc})", file=ctx.err)
                recorded = False
        notify_item(item, ctx.config, ctx.inbox, ctx.ntfy, ctx.out)
    except InboxError as exc:
        print(f"digest: inbox failed ({exc})", file=ctx.err)
        return 1
    except NtfyError as exc:
        print(f"digest: ntfy failed ({exc})", file=ctx.err)
        return 1
    return 0 if recorded else 1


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
