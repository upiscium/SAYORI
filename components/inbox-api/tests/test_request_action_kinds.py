"""The kinds of operation a request may carry: calendar, task and ledger (#65)."""

import sqlite3

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient
from test_inbox import item
from test_requests import action_states, ask, result, snap

from sayori_inbox import db
from sayori_inbox.app import create_app

NEW_KINDS = ("task_create", "task_update", "task_done", "ledger_add")
OLD_KINDS = ("calendar_create", "calendar_update", "calendar_delete")


def act(kind, n=1):
    return {"kind": kind, "target": f"{kind}-{n}", "summary": f"{kind} をした"}


def open_actions(client, i):
    (row,) = [r for r in client.get("/internal/requests?state=open").json() if r["id"] == i]
    return row["actions"]


@pytest.mark.parametrize("kind", NEW_KINDS)
def test_result_takes_a_task_or_ledger_operation_and_shows_its_kind(client, db_path, kind):
    i = ask(client)
    r = result(client, i, "requested", "done", [act(kind)])
    assert r["applied"] is True and r["item"]["state"] == "done"
    assert item(client, i)["actions"] == [
        {"seq": 1, "kind": kind, "summary": f"{kind} をした", "state": "done"}
    ]
    # Shown to the runner once the human asks to undo it (the request is open again).
    assert client.post(f"/api/items/{i}/undo").status_code == 200
    (shown,) = open_actions(client, i)
    assert (shown["kind"], shown["target"], shown["state"]) == (kind, f"{kind}-1", "done")


def test_needs_go_with_the_new_kinds_is_shown_to_the_runner_after_go(client):
    i = ask(client)
    planned = [act(k, n) for n, k in enumerate(NEW_KINDS, 1)]
    assert result(client, i, "requested", "needs_go", planned)["applied"] is True
    assert client.post(f"/api/items/{i}/go", json={"base_version": 4}).status_code == 200
    assert [(a["kind"], a["state"]) for a in open_actions(client, i)] == [
        (k, "pending") for k in NEW_KINDS
    ]
    assert [a["kind"] for a in item(client, i)["actions"]] == list(NEW_KINDS)


@pytest.mark.parametrize("kind", OLD_KINDS)
def test_result_still_takes_the_calendar_operations(client, kind):
    i = ask(client)
    r = result(client, i, "requested", "done", [act(kind)])
    assert r["applied"] is True
    assert [a["kind"] for a in item(client, i)["actions"]] == [kind]


@pytest.mark.parametrize("kind", ["task_delete", "ledger_remove", ""])
def test_result_with_an_unknown_kind_is_422_and_changes_nothing(client, db_path, kind):
    i = ask(client)
    before = snap(db_path)
    result(client, i, "requested", "done", [act("task_create"), act(kind, 2)], expect=422)
    assert snap(db_path) == before
    assert item(client, i)["state"] == "requested"


def test_undo_of_the_new_kinds_marks_them_undone(client, db_path):
    i = ask(client)
    result(client, i, "requested", "done", [act(k, n) for n, k in enumerate(NEW_KINDS, 1)])
    assert client.post(f"/api/items/{i}/undo").json()["state"] == "undo_requested"
    r = result(client, i, "undo_requested", "undone")
    assert r["applied"] is True and r["item"]["state"] == "undone"
    assert action_states(db_path, i) == ["undone"] * 4
    assert [(a["kind"], a["state"]) for a in item(client, i)["actions"]] == [
        (k, "undone") for k in NEW_KINDS
    ]


# --- an old file


def old_schema():
    """SCHEMA as it was before #65: the CHECK on request_actions.kind has 3 values."""
    old = db.SCHEMA.replace(
        ",\n         'task_create', 'task_update', 'task_done', 'ledger_add')", ")"
    )
    assert old != db.SCHEMA and "task_create" not in old
    return old


def test_old_file_takes_the_new_kinds_and_keeps_its_rows(db_path, clock):
    c = sqlite3.connect(db_path)
    c.executescript(old_schema())
    for kind, state in (("approval", "awaiting_go"), ("request", "done"), ("request", "undone")):
        c.execute(
            "INSERT INTO items (kind, state, title, source, body, draft_version, created_at,"
            " updated_at) VALUES (?, ?, '前の項目', 'manual', 'b', 1, 'T0', 'T1')",
            (kind, state),
        )
    c.execute("INSERT INTO drafts VALUES (1, 1, '下書き', 'sayori', 'T0')")
    for id_, item_id, type_ in ((1, 3, "asked"), (2, 1, "created"), (6, 2, "asked")):
        c.execute(
            "INSERT INTO events (id, item_id, type, actor, body, created_at)"
            " VALUES (?, ?, ?, 'human', 'note', 'T0')",
            (id_, item_id, type_),
        )
    c.execute(
        "INSERT INTO jobs (id, ref, kind, request, state, item_id, created_at, expires_at)"
        " VALUES (3, 'ref-3', 'draft', '{}', 'pending', 1, 1.0, 2.0)"
    )
    # Inserted out of (item_id, seq) order, with a NULL and a JSON `before`.
    for row in (
        (3, 2, "calendar_delete", "ev-2", '{"title": "会議"}', "消した", "undone", "T2", "T3"),
        (2, 1, "calendar_create", "ev-1", None, "入れた", "done", "T0", "T1"),
        (3, 1, "calendar_update", "ev-3", '{"a": 1}', "動かした", "undone", "T4", "T5"),
    ):
        c.execute(
            'INSERT INTO request_actions (item_id, seq, kind, target, "before", summary, state,'
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
    with pytest.raises(sqlite3.IntegrityError):  # the old CHECK refuses the new kinds
        c.execute(
            'INSERT INTO request_actions (item_id, seq, kind, target, "before", summary, state,'
            " created_at, updated_at) VALUES (2, 9, 'task_create', 't', NULL, 's', 'done',"
            " 'T', 'T')"
        )
    c.commit()
    c.close()

    def rows():
        c = sqlite3.connect(db_path)
        try:
            tables = [
                c.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()  # noqa: S608
                for t in ("items", "drafts", "events", "jobs")
            ]
            actions = c.execute(
                'SELECT item_id, seq, kind, target, "before", summary, state, created_at,'
                " updated_at FROM request_actions ORDER BY item_id, seq"
            ).fetchall()
            return [*tables, actions]
        finally:
            c.close()

    before = rows()
    assert [len(t) for t in before] == [3, 1, 3, 1, 3]
    create_app(db_path, clock=clock)
    assert rows() == before
    app = create_app(db_path, clock=clock)  # a second start changes nothing
    assert rows() == before

    raw = sqlite3.connect(db_path)
    sql = raw.execute("SELECT sql FROM sqlite_master WHERE name = 'request_actions'").fetchone()
    names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    raw.close()
    assert all(f"'{k}'" in sql[0] for k in (*OLD_KINDS, *NEW_KINDS))
    assert "request_actions_new" not in names

    client = TestClient(app, headers={**BROWSER, **INTERNAL})
    assert client.post("/api/session", json={"passphrase": PASSPHRASE}).status_code == 204
    i = ask(client)
    assert i == 4
    assert result(client, i, "requested", "done", [act("task_create")])["applied"] is True
    after = rows()
    assert all(a[: len(b)] == b for a, b in zip(after, before, strict=True))
    assert after[4][:3] == before[4]
    assert after[4][3][:3] == (4, 1, "task_create")
    assert [(a["kind"], a["state"]) for a in item(client, 3)["actions"]] == [
        ("calendar_update", "undone"),
        ("calendar_delete", "undone"),
    ]
