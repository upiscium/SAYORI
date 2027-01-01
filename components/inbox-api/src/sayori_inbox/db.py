"""SQLite storage: schema and connection helper."""

import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

DEFAULT_DB_PATH = "./inbox.sqlite3"
DB_ENV = "SAYORI_INBOX_DB"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('notice', 'approval', 'request',
        'worker_task', 'worker_ask')),
    state TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN
        ('gmail', 'github', 'slack', 'discord', 'sayori', 'manual', 'muse')),
    source_ref TEXT,
    body TEXT NOT NULL,
    draft_version INTEGER,
    dedupe_key TEXT UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived_at TEXT
);
CREATE TABLE IF NOT EXISTS drafts (
    item_id INTEGER NOT NULL REFERENCES items(id),
    version INTEGER NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL CHECK (author IN ('human', 'sayori')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (item_id, version)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id),
    type TEXT NOT NULL CHECK (type IN ('created', 'read', 'edited', 'returned', 'revised',
        'go', 'closed', 'sent', 'send_failed', 'comment', 'notified', 'archived', 'unarchived',
        'asked', 'answered', 'undo')),
    actor TEXT NOT NULL CHECK (actor IN ('human', 'sayori')),
    body TEXT,
    draft_version INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    request TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'taken', 'answered')),
    answer TEXT,
    item_id INTEGER REFERENCES items(id),
    created_at REAL NOT NULL,
    taken_at REAL,
    answered_at REAL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS request_actions (
    item_id INTEGER NOT NULL REFERENCES items(id),
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN
        ('calendar_create', 'calendar_update', 'calendar_delete',
         'task_create', 'task_update', 'task_done', 'ledger_add')),
    target TEXT NOT NULL,
    "before" TEXT,
    summary TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('done', 'pending', 'undone', 'cancelled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (item_id, seq)
);
CREATE TABLE IF NOT EXISTS request_texts (  -- what the talk role added to a request, in order
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id),
    key TEXT NOT NULL UNIQUE,
    text TEXT NOT NULL,
    how TEXT NOT NULL,  -- how the request stood then (service.py, `add_text`)
    used INTEGER,  -- 1: it is a record of the request. 0: it came too late. NULL: it waits
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_tasks (
    item_id INTEGER PRIMARY KEY REFERENCES items(id),
    project TEXT NOT NULL,
    session_id TEXT,
    active_at TEXT,
    after_task_id INTEGER
);
CREATE TABLE IF NOT EXISTS worker_texts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- what the owner said to a task that goes on, in order
    task_id INTEGER NOT NULL REFERENCES items(id),
    key TEXT NOT NULL UNIQUE,
    via TEXT NOT NULL CHECK (via IN ('browser', 'talk')),
    text TEXT,  -- one of the two
    ahead INTEGER,  -- the switch: may the change go to GitHub without a question
    created_at TEXT NOT NULL,
    given_at TEXT,  -- the worker's program has it: from here on it cannot be taken back
    read_at TEXT,  -- the worker went on with it
    withdrawn_at TEXT,
    CHECK ((text IS NULL) <> (ahead IS NULL))
);
CREATE TABLE IF NOT EXISTS worker_ends (  -- what the worker's program says of how the task ends
    task_id INTEGER PRIMARY KEY REFERENCES items(id),
    ahead INTEGER NOT NULL,
    choice INTEGER NOT NULL,  -- whether the switch works on that host
    updated_at TEXT NOT NULL,
    closed_at TEXT  -- the worker has ended: no text can be read any more
);
CREATE TABLE IF NOT EXISTS worker_untils (  -- how far a task may go by itself
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES items(id),
    text_id INTEGER UNIQUE REFERENCES worker_texts(id),  -- the press. NULL: the program said so
    until TEXT NOT NULL CHECK (until IN ('report', 'change', 'pr')),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_projects (
    name TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS worker_asks (
    item_id INTEGER PRIMARY KEY REFERENCES items(id),
    task_id INTEGER NOT NULL REFERENCES items(id),
    tool_use_id TEXT NOT NULL UNIQUE,
    tool TEXT NOT NULL,
    input TEXT NOT NULL,
    answer TEXT,
    answered_via TEXT CHECK (answered_via IN ('browser', 'main'))
);
CREATE INDEX IF NOT EXISTS worker_asks_task ON worker_asks(task_id);
CREATE TABLE IF NOT EXISTS worker_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES items(id),
    tool_use_id TEXT NOT NULL UNIQUE,
    due_at TEXT NOT NULL,
    what TEXT NOT NULL,
    done_when TEXT NOT NULL,
    command TEXT,
    state TEXT NOT NULL CHECK (state IN ('scheduled', 'resumed', 'done', 'closed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waiting_hosts (
    host TEXT PRIMARY KEY,
    first_at REAL NOT NULL,
    reported_at REAL NOT NULL,
    list_at REAL,
    told_at REAL
);
CREATE TABLE IF NOT EXISTS waiting_sessions (
    host TEXT NOT NULL,
    session_id TEXT NOT NULL,
    name TEXT NOT NULL,
    folder TEXT NOT NULL,
    remote_id TEXT,
    state TEXT NOT NULL,
    since REAL NOT NULL,
    told_at REAL,
    PRIMARY KEY (host, session_id)
);
CREATE TABLE IF NOT EXISTS host_state_lists (
    host TEXT PRIMARY KEY,
    at REAL NOT NULL,
    partial INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS host_states (
    host TEXT NOT NULL,
    name TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (host, name)
);
CREATE TABLE IF NOT EXISTS talk_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sdk_id TEXT,
    model TEXT NOT NULL,
    handover TEXT NOT NULL,
    context INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL,
    last_at REAL NOT NULL,
    ended_why TEXT
);
CREATE TABLE IF NOT EXISTS talk_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('human', 'claude')),
    text TEXT NOT NULL,
    state TEXT NOT NULL,
    model TEXT,
    turn INTEGER,  -- the first message of the turn it was read or written in
    session_id INTEGER REFERENCES talk_sessions(id),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS talk_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES talk_messages(id),
    text TEXT NOT NULL,
    quote TEXT NOT NULL,
    created_at REAL NOT NULL,
    dropped_at REAL
);
CREATE TABLE IF NOT EXISTS talk_topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- one for each writing: the newest of a key holds
    key TEXT NOT NULL,  -- the name, as it is compared
    name TEXT NOT NULL,
    now TEXT NOT NULL,
    next TEXT NOT NULL,  -- empty when nothing is left: no longer told of
    turn INTEGER NOT NULL REFERENCES talk_messages(id),
    created_at REAL NOT NULL,
    dropped_at REAL
);
CREATE TABLE IF NOT EXISTS talk_replies (
    reply INTEGER PRIMARY KEY REFERENCES talk_messages(id),
    answers TEXT NOT NULL,  -- JSON: the messages it is for
    did TEXT NOT NULL  -- JSON: what the turn started that it tells of, by number
);
CREATE TABLE IF NOT EXISTS talk_filed (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- one for each naming: the newest of a reply holds
    reply INTEGER NOT NULL REFERENCES talk_replies(reply),
    key TEXT NOT NULL,  -- as in talk_topics
    name TEXT NOT NULL,
    by TEXT NOT NULL CHECK (by IN ('model', 'carried', 'owner')),
    told INTEGER,  -- by the owner: the turn it was told to Claude in
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS claude_limits (
    name TEXT PRIMARY KEY,
    used REAL,
    resets_at REAL,
    seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS talk_messages_state ON talk_messages(state);
CREATE INDEX IF NOT EXISTS talk_messages_turn ON talk_messages(turn);
CREATE INDEX IF NOT EXISTS talk_decisions_message ON talk_decisions(message_id);
CREATE INDEX IF NOT EXISTS talk_topics_key ON talk_topics(key, id);
CREATE INDEX IF NOT EXISTS talk_filed_reply ON talk_filed(reply, id);
CREATE INDEX IF NOT EXISTS talk_filed_key ON talk_filed(key, id);
CREATE INDEX IF NOT EXISTS request_texts_item ON request_texts(item_id, id);
CREATE INDEX IF NOT EXISTS worker_texts_task ON worker_texts(task_id, id);
CREATE INDEX IF NOT EXISTS worker_untils_task ON worker_untils(task_id, id);
CREATE INDEX IF NOT EXISTS worker_checks_task ON worker_checks(task_id);
CREATE INDEX IF NOT EXISTS events_item ON events(item_id, id);
CREATE TRIGGER IF NOT EXISTS drafts_no_update BEFORE UPDATE ON drafts
BEGIN SELECT RAISE(ABORT, 'drafts is append-only'); END;
CREATE TRIGGER IF NOT EXISTS drafts_no_delete BEFORE DELETE ON drafts
BEGIN SELECT RAISE(ABORT, 'drafts is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
"""


def resolve_db_path(path: str | None = None) -> str:
    return path or os.environ.get(DB_ENV) or DEFAULT_DB_PATH


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _events_table_sql() -> str:
    start = SCHEMA.index("CREATE TABLE IF NOT EXISTS events")
    return SCHEMA[start : SCHEMA.index(";", start)]


def _event_types(table_sql: str) -> set[str]:
    """The values the CHECK on `events.type` allows, read from a CREATE TABLE text."""
    found = re.search(r"\btype\s+IN\s*\(([^)]*)\)", table_sql, re.IGNORECASE)
    return set(re.findall(r"'([^']*)'", found.group(1))) if found else set()


def _widen_event_types(conn: sqlite3.Connection) -> None:
    """Rebuild `events` when the file's CHECK on `type` lacks a type that SCHEMA has now.

    SQLite cannot alter a CHECK, so the rows are copied into a new table (same ids, same order).
    The index and the append-only triggers go away with the old table; SCHEMA makes them again.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'events'"
    ).fetchone()
    if row is None or _event_types(_events_table_sql()) <= _event_types(row[0]):
        return
    conn.execute("DROP TABLE IF EXISTS events_new")
    conn.execute(
        _events_table_sql().replace("CREATE TABLE IF NOT EXISTS events", "CREATE TABLE events_new")
    )
    conn.execute(
        "INSERT INTO events_new (id, item_id, type, actor, body, draft_version, created_at)"
        " SELECT id, item_id, type, actor, body, draft_version, created_at"
        " FROM events ORDER BY id"
    )
    conn.execute("DROP TABLE events")
    conn.execute("ALTER TABLE events_new RENAME TO events")


def _items_table_sql() -> str:
    start = SCHEMA.index("CREATE TABLE IF NOT EXISTS items")
    return SCHEMA[start : SCHEMA.index(";", start)]


def _allowed(table_sql: str, column: str) -> set[str]:
    """The values the CHECK on `column` allows, read from a CREATE TABLE text."""
    found = re.search(rf"\b{column}\s+IN\s*\(([^)]*)\)", table_sql, re.IGNORECASE)
    return set(re.findall(r"'([^']*)'", found.group(1))) if found else set()


def _widen_items(conn: sqlite3.Connection) -> None:
    """Rebuild `items` when the file's CHECK on `kind` or `source` lacks a value SCHEMA has now.

    Same way as `_widen_event_types`: the rows are copied with their ids, so the drafts, events
    and jobs that point at them stay right. Called after `_add_archived_at`.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'items'"
    ).fetchone()
    if row is None or all(
        _allowed(_items_table_sql(), column) <= _allowed(row[0], column)
        for column in ("kind", "source")
    ):
        return
    columns = (
        "id, kind, state, title, source, source_ref, body, draft_version, dedupe_key,"
        " created_at, updated_at, archived_at"
    )
    conn.execute("DROP TABLE IF EXISTS items_new")
    conn.execute(
        _items_table_sql().replace("CREATE TABLE IF NOT EXISTS items", "CREATE TABLE items_new")
    )
    conn.execute(f"INSERT INTO items_new ({columns}) SELECT {columns} FROM items ORDER BY id")  # noqa: S608
    last = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'items'").fetchone()
    conn.execute("DROP TABLE items")
    conn.execute("ALTER TABLE items_new RENAME TO items")
    if last is not None:
        # Keep the counter, so an id is never given twice even if the newest rows were removed.
        conn.execute("UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = 'items'", last)


def _request_actions_table_sql() -> str:
    start = SCHEMA.index("CREATE TABLE IF NOT EXISTS request_actions")
    return SCHEMA[start : SCHEMA.index(";", start)]


def _widen_request_actions(conn: sqlite3.Connection) -> None:
    """Rebuild `request_actions` when the file's CHECK on `kind` lacks a value SCHEMA has now.

    Same way as `_widen_event_types`: every row is copied as it is, in `(item_id, seq)` order.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'request_actions'"
    ).fetchone()
    if row is None or _allowed(_request_actions_table_sql(), "kind") <= _allowed(row[0], "kind"):
        return
    columns = 'item_id, seq, kind, target, "before", summary, state, created_at, updated_at'
    conn.execute("DROP TABLE IF EXISTS request_actions_new")
    conn.execute(
        _request_actions_table_sql().replace(
            "CREATE TABLE IF NOT EXISTS request_actions", "CREATE TABLE request_actions_new"
        )
    )
    conn.execute(
        f"INSERT INTO request_actions_new ({columns})"  # noqa: S608
        f" SELECT {columns} FROM request_actions ORDER BY item_id, seq"
    )
    conn.execute("DROP TABLE request_actions")
    conn.execute("ALTER TABLE request_actions_new RENAME TO request_actions")


def _add_archived_at(conn: sqlite3.Connection) -> None:
    """Add `items.archived_at` (NULL for every row) to a file made before archiving."""
    columns = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
    if columns and "archived_at" not in columns:
        conn.execute("ALTER TABLE items ADD COLUMN archived_at TEXT")


def _add_worker_columns(conn: sqlite3.Connection) -> None:
    """Add what `worker_tasks` got later (NULL for every row)."""
    columns = [r[1] for r in conn.execute("PRAGMA table_info(worker_tasks)")]
    if columns and "active_at" not in columns:
        conn.execute("ALTER TABLE worker_tasks ADD COLUMN active_at TEXT")
    if columns and "after_task_id" not in columns:
        conn.execute("ALTER TABLE worker_tasks ADD COLUMN after_task_id INTEGER")


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring an older file up to SCHEMA, in one transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        _widen_event_types(conn)
        _add_archived_at(conn)
        _widen_items(conn)
        _widen_request_actions(conn)
        _add_worker_columns(conn)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init_db(path: str) -> None:
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    try:
        _migrate(conn)
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def transaction(path: str) -> Iterator[sqlite3.Connection]:
    """Open a connection and run one write transaction (commit or roll back)."""
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()
