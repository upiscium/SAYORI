"""Read-only queries."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

from . import shown
from .service import REQUEST_OPEN_STATES, WORKER_KINDS, NotFound

# Kinds with their own routes: their makers' lists and 澪 do not get them with the others.
OWN_ROUTE_KINDS = ("request", *WORKER_KINDS)
# A check nobody took this long after its time, or taken this long ago and still not made, has
# been missed. Worked out here on reading: what takes the checks up cannot report its own end.
CHECK_LATE_MINUTES = 10
CHECK_STUCK_MINUTES = 60


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _late_tasks(conn: sqlite3.Connection) -> set[int]:
    """The tasks that go on, with a check that was missed."""

    def ago(minutes: int) -> str:
        return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat(timespec="microseconds")

    rows = conn.execute(
        "SELECT c.task_id FROM worker_checks c JOIN items i ON i.id = c.task_id"
        " WHERE i.state IN ('running', 'waiting') AND ("
        "   (c.state = 'scheduled' AND c.due_at < ?)"
        "   OR (c.state = 'resumed' AND c.updated_at < ?))",
        (ago(CHECK_LATE_MINUTES), ago(CHECK_STUCK_MINUTES)),
    ).fetchall()
    return {r["task_id"] for r in rows}


def _progress(conn: sqlite3.Connection) -> dict[int, str]:
    """What a task that goes on is at, where its state alone does not say it."""
    rows = conn.execute(
        "SELECT i.id, i.state, t.session_id,"
        " EXISTS (SELECT 1 FROM worker_asks a JOIN items q ON q.id = a.item_id"
        "   WHERE a.task_id = i.id AND q.state IN ('needs_answer', 'awaiting_go')) AS asks,"
        " EXISTS (SELECT 1 FROM worker_checks c"
        "   WHERE c.task_id = i.id AND c.state = 'scheduled') AS checks"
        " FROM items i JOIN worker_tasks t ON t.item_id = i.id"
        " WHERE i.state IN ('running', 'waiting')"
    ).fetchall()
    found = {}
    for r in rows:
        if r["state"] == "running":
            if r["session_id"] is None:  # the program still makes the worktree
                found[r["id"]] = "preparing"
        elif r["asks"]:
            found[r["id"]] = "answer"
        elif r["checks"]:
            found[r["id"]] = "check"
    return found


def list_items(
    path: str, kind: str | None, state: str | None, archived: bool = False
) -> dict[str, Any]:
    """Items that are not archived, or (`archived`) only the archived ones, newest archive first.

    The counts do not follow the filters: the first two count items that are not archived.
    """
    where = ["archived_at IS NOT NULL" if archived else "archived_at IS NULL"]
    args = []
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if state:
        where.append("state = ?")
        args.append(state)
    sql = "SELECT * FROM items WHERE " + " AND ".join(where)
    if archived:
        sql += " ORDER BY archived_at DESC, id DESC"
    else:
        sql += " ORDER BY (state IN ('awaiting_go', 'needs_answer')) DESC, created_at DESC, id DESC"
    with closing(_connect(path)) as conn:
        late = _late_tasks(conn)
        progress = _progress(conn)
        items = [
            dict(r) | {"check_late": r["id"] in late, "progress": progress.get(r["id"])}
            for r in conn.execute(sql, args)
        ]
        items.sort(key=lambda item: not item["check_late"])  # stable: the rest keeps its order
        counts = conn.execute(
            "SELECT"
            " COALESCE(SUM(archived_at IS NULL AND state = 'awaiting_go'), 0) AS a,"
            " COALESCE(SUM(archived_at IS NULL AND state = 'unread'), 0) AS u,"
            " COALESCE(SUM(archived_at IS NULL AND kind IN ('request', 'worker_ask')"
            "   AND state = 'needs_answer'), 0) AS n,"
            " COALESCE(SUM(archived_at IS NOT NULL), 0) AS x FROM items"
        ).fetchone()
    return {
        "items": items,
        "awaiting_go_count": counts["a"],
        "unread_count": counts["u"],
        "needs_answer_count": counts["n"],
        "archived_count": counts["x"],
    }


def get_item(path: str, item_id: int) -> dict[str, Any]:
    with closing(_connect(path)) as conn:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise NotFound(item_id)
        item = dict(row)
        draft = conn.execute(
            "SELECT version, body, author, created_at FROM drafts"
            " WHERE item_id = ? AND version = ?",
            (item_id, item["draft_version"]),
        ).fetchone()
        events = conn.execute(
            "SELECT type, actor, body, draft_version, created_at FROM events"
            " WHERE item_id = ? ORDER BY created_at, id",
            (item_id,),
        ).fetchall()
        actions = conn.execute(
            "SELECT seq, kind, summary, state FROM request_actions WHERE item_id = ? ORDER BY seq",
            (item_id,),
        ).fetchall()
    item["draft"] = dict(draft) if draft else None
    item["events"] = [dict(e) for e in events]
    if item["kind"] == "request":
        # The browser gets what was done, not the target or the old value.
        item["actions"] = [dict(a) for a in actions]
    if item["kind"] in WORKER_KINDS:
        with closing(_connect(path)) as conn:
            item["worker"] = worker_details(conn, item_id, item["kind"])
    return item


def _task_result(conn: sqlite3.Connection, task_id: int) -> str | None:
    row = conn.execute(
        "SELECT body FROM events WHERE item_id = ? AND type = 'answered' ORDER BY id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return None if row is None else row["body"]


def _task_before(conn: sqlite3.Connection, task_id: int | None) -> dict[str, Any] | None:
    """The finished task this one goes on from."""
    if task_id is None:
        return None
    row = conn.execute("SELECT id, title, body FROM items WHERE id = ?", (task_id,)).fetchone()
    return dict(row) | {"result": _task_result(conn, task_id)}


def _settled(conn: sqlite3.Connection, task_id: int) -> bool:
    """The human is asked whether the change goes to GitHub, or it went: the switch is over."""
    row = conn.execute(
        "SELECT 1 FROM worker_asks WHERE task_id = ? AND tool = ?", (task_id, shown.PUBLISH_TOOL)
    ).fetchone()
    return row is not None


# A step of a task is kept as a comment: the version before shows it as it reads.
STEP, STEP_REPORT = "聞かずに続けた：\n", "\n\nここまでの報告：\n"


def worker_steps(conn: sqlite3.Connection, task_id: int) -> list[dict[str, Any]]:
    """Where the worker went on without a question: what it had found, and what came next."""
    rows = conn.execute(
        "SELECT body, created_at FROM events WHERE item_id = ? AND type = 'comment'"
        " AND actor = 'sayori' AND substr(body, 1, ?) = ? ORDER BY id",
        (task_id, len(STEP), STEP),
    )
    out = []
    for row in rows:
        lines, _, report = row["body"].removeprefix(STEP).partition(STEP_REPORT)
        next_ = [line.removeprefix("- ") for line in lines.split("\n")]
        out.append({"at": row["created_at"], "report": report, "next": next_})
    return out


def task_end(conn: sqlite3.Connection, task_id: int) -> dict[str, Any] | None:
    """How a task ends, as the worker's program says it, and what the human pressed since. None
    until the program said it."""
    end = conn.execute("SELECT * FROM worker_ends WHERE task_id = ?", (task_id,)).fetchone()
    if end is None:
        return None
    read = conn.execute(
        "SELECT until FROM worker_untils WHERE task_id = ? AND text_id IS NULL", (task_id,)
    ).fetchone()
    ahead, until = bool(end["ahead"]), read and read["until"]
    # What the human pressed since the worker's program looked last holds already.
    pressed = conn.execute(
        "SELECT t.ahead, t.created_at, u.until FROM worker_texts t"
        " LEFT JOIN worker_untils u ON u.text_id = t.id"
        " WHERE t.task_id = ? AND t.ahead IS NOT NULL ORDER BY t.id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if pressed and pressed["created_at"] > end["updated_at"]:
        ahead = bool(pressed["ahead"])
        if until is not None:  # else the task has no such thing
            until = pressed["until"] or ("pr" if ahead else "change")
    return {
        "ahead": ahead,
        "choice": bool(end["choice"]),
        "closed": end["closed_at"] is not None,
        "settled": _settled(conn, task_id),
        "until": until,
    }


def worker_details(conn: sqlite3.Connection, item_id: int, kind: str) -> dict[str, Any]:
    """What an item of a worker kind has besides the columns of `items`."""
    if kind == "worker_task":
        row = conn.execute("SELECT * FROM worker_tasks WHERE item_id = ?", (item_id,)).fetchone()
        asks = conn.execute(
            "SELECT i.id, i.state, i.title, i.created_at FROM items i"
            " JOIN worker_asks a ON a.item_id = i.id WHERE a.task_id = ? ORDER BY i.id",
            (item_id,),
        ).fetchall()
        checks = conn.execute(
            "SELECT id, tool_use_id, due_at, what, done_when, command, state, updated_at"
            " FROM worker_checks WHERE task_id = ? ORDER BY id",
            (item_id,),
        ).fetchall()
        texts = conn.execute(
            "SELECT t.id, t.via, t.text, t.ahead, t.created_at, t.given_at, t.read_at,"
            " t.withdrawn_at, u.until FROM worker_texts t"
            " LEFT JOIN worker_untils u ON u.text_id = t.id WHERE t.task_id = ? ORDER BY t.id",
            (item_id,),
        ).fetchall()
        end = task_end(conn, item_id)
        return {
            "texts": [
                dict(t) | {"ahead": None if t["ahead"] is None else bool(t["ahead"])} for t in texts
            ],
            "end": end,
            "until": end and end["until"],
            "steps": worker_steps(conn, item_id),
            "checks": [dict(c) for c in checks],
            "check_late": item_id in _late_tasks(conn),
            "progress": _progress(conn).get(item_id),
            "active_at": row["active_at"],
            "project": row["project"],
            "session_id": row["session_id"],
            "asks": [dict(a) for a in asks],
            "after": _task_before(conn, row["after_task_id"]),
            "result": _task_result(conn, item_id),
        }
    row = conn.execute(
        "SELECT a.*, t.project, t.session_id, i.title AS task_title, i.body AS task_text"
        " FROM worker_asks a"
        " JOIN worker_tasks t ON t.item_id = a.task_id JOIN items i ON i.id = a.task_id"
        " WHERE a.item_id = ?",
        (item_id,),
    ).fetchone()
    tool_input = json.loads(row["input"])
    question = row["tool"] == "AskUserQuestion"
    return {
        "task_id": row["task_id"],
        "task_title": shown.title(row["task_title"]),
        "task_text": row["task_text"],
        "project": row["project"],
        "session_id": row["session_id"],
        "tool_use_id": row["tool_use_id"],
        "tool": row["tool"],
        "input": tool_input,
        "shown": None if question else shown.operation(row["tool"], tool_input),
        "answer": None if row["answer"] is None else json.loads(row["answer"]),
        "answered_via": row["answered_via"],
    }


def open_requests(path: str, older_than_seconds: int | None = None) -> list[dict[str, Any]]:
    """Requests that wait for the runner, the longest-waiting first, with records and operations.

    With `older_than_seconds`: only the ones not touched for that long (no result came).
    """
    marks = ", ".join("?" for _ in REQUEST_OPEN_STATES)
    sql = f"SELECT * FROM items WHERE kind = 'request' AND state IN ({marks})"  # noqa: S608
    args: list[Any] = list(REQUEST_OPEN_STATES)
    if older_than_seconds is not None:
        limit = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        sql += " AND updated_at < ?"
        args.append(limit.isoformat(timespec="microseconds"))
    out = []
    with closing(_connect(path)) as conn:
        for row in conn.execute(sql + " ORDER BY updated_at, id", args).fetchall():
            d = dict(row)
            d["events"] = [
                dict(e)
                for e in conn.execute(
                    "SELECT type, actor, body, draft_version, created_at FROM events"
                    " WHERE item_id = ? ORDER BY created_at, id",
                    (d["id"],),
                )
            ]
            d["actions"] = [
                dict(a) | {"before": None if a["before"] is None else json.loads(a["before"])}
                for a in conn.execute(
                    'SELECT seq, kind, target, "before", summary, state, created_at, updated_at'
                    " FROM request_actions WHERE item_id = ? ORDER BY seq",
                    (d["id"],),
                )
            ]
            out.append(d)
    return out


def get_item_by_key(path: str, dedupe_key: str) -> dict[str, Any]:
    with closing(_connect(path)) as conn:
        row = conn.execute("SELECT id FROM items WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
    if row is None:
        raise NotFound(dedupe_key)
    return get_item(path, row["id"])


def latest_item_by_key_prefix(path: str, key_prefix: str) -> dict[str, Any]:
    """The newest item whose dedupe_key starts with `key_prefix` (ties: the larger id).

    The prefix is compared as text (no LIKE, so `%` and `_` match only themselves, and case
    counts). A NULL dedupe_key matches nothing.
    """
    with closing(_connect(path)) as conn:
        row = conn.execute(
            "SELECT id FROM items"
            " WHERE dedupe_key IS NOT NULL AND substr(dedupe_key, 1, length(?)) = ?"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (key_prefix, key_prefix),
        ).fetchone()
    if row is None:
        raise NotFound(key_prefix)
    return get_item(path, row["id"])


def open_returns(path: str) -> list[dict[str, Any]]:
    """Items in `revising`, with the latest return instruction and the item's source values."""
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT i.id AS item_id, i.title, i.body, i.draft_version AS base_version,"
            " e.body AS instruction, e.created_at AS returned_at,"
            " (SELECT d.body FROM drafts d WHERE d.item_id = i.id AND d.version = i.draft_version)"
            "   AS draft,"
            " i.dedupe_key, i.source, i.source_ref"
            " FROM items i JOIN events e ON e.id = ("
            "   SELECT MAX(id) FROM events WHERE item_id = i.id AND type = 'returned')"
            " WHERE i.state = 'revising' ORDER BY i.id"
        ).fetchall()
        return [dict(r) for r in rows]


def list_filtered(
    path: str,
    state: str | None,
    source: str | None = None,
    kind: str | None = None,
    created_after: str | None = None,
) -> list[dict[str, Any]]:
    """Items for their maker (archived or not), oldest first, each with its current draft.

    Requests and the worker kinds are left out: they have no draft to send, and their makers
    read them through their own routes.
    """
    where, args = ["kind IN ('notice', 'approval')"], []
    for column, value in (("state", state), ("source", source), ("kind", kind)):
        if value is not None:
            where.append(f"{column} = ?")
            args.append(value)
    if created_after is not None:
        where.append("created_at > ?")
        args.append(created_after)
    sql = "SELECT * FROM items WHERE " + " AND ".join(where) + " ORDER BY id"  # noqa: S608
    with closing(_connect(path)) as conn:
        out = []
        for r in conn.execute(sql, args).fetchall():
            d = dict(r)
            draft = conn.execute(
                "SELECT version, body, author, created_at FROM drafts"
                " WHERE item_id = ? AND version = ?",
                (d["id"], d["draft_version"]),
            ).fetchone()
            d["draft"] = dict(draft) if draft else None
            out.append(d)
        return out


# --- what 澪 (Muse) may read: the items that are not archived

MUSE_LIST_FIELDS = ("id", "kind", "state", "title", "source", "created_at", "updated_at")


def muse_list(path: str) -> dict[str, Any]:
    """The list without what the human asked for and the work of the workers."""
    data = list_items(path, None, None)
    items = [item for item in data["items"] if item["kind"] not in OWN_ROUTE_KINDS]
    return {
        "items": [{k: item[k] for k in MUSE_LIST_FIELDS} for item in items],
        "awaiting_go_count": sum(item["state"] == "awaiting_go" for item in items),
        "unread_count": data["unread_count"],
    }


def muse_item(path: str, item_id: int) -> dict[str, Any]:
    item = get_item(path, item_id)
    if item["archived_at"] is not None or item["kind"] in OWN_ROUTE_KINDS:
        raise NotFound(item_id)
    return {
        **{k: item[k] for k in MUSE_LIST_FIELDS},
        "body": item["body"],
        "draft": item["draft"]["body"] if item["draft"] else None,
        "draft_version": item["draft_version"],
        "events": [
            {"type": e["type"], "actor": e["actor"], "created_at": e["created_at"]}
            for e in item["events"]
        ],
    }


def muse_request(path: str, item_id: int) -> dict[str, Any]:
    """A request 澪 made (archived or not), with what was asked and answered, oldest first.

    Any other item is not found: she does not see what the human asked for. Comments and the
    operations are left out.
    """
    with closing(_connect(path)) as conn:
        row = conn.execute(
            "SELECT id, state, title, created_at, updated_at FROM items"
            " WHERE id = ? AND kind = 'request' AND source = 'muse'",
            (item_id,),
        ).fetchone()
        if row is None:
            raise NotFound(item_id)
        talk = conn.execute(
            "SELECT type, body, created_at FROM events"
            " WHERE item_id = ? AND type IN ('asked', 'answered') ORDER BY created_at, id",
            (item_id,),
        ).fetchall()
    return dict(row) | {"talk": [dict(t) for t in talk]}


def count_recent(path: str, source: str, after: str) -> int:
    """Items of `source` made after `after`. Requests are left out: they have their own limit."""
    with closing(_connect(path)) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM items WHERE source = ? AND kind != 'request' AND created_at > ?",
            (source, after),
        ).fetchone()
    return int(row[0])
