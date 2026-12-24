"""`work`: what the owner asked for in the inbox, done within a minute or two.

Started every minute. Two questions to the inbox (no model): is a returned draft waiting for
a rewrite, and has GO been given to something? Only then is a model started.
(docs/reply/DESIGN.md, sections 6-8)
"""

from collections.abc import Callable, Mapping
from typing import Any

from . import ask_work, claude_cli, gmail_draft, muse, muse_work, reply
from .claude_cli import ClaudeError
from .commands import Context
from .inbox import InboxError
from .notify import item_url
from .ntfy import NtfyError

REVISE_FAILED = "直した版を作れませんでした"
MAX_REVISE_FAILURES = 3
# Written to the item before Gmail is touched. If it is still the last word after a run died,
# nobody knows whether a draft was made, so the next run asks the owner instead of trying again.
PLACE_STARTED = "sayori-place-started"
UNKNOWN_OUTCOME = (
    "前の処理の結果が分かりません。Gmail の下書きを確かめてください。"
    "出来ていなければ、もう一度 GO を出してください。"
)
PLACED = "Gmail の下書きに置きました。送信は Gmail で行ってください。"
NOT_PLACED = "Gmail の下書きを作れませんでした。もう一度 GO を出すか、閉じてください。"
MAYBE_PLACED = (
    "Gmail に、承認した内容と違う下書きが出来ている可能性があります。"
    "Gmail の下書きを確かめてください（送信はされていません）。"
)

Sleep = Callable[[float], None]


def work(ctx: Context, env: Mapping[str, str], sleep: Sleep | None = None) -> int:
    """One round. Returns 0 when everything that was tried worked (or nothing was waiting)."""
    # 澪's items are looked after only when she has the connector (docs/muse/DESIGN.md).
    way = muse.from_env(env)
    if way is not None and not way.connector:
        way = None
    ok = True
    try:
        returns = ctx.inbox.open_returns()
        waiting = ctx.inbox.go_given()
        if way is not None:
            ok &= muse_work.notify_new(ctx)
    except InboxError as exc:
        print(f"work: inbox failed ({exc})", file=ctx.err)
        return 1
    if not returns and not waiting:
        # The usual round for mail and 澪: nothing to do. 頼んだ用件 (docs/ask/DESIGN.md)
        # start a model only when one waits.
        return 0 if ask_work.round_(ctx, env, sleep) and ok else 1
    retry = {"sleep": sleep} if sleep else {}
    own_returns = [row for row in returns if not muse_work.is_hers(row)]
    style = reply.load_style(reply.self_dir(env)) if own_returns else ""
    for row in returns:
        if not muse_work.is_hers(row):
            ok &= _rewrite(row, ctx, env, style, retry)
        elif way is not None:
            ok &= muse_work.rewrite(row, ctx, way)
    for item in waiting:
        if not muse_work.is_hers(item):
            ok &= _put_out(item, ctx, env, retry)
        elif way is not None:
            ok &= muse_work.put_out(item, ctx, way)
        else:
            ok &= _no_way(item, ctx)
    ok &= ask_work.round_(ctx, env, sleep)
    return 0 if ok else 1


NO_WAY = (
    "澪 に繋ぐ設定がありません（SAYORI_MUSE_CONNECTOR）。"
    "設定してから、もう一度 GO を出してください。"
)


def _no_way(item: dict[str, Any], ctx: Context) -> bool:
    """An item of 澪's got GO, but this runner has no way to her: say so on the item."""
    try:
        if isinstance(item.get("id"), int):
            ctx.inbox.mark_send_failed(item["id"], NO_WAY)
    except InboxError as exc:
        print(f"work: inbox failed for item {item.get('id')} ({exc})", file=ctx.err)
    return False


def _events_since(item: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    """The item's records after its last record of type `kind`."""
    events = [e for e in item.get("events", []) if isinstance(e, dict)]
    last = max((i for i, e in enumerate(events) if e.get("type") == kind), default=-1)
    return events[last + 1 :]


def _comments(events: list[dict[str, Any]], prefix: str) -> int:
    return sum(
        1
        for e in events
        if e.get("type") == "comment" and str(e.get("body") or "").startswith(prefix)
    )


def _note_usage(ctx: Context, item_id: int, label: str, usage: Mapping[str, Any]) -> None:
    line = claude_cli.usage_line(usage)
    if line:
        ctx.inbox.add_comment(item_id, f"利用量（{label}）：{line}")


def _rewrite(
    row: dict[str, Any], ctx: Context, env: Mapping[str, str], style: str, retry: dict[str, Any]
) -> bool:
    item_id = row.get("item_id")
    thread_id = reply.thread_id_of(row.get("dedupe_key"))
    base, current, instruction = row.get("base_version"), row.get("draft"), row.get("instruction")
    if (
        not isinstance(item_id, int)
        or thread_id is None
        or not isinstance(base, int)
        or not isinstance(current, str)
        or not isinstance(instruction, str)
    ):
        # Not a mail reply SAYORI made: nothing here can rewrite it.
        # The owner can cancel the return.
        return True
    try:
        item = ctx.inbox.get_by_key(row["dedupe_key"])
        if item is None or item.get("id") != item_id:
            return True
        failures = _comments(_events_since(item, "returned"), REVISE_FAILED)
        if failures >= MAX_REVISE_FAILURES:
            return True  # tried enough; the record says so, the owner decides
        try:
            draft = claude_cli.with_retry(
                lambda: reply.revise(
                    thread_id, current=current, instruction=instruction, style=style, env=env
                ),
                **retry,
            )
        except ClaudeError as error:
            left = MAX_REVISE_FAILURES - failures - 1
            more = "次の回にもう一度試します。" if left else "これ以上は試しません。"
            ctx.inbox.add_comment(item_id, f"{REVISE_FAILED}（{failures + 1} 回目）。{more}")
            print(f"work: rewrite failed for item {item_id} ({error.kind})", file=ctx.err)
            return False
        current_now = ctx.inbox.deliver_revision(item_id, base, draft.body)
        if draft.caution:
            ctx.inbox.add_comment(item_id, f"注意：{draft.caution}")
        _note_usage(ctx, item_id, "直し", draft.usage)
        kept = "" if current_now else " (kept as an alternative)"
        print(f"work: delivered a rewrite for item {item_id}{kept}", file=ctx.out)
        return True
    except InboxError as exc:
        print(f"work: inbox failed for item {item_id} ({exc})", file=ctx.err)
        return False


def _put_out(
    item: dict[str, Any], ctx: Context, env: Mapping[str, str], retry: dict[str, Any]
) -> bool:
    item_id = item.get("id")
    key = item.get("dedupe_key")
    thread_id = reply.thread_id_of(key)
    draft = item.get("draft")
    body = draft.get("body") if isinstance(draft, dict) else None
    if not isinstance(item_id, int):
        return True
    try:
        if thread_id is None or not isinstance(body, str) or not body:
            _send_failed(ctx, item_id, "この項目は、Gmail の下書きにできません。")
            return False
        full = ctx.inbox.get_by_key(key)
        if full is None or full.get("id") != item_id:
            return True
        if _comments(_events_since(full, "go"), PLACE_STARTED):
            _send_failed(ctx, item_id, UNKNOWN_OUTCOME)
            print(f"work: unknown outcome for item {item_id}", file=ctx.err)
            return False
        ctx.inbox.add_comment(item_id, PLACE_STARTED)
        try:
            placed = _place(thread_id, body, env, retry)
        except gmail_draft.PlaceError as error:
            _send_failed(ctx, item_id, MAYBE_PLACED if error.created else NOT_PLACED)
            print(f"work: gmail draft failed for item {item_id} ({error.kind})", file=ctx.err)
            return False
        detail = PLACED + (f" {placed.view_url}" if placed.view_url else "")
        ctx.inbox.mark_sent(item_id, detail)
        _note_usage(ctx, item_id, "Gmail の下書き", placed.usage)
        print(f"work: put item {item_id} into gmail drafts", file=ctx.out)
        return True
    except InboxError as exc:
        print(f"work: inbox failed for item {item_id} ({exc})", file=ctx.err)
        return False


def _send_failed(ctx: Context, item_id: int, detail: str) -> None:
    """Record send_failed, then tell the phone once (docs/reply/DESIGN.md, section 7).

    Only after the record is made: the item leaves the GO list, so the next round does not
    come here again until the owner gives GO anew. An InboxError goes to the caller and nothing
    is sent. The notice carries the item's number and link only, never its title or text.
    """
    ctx.inbox.mark_send_failed(item_id, detail)
    try:
        ctx.ntfy.send(f"項目 {item_id}", "出せなかった", item_url(ctx.config, item_id))
    except NtfyError:
        print(f"work: could not notify about item {item_id}", file=ctx.err)


def _place(
    thread_id: str, body: str, env: Mapping[str, str], retry: dict[str, Any]
) -> gmail_draft.Placed:
    """Start again only when the session had no tools (then nothing was created)."""

    def once() -> gmail_draft.Placed:
        try:
            return gmail_draft.place(thread_id, body, env=env)
        except gmail_draft.PlaceError as error:
            if error.kind == claude_cli.TOOLS_UNAVAILABLE:
                raise ClaudeError(error.kind) from error
            raise

    try:
        return claude_cli.with_retry(once, **retry)
    except ClaudeError as error:
        raise gmail_draft.PlaceError(error.kind, created=False) from error
