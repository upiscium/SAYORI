"""SQLite storage: schema and connection helper."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

DEFAULT_DB_PATH = "./inbox.sqlite3"
DB_ENV = "SAYORI_INBOX_DB"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('notice', 'approval')),
    state TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN
        ('gmail', 'github', 'slack', 'discord', 'sayori', 'manual')),
    source_ref TEXT,
    body TEXT NOT NULL,
    draft_version INTEGER,
    dedupe_key TEXT UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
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
        'go', 'closed', 'sent', 'send_failed', 'comment')),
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


def init_db(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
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
