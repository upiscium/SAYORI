"""What SAYORI asks of 澪 (Muse), and her answers.

The runner puts a job (`/internal/muse/jobs`); 澪 takes the waiting ones and answers each once
(`/muse/jobs/*`). Times are epoch seconds from the app's clock. A job that is not answered by
`expires_at` reads as `expired` and takes no answer.
"""

import json
import secrets
from typing import Any

from .db import transaction

DEFAULT_TTL = 15 * 60
KEEP_SECONDS = 30 * 24 * 60 * 60
MAX_REQUEST_BYTES = 64 * 1024
TAKE_LIMIT = 10


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class TooLarge(Exception):
    pass


def _state(row: Any, now: float) -> str:
    return "expired" if row["state"] != "answered" and now >= row["expires_at"] else row["state"]


def _view(row: Any, now: float) -> dict[str, Any]:
    return {
        "ref": row["ref"],
        "kind": row["kind"],
        "state": _state(row, now),
        "answer": json.loads(row["answer"]) if row["answer"] is not None else None,
        "created_at": row["created_at"],
        "taken_at": row["taken_at"],
        "answered_at": row["answered_at"],
        "expires_at": row["expires_at"],
    }


def create(
    path: str, now: float, kind: str, request: dict[str, Any], ttl: int = DEFAULT_TTL
) -> dict[str, Any]:
    text = json.dumps(request, ensure_ascii=False)
    if len(text.encode("utf-8")) > MAX_REQUEST_BYTES:
        raise TooLarge
    ref = secrets.token_hex(16)
    with transaction(path) as conn:
        conn.execute("DELETE FROM jobs WHERE created_at < ?", (now - KEEP_SECONDS,))
        conn.execute(
            "INSERT INTO jobs (ref, kind, request, state, created_at, expires_at)"
            " VALUES (?, ?, ?, 'pending', ?, ?)",
            (ref, kind, text, now, now + ttl),
        )
        row = conn.execute("SELECT * FROM jobs WHERE ref = ?", (ref,)).fetchone()
    return _view(row, now)


def get(path: str, now: float, ref: str) -> dict[str, Any]:
    with transaction(path) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE ref = ?", (ref,)).fetchone()
    if row is None:
        raise NotFound
    return _view(row, now)


def take(path: str, now: float) -> list[dict[str, Any]]:
    """The waiting jobs, oldest first; each is handed out once."""
    with transaction(path) as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE state = 'pending' AND expires_at > ? ORDER BY id LIMIT ?",
            (now, TAKE_LIMIT),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE jobs SET state = 'taken', taken_at = ? WHERE id = ?", (now, row["id"])
            )
    return [
        {
            "ref": row["ref"],
            "kind": row["kind"],
            "request": json.loads(row["request"]),
            "expires_at": row["expires_at"],
        }
        for row in rows
    ]


def answer(path: str, now: float, ref: str, body: dict[str, Any]) -> None:
    with transaction(path) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE ref = ?", (ref,)).fetchone()
        if row is None:
            raise NotFound
        state = _state(row, now)
        if state == "answered":
            raise Conflict("already answered")
        if state == "expired":
            raise Conflict("expired")
        conn.execute(
            "UPDATE jobs SET state = 'answered', answer = ?, answered_at = ? WHERE id = ?",
            (json.dumps(body, ensure_ascii=False), now, row["id"]),
        )
