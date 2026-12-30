"""The owner's tasks as five small operations, for any caller: 頼む, a conversation, a script.

Plain values in, plain values out (JSON), no model. The caller says which task it means with
the `ref` that `list` gave, never with a place in a list: places move when a task is closed.
Every write goes through vault_ask (checked first, written only when nobody wrote in between,
and undone only while it is still as it was left).

    list   {range?, refs?, full?}          -> text (ready to show), tasks
    add    {title, due?, start?, again?}   -> text, action
    move   {ref, title?, due, start?}      -> text, action
    done   {ref, title?}                   -> text, action
    drop   {ref, title?}                   -> text, action
    undo   {action}                        -> text

Every answer has `ok` and `text` (for the owner, in Japanese). With `ok` false, `why` is one of
`not_set`, `unreachable`, `bad`, `not_found`, `exists`, `failed`; nothing was written, except
after `failed`, whose text says what to look at.
"""

import hashlib
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from . import vault_ask, vault_list
from .vault_ask import Context, OpenTask
from .vault_dav import Vault, VaultError

OPS = ("list", "add", "move", "done", "drop", "undo")
_KIND = {"add": "task_create", "move": "task_dates", "done": "task_done", "drop": "task_drop"}

GONE = "そのタスクは、もう開いていないか、見つかりません。一覧を取り直してください。"
OTHER = "番号の先は『{title}』で、言われた題と違います。何もしていません。"
EXISTS = "同じ題のタスクが、もうあります（{when}）。何もしていません。"


def ref(task: OpenTask) -> str:
    """A short name for this task's file. It stays the same while the file does."""
    return hashlib.sha256(task.path.encode("utf-8")).hexdigest()[:10]


def _no(why: str, text: str, **more: Any) -> dict[str, Any]:
    return {"ok": False, "why": why, "text": text} | more


def _shown(task: OpenTask) -> dict[str, Any]:
    return {
        "ref": ref(task),
        "title": task.title,
        "start": task.start,
        "due": task.due,
        "doing": task.doing,
    }


def call(op: str, args: Mapping[str, Any], env: Mapping[str, str], now: datetime) -> dict[str, Any]:
    """One operation. Never raises for what the caller gave or for the Vault being away."""
    if op not in OPS:
        return _no("bad", "知らない種類の操作です。")
    try:
        vault = vault_ask.connect(env)
        if vault is None:
            return _no("not_set", vault_ask.NOT_SET)
        if op == "undo":
            return _undo(args, vault)
        return _open(op, args, vault, vault_ask.load(vault, vault_ask.cache_file(env)), now)
    except VaultError:
        return _no("unreachable", vault_ask.NO_VAULT)


def _undo(args: Mapping[str, Any], vault: Vault) -> dict[str, Any]:
    action = args.get("action")
    if not isinstance(action, dict) or not str(action.get("kind")).startswith("task_"):
        return _no("bad", "取り消す操作の記録がありません。")
    undone = vault_ask.undo([action], vault)
    if undone.outcome == "undone":
        return {"ok": True, "text": undone.text}
    return _no("failed", undone.text)


def _open(
    op: str, args: Mapping[str, Any], vault: Vault, ctx: Context, now: datetime
) -> dict[str, Any]:
    by_ref = {ref(task): (n, task) for n, task in enumerate(ctx.tasks, 1)}
    if op == "list":
        return _list(args, ctx, by_ref, now)
    wish: dict[str, Any] = {"kind": _KIND[op]}
    if op == "add":
        wish |= {key: args.get(key) for key in ("title", "due", "start")}
        same = [t for t in ctx.tasks if t.title.strip() == str(args.get("title") or "").strip()]
        if same and args.get("again") is not True:
            when = "、".join(f"期限 {t.due}" if t.due else "期限なし" for t in same)
            return _no("exists", EXISTS.format(when=when), tasks=[_shown(t) for t in same])
    else:
        found = by_ref.get(str(args.get("ref")))
        if found is None:
            return _no("not_found", GONE)
        number, task = found
        said = args.get("title")
        if isinstance(said, str) and said.strip() and said.strip() != task.title.strip():
            return _no("not_found", OTHER.format(title=task.title), tasks=[_shown(task)])
        wish |= {"task": number, "due": args.get("due"), "start": args.get("start")}
    # The caller has named one file, so there is no question about tasks of the same title.
    result = vault_ask.apply([wish], ctx, vault, now, "", asked_back=True)
    if result.outcome == "done" and result.actions:
        return {"ok": True, "text": result.text + "。", "action": result.actions[0]}
    return _no("bad" if result.unclear else "failed", result.text)


def _list(
    args: Mapping[str, Any],
    ctx: Context,
    by_ref: Mapping[str, tuple[int, OpenTask]],
    now: datetime,
) -> dict[str, Any]:
    which, refs = args.get("range") or "all", args.get("refs")
    if which not in vault_list.RANGES:
        return _no("bad", "一覧の範囲が読み取れません。")
    today = vault_ask.today(now)
    picked = None
    if isinstance(refs, list):
        picked = [by_ref[str(r)][1] for r in dict.fromkeys(map(str, refs)) if str(r) in by_ref]
    text = vault_list.build(
        ctx.tasks,
        today,
        which,
        picked=picked,
        full=args.get("full") is True,
        unseen=ctx.unseen,
    )
    tasks = picked if picked is not None else vault_list.within(ctx.tasks, today, which)
    return {"ok": True, "text": text, "tasks": [_shown(t) for t in tasks]}
