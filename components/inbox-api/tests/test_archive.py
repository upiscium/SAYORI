"""Archiving items (#35)."""

import sqlite3

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient
from test_inbox import item, make, snapshot

from sayori_inbox.app import create_app
from sayori_inbox.db import SCHEMA

OPEN_STATES = ("awaiting_go", "revising", "go_given", "send_failed")
DONE_STATES = ("sent", "closed")


def make_in(client, state, **kw):
    """Make an item and bring it to `state` through the API."""
    if state in ("unread", "read"):
        i = make(client, kind="notice", **kw)
        if state == "read":
            assert client.post(f"/api/items/{i}/read").status_code == 200
        return i
    i = make(client, **kw)
    if state == "revising":
        client.post(f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "x"})
    elif state == "closed":
        client.post(f"/api/items/{i}/close")
    elif state in ("go_given", "sent", "send_failed"):
        client.post(f"/api/items/{i}/go", json={"base_version": 1})
        if state != "go_given":
            client.post(f"/internal/items/{i}/{state.replace('_', '-')}")
    assert item(client, i)["state"] == state
    return i


def archive_events(client, i):
    return [
        (e["type"], e["actor"])
        for e in item(client, i)["events"]
        if e["type"] in ("archived", "unarchived")
    ]


def listed(client, **params):
    return [x["id"] for x in client.get("/api/items", params=params).json()["items"]]


# --- one item


@pytest.mark.parametrize("state", ["unread", "read", *DONE_STATES])
def test_archive_allowed_states(client, state):
    i = make_in(client, state)
    assert item(client, i)["archived_at"] is None
    r = client.post(f"/api/items/{i}/archive")
    assert r.status_code == 200
    assert r.json()["id"] == i and r.json()["archived_at"] is not None
    assert r.json()["archived_at"].endswith("+00:00")
    assert r.json()["state"] == state
    assert item(client, i) == r.json()  # GET of one item returns archived items too


@pytest.mark.parametrize("state", OPEN_STATES)
def test_archive_open_approval_is_409_and_changes_nothing(client, db_path, state):
    i = make_in(client, state)
    before = snapshot(db_path)
    r = client.post(f"/api/items/{i}/archive")
    assert r.status_code == 409
    assert snapshot(db_path) == before
    assert item(client, i)["archived_at"] is None and i in listed(client)


def test_archive_missing_item_is_404(client):
    assert client.post("/api/items/999/archive").status_code == 404
    assert client.delete("/api/items/999/archive").status_code == 404


@pytest.mark.parametrize("state", ["unread", "read", *DONE_STATES])
def test_archive_and_unarchive_keep_state_and_add_one_record_each(client, db_path, state):
    i = make_in(client, state)
    before = item(client, i)
    # Putting back an item that is not archived changes nothing.
    snap = snapshot(db_path)
    assert client.delete(f"/api/items/{i}/archive").status_code == 200
    assert snapshot(db_path) == snap

    a1 = client.post(f"/api/items/{i}/archive").json()
    assert a1["state"] == state and a1["updated_at"] > before["updated_at"]
    assert archive_events(client, i) == [("archived", "human")]
    snap = snapshot(db_path)
    a2 = client.post(f"/api/items/{i}/archive")  # the second time adds nothing
    assert a2.status_code == 200 and a2.json() == a1
    assert snapshot(db_path) == snap

    u1 = client.delete(f"/api/items/{i}/archive")
    assert u1.status_code == 200
    assert u1.json()["archived_at"] is None and u1.json()["state"] == state
    assert u1.json()["updated_at"] > a1["updated_at"]
    assert archive_events(client, i) == [("archived", "human"), ("unarchived", "human")]
    snap = snapshot(db_path)
    u2 = client.delete(f"/api/items/{i}/archive")
    assert u2.status_code == 200 and u2.json() == u1.json()
    assert snapshot(db_path) == snap
    assert len(item(client, i)["events"]) == len(before["events"]) + 2


def test_unread_notice_stays_unread_and_counts_again_when_put_back(client):
    i = make_in(client, "unread")
    assert client.get("/api/items").json()["unread_count"] == 1
    client.post(f"/api/items/{i}/archive")
    assert client.get("/api/items").json()["unread_count"] == 0
    assert item(client, i)["state"] == "unread"
    client.delete(f"/api/items/{i}/archive")
    assert client.get("/api/items").json()["unread_count"] == 1
    assert client.post(f"/api/items/{i}/read").status_code == 200  # still an unread notice


@pytest.mark.parametrize("state", DONE_STATES)
def test_archived_approval_still_refuses_actions(client, db_path, state):
    i = make_in(client, state)
    client.post(f"/api/items/{i}/archive")
    before = snapshot(db_path)
    reqs = [
        client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "z"}),
        client.post(f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "z"}),
        client.post(f"/api/items/{i}/go", json={"base_version": 1}),
        client.post(f"/api/items/{i}/close"),
    ]
    assert [r.status_code for r in reqs] == [409] * len(reqs)
    assert snapshot(db_path) == before


# --- the list


def test_list_splits_by_archived_and_counts(client):
    unread = make_in(client, "unread")
    read = make_in(client, "read")
    waiting = make_in(client, "awaiting_go")
    sent = make_in(client, "sent")
    gone_unread = make_in(client, "unread")
    gone_read = make_in(client, "read")
    gone_closed = make_in(client, "closed")
    for i in (gone_read, gone_closed, gone_unread):  # the archive order differs from the id order
        assert client.post(f"/api/items/{i}/archive").status_code == 200

    default = client.get("/api/items").json()
    assert sorted(x["id"] for x in default["items"]) == [unread, read, waiting, sent]
    assert all(x["archived_at"] is None for x in default["items"])
    assert default["items"][0]["id"] == waiting  # the old order is kept
    assert listed(client, archived="false") == [x["id"] for x in default["items"]]

    arch = client.get("/api/items", params={"archived": "true"}).json()
    assert [x["id"] for x in arch["items"]] == [gone_unread, gone_closed, gone_read]
    assert all(x["archived_at"] is not None for x in arch["items"])

    for body in (default, arch):  # the counts are the same on both sides
        assert body["awaiting_go_count"] == 1
        assert body["unread_count"] == 1  # the archived unread notice is not counted
        assert body["archived_count"] == 3

    # kind and state still narrow, on both sides.
    assert listed(client, kind="notice") == [read, unread]
    assert listed(client, state="sent") == [sent]
    assert listed(client, archived="true", kind="notice") == [gone_unread, gone_read]
    assert listed(client, archived="true", state="closed") == [gone_closed]
    assert listed(client, archived="true", state="sent") == []
    filtered = client.get("/api/items", params={"archived": "true", "kind": "approval"}).json()
    assert (filtered["awaiting_go_count"], filtered["unread_count"]) == (1, 1)
    assert filtered["archived_count"] == 3

    client.delete(f"/api/items/{gone_unread}/archive")
    after = client.get("/api/items").json()
    assert gone_unread in [x["id"] for x in after["items"]]
    assert (after["unread_count"], after["archived_count"]) == (2, 2)
    assert client.get("/api/items", params={"archived": "x"}).status_code == 422


def test_empty_list_has_zero_counts(client):
    assert client.get("/api/items").json() == {
        "items": [],
        "awaiting_go_count": 0,
        "unread_count": 0,
        "needs_answer_count": 0,
        "archived_count": 0,
    }


# --- the chosen ones


def test_archive_many_mixed_ids(client, db_path):
    ok_notice = make_in(client, "unread")
    ok_sent = make_in(client, "sent")
    already = make_in(client, "read")
    client.post(f"/api/items/{already}/archive")
    open_ids = [make_in(client, s) for s in OPEN_STATES]
    already_before = item(client, already)
    ids = [ok_sent, 999, *open_ids, already, ok_notice, ok_sent, 2**70, 0, -1]
    r = client.post("/api/items/archive", json={"ids": ids})
    assert r.status_code == 200
    assert r.json() == {
        "archived": [ok_sent, ok_notice],
        "skipped": [
            {"id": 999, "reason": "not_found"},
            *({"id": i, "reason": "not_archivable"} for i in open_ids),
            {"id": 2**70, "reason": "not_found"},
            {"id": 0, "reason": "not_found"},
            {"id": -1, "reason": "not_found"},
        ],
    }
    assert item(client, already) == already_before  # no second record, same time
    for i in (ok_notice, ok_sent):
        assert item(client, i)["archived_at"] is not None
        assert archive_events(client, i) == [("archived", "human")]
    assert item(client, ok_notice)["state"] == "unread"
    for i, state in zip(open_ids, OPEN_STATES, strict=True):
        got = item(client, i)
        assert got["archived_at"] is None and got["state"] == state
        assert archive_events(client, i) == []
    assert sorted(listed(client, archived="true")) == sorted([ok_notice, ok_sent, already])

    snap = snapshot(db_path)
    again = client.post("/api/items/archive", json={"ids": [ok_notice, ok_sent, already]})
    assert again.json() == {"archived": [], "skipped": []}
    assert snapshot(db_path) == snap


@pytest.mark.parametrize(
    "body",
    [
        {"ids": []},
        {"ids": list(range(1, 202))},
        {"ids": ["1"]},
        {"ids": [1.5]},
        {"ids": [1.0]},
        {"ids": [True]},
        {"ids": [None]},
        {"ids": 1},
        {},
        {"ids": [1], "extra": 1},
    ],
)
def test_archive_many_bad_input_is_422(client, db_path, body):
    make_in(client, "read")
    before = snapshot(db_path)
    assert client.post("/api/items/archive", json=body).status_code == 422
    assert snapshot(db_path) == before


def test_archive_many_accepts_200_ids(client):
    i = make_in(client, "read")
    r = client.post("/api/items/archive", json={"ids": [i, *range(1000, 1199)]})
    assert r.status_code == 200
    assert r.json()["archived"] == [i] and len(r.json()["skipped"]) == 199


# --- every read one


def test_archive_read_takes_only_done_items(client, db_path):
    unread = make_in(client, "unread")
    read = make_in(client, "read")
    done = [make_in(client, s) for s in DONE_STATES]
    open_ids = [make_in(client, s) for s in OPEN_STATES]
    already = make_in(client, "read")
    client.post(f"/api/items/{already}/archive")
    already_before = item(client, already)

    r = client.post("/api/items/archive-read")
    assert r.status_code == 200
    assert r.json() == {"archived": [read, *done]}
    for i in (read, *done):
        assert item(client, i)["archived_at"] is not None
        assert archive_events(client, i) == [("archived", "human")]
    assert item(client, read)["state"] == "read"
    assert [item(client, i)["state"] for i in done] == list(DONE_STATES)
    assert item(client, already) == already_before
    assert sorted(listed(client)) == sorted([unread, *open_ids])  # these stay in the list
    for i in (unread, *open_ids):
        assert item(client, i)["archived_at"] is None and archive_events(client, i) == []
    assert item(client, unread)["state"] == "unread"

    snap = snapshot(db_path)
    assert client.post("/api/items/archive-read").json() == {"archived": []}
    assert snapshot(db_path) == snap


# --- the maker's routes


def test_create_with_archived_dedupe_key_returns_it_still_archived(client, db_path):
    i = make_in(client, "read", dedupe_key="digest:2026-12-16:morning")
    archived = client.post(f"/api/items/{i}/archive").json()
    before = snapshot(db_path)
    r = client.post(
        "/internal/items",
        json={
            "kind": "notice",
            "title": "again",
            "source": "manual",
            "body": "new body",
            "dedupe_key": "digest:2026-12-16:morning",
        },
    )
    assert r.status_code == 200
    assert r.json() == archived and r.json()["archived_at"] is not None
    assert snapshot(db_path) == before
    assert listed(client) == [] and listed(client, archived="true") == [i]


def test_internal_reads_and_records_work_on_archived_items(client):
    old = make_in(client, "read", dedupe_key="digest:2026-12-15:morning")
    new = make_in(client, "read", dedupe_key="digest:2026-12-16:morning")
    for i in (old, new):
        client.post(f"/api/items/{i}/archive")
    r = client.get("/internal/items/latest", params={"key_prefix": "digest:"})
    assert r.status_code == 200
    assert r.json()["id"] == new and r.json()["archived_at"] is not None
    k = client.get("/internal/items/by-key/digest:2026-12-15:morning")
    assert k.status_code == 200
    assert k.json()["id"] == old and k.json()["archived_at"] is not None

    archived_at = item(client, new)["archived_at"]
    assert client.post(f"/internal/items/{new}/notified").json()["first"] is True
    assert client.post(f"/internal/items/{new}/notified").json()["first"] is False
    c = client.post(f"/internal/items/{new}/comments", json={"body": "until T"})
    assert c.status_code == 200
    assert [e["type"] for e in c.json()["events"]][-3:] == ["archived", "notified", "comment"]
    assert c.json()["archived_at"] == archived_at  # still archived
    assert client.get("/internal/items/latest", params={"key_prefix": "digest:"}).json() == c.json()


# --- an old file


def test_old_file_gets_column_and_types_and_keeps_rows(db_path):
    old = SCHEMA.replace(",\n    archived_at TEXT", "").replace(", 'archived', 'unarchived'", "")
    assert "archived" not in old
    c = sqlite3.connect(db_path)
    c.executescript(old)
    for kind, state, key in (("notice", "read", "k1"), ("approval", "awaiting_go", None)):
        c.execute(
            "INSERT INTO items (kind, state, title, source, body, dedupe_key, created_at,"
            " updated_at) VALUES (?, ?, 't', 'manual', 'b', ?, 'T0', 'T1')",
            (kind, state, key),
        )
    # Ids with a gap, and an order that differs from the item order.
    for id_, item_id, type_ in (
        (1, 2, "created"),
        (2, 1, "created"),
        (5, 1, "read"),
        (7, 1, "notified"),
    ):
        c.execute(
            "INSERT INTO events (id, item_id, type, actor, body, created_at)"
            " VALUES (?, ?, ?, 'sayori', 'note', 'T0')",
            (id_, item_id, type_),
        )
    with pytest.raises(sqlite3.IntegrityError):
        c.execute(
            "INSERT INTO events (item_id, type, actor, created_at)"
            " VALUES (1, 'archived', 'human', 'T0')"
        )
    with pytest.raises(sqlite3.OperationalError):
        c.execute("SELECT archived_at FROM items")
    c.commit()
    c.close()
    items, drafts, events = snapshot(db_path)

    app = create_app(db_path)
    new_items, new_drafts, new_events = snapshot(db_path)
    assert new_items == [(*row, None) for row in items]  # same rows, archived_at is NULL
    assert (new_drafts, new_events) == (drafts, events)

    c = TestClient(app, headers={**BROWSER, **INTERNAL})
    assert c.post("/api/session", json={"passphrase": PASSPHRASE}).status_code == 204
    assert c.post("/api/items/2/archive").status_code == 409
    r = c.post("/api/items/1/archive")
    assert r.status_code == 200 and r.json()["archived_at"] is not None
    assert c.delete("/api/items/1/archive").json()["archived_at"] is None
    create_app(db_path)  # a second start keeps the rows
    rows = snapshot(db_path)[2]
    assert rows[: len(events)] == events
    assert [(r[0], r[1], r[2], r[3]) for r in rows[len(events) :]] == [
        (8, 1, "archived", "human"),
        (9, 1, "unarchived", "human"),
    ]
    assert c.get("/internal/items/by-key/k1").json()["id"] == 1
    raw = sqlite3.connect(db_path)
    for sql in ("UPDATE events SET body='x'", "DELETE FROM events"):
        with pytest.raises(sqlite3.DatabaseError):  # the append-only triggers are back
            raw.execute(sql)
    raw.close()


def test_rebuild_is_decided_by_the_whole_type_list(db_path):
    """A file that lacks any one of today's types is rebuilt, not only one named type."""
    old = SCHEMA.replace(", 'unarchived'", "")
    assert old != SCHEMA
    c = sqlite3.connect(db_path)
    c.executescript(old)
    c.close()
    create_app(db_path)
    c = sqlite3.connect(db_path)
    sql = c.execute("SELECT sql FROM sqlite_master WHERE name = 'events'").fetchone()[0]
    c.close()
    assert "'unarchived'" in sql and "'archived'" in sql


# --- login and Origin


def new_routes(c, i, headers):
    return [
        c.post(f"/api/items/{i}/archive", headers=headers),
        c.delete(f"/api/items/{i}/archive", headers=headers),
        c.post("/api/items/archive", json={"ids": [i]}, headers=headers),
        c.post("/api/items/archive-read", headers=headers),
    ]


def test_new_routes_need_login(client, anon, db_path):
    i = make_in(client, "read")
    before = snapshot(db_path)
    assert [r.status_code for r in new_routes(anon, i, BROWSER)] == [401] * 4
    assert anon.get("/api/items", params={"archived": "true"}).status_code == 401
    assert snapshot(db_path) == before


@pytest.mark.parametrize("origin", [None, "http://evil.test"])
def test_new_routes_need_allowed_origin(db_path, clock, origin):
    c = TestClient(create_app(db_path, clock=clock), headers=INTERNAL)
    assert (
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code == 204
    )
    i = c.post(
        "/internal/items", json={"kind": "notice", "title": "t", "source": "manual", "body": "b"}
    ).json()["id"]
    assert c.post(f"/api/items/{i}/read", headers=BROWSER).status_code == 200
    before = snapshot(db_path)
    h = {} if origin is None else {"Origin": origin}
    assert [r.status_code for r in new_routes(c, i, h)] == [403] * 4
    assert snapshot(db_path) == before
    # The same requests pass with the session and an allowed Origin.
    assert [r.status_code for r in new_routes(c, i, BROWSER)] == [200] * 4
