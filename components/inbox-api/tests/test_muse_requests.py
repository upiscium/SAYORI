"""Requests 澪 makes on the human's behalf (`/muse/requests*`, #73)."""

import logging
import sqlite3

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient
from test_requests import ACT, DELETE, snap

from sayori_inbox import api
from sayori_inbox.app import create_app

MUSE_TOKEN = "MUSE-TOKEN-MARKER-abcdef"
MUSE = {"Authorization": f"Bearer {MUSE_TOKEN}"}
NOTICE = {"kind": "notice", "title": "調べた結果", "body": "本文"}
SECRET = "SECRET-MARKER-muse-request"
VIEW_KEYS = {"id", "state", "title", "created_at", "updated_at", "talk"}


@pytest.fixture
def app(db_path, clock, monkeypatch):
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", MUSE_TOKEN)
    monkeypatch.setenv("SAYORI_MUSE_REQUESTS", "true")
    c = TestClient(create_app(db_path, clock=clock))
    assert (
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code == 204
    )
    return c


def ask(app, text="明日の天気を調べて予定に入れて", expect=201):
    r = app.post("/muse/requests", json={"text": text}, headers=MUSE)
    assert r.status_code == expect, r.text
    return r.json()


def result(app, i, expected, outcome, actions=None, text="結果の文"):
    body = {"expected_state": expected, "outcome": outcome, "text": text}
    if actions is not None:
        body["actions"] = actions
    r = app.post(f"/internal/requests/{i}/results", json=body, headers=INTERNAL)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is True
    return r.json()


def stored(db_path, sql, args=()):
    c = sqlite3.connect(db_path)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def age(db_path, where):
    c = sqlite3.connect(db_path)
    c.execute(f"UPDATE items SET created_at = '2020-01-01T00:00:00.000000+00:00' WHERE {where}")  # noqa: S608
    c.commit()
    c.close()


def bring(app, state):
    """Make a request through 澪's route and bring it to `state` through the other routes."""
    i = ask(app)["id"]
    if state in ("done", "undo_requested", "undone"):
        result(app, i, "requested", "done", [ACT])
        if state != "done":
            assert app.post(f"/api/items/{i}/undo", headers=BROWSER).status_code == 200
        if state == "undone":
            result(app, i, "undo_requested", "undone")
    elif state in ("failed", "needs_answer"):
        result(app, i, "requested", state)
    elif state in ("awaiting_go", "go_given", "closed"):
        result(app, i, "requested", "needs_go", [DELETE])
        if state == "go_given":
            r = app.post(f"/api/items/{i}/go", json={"base_version": 1}, headers=BROWSER)
            assert r.status_code == 200
        if state == "closed":
            assert app.post(f"/api/items/{i}/close", headers=BROWSER).status_code == 200
    assert app.get(f"/api/items/{i}").json()["state"] == state
    return i


# --- asking (AC1)


def test_she_asks_and_a_request_from_muse_is_made(app, db_path):
    text = "い" * 45 + "\n二行目"
    r = app.post("/muse/requests", json={"text": f"  \n{text}\n "}, headers=MUSE)
    assert r.status_code == 201, r.text
    view = r.json()
    assert set(view) == VIEW_KEYS
    assert (view["state"], view["title"]) == ("requested", "い" * 40)
    assert [(t["type"], t["body"]) for t in view["talk"]] == [("asked", text)]
    row = stored(
        db_path, "SELECT kind, state, source, body, title FROM items WHERE id = ?", (view["id"],)
    )
    assert row == [("request", "requested", "muse", text, "い" * 40)]
    events = stored(
        db_path, "SELECT type, actor, body FROM events WHERE item_id = ?", (view["id"],)
    )
    assert events == [("asked", "human", text)]


@pytest.mark.parametrize(
    "body",
    [{"text": "  \n\t "}, {"text": "あ" * 2001}, {}, {"text": "x", "source": "manual"}],
)
def test_a_bad_text_is_422_and_makes_nothing(app, db_path, body):
    before = snap(db_path)
    assert app.post("/muse/requests", json=body, headers=MUSE).status_code == 422
    assert snap(db_path) == before


def test_2000_characters_after_trimming_are_taken(app):
    assert ask(app, "  " + "あ" * 2000 + "  ")["title"] == "あ" * 40


# --- the daily limit (AC2, AC3)


def test_at_most_30_requests_a_day_and_older_ones_do_not_count(app, db_path):
    for n in range(30):
        ask(app, f"用件 {n}")
    r = app.post("/muse/requests", json={"text": "31 個目"}, headers=MUSE)
    assert (r.status_code, r.json()) == (429, {"detail": "too many requests today"})
    assert stored(db_path, "SELECT COUNT(*) FROM items") == [(30,)]
    age(db_path, "id = 1")  # made more than a day ago
    ask(app, "31 個目")
    assert stored(db_path, "SELECT COUNT(*) FROM items") == [(31,)]


def test_her_requests_do_not_count_toward_the_item_limit(app):
    for n in range(30):
        ask(app, f"用件 {n}")
    assert app.post("/muse/items", json=NOTICE, headers=MUSE).status_code == 201


def test_her_items_do_not_count_toward_the_request_limit(app):
    for n in range(50):
        r = app.post("/muse/items", json=NOTICE | {"dedupe_key": f"n{n}"}, headers=MUSE)
        assert r.status_code == 201
    assert app.post("/muse/items", json=NOTICE, headers=MUSE).status_code == 429
    ask(app)


def test_the_human_s_requests_do_not_count_toward_her_limit(app):
    for n in range(30):
        r = app.post("/api/requests", json={"text": f"本人 {n}"}, headers=BROWSER)
        assert r.status_code == 201
    ask(app)


# --- reading (AC4)


def test_she_reads_what_was_asked_and_answered_only(app):
    i = ask(app, "最初の用件")["id"]
    result(app, i, "requested", "needs_answer", text="何時ですか")
    r = app.post(f"/internal/items/{i}/comments", json={"body": "メモ"}, headers=INTERNAL)
    assert r.status_code == 200
    r = app.post(f"/muse/requests/{i}/followups", json={"text": "15 時"}, headers=MUSE)
    assert r.status_code == 200
    result(app, i, "requested", "done", [ACT], text="入れました")
    view = app.get(f"/muse/requests/{i}", headers=MUSE)
    assert view.status_code == 200
    view = view.json()
    assert set(view) == VIEW_KEYS
    assert (view["id"], view["state"], view["title"]) == (i, "done", "最初の用件")
    assert [(t["type"], t["body"]) for t in view["talk"]] == [
        ("asked", "最初の用件"),
        ("answered", "何時ですか"),
        ("asked", "15 時"),
        ("answered", "入れました"),
    ]
    assert all(set(t) == {"type", "body", "created_at"} for t in view["talk"])
    times = [t["created_at"] for t in view["talk"]]
    assert times == sorted(times)
    # The browser sees the comment and the operation; 澪 does not.
    full = app.get(f"/api/items/{i}").json()
    assert "comment" in [e["type"] for e in full["events"]] and full["actions"]
    # Archived, it is still hers to read.
    assert app.post(f"/api/items/{i}/archive", headers=BROWSER).status_code == 200
    again = app.get(f"/muse/requests/{i}", headers=MUSE)
    assert again.status_code == 200 and again.json()["talk"] == view["talk"]


# --- what is not hers (AC5)


def test_other_items_are_not_found_and_nothing_changes(app, db_path):
    manual = app.post("/api/requests", json={"text": "本人の用件"}, headers=BROWSER).json()["id"]
    result(app, manual, "requested", "done", text="済み")  # so a followup would be allowed
    item = app.post("/muse/items", json=NOTICE, headers=MUSE).json()["id"]
    before = snap(db_path)
    for i in (manual, item, 9999):
        assert app.get(f"/muse/requests/{i}", headers=MUSE).status_code == 404
        r = app.post(f"/muse/requests/{i}/followups", json={"text": "続き"}, headers=MUSE)
        assert (r.status_code, r.json()) == (404, {"detail": "not found"})
    assert snap(db_path) == before


# --- writing on (AC6)


@pytest.mark.parametrize("state", ["done", "failed", "needs_answer"])
def test_followup_puts_her_request_back_to_requested(app, db_path, state):
    i = bring(app, state)
    r = app.post(f"/muse/requests/{i}/followups", json={"text": "続きの文"}, headers=MUSE)
    assert r.status_code == 200, r.text
    assert set(r.json()) == VIEW_KEYS
    assert r.json()["state"] == "requested"
    assert r.json()["talk"][-1]["type"] == "asked"
    last = stored(
        db_path,
        "SELECT type, actor, body FROM events WHERE item_id = ? ORDER BY id DESC LIMIT 1",
        (i,),
    )
    assert last == [("asked", "human", "続きの文")]


@pytest.mark.parametrize(
    "state",
    ["requested", "awaiting_go", "go_given", "undo_requested", "undone", "closed"],
)
def test_followup_in_another_state_is_409_and_changes_nothing(app, db_path, state):
    i = bring(app, state)
    before = snap(db_path)
    r = app.post(f"/muse/requests/{i}/followups", json={"text": "続き"}, headers=MUSE)
    assert r.status_code == 409
    assert snap(db_path) == before


def test_followup_with_a_bad_text_is_422(app, db_path):
    i = bring(app, "done")
    before = snap(db_path)
    for body in ({"text": " "}, {"text": "あ" * 2001}, {}):
        r = app.post(f"/muse/requests/{i}/followups", json=body, headers=MUSE)
        assert r.status_code == 422
    assert snap(db_path) == before


# --- keys (AC7) and routes (AC9)


def test_the_request_routes_need_her_token(app, db_path):
    i = bring(app, "done")
    plain = TestClient(app.app)  # no session cookie
    before = snap(db_path)
    for headers in ({}, INTERNAL, BROWSER, INTERNAL | BROWSER):
        codes = [
            plain.post("/muse/requests", json={"text": "頼む"}, headers=headers).status_code,
            plain.get(f"/muse/requests/{i}", headers=headers).status_code,
            plain.post(
                f"/muse/requests/{i}/followups", json={"text": "続き"}, headers=headers
            ).status_code,
        ]
        assert codes == [401] * 3, headers
        # Her token clears the count of wrong tries, so the next round is not blocked (429).
        assert plain.get(f"/muse/requests/{i}", headers=MUSE).status_code == 200
    # The logged-in browser cookie does not open them either.
    assert app.get(f"/muse/requests/{i}").status_code == 401
    assert snap(db_path) == before


def test_no_muse_route_can_go_close_undo_or_archive():
    paths = [r.path for r in api.muse.routes]
    assert "/muse/requests" in paths and "/muse/requests/{item_id}/followups" in paths
    for path in paths:
        assert path.startswith("/muse/")
        for word in ("go", "close", "undo", "archive"):
            assert word not in path.lower(), path


# --- the browser and the runner (AC8)


def test_her_request_goes_through_the_runner_and_the_browser_like_any_other(app):
    i = ask(app, "会議を入れて")["id"]
    manual = app.post("/api/requests", json={"text": "本人の用件"}, headers=BROWSER).json()["id"]
    open_ = app.get("/internal/requests", params={"state": "open"}, headers=INTERNAL).json()
    rows = {r["id"]: r for r in open_}
    assert set(rows) == {i, manual}
    assert set(rows[i]) == set(rows[manual])
    assert rows[i]["source"] == "muse" and rows[manual]["source"] == "manual"
    assert [(e["type"], e["actor"]) for e in rows[i]["events"]] == [("asked", "human")]
    result(app, i, "requested", "done", [ACT], text="入れました")
    seen = app.get(f"/api/items/{i}")
    assert seen.status_code == 200
    seen = seen.json()
    assert (seen["source"], seen["kind"], seen["state"]) == ("muse", "request", "done")
    assert set(seen) == set(app.get(f"/api/items/{manual}").json())
    listed = {x["id"]: x for x in app.get("/api/items").json()["items"]}
    assert listed[i]["source"] == "muse"
    undo = app.post(f"/api/items/{i}/undo", headers=BROWSER)
    assert (undo.status_code, undo.json()["state"]) == (200, "undo_requested")
    result(app, i, "undo_requested", "undone")
    # The browser may write on, too.
    r = app.post(f"/api/items/{i}/followups", json={"text": "やはり"}, headers=BROWSER)
    assert r.status_code == 409  # undone takes no followup, as for any request


def test_go_and_close_work_on_her_request_from_the_browser(app):
    go = bring(app, "go_given")
    result(app, go, "go_given", "done")
    assert app.get(f"/muse/requests/{go}", headers=MUSE).json()["state"] == "done"
    closed = bring(app, "closed")
    assert app.get(f"/muse/requests/{closed}", headers=MUSE).json()["state"] == "closed"


def test_she_still_does_not_see_her_requests_through_the_item_routes(app):
    i = ask(app)["id"]
    assert app.get(f"/muse/items/{i}", headers=MUSE).status_code == 404
    assert app.get("/muse/items", headers=MUSE).json()["items"] == []


# --- logs


def test_her_request_texts_are_not_logged(app, caplog):
    caplog.set_level(logging.DEBUG)
    i = ask(app, SECRET + "a")["id"]
    app.post("/muse/requests", json={"text": SECRET + "x" * 2000}, headers=MUSE)
    result(app, i, "requested", "needs_answer", text=SECRET + "q")
    app.post(f"/muse/requests/{i}/followups", json={"text": SECRET + "f"}, headers=MUSE)
    app.post(f"/muse/requests/{i}/followups", json={"text": SECRET + "late"}, headers=MUSE)
    app.get(f"/muse/requests/{i}", headers=MUSE)
    assert SECRET not in caplog.text
