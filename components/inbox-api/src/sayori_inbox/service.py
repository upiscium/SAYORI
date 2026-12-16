"""State rules. Every mutation goes through here (one transaction each)."""

import sqlite3
from typing import Any

from .db import now, transaction


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


NOTICE_STATES = ("unread", "read")
# An approval item can be archived only when nothing is left to do or to send.
ARCHIVABLE_APPROVAL_STATES = ("sent", "closed")
SQLITE_MAX_ID = 2**63 - 1


def _get(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise NotFound(item_id)
    return row


def _approval(conn: sqlite3.Connection, item_id: int, states: tuple[str, ...]) -> sqlite3.Row:
    item = _get(conn, item_id)
    if item["kind"] != "approval":
        raise Conflict("not an approval item")
    if item["state"] not in states:
        raise Conflict(f"invalid transition from {item['state']}")
    return item


def _check_version(item: sqlite3.Row, base_version: int) -> None:
    if item["draft_version"] != base_version:
        raise Conflict("stale base_version")


def _event(
    conn: sqlite3.Connection,
    item_id: int,
    type_: str,
    actor: str,
    body: str | None = None,
    draft_version: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO events (item_id, type, actor, body, draft_version, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (item_id, type_, actor, body, draft_version, now()),
    )


def _set_state(conn: sqlite3.Connection, item_id: int, state: str) -> None:
    conn.execute("UPDATE items SET state = ?, updated_at = ? WHERE id = ?", (state, now(), item_id))


def _add_draft(
    conn: sqlite3.Connection, item_id: int, version: int, body: str, author: str
) -> None:
    conn.execute(
        "INSERT INTO drafts (item_id, version, body, author, created_at) VALUES (?, ?, ?, ?, ?)",
        (item_id, version, body, author, now()),
    )
    conn.execute(
        "UPDATE items SET draft_version = ?, updated_at = ? WHERE id = ?",
        (version, now(), item_id),
    )


def create_item(path: str, data: dict[str, Any]) -> tuple[int, bool]:
    """Return (item_id, created). A repeated dedupe_key returns the existing item."""
    with transaction(path) as conn:
        key = data.get("dedupe_key")
        if key is not None:
            row = conn.execute("SELECT id FROM items WHERE dedupe_key = ?", (key,)).fetchone()
            if row is not None:
                return row["id"], False
        approval = data["kind"] == "approval"
        ts = now()
        cur = conn.execute(
            "INSERT INTO items (kind, state, title, source, source_ref, body, draft_version,"
            " dedupe_key, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                data["kind"],
                "awaiting_go" if approval else "unread",
                data["title"],
                data["source"],
                data.get("source_ref"),
                data["body"],
                1 if approval else None,
                key,
                ts,
                ts,
            ),
        )
        item_id = cur.lastrowid
        assert item_id is not None
        if approval:
            _add_draft(conn, item_id, 1, data["draft"], "sayori")
        _event(conn, item_id, "created", data["actor"], None, 1 if approval else None)
        return item_id, True


def mark_read(path: str, item_id: int) -> None:
    with transaction(path) as conn:
        item = _get(conn, item_id)
        if item["kind"] != "notice" or item["state"] != "unread":
            raise Conflict("cannot mark read")
        _set_state(conn, item_id, "read")
        _event(conn, item_id, "read", "human")


def edit_draft(path: str, item_id: int, base_version: int, body: str) -> None:
    with transaction(path) as conn:
        item = _approval(conn, item_id, ("awaiting_go",))
        _check_version(item, base_version)
        version = item["draft_version"] + 1
        _add_draft(conn, item_id, version, body, "human")
        _event(conn, item_id, "edited", "human", None, version)


def return_item(path: str, item_id: int, base_version: int, instruction: str) -> None:
    with transaction(path) as conn:
        item = _approval(conn, item_id, ("awaiting_go",))
        _check_version(item, base_version)
        _set_state(conn, item_id, "revising")
        _event(conn, item_id, "returned", "human", instruction, base_version)


def cancel_return(path: str, item_id: int) -> None:
    with transaction(path) as conn:
        item = _approval(conn, item_id, ("revising",))
        _set_state(conn, item_id, "awaiting_go")
        _event(conn, item_id, "comment", "human", "return cancelled", item["draft_version"])


def give_go(path: str, item_id: int, base_version: int) -> None:
    with transaction(path) as conn:
        item = _approval(conn, item_id, ("awaiting_go", "send_failed"))
        _check_version(item, base_version)
        _set_state(conn, item_id, "go_given")
        _event(conn, item_id, "go", "human", None, item["draft_version"])


def close_item(path: str, item_id: int, reason: str | None) -> None:
    with transaction(path) as conn:
        item = _approval(conn, item_id, ("awaiting_go", "revising", "send_failed"))
        _set_state(conn, item_id, "closed")
        _event(conn, item_id, "closed", "human", reason, item["draft_version"])


def deliver_revision(path: str, item_id: int, base_version: int, body: str) -> bool:
    """Receive a new draft for a return. True if it became current, False if kept as alternative."""
    with transaction(path) as conn:
        item = _get(conn, item_id)
        if item["kind"] != "approval":
            raise Conflict("not an approval item")
        if item["state"] == "revising":
            if item["draft_version"] != base_version:
                raise Conflict("stale base_version")
            version = item["draft_version"] + 1
            _add_draft(conn, item_id, version, body, "sayori")
            _set_state(conn, item_id, "awaiting_go")
            _event(conn, item_id, "revised", "sayori", None, version)
            return True
        if item["state"] == "awaiting_go" and item["draft_version"] > base_version:
            # The human edited directly after the return was cancelled: the human wins.
            _event(conn, item_id, "revised", "sayori", body, item["draft_version"])
            return False
        raise Conflict(f"invalid transition from {item['state']}")


def record_sent(path: str, item_id: int, ok: bool, detail: str | None) -> None:
    with transaction(path) as conn:
        item = _approval(conn, item_id, ("go_given",))
        _set_state(conn, item_id, "sent" if ok else "send_failed")
        _event(
            conn, item_id, "sent" if ok else "send_failed", "sayori", detail, item["draft_version"]
        )


def record_notified(path: str, item_id: int) -> bool:
    """Record that the notification for this item went out. True if this call added the row.

    The check and the insert share one transaction, so concurrent calls leave one row.
    The item itself (state, updated_at) is not touched, and any kind of item is accepted.
    """
    with transaction(path) as conn:
        _get(conn, item_id)
        seen = conn.execute(
            "SELECT 1 FROM events WHERE item_id = ? AND type = 'notified' LIMIT 1", (item_id,)
        ).fetchone()
        if seen is not None:
            return False
        _event(conn, item_id, "notified", "sayori")
        return True


def add_comment(path: str, item_id: int, body: str) -> None:
    """Add one `comment` row from the item's maker. Any kind and any state is accepted.

    The item itself (state, updated_at) is not touched.
    """
    with transaction(path) as conn:
        _get(conn, item_id)
        _event(conn, item_id, "comment", "sayori", body)


def _archivable(item: sqlite3.Row) -> bool:
    return item["kind"] == "notice" or item["state"] in ARCHIVABLE_APPROVAL_STATES


def _set_archived(conn: sqlite3.Connection, item_id: int, archived: bool) -> None:
    """Set or clear `archived_at` and add the record. `state` is not touched."""
    ts = now()
    conn.execute(
        "UPDATE items SET archived_at = ?, updated_at = ? WHERE id = ?",
        (ts if archived else None, ts, item_id),
    )
    _event(conn, item_id, "archived" if archived else "unarchived", "human")


def archive_item(path: str, item_id: int) -> None:
    """Archive one item. An item that is already archived is left as it is."""
    with transaction(path) as conn:
        item = _get(conn, item_id)
        if item["archived_at"] is not None:
            return
        if not _archivable(item):
            raise Conflict(f"cannot archive in {item['state']}")
        _set_archived(conn, item_id, True)


def unarchive_item(path: str, item_id: int) -> None:
    """Put one archived item back. An item that is not archived is left as it is."""
    with transaction(path) as conn:
        item = _get(conn, item_id)
        if item["archived_at"] is None:
            return
        _set_archived(conn, item_id, False)


def archive_items(path: str, ids: list[int]) -> dict[str, list[Any]]:
    """Archive the chosen items that can be archived, in one transaction.

    An id that is already archived goes into neither list. A repeated id counts once.
    """
    archived: list[int] = []
    skipped: list[dict[str, Any]] = []
    with transaction(path) as conn:
        for item_id in dict.fromkeys(ids):
            row = None
            if 0 < item_id <= SQLITE_MAX_ID:
                row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                skipped.append({"id": item_id, "reason": "not_found"})
            elif row["archived_at"] is not None:
                continue
            elif not _archivable(row):
                skipped.append({"id": item_id, "reason": "not_archivable"})
            else:
                _set_archived(conn, item_id, True)
                archived.append(item_id)
    return {"archived": archived, "skipped": skipped}


def archive_read(path: str) -> list[int]:
    """Archive every item that is done: read notices, and sent or closed approval items."""
    marks = ", ".join("?" for _ in ARCHIVABLE_APPROVAL_STATES)
    with transaction(path) as conn:
        rows = conn.execute(
            "SELECT id FROM items WHERE archived_at IS NULL AND ("
            " (kind = 'notice' AND state = 'read')"
            f" OR (kind = 'approval' AND state IN ({marks}))) ORDER BY id",
            ARCHIVABLE_APPROVAL_STATES,
        ).fetchall()
        ids = [r["id"] for r in rows]
        for item_id in ids:
            _set_archived(conn, item_id, True)
    return ids
