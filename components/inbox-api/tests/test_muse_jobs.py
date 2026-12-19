"""What SAYORI asks of 澪, and her answers: `/internal/muse/jobs` and `/muse/jobs/*`."""

import logging
import sqlite3

import pytest
from conftest import BROWSER, INTERNAL, INTERNAL_TOKEN, PASSPHRASE
from fastapi.testclient import TestClient

from sayori_inbox.app import create_app

MUSE_TOKEN = "MUSE-TOKEN-MARKER-abcdef"
MUSE = {"Authorization": f"Bearer {MUSE_TOKEN}"}
REQUEST = {"since": "2026-12-17 18:30", "text": "REQUEST-MARKER 読んでください"}
ANSWER = {"ok": True, "info": [{"summary": "ANSWER-MARKER 欠席の連絡"}]}


@pytest.fixture
def app(db_path, clock, monkeypatch):
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", MUSE_TOKEN)
    return TestClient(create_app(db_path, clock=clock))


def put(app, **more):
    r = app.post(
        "/internal/muse/jobs",
        json={"kind": "slack_digest", "request": REQUEST} | more,
        headers=INTERNAL,
    )
    assert r.status_code == 201, r.text
    return r.json()


def take(app):
    r = app.post("/muse/jobs/take", headers=MUSE)
    assert r.status_code == 200, r.text
    return r.json()


def answer(app, ref, body=None):
    return app.post(f"/muse/jobs/{ref}/answer", json={"answer": body or ANSWER}, headers=MUSE)


def state(app, ref):
    r = app.get(f"/internal/muse/jobs/{ref}", headers=INTERNAL)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_job_goes_from_pending_to_taken_to_answered(app, clock):
    job = put(app)
    assert job["state"] == "pending" and len(job["ref"]) == 32 and job["answer"] is None
    assert job["expires_at"] == clock.now + 900
    clock.advance(30)
    (taken,) = take(app)
    assert taken == {
        "ref": job["ref"],
        "kind": "slack_digest",
        "request": REQUEST,
        "expires_at": job["expires_at"],
    }
    assert state(app, job["ref"])["state"] == "taken"
    assert take(app) == []  # handed out once
    clock.advance(60)
    assert answer(app, job["ref"]).status_code == 204
    done = state(app, job["ref"])
    assert (done["state"], done["answer"]) == ("answered", ANSWER)
    assert (done["taken_at"], done["answered_at"]) == (
        job["created_at"] + 30,
        job["created_at"] + 90,
    )


def test_an_answer_is_taken_once_and_not_after_the_job_expired(app, clock):
    first, late = put(app)["ref"], put(app, ttl_seconds=60)["ref"]
    take(app)
    assert answer(app, first).status_code == 204
    again = answer(app, first, {"ok": False})
    assert (again.status_code, again.json()) == (409, {"detail": "already answered"})
    assert state(app, first)["answer"] == ANSWER
    clock.advance(60)
    expired = answer(app, late)
    assert (expired.status_code, expired.json()) == (409, {"detail": "expired"})
    assert state(app, late) | {"state": "expired", "answer": None} == state(app, late)
    assert answer(app, "0" * 32).status_code == 404
    assert app.get("/internal/muse/jobs/" + "0" * 32, headers=INTERNAL).status_code == 404


def test_expired_jobs_are_not_handed_out_and_jobs_come_oldest_first(app, clock):
    old = put(app, ttl_seconds=60)["ref"]
    clock.advance(61)
    refs = [put(app)["ref"] for _ in range(12)]
    got = [job["ref"] for job in take(app)]
    assert got == refs[:10] and old not in got
    assert [job["ref"] for job in take(app)] == refs[10:]
    assert state(app, old)["state"] == "expired"


def test_jobs_older_than_30_days_are_removed_when_a_new_one_is_put(app, clock):
    old = put(app)["ref"]
    clock.advance(30 * 24 * 3600 + 1)
    put(app)
    assert app.get(f"/internal/muse/jobs/{old}", headers=INTERNAL).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "Slack", "request": {}},
        {"kind": "slack_digest", "request": "text"},
        {"kind": "slack_digest", "request": {}, "ttl_seconds": 59},
        {"kind": "slack_digest", "request": {}, "ttl_seconds": 3601},
        {"kind": "slack_digest", "request": {}, "extra": 1},
        {"kind": "slack_digest"},
    ],
)
def test_a_job_not_in_the_form_is_refused(app, body):
    assert app.post("/internal/muse/jobs", json=body, headers=INTERNAL).status_code == 422


def test_a_request_too_large_is_refused(app):
    r = app.post(
        "/internal/muse/jobs",
        headers=INTERNAL,
        json={"kind": "slack_digest", "request": {"text": "あ" * 30000}},
    )
    assert r.status_code == 413


def test_an_answer_must_be_an_object(app):
    ref = put(app)["ref"]
    for body in ({"answer": "text"}, {"answer": [1]}, {}, {"answer": {}, "extra": 1}):
        assert app.post(f"/muse/jobs/{ref}/answer", json=body, headers=MUSE).status_code == 422
    assert state(app, ref)["state"] == "pending"


# --- who may come in


def test_each_token_opens_only_its_own_way(app):
    ref = put(app)["ref"]
    assert app.post("/muse/jobs/take", headers=INTERNAL).status_code == 401
    assert app.post("/muse/jobs/take").status_code == 401
    assert (
        app.post("/internal/muse/jobs", json={"kind": "k", "request": {}}, headers=MUSE).status_code
        == 401
    )
    assert app.get(f"/internal/muse/jobs/{ref}", headers=MUSE).status_code == 401
    assert app.get("/internal/items", headers=MUSE).status_code == 401
    assert app.get("/api/items", headers=MUSE).status_code == 401
    assert (
        app.post("/api/items/1/go", json={"base_version": 1}, headers=MUSE | BROWSER).status_code
        == 401
    )
    assert app.get("/muse/anything", headers=MUSE).status_code == 404
    assert app.get("/muse/anything").status_code == 401


def test_a_logged_in_browser_cannot_use_the_muse_way(app):
    assert (
        app.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code
        == 204
    )
    assert app.post("/muse/jobs/take", headers=BROWSER).status_code == 401


def test_without_a_muse_token_the_way_is_closed(db_path, clock, monkeypatch):
    for value in (None, "", INTERNAL_TOKEN):  # the internal token must not double as 澪's
        if value is None:
            monkeypatch.delenv("SAYORI_MUSE_TOKEN", raising=False)
        else:
            monkeypatch.setenv("SAYORI_MUSE_TOKEN", value)
        c = TestClient(create_app(db_path, clock=clock))
        r = c.post("/muse/jobs/take", headers={"Authorization": f"Bearer {value}"})
        assert r.status_code == 503, value
        assert (
            c.post(
                "/internal/muse/jobs", json={"kind": "k", "request": {}}, headers=INTERNAL
            ).status_code
            == 201
        )


def test_wrong_tokens_block_the_source_for_15_minutes(app, clock):
    wrong = {"Authorization": "Bearer nope"}
    for _ in range(5):
        assert app.post("/muse/jobs/take", headers=wrong).status_code == 401
    assert app.post("/muse/jobs/take", headers=MUSE).status_code == 429
    clock.advance(15 * 60)
    assert app.post("/muse/jobs/take", headers=MUSE).status_code == 200
    for _ in range(4):
        assert app.post("/muse/jobs/take", headers=wrong).status_code == 401
    assert app.post("/muse/jobs/take", headers=MUSE).status_code == 200  # a right one clears


def test_what_she_sends_is_limited_in_size(app):
    ref = put(app)["ref"]
    big = answer(app, ref, {"text": "x" * (256 * 1024)})
    assert big.status_code == 413
    assert state(app, ref)["state"] == "pending"
    r = app.post(f"/muse/jobs/{ref}/answer", content=iter([b'{"answer": {}}']), headers=MUSE)
    assert r.status_code == 411


def test_requests_and_answers_are_not_logged_and_tokens_are_not_stored(app, db_path, caplog):
    with caplog.at_level(logging.DEBUG):
        ref = put(app)["ref"]
        take(app)
        answer(app, ref)
        app.post("/muse/jobs/take", headers={"Authorization": "Bearer WRONG-MARKER"})
    for marker in ("REQUEST-MARKER", "ANSWER-MARKER", MUSE_TOKEN, "WRONG-MARKER"):
        assert marker not in caplog.text
    conn = sqlite3.connect(db_path)
    try:
        stored = repr(conn.execute("SELECT * FROM jobs").fetchall())
    finally:
        conn.close()
    assert MUSE_TOKEN not in stored and INTERNAL_TOKEN not in stored


def test_an_older_file_gets_the_jobs_table(db_path, clock, monkeypatch):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, created_at REAL NOT NULL,"
        " expires_at REAL NOT NULL)"
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", MUSE_TOKEN)
    c = TestClient(create_app(db_path, clock=clock))
    assert put(c)["state"] == "pending"


def test_a_job_for_an_item_is_not_put_twice_while_it_is_open(app, clock):
    item = app.post(
        "/internal/items",
        headers=INTERNAL,
        json={"kind": "notice", "title": "t", "source": "muse", "body": "b"},
    ).json()["id"]
    first = put(app, kind="go", item_id=item)
    assert first["item_id"] == item
    assert put(app, kind="go", item_id=item)["ref"] == first["ref"]
    take(app)
    assert put(app, kind="go", item_id=item)["ref"] == first["ref"]  # taken is still open
    assert put(app, kind="revise", item_id=item)["ref"] != first["ref"]  # another kind
    assert answer(app, first["ref"]).status_code == 204
    second = put(app, kind="go", item_id=item, ttl_seconds=60)
    assert second["ref"] != first["ref"]  # the first is done: a new GO gets a new job
    clock.advance(60)
    assert put(app, kind="go", item_id=item)["ref"] != second["ref"]  # expired: a new one
    missing = app.post(
        "/internal/muse/jobs", headers=INTERNAL, json={"kind": "go", "request": {}, "item_id": 9999}
    )
    assert missing.status_code == 404
