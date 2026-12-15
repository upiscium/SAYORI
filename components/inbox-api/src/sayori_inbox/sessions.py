"""Browser sessions. The database keeps the SHA-256 of the cookie value, never the value."""

import hashlib
import secrets
import sqlite3
from contextlib import closing

from .db import transaction

COOKIE_NAME = "sayori_inbox_session"
MAX_AGE_SECONDS = 90 * 24 * 60 * 60


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create(path: str, now: float) -> str:
    """Store a new session and return its value (the only place the value exists)."""
    token = secrets.token_urlsafe(32)
    with transaction(path) as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO sessions (token_hash, created_at, expires_at) VALUES (?, ?, ?)",
            (_digest(token), now, now + MAX_AGE_SECONDS),
        )
    return token


def is_valid(path: str, token: str | None, now: float) -> bool:
    if not token:
        return False
    with closing(sqlite3.connect(path, timeout=10)) as conn:
        row = conn.execute(
            "SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ?",
            (_digest(token), now),
        ).fetchone()
    return row is not None


def revoke(path: str, token: str | None) -> None:
    if not token:
        return
    with transaction(path) as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_digest(token),))
