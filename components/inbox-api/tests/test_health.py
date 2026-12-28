import os
import sqlite3
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from sayori_inbox import health
from sayori_inbox.app import create_app


def test_healthz_returns_ok() -> None:
    client = TestClient(create_app())
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# --- GET /health: whether the work can be done (#81) ---

HOUR = 3600.0
ALL_OK = {"db": "ok", "config": "ok", "digest": "ok", "queue": "ok"}


def _stamp(clock, seconds_ago: float) -> str:
    return datetime.fromtimestamp(clock() - seconds_ago, UTC).isoformat(timespec="microseconds")


def _add(db_path, clock, *, kind="notice", state="unread", key=None, created=0.0, updated=None):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO items (kind, state, title, source, body, dedupe_key, created_at,"
            " updated_at) VALUES (?, ?, 'TITLE-MARKER', 'sayori', 'BODY-MARKER', ?, ?, ?)",
            (
                kind,
                state,
                key,
                _stamp(clock, created),
                _stamp(clock, created if updated is None else updated),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _get(client):
    """GET /health with no Cookie and no key, and check the shape every answer must have."""
    r = client.get("/health")
    body = r.json()
    assert set(body) == {"status", "checks"}
    assert set(body["checks"]) == {"db", "config", "digest", "queue"}
    assert body["status"] in {"ok", "degraded", "failed"}
    assert all(v in {"ok", "degraded", "failed"} for v in body["checks"].values())
    assert r.status_code == (503 if body["status"] == "failed" else 200)
    for leak in ("TITLE-MARKER", "BODY-MARKER", "MARKER-", "sqlite", "/"):
        assert leak not in r.text
    return r.status_code, body


@pytest.fixture
def ready(db_path, clock):
    """An app whose newest digest is 1 hour old."""
    app = create_app(db_path, clock=clock)
    _add(db_path, clock, key="digest:2027-01-15:morning", created=20 * HOUR)
    _add(db_path, clock, key="digest:2027-01-15:evening", created=HOUR)
    return TestClient(app)


def test_health_all_ok(ready) -> None:
    assert _get(ready) == (200, {"status": "ok", "checks": ALL_OK})


def test_health_needs_no_login(ready) -> None:
    r = ready.get("/health")
    assert r.status_code in (200, 503)
    assert r.status_code != 401


@pytest.mark.parametrize("damage", ["delete", "corrupt"])
def test_health_db_unreadable_fails(ready, db_path, damage) -> None:
    if damage == "delete":
        os.remove(db_path)
    else:
        with open(db_path, "wb") as f:
            f.write(b"not a database at all " * 200)
    code, body = _get(ready)
    assert code == 503
    assert body["status"] == "failed" and body["checks"]["db"] == "failed"


def test_health_db_without_items_table_fails(ready, db_path) -> None:
    os.remove(db_path)
    sqlite3.connect(db_path).close()
    code, body = _get(ready)
    assert code == 503 and body["checks"]["db"] == "failed"


@pytest.mark.parametrize("env", ["SAYORI_INBOX_INTERNAL_TOKEN", "SAYORI_INBOX_PASSPHRASE_HASH"])
def test_health_missing_setting_fails(db_path, clock, monkeypatch, env) -> None:
    monkeypatch.setenv(env, "")
    client = TestClient(create_app(db_path, clock=clock))
    _add(db_path, clock, key="digest:2027-01-15:evening", created=HOUR)
    code, body = _get(client)
    assert code == 503
    assert body["status"] == "failed" and body["checks"]["config"] == "failed"
    assert body["checks"]["db"] == "ok"


def test_health_muse_token_is_not_checked(ready, monkeypatch) -> None:
    monkeypatch.delenv("SAYORI_MUSE_TOKEN", raising=False)
    assert _get(ready) == (200, {"status": "ok", "checks": ALL_OK})


def test_health_old_digest_is_degraded(db_path, clock) -> None:
    client = TestClient(create_app(db_path, clock=clock))
    _add(db_path, clock, key="digest:2027-01-15:morning", created=16 * HOUR)
    _add(db_path, clock, key="other:newer", created=0)
    code, body = _get(client)
    assert code == 200
    assert body["status"] == "degraded" and body["checks"]["digest"] == "degraded"
    assert body["checks"]["db"] == "ok" and body["checks"]["config"] == "ok"


def test_health_no_digest_is_degraded(db_path, clock) -> None:
    client = TestClient(create_app(db_path, clock=clock))
    code, body = _get(client)
    assert code == 200
    assert body["status"] == "degraded" and body["checks"]["digest"] == "degraded"


def test_health_digest_follows_the_clock(ready, clock) -> None:
    assert _get(ready)[1]["checks"]["digest"] == "ok"
    clock.advance(15 * HOUR)
    assert _get(ready)[1]["checks"]["digest"] == "degraded"


@pytest.mark.parametrize(("minutes", "expected"), [(61, "degraded"), (59, "ok")])
def test_health_stuck_go_given_approval(ready, db_path, clock, minutes, expected) -> None:
    _add(
        db_path, clock, kind="approval", state="go_given", created=2 * HOUR,
        updated=minutes * 60,
    )  # fmt: skip
    code, body = _get(ready)
    assert code == 200
    assert body["status"] == expected and body["checks"]["queue"] == expected


@pytest.mark.parametrize("state", ["requested", "go_given", "undo_requested"])
def test_health_stuck_request_is_degraded(ready, db_path, clock, state) -> None:
    _add(db_path, clock, kind="request", state=state, created=3 * HOUR, updated=2 * HOUR)
    code, body = _get(ready)
    assert code == 200 and body["checks"]["queue"] == "degraded"


@pytest.mark.parametrize(
    ("kind", "state"),
    [("approval", "awaiting_go"), ("request", "done"), ("request", "awaiting_go"),
     ("notice", "unread")],
)  # fmt: skip
def test_health_old_items_not_waiting_for_runner_are_ok(ready, db_path, clock, kind, state):
    _add(db_path, clock, kind=kind, state=state, created=3 * HOUR, updated=2 * HOUR)
    assert _get(ready) == (200, {"status": "ok", "checks": ALL_OK})


def test_health_locked_db_fails_within_two_seconds(ready, db_path) -> None:
    locker = sqlite3.connect(db_path, isolation_level=None)
    try:
        locker.execute("PRAGMA locking_mode = EXCLUSIVE")  # a write alone holds back no reader
        locker.execute("BEGIN EXCLUSIVE")
        start = time.monotonic()
        code, body = _get(ready)
        elapsed = time.monotonic() - start
        locker.execute("ROLLBACK")
    finally:
        locker.close()
    assert elapsed < 2.0
    assert code == 503 and body["checks"]["db"] == "failed"


def test_health_does_not_touch_the_network(ready, monkeypatch) -> None:
    import socket

    def refuse(*_a, **_k):
        raise AssertionError("no network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert _get(ready)[0] == 200


def test_health_status_is_the_worst_check() -> None:
    assert health._RANK["failed"] > health._RANK["degraded"] > health._RANK["ok"]


def test_healthz_unchanged_while_health_fails(ready, db_path) -> None:
    os.remove(db_path)
    assert ready.get("/health").status_code == 503
    r = ready.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
