"""Requests: what the human asks for, and what the runner reports back (#55)."""

import logging
import re
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient
from test_inbox import item, make

from sayori_inbox import db
from sayori_inbox.app import create_app

MUSE_TOKEN = "MUSE-TOKEN-MARKER-abcdef"
MUSE = {"Authorization": f"Bearer {MUSE_TOKEN}"}
SECRET = "SECRET-MARKER-request"
ACT = {"kind": "calendar_create", "target": "ev-1", "summary": "歯医者を入れた"}
DELETE = {
    "kind": "calendar_delete",
    "target": "ev-9",
    "summary": "会議を消す",
    "before": {"title": "会議", "start": "2026-12-29T15:00"},
}
STATES = (
    "requested",
    "done",
    "failed",
    "needs_answer",
    "awaiting_go",
    "go_given",
    "undo_requested",
    "undone",
    "closed",
)
ARCHIVABLE = ("done", "failed", "undone", "closed")


def ask(client, text="歯医者を 12/29 15 時に入れて"):
    r = client.post("/api/requests", json={"text": text})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def result(client, i, expected, outcome, actions=None, text="結果の文", expect=200):
    body = {"expected_state": expected, "outcome": outcome, "text": text}
    if actions is not None:
        body["actions"] = actions
    r = client.post(f"/internal/requests/{i}/results", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def bring(client, state):
    """Make a request and bring it to `state` through the API."""
    i = ask(client)
    if state in ("done", "undo_requested", "undone"):
        result(client, i, "requested", "done", [ACT])
        if state != "done":
            assert client.post(f"/api/items/{i}/undo").status_code == 200
        if state == "undone":
            result(client, i, "undo_requested", "undone")
    elif state in ("failed", "needs_answer"):
        result(client, i, "requested", state)
    elif state in ("awaiting_go", "go_given", "closed"):
        result(client, i, "requested", "needs_go", [DELETE])
        if state == "go_given":
            assert client.post(f"/api/items/{i}/go", json={"base_version": 1}).status_code == 200
        if state == "closed":
            assert client.post(f"/api/items/{i}/close").status_code == 200
    assert item(client, i)["state"] == state
    return i


def snap(db_path):
    """Every row the routes may change."""
    c = sqlite3.connect(db_path)
    try:
        return [
            c.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
            for table in ("items", "drafts", "events", "request_actions", "jobs")
        ]
    finally:
        c.close()


def stored_actions(db_path, i):
    c = sqlite3.connect(db_path)
    try:
        return c.execute(
            'SELECT seq, kind, target, "before", summary, state FROM request_actions'
            " WHERE item_id = ? ORDER BY seq",
            (i,),
        ).fetchall()
    finally:
        c.close()


def action_states(db_path, i):
    return [row[5] for row in stored_actions(db_path, i)]


def events(client, i):
    return [(e["type"], e["actor"], e["body"]) for e in item(client, i)["events"]]


def set_updated_at(db_path, i, seconds_ago):
    ts = (datetime.now(UTC) - timedelta(seconds=seconds_ago)).isoformat(timespec="microseconds")
    c = sqlite3.connect(db_path)
    c.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, i))
    c.commit()
    c.close()


# --- asking


def test_ask_makes_a_request_with_one_asked_record(client, db_path):
    text = "あ" * 45 + "\n二行目"
    r = client.post("/api/requests", json={"text": f"  \n{text}\n  "})
    assert r.status_code == 201
    d = r.json()
    assert (d["kind"], d["state"], d["source"]) == ("request", "requested", "manual")
    assert d["body"] == text
    assert d["title"] == "あ" * 40
    assert d["actions"] == [] and d["draft"] is None and d["archived_at"] is None
    assert events(client, d["id"]) == [("asked", "human", text)]
    assert item(client, d["id"]) == d
    short = client.post("/api/requests", json={"text": "短い\n続き"}).json()
    assert short["title"] == "短い"


@pytest.mark.parametrize(
    "body",
    [{"text": "   \n\t "}, {"text": ""}, {"text": "x" * 2001}, {}, {"text": 5}, {"text": None}],
)
def test_ask_with_a_bad_text_is_422(client, db_path, body):
    before = snap(db_path)
    assert client.post("/api/requests", json=body).status_code == 422
    assert snap(db_path) == before


def test_ask_takes_2000_characters_after_trimming(client):
    r = client.post("/api/requests", json={"text": " " + "x" * 2000 + "\n"})
    assert r.status_code == 201 and len(r.json()["body"]) == 2000


# --- writing on


@pytest.mark.parametrize("state", ["done", "failed", "needs_answer"])
def test_followup_puts_the_request_back_to_requested(client, state):
    i = bring(client, state)
    n = len(events(client, i))
    r = client.post(f"/api/items/{i}/followups", json={"text": " 16 時にして "})
    assert r.status_code == 200 and r.json()["state"] == "requested"
    assert events(client, i)[n:] == [("asked", "human", "16 時にして")]


@pytest.mark.parametrize(
    "state", [s for s in STATES if s not in ("done", "failed", "needs_answer")]
)
def test_followup_in_another_state_is_409_and_changes_nothing(client, db_path, state):
    i = bring(client, state)
    before = snap(db_path)
    assert client.post(f"/api/items/{i}/followups", json={"text": "続き"}).status_code == 409
    assert snap(db_path) == before


@pytest.mark.parametrize("kind", ["notice", "approval"])
def test_followup_and_undo_on_another_kind_are_409(client, db_path, kind):
    i = make(client, kind=kind)
    before = snap(db_path)
    assert client.post(f"/api/items/{i}/followups", json={"text": "続き"}).status_code == 409
    assert client.post(f"/api/items/{i}/undo").status_code == 409
    assert snap(db_path) == before


def test_followup_bad_text_is_422_and_missing_item_is_404(client, db_path):
    i = bring(client, "done")
    before = snap(db_path)
    for body in ({"text": "  "}, {"text": "x" * 2001}, {}):
        assert client.post(f"/api/items/{i}/followups", json=body).status_code == 422
    assert client.post("/api/items/999/followups", json={"text": "x"}).status_code == 404
    assert client.post("/api/items/999/undo").status_code == 404
    assert snap(db_path) == before


def test_an_archived_request_is_not_taken_up_again(client, db_path):
    i = bring(client, "done")
    assert client.post(f"/api/items/{i}/archive").status_code == 200
    before = snap(db_path)
    assert client.post(f"/api/items/{i}/followups", json={"text": "続き"}).status_code == 409
    assert client.post(f"/api/items/{i}/undo").status_code == 409
    assert snap(db_path) == before
    assert client.delete(f"/api/items/{i}/archive").status_code == 200
    assert client.post(f"/api/items/{i}/undo").json()["state"] == "undo_requested"


# --- undo


def test_undo_asks_for_the_done_operations_to_be_taken_back(client, db_path):
    i = bring(client, "done")
    n = len(events(client, i))
    r = client.post(f"/api/items/{i}/undo")
    assert r.status_code == 200 and r.json()["state"] == "undo_requested"
    assert events(client, i)[n:] == [("undo", "human", None)]
    assert action_states(db_path, i) == ["done"]  # the runner has not undone it yet


def test_undo_with_no_done_operation_is_409(client, db_path):
    i = ask(client)
    result(client, i, "requested", "done")  # answered, but nothing was done
    assert item(client, i)["state"] == "done"
    before = snap(db_path)
    assert client.post(f"/api/items/{i}/undo").status_code == 409
    assert snap(db_path) == before


def test_undo_after_everything_was_undone_and_answered_again_is_409(client, db_path):
    i = bring(client, "failed")
    client.post(f"/api/items/{i}/followups", json={"text": "もう一度"})
    result(client, i, "requested", "done")
    before = snap(db_path)
    assert client.post(f"/api/items/{i}/undo").status_code == 409
    assert snap(db_path) == before


@pytest.mark.parametrize("state", [s for s in STATES if s != "done"])
def test_undo_in_another_state_is_409_and_changes_nothing(client, db_path, state):
    i = bring(client, state)
    before = snap(db_path)
    assert client.post(f"/api/items/{i}/undo").status_code == 409
    assert snap(db_path) == before


# --- results


@pytest.mark.parametrize(
    ("start", "outcome", "actions", "state", "action_state"),
    [
        ("requested", "done", [ACT, DELETE], "done", ["done", "done"]),
        ("requested", "done", None, "done", []),
        ("requested", "failed", None, "failed", []),
        ("requested", "needs_answer", [], "needs_answer", []),
        ("requested", "needs_go", [ACT, DELETE], "awaiting_go", ["pending", "pending"]),
        ("go_given", "done", None, "done", ["done"]),
        ("go_given", "failed", None, "failed", ["cancelled"]),
        ("undo_requested", "undone", None, "undone", ["undone"]),
        ("undo_requested", "undo_failed", None, "done", ["done"]),
    ],
)
def test_result_moves_the_request_and_its_operations(
    client, db_path, start, outcome, actions, state, action_state
):
    i = bring(client, start)
    n = len(events(client, i))
    out = result(client, i, start, outcome, actions, text="こうなりました")
    assert out["applied"] is True
    assert out["item"] == item(client, i)
    assert out["item"]["state"] == state
    assert action_states(db_path, i) == action_state
    assert [a["state"] for a in out["item"]["actions"]] == action_state
    assert events(client, i)[n:] == [("answered", "sayori", "こうなりました")]


def test_result_stores_target_and_before_and_numbers_from_one(client, db_path):
    i = ask(client)
    result(client, i, "requested", "done", [ACT, DELETE])
    rows = stored_actions(db_path, i)
    assert [r[:3] for r in rows] == [
        (1, "calendar_create", "ev-1"),
        (2, "calendar_delete", "ev-9"),
    ]
    assert rows[0][3] is None
    assert '"会議"' in rows[1][3]
    # A later round goes on counting, and a second request starts from 1 again.
    client.post(f"/api/items/{i}/followups", json={"text": "もう一つ"})
    result(client, i, "requested", "needs_go", [DELETE])
    assert [(r[0], r[5]) for r in stored_actions(db_path, i)] == [
        (1, "done"),
        (2, "done"),
        (3, "pending"),
    ]
    j = ask(client)
    result(client, j, "requested", "done", [ACT])
    assert [r[0] for r in stored_actions(db_path, j)] == [1]
    c = sqlite3.connect(db_path)
    with pytest.raises(sqlite3.IntegrityError):  # (item_id, seq) is unique
        c.execute(
            "INSERT INTO request_actions (item_id, seq, kind, target, summary, state,"
            " created_at, updated_at) VALUES (?, 1, 'calendar_create', 't', 's', 'done', 'T', 'T')",
            (j,),
        )
    c.close()


def test_go_given_done_replaces_what_was_planned_in_seq_order(client, db_path):
    i = ask(client)
    result(client, i, "requested", "done", [ACT])
    client.post(f"/api/items/{i}/followups", json={"text": "二つ消して"})
    planned = [DELETE, {"kind": "calendar_update", "target": "ev-2", "summary": "動かす"}]
    result(client, i, "requested", "needs_go", planned)
    assert client.post(f"/api/items/{i}/go", json={"base_version": 3}).status_code == 200
    did = [
        {"kind": "calendar_delete", "target": "ev-9b", "summary": "消した", "before": {"a": 1}},
        {"kind": "calendar_update", "target": "ev-2b", "summary": "動かした"},
    ]
    assert result(client, i, "go_given", "done", did)["applied"] is True
    assert stored_actions(db_path, i) == [
        (1, "calendar_create", "ev-1", None, "歯医者を入れた", "done"),
        (2, "calendar_delete", "ev-9b", '{"a": 1}', "消した", "done"),
        (3, "calendar_update", "ev-2b", None, "動かした", "done"),
    ]


@pytest.mark.parametrize(
    "did",
    [
        [DELETE, DELETE],  # more than GO was given to
        [ACT],  # another kind of operation
    ],
)
def test_go_given_done_with_other_operations_is_422(client, db_path, did):
    i = bring(client, "go_given")
    before = snap(db_path)
    result(client, i, "go_given", "done", did, expect=422)
    assert snap(db_path) == before


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize(
    ("expected", "outcome", "actions"),
    [
        ("requested", "done", [ACT]),
        ("go_given", "done", None),
        ("go_given", "failed", None),
        ("undo_requested", "undone", None),
    ],
)
def test_result_for_another_state_only_leaves_a_comment(
    client, db_path, state, expected, outcome, actions
):
    if state == expected:
        return
    i = bring(client, state)
    before = snap(db_path)
    out = result(client, i, expected, outcome, actions, text="遅れた結果")
    assert out["applied"] is False
    assert out["item"] == item(client, i)
    after = snap(db_path)
    assert (after[0], after[1], after[3], after[4]) == (before[0], before[1], before[3], before[4])
    assert after[2][: len(before[2])] == before[2]
    added = after[2][len(before[2]) :]
    assert [(e[1], e[2], e[3], e[4]) for e in added] == [(i, "comment", "sayori", "遅れた結果")]


def test_a_result_that_comes_after_the_human_wrote_on_does_not_roll_back(client, db_path):
    """The runner answers twice: the second answer is for a request that has moved on."""
    i = ask(client)
    assert result(client, i, "requested", "needs_answer")["applied"] is True
    assert client.post(f"/api/items/{i}/followups", json={"text": "15 時です"}).status_code == 200
    assert result(client, i, "requested", "done", [ACT])["applied"] is True
    # The human asks to take it back; an old `done` for the first round arrives late.
    assert client.post(f"/api/items/{i}/undo").status_code == 200
    late = result(client, i, "requested", "done", [DELETE], text="古い結果")
    assert late["applied"] is False and late["item"]["state"] == "undo_requested"
    assert action_states(db_path, i) == ["done"]
    assert events(client, i)[-1] == ("comment", "sayori", "古い結果")
    # A closed request does not become runnable by a late answer either.
    j = bring(client, "closed")
    assert result(client, j, "go_given", "done")["applied"] is False
    assert item(client, j)["state"] == "closed" and action_states(db_path, j) == ["cancelled"]


@pytest.mark.parametrize(
    ("state", "body"),
    [
        ("requested", {"expected_state": "requested", "outcome": "needs_go", "text": "t"}),
        (
            "requested",
            {"expected_state": "requested", "outcome": "needs_go", "text": "t", "actions": []},
        ),
        (
            "requested",
            {"expected_state": "requested", "outcome": "failed", "text": "t", "actions": [ACT]},
        ),
        (
            "requested",
            {
                "expected_state": "requested",
                "outcome": "needs_answer",
                "text": "t",
                "actions": [ACT],
            },
        ),
        ("requested", {"expected_state": "requested", "outcome": "undone", "text": "t"}),
        ("requested", {"expected_state": "requested", "outcome": "undo_failed", "text": "t"}),
        (
            "requested",
            {"expected_state": "requested", "outcome": "done", "text": "t", "actions": [ACT] * 11},
        ),
        ("requested", {"expected_state": "requested", "outcome": "done", "text": ""}),
        ("requested", {"expected_state": "requested", "outcome": "done"}),
        ("requested", {"expected_state": "requested", "outcome": "done", "text": "x" * 4001}),
        ("requested", {"expected_state": "done", "outcome": "done", "text": "t"}),
        ("requested", {"expected_state": "requested", "outcome": "sent", "text": "t"}),
        (
            "requested",
            {
                "expected_state": "requested",
                "outcome": "done",
                "text": "t",
                "actions": [{"kind": "mail_send", "target": "x", "summary": "s"}],
            },
        ),
        (
            "requested",
            {
                "expected_state": "requested",
                "outcome": "done",
                "text": "t",
                "actions": [ACT | {"before": "not an object"}],
            },
        ),
        (
            "requested",
            {
                "expected_state": "requested",
                "outcome": "done",
                "text": "t",
                "actions": [{"kind": "calendar_create", "summary": "s"}],
            },
        ),
        ("go_given", {"expected_state": "go_given", "outcome": "needs_answer", "text": "t"}),
        ("go_given", {"expected_state": "go_given", "outcome": "needs_go", "text": "t"}),
        (
            "go_given",
            {"expected_state": "go_given", "outcome": "failed", "text": "t", "actions": [DELETE]},
        ),
        ("undo_requested", {"expected_state": "undo_requested", "outcome": "done", "text": "t"}),
        ("undo_requested", {"expected_state": "undo_requested", "outcome": "failed", "text": "t"}),
        (
            "undo_requested",
            {
                "expected_state": "undo_requested",
                "outcome": "undone",
                "text": "t",
                "actions": [ACT],
            },
        ),
    ],
)
def test_result_that_does_not_fit_is_422_and_changes_nothing(client, db_path, state, body):
    i = bring(client, state)
    before = snap(db_path)
    assert client.post(f"/internal/requests/{i}/results", json=body).status_code == 422
    assert snap(db_path) == before


def test_result_takes_ten_operations_and_4000_characters(client, db_path):
    i = ask(client)
    out = result(client, i, "requested", "done", [ACT] * 10, text="x" * 4000)
    assert out["applied"] is True and len(action_states(db_path, i)) == 10


@pytest.mark.parametrize("kind", ["notice", "approval"])
def test_result_for_another_kind_is_409(client, db_path, kind):
    i = make(client, kind=kind)
    before = snap(db_path)
    result(client, i, "requested", "done", expect=409)
    result(client, i, "go_given", "done", expect=409)
    assert snap(db_path) == before


def test_result_for_a_missing_item_is_404(client, db_path):
    ask(client)
    before = snap(db_path)
    result(client, 999, "requested", "done", expect=404)
    assert snap(db_path) == before


# --- GO and close


def test_go_names_the_last_pending_operation(client, db_path):
    i = ask(client)
    result(client, i, "requested", "done", [ACT])
    client.post(f"/api/items/{i}/followups", json={"text": "二つ消して"})
    result(client, i, "requested", "needs_go", [DELETE, DELETE])
    before = snap(db_path)
    for wrong in (1, 2, 4, 0):  # 3 is the largest pending seq
        assert client.post(f"/api/items/{i}/go", json={"base_version": wrong}).status_code == 409
    assert snap(db_path) == before
    n = len(events(client, i))
    r = client.post(f"/api/items/{i}/go", json={"base_version": 3})
    assert r.status_code == 200 and r.json()["state"] == "go_given"
    assert events(client, i)[n:] == [("go", "human", None)]
    assert action_states(db_path, i) == ["done", "pending", "pending"]  # not run yet


@pytest.mark.parametrize("state", [s for s in STATES if s != "awaiting_go"])
def test_go_and_close_in_another_state_are_409(client, db_path, state):
    i = bring(client, state)
    before = snap(db_path)
    for version in (0, 1):
        assert client.post(f"/api/items/{i}/go", json={"base_version": version}).status_code == 409
    assert client.post(f"/api/items/{i}/close").status_code == 409
    assert snap(db_path) == before


def test_close_cancels_the_pending_operations(client, db_path):
    i = ask(client)
    result(client, i, "requested", "done", [ACT])
    client.post(f"/api/items/{i}/followups", json={"text": "消して"})
    result(client, i, "requested", "needs_go", [DELETE])
    n = len(events(client, i))
    r = client.post(f"/api/items/{i}/close", json={"reason": "やめる"})
    assert r.status_code == 200 and r.json()["state"] == "closed"
    assert action_states(db_path, i) == ["done", "cancelled"]
    assert events(client, i)[n:] == [("closed", "human", "やめる")]
    # Closed: GO can no longer be given, so the cancelled operation cannot be run.
    assert client.post(f"/api/items/{i}/go", json={"base_version": 2}).status_code == 409


# --- what a request does not take


@pytest.mark.parametrize("state", STATES)
def test_notice_and_draft_actions_on_a_request_are_409(client, db_path, state):
    i = bring(client, state)
    before = snap(db_path)
    refused = [
        client.post(f"/api/items/{i}/read"),
        client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "x"}),
        client.post(f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "x"}),
        client.delete(f"/api/items/{i}/returns/current"),
        client.post(f"/internal/items/{i}/revisions", json={"base_version": 1, "body": "x"}),
        client.post(f"/internal/items/{i}/sent"),
        client.post(f"/internal/items/{i}/send-failed"),
    ]
    assert [r.status_code for r in refused] == [409] * 7
    assert snap(db_path) == before


def test_approval_go_and_close_still_work(client):
    a = make(client)
    assert client.post(f"/api/items/{a}/go", json={"base_version": 1}).json()["state"] == (
        "go_given"
    )
    b = make(client)
    assert client.post(f"/api/items/{b}/close").json()["state"] == "closed"


# --- what the runner reads


def test_open_lists_the_waiting_requests_oldest_update_first(client, db_path):
    ids = {state: bring(client, state) for state in STATES}
    make(client)  # an approval item in awaiting_go
    go = make(client)
    client.post(f"/api/items/{go}/go", json={"base_version": 1})  # an approval in go_given
    set_updated_at(db_path, ids["go_given"], 30)
    set_updated_at(db_path, ids["requested"], 20)
    set_updated_at(db_path, ids["undo_requested"], 10)
    for path in ("/internal/requests?state=open", "/internal/requests"):
        rows = client.get(path).json()
        assert [r["id"] for r in rows] == [
            ids["go_given"],
            ids["requested"],
            ids["undo_requested"],
        ]
    waiting, asked, undo = rows
    assert (asked["kind"], asked["state"], asked["body"]) == (
        "request",
        "requested",
        "歯医者を 12/29 15 時に入れて",
    )
    assert asked["actions"] == []
    assert [(e["type"], e["actor"], e["body"]) for e in asked["events"]] == events(
        client, asked["id"]
    )
    assert [e["type"] for e in waiting["events"]] == ["asked", "answered", "go"]
    (planned,) = waiting["actions"]
    assert {k: planned[k] for k in ("seq", "kind", "target", "before", "summary", "state")} == {
        "seq": 1,
        "kind": "calendar_delete",
        "target": "ev-9",
        "before": DELETE["before"],
        "summary": "会議を消す",
        "state": "pending",
    }
    (did,) = undo["actions"]
    assert (did["target"], did["before"], did["state"]) == ("ev-1", None, "done")
    # The list for approval items does not hand a request to the sender.
    sendable = [r["id"] for r in client.get("/internal/items").json()]
    assert sendable == [go]
    assert all(r["kind"] != "request" for r in client.get("/internal/items?state=any").json())


def test_stale_lists_only_the_requests_left_untouched(client, db_path):
    old = bring(client, "requested")
    older = bring(client, "go_given")
    fresh = bring(client, "undo_requested")
    finished = bring(client, "done")
    waiting = bring(client, "awaiting_go")
    set_updated_at(db_path, old, 400)
    set_updated_at(db_path, older, 4000)
    set_updated_at(db_path, fresh, 200)
    set_updated_at(db_path, finished, 9000)
    set_updated_at(db_path, waiting, 9000)

    def stale(**params):
        r = client.get("/internal/requests", params={"state": "stale", **params})
        assert r.status_code == 200, r.text
        return [row["id"] for row in r.json()]

    assert stale() == [older, old]  # the default is 300 seconds
    assert stale(older_than_seconds=60) == [older, old, fresh]
    assert stale(older_than_seconds=1000) == [older]
    assert stale(older_than_seconds=86400) == []
    row = client.get("/internal/requests?state=stale").json()[0]
    assert row["actions"][0]["target"] == "ev-9" and row["events"][0]["type"] == "asked"
    assert len(client.get("/internal/requests?state=open").json()) == 3


@pytest.mark.parametrize("seconds", [59, 86401, 0, -1, "x"])
def test_older_than_seconds_out_of_range_is_422(client, seconds):
    r = client.get("/internal/requests", params={"state": "stale", "older_than_seconds": seconds})
    assert r.status_code == 422
    assert client.get("/internal/requests?state=closed").status_code == 422


# --- the list and one item


def test_list_shows_requests_and_puts_the_waiting_ones_first(client):
    notice = make(client, kind="notice")
    done = bring(client, "done")
    question = bring(client, "needs_answer")
    approval = make(client)
    asked = ask(client)
    go = bring(client, "awaiting_go")
    question2 = bring(client, "needs_answer")
    archived = bring(client, "needs_answer")
    result(client, archived, "requested", "done", expect=200)  # late: stays needs_answer
    client.post(f"/api/items/{archived}/followups", json={"text": "x"})
    result(client, archived, "requested", "failed")
    assert client.post(f"/api/items/{archived}/archive").status_code == 200

    data = client.get("/api/items").json()
    assert [x["id"] for x in data["items"]] == [
        question2,
        go,
        approval,
        question,
        asked,
        done,
        notice,
    ]
    assert data["needs_answer_count"] == 2
    assert data["awaiting_go_count"] == 2
    assert data["unread_count"] == 1  # the notice only
    assert data["archived_count"] == 1
    only = client.get("/api/items", params={"kind": "request"}).json()
    assert [x["id"] for x in only["items"]] == [question2, go, question, asked, done]
    assert only["needs_answer_count"] == 2
    by_state = client.get("/api/items", params={"state": "needs_answer"}).json()["items"]
    assert [x["id"] for x in by_state] == [question2, question]
    assert [x["id"] for x in client.get("/api/items?kind=approval").json()["items"]] == [approval]
    assert client.get("/api/items?kind=bogus").status_code == 422


def test_needs_answer_count_follows_the_archive_and_the_state(client):
    i = bring(client, "needs_answer")
    assert client.get("/api/items").json()["needs_answer_count"] == 1
    client.post(f"/api/items/{i}/followups", json={"text": "答え"})
    data = client.get("/api/items").json()
    assert (data["needs_answer_count"], data["unread_count"]) == (0, 0)


def test_one_request_shows_its_operations_without_target_and_before(client):
    i = ask(client)
    result(client, i, "requested", "done", [ACT, DELETE])
    d = item(client, i)
    assert d["actions"] == [
        {"seq": 1, "kind": "calendar_create", "summary": "歯医者を入れた", "state": "done"},
        {"seq": 2, "kind": "calendar_delete", "summary": "会議を消す", "state": "done"},
    ]
    assert "ev-9" not in client.get(f"/api/items/{i}").text
    assert "actions" not in item(client, make(client))
    assert "actions" not in item(client, make(client, kind="notice"))


# --- archive


@pytest.mark.parametrize("state", ARCHIVABLE)
def test_a_finished_request_can_be_archived(client, state):
    i = bring(client, state)
    r = client.post(f"/api/items/{i}/archive")
    assert r.status_code == 200 and r.json()["archived_at"] is not None
    assert r.json()["state"] == state


@pytest.mark.parametrize("state", [s for s in STATES if s not in ARCHIVABLE])
def test_an_open_request_cannot_be_archived(client, db_path, state):
    i = bring(client, state)
    before = snap(db_path)
    assert client.post(f"/api/items/{i}/archive").status_code == 409
    assert client.post("/api/items/archive", json={"ids": [i]}).json() == {
        "archived": [],
        "skipped": [{"id": i, "reason": "not_archivable"}],
    }
    assert snap(db_path) == before


def test_archive_read_takes_the_finished_requests(client):
    ids = {state: bring(client, state) for state in STATES}
    unread = make(client, kind="notice")
    assert unread
    r = client.post("/api/items/archive-read")
    assert r.json() == {"archived": sorted(ids[s] for s in ARCHIVABLE)}
    left = {x["id"] for x in client.get("/api/items").json()["items"]}
    assert left == {unread} | {ids[s] for s in STATES if s not in ARCHIVABLE}


# --- an old file


def without_kinds_since_requests(schema):
    return re.sub(r"(kind IN \('notice', 'approval')[^)]*\)", r"\1)", schema)


def old_schema():
    """SCHEMA as it was before requests: no kind, no record types, no table."""
    old = without_kinds_since_requests(db.SCHEMA)
    old = old.replace(",\n        'asked', 'answered', 'undo'))", "))")
    start = old.index("CREATE TABLE IF NOT EXISTS request_actions")
    old = old[:start] + old[old.index(";", start) + 1 :]
    assert "'request'" not in old and "request_actions" not in old and "asked" not in old
    return old


def test_old_file_takes_requests_and_keeps_its_rows(db_path, clock):
    c = sqlite3.connect(db_path)
    c.executescript(old_schema())
    for kind, state, version, key in (
        ("approval", "awaiting_go", 2, "gmail:t1"),
        ("notice", "read", None, None),
        ("notice", "unread", None, "k3"),
    ):
        c.execute(
            "INSERT INTO items (kind, state, title, source, source_ref, body, draft_version,"
            " dedupe_key, created_at, updated_at, archived_at)"
            " VALUES (?, ?, '前の項目', 'muse', 'ref', 'b', ?, ?, 'T0', 'T1', NULL)",
            (kind, state, version, key),
        )
    c.execute("UPDATE items SET archived_at = 'T2' WHERE id = 2")
    c.execute("DELETE FROM items WHERE id = 3")  # the counter must not give id 3 again
    c.execute("INSERT INTO drafts VALUES (1, 1, '下書き 1', 'sayori', 'T0')")
    c.execute("INSERT INTO drafts VALUES (1, 2, '下書き 2', 'human', 'T1')")
    # Ids with a gap, and an order that differs from the item order.
    for id_, item_id, type_ in ((1, 2, "created"), (2, 1, "created"), (5, 1, "edited")):
        c.execute(
            "INSERT INTO events (id, item_id, type, actor, body, draft_version, created_at)"
            " VALUES (?, ?, ?, 'sayori', 'note', 1, 'T0')",
            (id_, item_id, type_),
        )
    c.execute(
        "INSERT INTO events (id, item_id, type, actor, created_at)"
        " VALUES (9, 2, 'archived', 'human', 'T2')"
    )
    c.execute(
        "INSERT INTO jobs (id, ref, kind, request, state, answer, item_id, created_at,"
        " expires_at) VALUES (4, 'ref-4', 'draft', '{}', 'answered', '{\"b\": 2}', 1, 1.0, 2.0)"
    )
    for sql in (
        "INSERT INTO items (kind, state, title, source, body, created_at, updated_at)"
        " VALUES ('request', 'requested', 't', 'manual', 'b', 'T', 'T')",
        "INSERT INTO events (item_id, type, actor, created_at) VALUES (1, 'asked', 'human', 'T')",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(sql)
    with pytest.raises(sqlite3.OperationalError):
        c.execute("SELECT * FROM request_actions")
    c.commit()
    c.close()

    def rows():
        c = sqlite3.connect(db_path)
        try:
            return [
                c.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()  # noqa: S608
                for t in ("items", "drafts", "events", "jobs")
            ]
        finally:
            c.close()

    before = rows()
    assert [len(t) for t in before] == [2, 2, 4, 1]
    create_app(db_path, clock=clock)
    assert rows() == before
    app = create_app(db_path, clock=clock)  # a second start changes nothing
    assert rows() == before

    client = TestClient(app, headers={**BROWSER, **INTERNAL})
    assert client.post("/api/session", json={"passphrase": PASSPHRASE}).status_code == 204
    i = ask(client)
    assert i == 4  # ids 1 to 3 were given before
    assert result(client, i, "requested", "done", [ACT])["applied"] is True
    assert client.post(f"/api/items/{i}/undo").json()["state"] == "undo_requested"
    after = rows()
    assert after[0][:2] == before[0] and (after[1], after[3]) == (before[1], before[3])
    assert after[2][:4] == before[2]
    assert [(e[0], e[1], e[2]) for e in after[2][4:]] == [
        (10, 4, "asked"),
        (11, 4, "answered"),
        (12, 4, "undo"),
    ]
    kept = client.get("/api/items/1").json()
    assert (kept["draft"]["body"], kept["dedupe_key"]) == ("下書き 2", "gmail:t1")
    create_app(db_path, clock=clock)  # and a third, with requests in the file
    assert rows() == after
    raw = sqlite3.connect(db_path)
    names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "items_new" not in names and "events_new" not in names
    with pytest.raises(sqlite3.DatabaseError):  # the append-only triggers are back
        raw.execute("DELETE FROM events")
    raw.close()


def test_items_are_rebuilt_when_only_the_kind_is_missing(db_path):
    """The rebuild is decided by the whole list of kinds, with every source already there."""
    old = without_kinds_since_requests(db.SCHEMA)
    assert old != db.SCHEMA and "'muse'" in old
    c = sqlite3.connect(db_path)
    c.executescript(old)
    c.close()
    create_app(db_path)
    c = sqlite3.connect(db_path)
    sql = c.execute("SELECT sql FROM sqlite_master WHERE name = 'items'").fetchone()[0]
    c.close()
    assert "'request'" in sql and "'approval'" in sql


# --- login, Origin and keys


def browser_routes(c, i, headers):
    return [
        c.post("/api/requests", json={"text": "頼む"}, headers=headers),
        c.post(f"/api/items/{i}/followups", json={"text": "続き"}, headers=headers),
        c.post(f"/api/items/{i}/undo", headers=headers),
    ]


RESULT = {"expected_state": "requested", "outcome": "done", "text": "t"}


def internal_routes(c, i, headers):
    return [
        c.get("/internal/requests?state=open", headers=headers),
        c.get("/internal/requests?state=stale", headers=headers),
        c.post(f"/internal/requests/{i}/results", json=RESULT, headers=headers),
    ]


def test_new_browser_routes_need_login(client, anon, db_path):
    i = bring(client, "done")
    before = snap(db_path)
    assert [r.status_code for r in browser_routes(anon, i, BROWSER)] == [401] * 3
    # The internal key is not a login.
    assert [r.status_code for r in browser_routes(anon, i, BROWSER | INTERNAL)] == [401] * 3
    assert snap(db_path) == before


@pytest.mark.parametrize("origin", [None, "http://evil.test"])
def test_new_browser_routes_need_an_allowed_origin(db_path, clock, origin):
    c = TestClient(create_app(db_path, clock=clock), headers=INTERNAL)
    assert (
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code == 204
    )
    i = c.post("/api/requests", json={"text": "頼む"}, headers=BROWSER).json()["id"]
    assert c.post(f"/internal/requests/{i}/results", json=RESULT | {"actions": [ACT]}).json()[
        "applied"
    ]
    before = snap(db_path)
    h = {} if origin is None else {"Origin": origin}
    assert [r.status_code for r in browser_routes(c, i, h)] == [403] * 3
    assert snap(db_path) == before
    # The same requests pass with the session and an allowed Origin.
    assert [r.status_code for r in browser_routes(c, i, BROWSER)] == [201, 200, 409]


def test_new_internal_routes_need_the_internal_key(db_path, clock, monkeypatch):
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", MUSE_TOKEN)
    c = TestClient(create_app(db_path, clock=clock))
    assert (
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code == 204
    )
    i = c.post("/api/requests", json={"text": "頼む"}, headers=BROWSER).json()["id"]
    before = snap(db_path)
    wrong = {"Authorization": "Bearer wrong"}
    for headers in ({}, MUSE, wrong, BROWSER):  # no key, 澪's key, a wrong key, the login only
        assert [r.status_code for r in internal_routes(c, i, headers)] == [401] * 3
    assert snap(db_path) == before
    assert [r.status_code for r in internal_routes(c, i, INTERNAL)] == [200] * 3


def test_requests_are_not_on_the_muse_routes(db_path, clock, monkeypatch):
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", MUSE_TOKEN)
    monkeypatch.setenv("SAYORI_MUSE_REQUESTS", "true")  # 404 for not being hers, not the switch
    c = TestClient(create_app(db_path, clock=clock))
    assert (
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code == 204
    )
    i = c.post("/api/requests", json={"text": "頼む"}, headers=BROWSER).json()["id"]
    c.post(
        f"/internal/requests/{i}/results",
        json=RESULT | {"outcome": "needs_go", "actions": [DELETE]},
        headers=INTERNAL,
    )
    before = snap(db_path)
    # The human's request is not 澪's: her own request routes do not find it (#73).
    refused = [
        c.get(f"/muse/requests/{i}", headers=MUSE),
        c.post(f"/muse/requests/{i}/followups", json={"text": "続き"}, headers=MUSE),
        c.post(f"/muse/requests/{i}/results", json=RESULT, headers=MUSE),
        c.post(f"/muse/items/{i}/followups", json={"text": "続き"}, headers=MUSE),
        c.post(f"/muse/items/{i}/undo", headers=MUSE),
        c.post(f"/muse/items/{i}/go", json={"base_version": 1}, headers=MUSE),
        c.post("/muse/items", json={"kind": "request", "title": "t", "body": "b"}, headers=MUSE),
        c.get(f"/muse/items/{i}", headers=MUSE),
    ]
    assert [r.status_code for r in refused] == [404, 404, 404, 404, 404, 404, 422, 404]
    assert snap(db_path) == before
    listed = c.get("/muse/items", headers=MUSE).json()
    assert listed == {"items": [], "awaiting_go_count": 0, "unread_count": 0}
    # Nor can the item route for makers put one in.
    r = c.post(
        "/internal/items",
        json={"kind": "request", "title": "t", "source": "manual", "body": "b"},
        headers=INTERNAL,
    )
    assert r.status_code == 422


# --- logs


def test_request_and_result_texts_are_not_logged(client, caplog):
    caplog.set_level(logging.DEBUG)
    i = ask(client, SECRET + "a")
    client.post("/api/requests", json={"text": SECRET + "x" * 2000})
    result(client, i, "requested", "needs_answer", text=SECRET + "q")
    client.post(f"/api/items/{i}/followups", json={"text": SECRET + "f"})
    action = ACT | {"target": SECRET + "t", "summary": SECRET + "s", "before": {"k": SECRET}}
    result(client, i, "requested", "done", [action], text=SECRET + "r")
    result(client, i, "requested", "done", [action], text=SECRET + "late")
    result(client, i, "requested", "undone", [action], text=SECRET + "bad", expect=422)
    client.post(f"/api/items/{i}/undo")
    client.get("/internal/requests?state=open")
    assert SECRET not in caplog.text
