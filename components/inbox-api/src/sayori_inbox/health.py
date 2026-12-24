"""Whether SAYORI can do its work (`GET /health`), read from this process and the DB only.

Never calls an outside service. The answer carries only `status` and `checks`, and each value
is one of `ok`, `degraded`, `failed`: no secret, path, host name, error text or item text.
`failed` comes only from `db` and `config`; what an outside service can cause (no digest made,
work after GO not moving) stays `degraded`.
"""

import sqlite3
from datetime import datetime
from pathlib import Path

from .config import Settings
from .service import REQUEST_OPEN_STATES

OK = "ok"
DEGRADED = "degraded"
FAILED = "failed"
_RANK = {OK: 0, DEGRADED: 1, FAILED: 2}

# The longest gap between two digests is 14 hours (18:30 to 8:30), and one run takes up to
# 25 minutes: older than 15 hours means one was missed.
DIGEST_MAX_AGE_SECONDS = 15 * 60 * 60
# Work after GO runs every minute and takes up to 20 minutes.
QUEUE_MAX_AGE_SECONDS = 60 * 60
BUSY_TIMEOUT_SECONDS = 1.0

_PLACEHOLDERS = ", ".join("?" for _ in REQUEST_OPEN_STATES)
# One read of `items`: the newest digest and the oldest item waiting for the runner.
_QUERY = (
    "SELECT"
    " (SELECT max(created_at) FROM items WHERE dedupe_key GLOB 'digest:*'),"
    " (SELECT min(updated_at) FROM items"
    "  WHERE (kind = 'approval' AND state = 'go_given')"
    f"  OR (kind = 'request' AND state IN ({_PLACEHOLDERS})))"
)


def _read(db_path: str) -> tuple[str | None, str | None]:
    """Raises on a missing or broken file, a missing table, or a lock held over 1 second."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_SECONDS * 1000)}")
        row = conn.execute(_QUERY, REQUEST_OPEN_STATES).fetchone()
    finally:
        conn.close()
    return row[0], row[1]


def _age(stamp: str, now: float) -> float | None:
    try:
        return now - datetime.fromisoformat(stamp).timestamp()
    except (TypeError, ValueError):
        return None


def _digest(newest: str | None, now: float) -> str:
    if newest is None:
        return DEGRADED
    age = _age(newest, now)
    return OK if age is not None and age <= DIGEST_MAX_AGE_SECONDS else DEGRADED


def _queue(oldest: str | None, now: float) -> str:
    if oldest is None:
        return OK
    age = _age(oldest, now)
    return OK if age is not None and age <= QUEUE_MAX_AGE_SECONDS else DEGRADED


def check(db_path: str, settings: Settings, now: float) -> tuple[str, dict[str, str]]:
    """Return the overall status (the worst check) and the four checks."""
    config = OK if settings.passphrase_hash and settings.internal_token else FAILED
    try:
        newest_digest, oldest_waiting = _read(db_path)
    except Exception:  # noqa: BLE001 — any failure to read means the DB cannot be used
        checks = {"db": FAILED, "config": config, "digest": DEGRADED, "queue": DEGRADED}
    else:
        checks = {
            "db": OK,
            "config": config,
            "digest": _digest(newest_digest, now),
            "queue": _queue(oldest_waiting, now),
        }
    status = max(checks.values(), key=_RANK.__getitem__)
    return status, checks
