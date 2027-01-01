"""State rules. Every mutation goes through here (one transaction each)."""

import json
import sqlite3
from typing import Any

from .db import now, transaction


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class TooMany(Exception):
    """Too many requests from one source in a day (answered with 429)."""


class Invalid(Exception):
    """A result that does not fit the request as it is stored (answered with 422)."""


NOTICE_STATES = ("unread", "read")
# An approval item can be archived only when nothing is left to do or to send.
ARCHIVABLE_APPROVAL_STATES = ("sent", "closed")
# A request can be archived only when nothing is left for the runner or the human to do.
ARCHIVABLE_REQUEST_STATES = ("done", "failed", "undone", "closed")
# A worker's task or ask can be archived once the worker is through with it.
ARCHIVABLE_WORKER_STATES = {
    "worker_task": ("done", "failed", "closed"),
    "worker_ask": ("resumed", "closed"),
}
WORKER_KINDS = tuple(ARCHIVABLE_WORKER_STATES)
# The states a request waits in for the runner. A result is taken only in the one it names.
REQUEST_OPEN_STATES = ("requested", "go_given", "undo_requested")
FOLLOWUP_STATES = ("done", "failed", "needs_answer")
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
        if _get(conn, item_id)["kind"] == "request":
            _request(conn, item_id, ("awaiting_go",))
            # GO names the last waiting operation, so it covers exactly what was shown.
            last = conn.execute(
                "SELECT MAX(seq) FROM request_actions WHERE item_id = ? AND state = 'pending'",
                (item_id,),
            ).fetchone()[0]
            if last is None or last != base_version:
                raise Conflict("stale base_version")
            _set_state(conn, item_id, "go_given")
            _event(conn, item_id, "go", "human")
            return
        item = _approval(conn, item_id, ("awaiting_go", "send_failed"))
        _check_version(item, base_version)
        _set_state(conn, item_id, "go_given")
        _event(conn, item_id, "go", "human", None, item["draft_version"])


def close_item(path: str, item_id: int, reason: str | None) -> None:
    with transaction(path) as conn:
        if _get(conn, item_id)["kind"] == "request":
            _request(conn, item_id, ("awaiting_go",))
            _move_actions(conn, item_id, "pending", "cancelled")
            _set_state(conn, item_id, "closed")
            _event(conn, item_id, "closed", "human", reason)
            return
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


# --- requests (docs/ask/DESIGN.md)


def _request(conn: sqlite3.Connection, item_id: int, states: tuple[str, ...]) -> sqlite3.Row:
    item = _get(conn, item_id)
    if item["kind"] != "request":
        raise Conflict("not a request item")
    if item["state"] not in states:
        raise Conflict(f"invalid transition from {item['state']}")
    if item["archived_at"] is not None:
        # An archived request stays finished: it is put back before it is taken up again.
        raise Conflict("archived")
    return item


def _move_actions(conn: sqlite3.Connection, item_id: int, old: str, new: str) -> None:
    conn.execute(
        "UPDATE request_actions SET state = ?, updated_at = ? WHERE item_id = ? AND state = ?",
        (new, now(), item_id, old),
    )


def _before(action: dict[str, Any]) -> str | None:
    before = action.get("before")
    return None if before is None else json.dumps(before, ensure_ascii=False)


def _add_actions(
    conn: sqlite3.Connection, item_id: int, actions: list[dict[str, Any]], state: str
) -> None:
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM request_actions WHERE item_id = ?", (item_id,)
    ).fetchone()[0]
    ts = now()
    for n, action in enumerate(actions, start=seq + 1):
        conn.execute(
            'INSERT INTO request_actions (item_id, seq, kind, target, "before", summary, state,'
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item_id, n, action["kind"], action["target"], _before(action), action["summary"])
            + (state, ts, ts),
        )


def create_request(
    path: str,
    text: str,
    source: str = "manual",
    limit: tuple[int, str] | None = None,
    key: str | None = None,
) -> int:
    """Store what the human asked for. `text` is already trimmed and 1 to 2000 characters.

    With `limit` = (count, after): refuse (`TooMany`) when `count` requests of this `source`
    were made after `after`. The count and the insert share one transaction.
    A repeated `key` returns the request that is there.
    """
    with transaction(path) as conn:
        if key is not None:
            row = conn.execute("SELECT id FROM items WHERE dedupe_key = ?", (key,)).fetchone()
            if row is not None:
                return row["id"]
        if limit is not None:
            made = conn.execute(
                "SELECT COUNT(*) FROM items"
                " WHERE kind = 'request' AND source = ? AND created_at > ?",
                (source, limit[1]),
            ).fetchone()[0]
            if made >= limit[0]:
                raise TooMany(source)
        ts = now()
        cur = conn.execute(
            "INSERT INTO items (kind, state, title, source, body, dedupe_key, created_at,"
            " updated_at) VALUES ('request', 'requested', ?, ?, ?, ?, ?, ?)",
            (text.splitlines()[0][:40], source, text, key, ts, ts),
        )
        item_id = cur.lastrowid
        assert item_id is not None
        _event(conn, item_id, "asked", "human", text)
        return item_id


def record_request(
    path: str, text: str, result: str, actions: list[dict[str, Any]], key: str
) -> int:
    """A request that is done already, by the talk role: kept so that it can be undone like any
    other. A repeated `key` returns the one that is there."""
    with transaction(path) as conn:
        row = conn.execute("SELECT id FROM items WHERE dedupe_key = ?", (key,)).fetchone()
        if row is not None:
            return row["id"]
        ts = now()
        cur = conn.execute(
            "INSERT INTO items (kind, state, title, source, body, dedupe_key, created_at,"
            " updated_at) VALUES ('request', 'done', ?, 'manual', ?, ?, ?, ?)",
            (text.splitlines()[0][:40], text, key, ts, ts),
        )
        item_id = cur.lastrowid
        assert item_id is not None
        _event(conn, item_id, "asked", "human", text)
        _add_actions(conn, item_id, actions, "done")
        _event(conn, item_id, "answered", "sayori", result)
        return item_id


def add_followup(path: str, item_id: int, text: str, source: str | None = None) -> None:
    """Write on. With `source`: a request of another source is `NotFound` (not shown)."""
    with transaction(path) as conn:
        if source is not None:
            item = _get(conn, item_id)
            if item["kind"] != "request" or item["source"] != source:
                raise NotFound(item_id)
        _request(conn, item_id, FOLLOWUP_STATES)
        _set_state(conn, item_id, "requested")
        _event(conn, item_id, "asked", "human", text)


# Comments the runner leaves on a request (components/runner, ask_work.py).
STARTED = "sayori-ask-started"  # before it starts
UNSURE = "sayori-ask-unsure"  # before it delivers a result the human has to look into
NOT_USED = {
    "recorded": "家計簿の記録は、後から変えられません。直すなら、「取り消す」で戻してから、"
    "まとめて頼み直してください。",
    "unsure": "先に、上のことを確かめてください。",
    "go": "中身を変えるなら、GO を出さずに閉じてから、頼み直してください。",
}


def _marked(conn: sqlite3.Connection, item_id: int, mark: str) -> bool:
    """Whether the runner left this mark since the human asked last."""
    return (
        conn.execute(
            "SELECT 1 FROM events WHERE item_id = ? AND type = 'comment' AND actor = 'sayori'"
            " AND body = ? AND id > (SELECT COALESCE(MAX(id), 0) FROM events"
            " WHERE item_id = ? AND type IN ('asked', 'go', 'undo')) LIMIT 1",
            (item_id, mark, item_id),
        ).fetchone()
        is not None
    )


def _ends(conn: sqlite3.Connection, item_id: int, state: str) -> str | None:
    """Why no text may go on from the result of a request in this state. None: one may."""
    if state not in FOLLOWUP_STATES:
        return "go"  # fixed operations wait for GO, or are being done
    if _marked(conn, item_id, UNSURE):
        return "unsure"  # to do it again could enter the same thing twice
    if state == "needs_answer":
        return None
    written = conn.execute(
        "SELECT 1 FROM request_actions WHERE item_id = ? AND kind = 'ledger_add'"
        " AND state = 'done' LIMIT 1",
        (item_id,),
    ).fetchone()
    return None if written is None else "recorded"  # nothing changes a line of the ledger


def _how(conn: sqlite3.Connection, item: sqlite3.Row) -> tuple[str, bool]:
    """How a request stands for one more text of the human, and whether it takes it."""
    state = item["state"]
    if item["archived_at"] is not None or state in ("undone", "closed"):
        return "over", False
    if state == "requested":
        return ("running" if _marked(conn, item["id"], STARTED) else "before"), True
    if (ends := _ends(conn, item["id"], state)) is not None:
        return ends, False
    return ("answer" if state == "needs_answer" else "after"), True


def add_text(path: str, item_id: int, text: str, key: str) -> str:
    """Add what the human wrote in the talk to a request. Returns how it stood:

    `before` (the runner reads both at once), `answer` (to its question) and `after` (it goes on
    from the result): the text is a record of the request now. `running`: the text waits for the
    result (`deliver_result`). `recorded`, `unsure`, `go` and `over`: nothing was added.
    A repeated `key` adds nothing, and returns the same.
    """
    with transaction(path) as conn:
        row = conn.execute("SELECT * FROM request_texts WHERE key = ?", (key,)).fetchone()
        if row is not None:
            if row["item_id"] != item_id:
                raise Conflict("the key belongs to another request")
            return row["how"]
        item = _get(conn, item_id)
        if item["kind"] != "request":
            raise NotFound(item_id)
        how, takes = _how(conn, item)
        if not takes:
            return how
        conn.execute(
            "INSERT INTO request_texts (item_id, key, text, how, used, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, key, text, how, None if how == "running" else 1, now()),
        )
        if how != "running":
            if item["state"] != "requested":  # else its place in the queue stays
                _set_state(conn, item_id, "requested")
            _event(conn, item_id, "asked", "human", text)
        return how


def _take_waiting(conn: sqlite3.Connection, item_id: int, state: str, result: str) -> str:
    """Record the result, and what becomes of the texts that came while the runner was at it."""
    waiting = conn.execute(
        "SELECT id, text FROM request_texts WHERE item_id = ? AND used IS NULL ORDER BY id",
        (item_id,),
    ).fetchall()
    ends = _ends(conn, item_id, state)
    if waiting and ends is not None:
        texts = "".join(f"「{w['text'][:100]}」" for w in waiting)
        result += f"\n\n処理の間に届いた文は、使っていません（{texts}）。{NOT_USED[ends]}"
    _event(conn, item_id, "answered", "sayori", result)
    if not waiting:
        return "applied"
    conn.execute(
        "UPDATE request_texts SET used = ? WHERE item_id = ? AND used IS NULL",
        (ends is None, item_id),
    )
    if ends is not None:
        return "unused"
    for w in waiting:
        _event(conn, item_id, "asked", "human", w["text"])
    _set_state(conn, item_id, "requested")
    return "again"


def request_undo(path: str, item_id: int) -> None:
    with transaction(path) as conn:
        _request(conn, item_id, ("done",))
        done = conn.execute(
            "SELECT 1 FROM request_actions WHERE item_id = ? AND state = 'done' LIMIT 1",
            (item_id,),
        ).fetchone()
        if done is None:
            raise Conflict("nothing to undo")
        _set_state(conn, item_id, "undo_requested")
        _event(conn, item_id, "undo", "human")


def _finish_go(conn: sqlite3.Connection, item_id: int, actions: list[dict[str, Any]]) -> None:
    """Mark the operations GO was given to as done, with what the runner reports about them."""
    pending = conn.execute(
        "SELECT seq, kind FROM request_actions WHERE item_id = ? AND state = 'pending'"
        " ORDER BY seq",
        (item_id,),
    ).fetchall()
    if actions:
        # The report must be about the operations the human saw: same number, same kinds.
        if [a["kind"] for a in actions] != [p["kind"] for p in pending]:
            raise Invalid("actions do not match the pending ones")
        for row, action in zip(pending, actions, strict=True):
            conn.execute(
                'UPDATE request_actions SET target = ?, "before" = ?, summary = ?'
                " WHERE item_id = ? AND seq = ?",
                (action["target"], _before(action), action["summary"], item_id, row["seq"]),
            )
    _move_actions(conn, item_id, "pending", "done")


def deliver_result(
    path: str,
    item_id: int,
    expected_state: str,
    outcome: str,
    text: str,
    actions: list[dict[str, Any]],
) -> str:
    """Take the runner's result. Empty when the request is no longer in `expected_state`, else
    `applied`; or, when texts came meanwhile, `again` (it goes on with them) or `unused`.

    The route has already refused the pairs of `expected_state` and `outcome` that do not exist.
    A late result (the human wrote on, or closed) is kept as a comment and changes nothing else.
    """
    with transaction(path) as conn:
        item = _get(conn, item_id)
        if item["kind"] != "request":
            raise Conflict("not a request item")
        if item["state"] != expected_state:
            _event(conn, item_id, "comment", "sayori", text)
            return ""
        if expected_state == "requested":
            if outcome == "needs_go":
                _add_actions(conn, item_id, actions, "pending")
                state = "awaiting_go"
            else:
                _add_actions(conn, item_id, actions, "done")
                state = outcome
        elif expected_state == "go_given":
            if outcome == "done":
                _finish_go(conn, item_id, actions)
            else:
                _move_actions(conn, item_id, "pending", "cancelled")
            state = outcome
        elif outcome == "undone":
            _move_actions(conn, item_id, "done", "undone")
            state = "undone"
        else:
            state = "done"
        _set_state(conn, item_id, state)
        return _take_waiting(conn, item_id, state, text)


def _archivable(item: sqlite3.Row) -> bool:
    if item["kind"] == "request":
        return item["state"] in ARCHIVABLE_REQUEST_STATES
    if item["kind"] in WORKER_KINDS:
        return item["state"] in ARCHIVABLE_WORKER_STATES[item["kind"]]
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
    """Archive every item that is done: read notices, sent or closed approval items, requests
    with nothing left to do, and the tasks and asks a worker is through with."""
    approval = ", ".join("?" for _ in ARCHIVABLE_APPROVAL_STATES)
    request = ", ".join("?" for _ in ARCHIVABLE_REQUEST_STATES)
    with transaction(path) as conn:
        rows = conn.execute(
            "SELECT id FROM items WHERE archived_at IS NULL AND ("
            " (kind = 'notice' AND state = 'read')"
            f" OR (kind = 'approval' AND state IN ({approval}))"
            f" OR (kind = 'request' AND state IN ({request}))"
            " OR (kind = 'worker_task' AND state IN (?, ?, ?))"
            " OR (kind = 'worker_ask' AND state IN (?, ?))) ORDER BY id",
            ARCHIVABLE_APPROVAL_STATES
            + ARCHIVABLE_REQUEST_STATES
            + ARCHIVABLE_WORKER_STATES["worker_task"]
            + ARCHIVABLE_WORKER_STATES["worker_ask"],
        ).fetchall()
        ids = [r["id"] for r in rows]
        for item_id in ids:
            _set_archived(conn, item_id, True)
    return ids
