"""Read-only queries."""

import sqlite3
from contextlib import closing
from typing import Any

from .service import NotFound


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def list_items(path: str, kind: str | None, state: str | None) -> dict[str, Any]:
    where, args = [], []
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if state:
        where.append("state = ?")
        args.append(state)
    sql = "SELECT * FROM items"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY (state = 'awaiting_go') DESC, created_at DESC, id DESC"
    with closing(_connect(path)) as conn:
        items = [dict(r) for r in conn.execute(sql, args)]
        counts = conn.execute(
            "SELECT COALESCE(SUM(state = 'awaiting_go'), 0) AS a,"
            " COALESCE(SUM(state = 'unread'), 0) AS u FROM items"
        ).fetchone()
    return {"items": items, "awaiting_go_count": counts["a"], "unread_count": counts["u"]}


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
    item["draft"] = dict(draft) if draft else None
    item["events"] = [dict(e) for e in events]
    return item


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


def list_by_state(path: str, state: str) -> list[dict[str, Any]]:
    with closing(_connect(path)) as conn:
        rows = conn.execute("SELECT * FROM items WHERE state = ? ORDER BY id", (state,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            draft = conn.execute(
                "SELECT version, body, author, created_at FROM drafts"
                " WHERE item_id = ? AND version = ?",
                (d["id"], d["draft_version"]),
            ).fetchone()
            d["draft"] = dict(draft) if draft else None
            out.append(d)
        return out


def open_returns(path: str) -> list[dict[str, Any]]:
    """Items in `revising`, with the latest return instruction."""
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT i.id AS item_id, i.title, i.body, i.draft_version AS base_version,"
            " e.body AS instruction, e.created_at AS returned_at,"
            " (SELECT d.body FROM drafts d WHERE d.item_id = i.id AND d.version = i.draft_version)"
            "   AS draft"
            " FROM items i JOIN events e ON e.id = ("
            "   SELECT MAX(id) FROM events WHERE item_id = i.id AND type = 'returned')"
            " WHERE i.state = 'revising' ORDER BY i.id"
        ).fetchall()
        return [dict(r) for r in rows]
