"""What 澪 (Muse) put into the inbox, looked after by `work` and by the digest.

- A new item of hers that waits for GO is notified (once).
- After GO, the approved draft goes to her as a `go` job; her answer becomes sent / send_failed.
  SAYORI cannot check what she really did outside: the record says it is her report.
- A returned draft goes to her as a `revise` job; her answer becomes the next draft.
- Her notices are one line each in the next digest.

`work` runs every minute and never waits for her: one round puts a job and wakes her, a later
round reads the answer. The job's ref is kept on the item as a comment (after the GO or the
return it belongs to). (docs/muse/DESIGN.md, section 7)
"""

from datetime import datetime
from typing import Any

from . import muse as muse_client
from . import render
from .collect import Collector, Entry, Result, failed
from .commands import Context
from .inbox import InboxClient, InboxError
from .muse import Muse, MuseError
from .notify import notify_item
from .ntfy import NtfyError

SOURCE = "muse"
JOB_MARK = "sayori-muse-job: "
DONE_MARK = "sayori-muse-done"
MAX_NOTE, MAX_DRAFT = 200, 20000

GO_TEXT = (
    "この項目に、本人が GO を出しました。draft の文面を一字も変えずに、項目が指す相手・場所へ"
    '出してください。出したら {"ok": true}、出せなかったら {"ok": false, "note": 短い理由} を '
    "answer で届けてください。draft と違う文面では出さないでください。"
)
REVISE_TEXT = (
    "本人が、この項目の下書きを差し戻しました。instruction に従って draft を直し、直した全文を "
    '{"ok": true, "draft": 全文} で answer に届けてください。'
    '直せなかったら {"ok": false}。外には何も出さないでください。'
)
SENT = "澪 が出したと報告しました（SAYORI は、実際に出たものを確かめていません）。"
NOT_SENT = "澪 が出せなかったと報告しました。もう一度 GO を出すか、閉じてください。"
NO_ANSWER = (
    "澪 から返事がありませんでした。出たかどうかは分かりません。"
    "澪 に確かめてから、もう一度 GO を出すか、閉じてください。"
)
NOT_REVISED = "澪 が直した版を作れませんでした。差し戻しを取り消すか、閉じてください。"


def is_hers(row: dict[str, Any]) -> bool:
    return row.get("source") == SOURCE


def _since(item: dict[str, Any], kind: str) -> list[str]:
    """The comments after the item's last record of type `kind`."""
    events = [e for e in item.get("events", []) if isinstance(e, dict)]
    last = max((i for i, e in enumerate(events) if e.get("type") == kind), default=-1)
    return [str(e.get("body") or "") for e in events[last + 1 :] if e.get("type") == "comment"]


def _ref(comments: list[str]) -> str | None:
    refs = [c.removeprefix(JOB_MARK) for c in comments if c.startswith(JOB_MARK)]
    return refs[-1] if refs else None


def _start(ctx: Context, way: Muse, item_id: int, kind: str, request: dict[str, Any]) -> None:
    """Put the job (the same one again if it is still open), wake her, then note the ref.
    If the wake-up fails nothing is noted, so the next round does this again."""
    job = ctx.inbox.create_job(kind, request, item_id)
    muse_client.wake(way, job["ref"])
    ctx.inbox.add_comment(item_id, JOB_MARK + job["ref"])
    print(f"work: asked muse ({kind}) for item {item_id}", file=ctx.out)


def notify_new(ctx: Context) -> bool:
    """Notify about her items that wait for GO and were not notified yet."""
    ok = True
    for row in ctx.inbox.items(state="awaiting_go", source=SOURCE):
        try:
            item = ctx.inbox.get_item(row["id"])
            if not any(e.get("type") == "notified" for e in item.get("events", [])):
                notify_item(item, ctx.config, ctx.inbox, ctx.ntfy, ctx.out)
        except (InboxError, NtfyError, KeyError) as exc:
            print(f"work: could not notify a muse item ({type(exc).__name__})", file=ctx.err)
            ok = False
    return ok


def put_out(row: dict[str, Any], ctx: Context, way: Muse) -> bool:
    """One round for an item of hers that GO was given to."""
    item_id = row.get("id")
    if not isinstance(item_id, int):
        return True
    try:
        item = ctx.inbox.get_item(item_id)
        draft = item.get("draft")
        text = draft.get("body") if isinstance(draft, dict) else None
        if not isinstance(text, str) or not text:
            ctx.inbox.mark_send_failed(item_id, "下書きがありません。")
            return False
        ref = _ref(_since(item, "go"))
        if ref is None:
            request = {
                "text": GO_TEXT,
                "item_id": item_id,
                "title": item.get("title"),
                "body": item.get("body"),
                "draft": text,
                "draft_version": item.get("draft_version"),
            }
            _start(ctx, way, item_id, "go", request)
            return True
        job = ctx.inbox.get_job(ref)
        state, answer = job.get("state"), job.get("answer")
        if state == "answered":
            if isinstance(answer, dict) and answer.get("ok") is True:
                ctx.inbox.mark_sent(item_id, SENT)
                print(f"work: muse reported item {item_id} as put out", file=ctx.out)
                return True
            note = answer.get("note") if isinstance(answer, dict) else None
            more = ""
            if isinstance(note, str) and note.strip():
                more = f"（澪 の説明：{render.one_line(note)[:MAX_NOTE]}）"
            ctx.inbox.mark_send_failed(item_id, NOT_SENT + more)
            _tell(ctx, item_id)
            print(f"work: muse could not put out item {item_id}", file=ctx.err)
            return False
        if state == "expired":
            ctx.inbox.mark_send_failed(item_id, NO_ANSWER)
            _tell(ctx, item_id)
            print(f"work: no answer from muse for item {item_id}", file=ctx.err)
            return False
        return True  # she is at it
    except (InboxError, MuseError) as exc:
        print(f"work: muse item {item_id} failed ({_word(exc)})", file=ctx.err)
        return False


def rewrite(row: dict[str, Any], ctx: Context, way: Muse) -> bool:
    """One round for an item of hers whose draft the owner returned."""
    item_id, base = row.get("item_id"), row.get("base_version")
    if not isinstance(item_id, int) or not isinstance(base, int):
        return True
    try:
        item = ctx.inbox.get_item(item_id)
        comments = _since(item, "returned")
        if DONE_MARK in comments:
            return True  # tried; the record says how it ended, the owner decides
        ref = _ref(comments)
        if ref is None:
            request = {
                "text": REVISE_TEXT,
                "item_id": item_id,
                "title": row.get("title"),
                "body": row.get("body"),
                "draft": row.get("draft"),
                "instruction": row.get("instruction"),
            }
            _start(ctx, way, item_id, "revise", request)
            return True
        job = ctx.inbox.get_job(ref)
        state, answer = job.get("state"), job.get("answer")
        if state not in ("answered", "expired"):
            return True
        draft = answer.get("draft") if isinstance(answer, dict) else None
        if (
            state == "answered"
            and isinstance(answer, dict)
            and answer.get("ok") is True
            and isinstance(draft, str)
            and draft.strip()
            and len(draft) <= MAX_DRAFT
        ):
            ctx.inbox.deliver_revision(item_id, base, draft)
            print(f"work: muse rewrote item {item_id}", file=ctx.out)
            return True
        ctx.inbox.add_comment(item_id, NOT_REVISED)
        ctx.inbox.add_comment(item_id, DONE_MARK)
        print(f"work: muse could not rewrite item {item_id}", file=ctx.err)
        return False
    except (InboxError, MuseError) as exc:
        print(f"work: muse item {item_id} failed ({_word(exc)})", file=ctx.err)
        return False


def _tell(ctx: Context, item_id: int) -> None:
    """Notify that an item of hers could not be put out (the item's title is not sent)."""
    try:
        ctx.ntfy.send(f"項目 {item_id}", "出せなかった", f"{ctx.config.public_url}/?item={item_id}")
    except NtfyError:
        print(f"work: could not notify about item {item_id}", file=ctx.err)


def _word(exc: Exception) -> str:
    return exc.kind if isinstance(exc, MuseError) else type(exc).__name__


def collector(inbox: InboxClient) -> Collector:
    """Her notices since the last digest, one line each under 知っておくこと."""

    def collect(since: datetime) -> Result:
        after = since.isoformat(timespec="microseconds")
        try:
            rows = inbox.items(state="any", source=SOURCE, kind="notice", created_after=after)
        except InboxError:
            return failed("inbox_failed")
        info = tuple(
            Entry("muse", "知らせ", str(row.get("title") or ""), "", f"muse-item:{row.get('id')}")
            for row in rows
        )
        return Result(ok=True, info=info)

    return collect
