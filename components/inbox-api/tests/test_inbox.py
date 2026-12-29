import logging
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import INTERNAL
from fastapi.testclient import TestClient

from sayori_inbox import api, auth, hosts_api, service, talk_api, worker_api
from sayori_inbox.app import create_app
from sayori_inbox.db import SCHEMA

SECRET = "SECRET-MARKER-xyz"


def make(client, kind="approval", **kw):
    data = {"kind": kind, "title": "t", "source": "manual", "body": "orig"}
    if kind == "approval":
        data["draft"] = "v1"
    data.update(kw)
    r = client.post("/internal/items", json=data)
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def item(client, i):
    return client.get(f"/api/items/{i}").json()


def snapshot(db_path):
    c = sqlite3.connect(db_path)
    try:
        return (
            c.execute("SELECT * FROM items ORDER BY id").fetchall(),
            c.execute("SELECT * FROM drafts ORDER BY item_id, version").fetchall(),
            c.execute("SELECT * FROM events ORDER BY id").fetchall(),
        )
    finally:
        c.close()


def test_schema_created_from_empty_file(db_path):
    open(db_path, "w").close()
    client = TestClient(create_app(db_path))
    assert client.get("/healthz").status_code == 200
    c = sqlite3.connect(db_path)
    cols = lambda t: [r[1] for r in c.execute(f"PRAGMA table_info({t})")]  # noqa: E731
    assert cols("items") == [
        "id", "kind", "state", "title", "source", "source_ref", "body",
        "draft_version", "dedupe_key", "created_at", "updated_at", "archived_at",
    ]  # fmt: skip
    assert cols("drafts") == ["item_id", "version", "body", "author", "created_at"]
    assert cols("events") == [
        "id", "item_id", "type", "actor", "body", "draft_version", "created_at",
    ]  # fmt: skip


def test_db_path_from_env(tmp_path, monkeypatch):
    p = tmp_path / "x.sqlite3"
    monkeypatch.setenv("SAYORI_INBOX_DB", str(p))
    create_app()
    assert p.exists()


def test_allowed_transitions(client):
    i = make(client)
    assert (
        client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "v2"}).status_code
        == 200
    )
    d = item(client, i)
    assert d["draft_version"] == 2 and d["draft"]["body"] == "v2" and d["state"] == "awaiting_go"
    assert (
        client.post(
            f"/api/items/{i}/returns", json={"base_version": 2, "instruction": "shorter"}
        ).status_code
        == 200
    )
    assert item(client, i)["state"] == "revising"
    assert client.delete(f"/api/items/{i}/returns/current").status_code == 200
    assert item(client, i)["state"] == "awaiting_go"
    client.post(f"/api/items/{i}/returns", json={"base_version": 2, "instruction": "x"})
    assert (
        client.post(
            f"/internal/items/{i}/revisions", json={"base_version": 2, "body": "v3"}
        ).status_code
        == 200
    )
    assert item(client, i)["state"] == "awaiting_go"
    assert client.post(f"/api/items/{i}/go", json={"base_version": 3}).status_code == 200
    assert item(client, i)["state"] == "go_given"
    assert client.post(f"/internal/items/{i}/send-failed", json={"detail": "x"}).status_code == 200
    assert item(client, i)["state"] == "send_failed"
    assert client.post(f"/api/items/{i}/go", json={"base_version": 3}).status_code == 200
    assert client.post(f"/internal/items/{i}/sent").status_code == 200
    assert item(client, i)["state"] == "sent"
    # close paths
    a = make(client, dedupe_key="a")
    assert client.post(f"/api/items/{a}/close", json={"reason": "no"}).status_code == 200
    b = make(client, dedupe_key="b")
    client.post(f"/api/items/{b}/returns", json={"base_version": 1, "instruction": "x"})
    assert client.post(f"/api/items/{b}/close").status_code == 200
    c = make(client, dedupe_key="c")
    client.post(f"/api/items/{c}/go", json={"base_version": 1})
    client.post(f"/internal/items/{c}/send-failed")
    assert client.post(f"/api/items/{c}/close").status_code == 200
    n = make(client, kind="notice")
    assert client.post(f"/api/items/{n}/read").status_code == 200
    assert item(client, n)["state"] == "read"


def test_forbidden_transitions_return_409_and_change_nothing(client, db_path):
    i = make(client)
    client.post(f"/api/items/{i}/go", json={"base_version": 1})
    r = make(client, dedupe_key="r")
    client.post(f"/api/items/{r}/returns", json={"base_version": 1, "instruction": "x"})
    s = make(client, dedupe_key="s")
    client.post(f"/api/items/{s}/go", json={"base_version": 1})
    client.post(f"/internal/items/{s}/sent")
    n = make(client, kind="notice")
    before = snapshot(db_path)
    reqs = [
        client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "z"}),
        client.post(f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "z"}),
        client.post(f"/api/items/{i}/close"),
        client.post(f"/api/items/{r}/go", json={"base_version": 1}),
        client.put(f"/api/items/{r}/draft", json={"base_version": 1, "body": "z"}),
        client.post(f"/api/items/{r}/returns", json={"base_version": 1, "instruction": "z"}),
        client.post(f"/api/items/{s}/close"),
        client.post(f"/api/items/{s}/go", json={"base_version": 1}),
        client.post(f"/api/items/{n}/go", json={"base_version": 1}),
        client.post(f"/api/items/{n}/close"),
        client.put(f"/api/items/{n}/draft", json={"base_version": 1, "body": "z"}),
        client.post(f"/api/items/{i}/read"),
        client.delete(f"/api/items/{i}/returns/current"),
        client.post(f"/internal/items/{i}/revisions", json={"base_version": 1, "body": "z"}),
        client.post(f"/internal/items/{r}/sent"),
    ]
    assert [x.status_code for x in reqs] == [409] * len(reqs)
    assert snapshot(db_path) == before


def test_stale_base_version_409_changes_nothing(client, db_path):
    i = make(client)
    client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "v2"})
    before = snapshot(db_path)
    assert (
        client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "q"}).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "q"}
        ).status_code
        == 409
    )
    assert client.post(f"/api/items/{i}/go", json={"base_version": 1}).status_code == 409
    assert snapshot(db_path) == before


def test_revision_while_revising_becomes_current(client):
    i = make(client)
    client.post(f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "x"})
    r = client.post(f"/internal/items/{i}/revisions", json={"base_version": 1, "body": "new"})
    assert r.status_code == 200 and r.json()["current"] is True
    d = item(client, i)
    assert d["state"] == "awaiting_go" and d["draft_version"] == 2 and d["draft"]["body"] == "new"


def test_revision_after_cancel_and_edit_is_alternative(client, db_path):
    i = make(client)
    client.post(f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "x"})
    client.delete(f"/api/items/{i}/returns/current")
    client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "mine"})
    r = client.post(f"/internal/items/{i}/revisions", json={"base_version": 1, "body": "theirs"})
    assert r.status_code == 200 and r.json()["current"] is False
    d = item(client, i)
    assert d["draft_version"] == 2 and d["draft"]["body"] == "mine"
    alt = [e for e in d["events"] if e["type"] == "revised"]
    assert len(alt) == 1 and alt[0]["body"] == "theirs"
    c = sqlite3.connect(db_path)
    assert c.execute("SELECT COUNT(*) FROM drafts WHERE body='theirs'").fetchone()[0] == 0


def test_go_event_records_version(client):
    i = make(client)
    client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "v2"})
    client.post(f"/api/items/{i}/go", json={"base_version": 2})
    go = [e for e in item(client, i)["events"] if e["type"] == "go"]
    assert len(go) == 1 and go[0]["draft_version"] == 2


def test_dedupe_key(client):
    a = client.post(
        "/internal/items",
        json={"kind": "notice", "title": "t", "source": "gmail", "body": "b", "dedupe_key": "k"},
    )
    b = client.post(
        "/internal/items",
        json={
            "kind": "notice",
            "title": "other",
            "source": "gmail",
            "body": "b",
            "dedupe_key": "k",
        },
    )
    assert a.status_code == 201 and b.status_code == 200
    assert a.json()["id"] == b.json()["id"]
    assert len(client.get("/api/items").json()["items"]) == 1


def test_list_counts_order_and_filter(client):
    n1 = make(client, kind="notice", dedupe_key="n1")
    a1 = make(client, dedupe_key="a1")
    n2 = make(client, kind="notice", dedupe_key="n2")
    a2 = make(client, dedupe_key="a2")
    client.post(f"/api/items/{n1}/read")
    body = client.get("/api/items").json()
    assert body["awaiting_go_count"] == 2 and body["unread_count"] == 1
    assert [x["id"] for x in body["items"]] == [a2, a1, n2, n1]
    only = client.get("/api/items", params={"kind": "approval"}).json()["items"]
    assert [x["id"] for x in only] == [a2, a1]
    unread = client.get("/api/items", params={"state": "unread"}).json()["items"]
    assert [x["id"] for x in unread] == [n2]
    assert client.get("/api/items", params={"state": "bogus"}).status_code == 422


def test_internal_lists(client):
    i = make(client)
    j = make(client, dedupe_key="j")
    client.post(f"/api/items/{i}/returns", json={"base_version": 1, "instruction": "short"})
    client.post(f"/api/items/{j}/go", json={"base_version": 1})
    rets = client.get("/internal/returns", params={"state": "open"}).json()
    assert [(r["item_id"], r["instruction"], r["base_version"]) for r in rets] == [(i, "short", 1)]
    gos = client.get("/internal/items", params={"state": "go_given"}).json()
    assert [g["id"] for g in gos] == [j]


def test_open_returns_rows_carry_thread_values(client):
    mail = make(
        client,
        title="mail",
        source="gmail",
        source_ref="https://mail.google.com/mail/u/0/#inbox/abc",
        dedupe_key="gmail:abc",
        body="mail body",
    )
    plain = make(client, title="plain")
    other = make(client, dedupe_key="not-returned")
    # Return the later item first: the order must follow item_id, not the time of the return.
    client.post(f"/api/items/{plain}/returns", json={"base_version": 1, "instruction": "p"})
    client.put(f"/api/items/{mail}/draft", json={"base_version": 1, "body": "v2"})
    client.post(f"/api/items/{mail}/returns", json={"base_version": 2, "instruction": "old"})
    client.delete(f"/api/items/{mail}/returns/current")
    client.post(f"/api/items/{mail}/returns", json={"base_version": 2, "instruction": "new"})
    returned_at = {
        i: [e for e in item(client, i)["events"] if e["type"] == "returned"][-1]["created_at"]
        for i in (mail, plain)
    }

    rets = client.get("/internal/returns", params={"state": "open"}).json()

    assert other not in [r["item_id"] for r in rets]
    assert [list(r) for r in rets] == [
        [
            "item_id", "title", "body", "base_version", "instruction", "returned_at", "draft",
            "dedupe_key", "source", "source_ref",
        ]
    ] * 2  # fmt: skip
    assert rets == [
        {
            "item_id": mail,
            "title": "mail",
            "body": "mail body",
            "base_version": 2,
            "instruction": "new",
            "returned_at": returned_at[mail],
            "draft": "v2",
            "dedupe_key": "gmail:abc",
            "source": "gmail",
            "source_ref": "https://mail.google.com/mail/u/0/#inbox/abc",
        },
        {
            "item_id": plain,
            "title": "plain",
            "body": "orig",
            "base_version": 1,
            "instruction": "p",
            "returned_at": returned_at[plain],
            "draft": "v1",
            "dedupe_key": None,
            "source": "manual",
            "source_ref": None,
        },
    ]


def test_status_codes(client):
    assert client.get("/api/items/999").status_code == 404
    assert client.post("/api/items/999/read").status_code == 404
    assert client.post("/internal/items/999/sent").status_code == 404
    assert client.post("/api/items/1/go", json={}).status_code == 422
    assert (
        client.post(
            "/internal/items",
            json={"kind": "approval", "title": "t", "source": "manual", "body": "b"},
        ).status_code
        == 422
    )
    assert client.post("/internal/items", json={"kind": "x"}).status_code == 422


def test_append_only(client, db_path):
    i = make(client)
    before = snapshot(db_path)
    client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": "v2"})
    client.post(f"/api/items/{i}/returns", json={"base_version": 2, "instruction": "x"})
    client.delete(f"/api/items/{i}/returns/current")
    client.post(f"/api/items/{i}/returns", json={"base_version": 2, "instruction": "x"})
    client.post(f"/internal/items/{i}/revisions", json={"base_version": 2, "body": "v3"})
    client.post(f"/api/items/{i}/go", json={"base_version": 3})
    client.post(f"/api/items/{i}/go", json={"base_version": 3})  # 409
    client.post(f"/internal/items/{i}/send-failed")
    client.post(f"/api/items/{i}/close")
    after = snapshot(db_path)
    for old, new in ((before[1], after[1]), (before[2], after[2])):
        assert len(new) >= len(old) and new[: len(old)] == old
    c = sqlite3.connect(db_path)
    for sql in (
        "UPDATE drafts SET body='x'",
        "DELETE FROM drafts",
        "UPDATE events SET body='x'",
        "DELETE FROM events",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            c.execute(sql)


# --- by-key and notified (#19)

DIGEST_KEY = "digest:2026-12-15:morning"


def notified_rows(db_path, i):
    c = sqlite3.connect(db_path)
    try:
        return c.execute(
            "SELECT type, actor FROM events WHERE item_id = ? AND type = 'notified'", (i,)
        ).fetchall()
    finally:
        c.close()


def test_by_key_returns_item_with_events_or_404(client):
    i = make(client, dedupe_key="k1")
    make(client, kind="notice", dedupe_key="k2")
    r = client.get("/internal/items/by-key/k1")
    assert r.status_code == 200
    assert r.json() == item(client, i)
    assert r.json()["dedupe_key"] == "k1" and r.json()["draft"]["body"] == "v1"
    assert [e["type"] for e in r.json()["events"]] == ["created"]
    assert client.get("/internal/items/by-key/nothing").status_code == 404
    assert client.get(f"/internal/items/by-key/{i}").status_code == 404  # an id is not a key


@pytest.mark.parametrize("url_key", [DIGEST_KEY, "digest%3A2026-12-15%3Amorning"])
def test_by_key_with_colons(client, url_key):
    i = make(client, kind="notice", dedupe_key=DIGEST_KEY, body="digest body")
    r = client.get(f"/internal/items/by-key/{url_key}")
    assert r.status_code == 200
    assert r.json()["id"] == i and r.json()["dedupe_key"] == DIGEST_KEY
    assert r.json()["body"] == "digest body" and "events" in r.json()
    assert client.get("/internal/items/by-key/digest:2026-12-15:evening").status_code == 404


def test_notified_first_then_not_first(client, db_path):
    i = make(client, kind="notice")
    other = make(client, kind="notice")
    r1 = client.post(f"/internal/items/{i}/notified")
    assert r1.status_code == 200 and r1.json()["first"] is True
    assert r1.json()["item"] == item(client, i)
    assert [(e["type"], e["actor"]) for e in r1.json()["item"]["events"]] == [
        ("created", "sayori"),
        ("notified", "sayori"),
    ]
    assert notified_rows(db_path, i) == [("notified", "sayori")]
    before = snapshot(db_path)
    r2 = client.post(f"/internal/items/{i}/notified")
    assert r2.status_code == 200 and r2.json()["first"] is False
    assert r2.json()["item"] == r1.json()["item"]
    assert snapshot(db_path) == before
    assert notified_rows(db_path, other) == []  # the record is per item
    assert client.post(f"/internal/items/{other}/notified").json()["first"] is True
    assert client.post("/internal/items/999/notified").status_code == 404


@pytest.mark.parametrize(("kind", "state"), [("notice", "unread"), ("approval", "awaiting_go")])
def test_notified_keeps_state_and_updated_at(client, db_path, kind, state):
    i = make(client, kind=kind)
    before = snapshot(db_path)
    assert item(client, i)["state"] == state
    for first in (True, False):
        r = client.post(f"/internal/items/{i}/notified")
        assert r.status_code == 200 and r.json()["first"] is first
        assert r.json()["item"]["state"] == state
    after = snapshot(db_path)
    assert after[0] == before[0]  # the items row, with state and updated_at
    assert after[1] == before[1]
    assert len(after[2]) == len(before[2]) + 1


def test_notified_in_any_state(client):
    i = make(client)
    client.post(f"/api/items/{i}/close")
    updated_at = item(client, i)["updated_at"]
    r = client.post(f"/internal/items/{i}/notified")
    assert r.json()["first"] is True
    assert r.json()["item"]["state"] == "closed" and r.json()["item"]["updated_at"] == updated_at


def test_notified_concurrent_calls_add_one_row(client, db_path):
    i = make(client, kind="notice")
    n = 8
    barrier = threading.Barrier(n)

    def call(_):
        barrier.wait()
        return service.record_notified(db_path, i)

    with ThreadPoolExecutor(n) as pool:
        results = list(pool.map(call, range(n)))
    assert sorted(results) == [False] * (n - 1) + [True]
    assert notified_rows(db_path, i) == [("notified", "sayori")]


def test_old_file_accepts_notified_after_start(db_path):
    """A file made before `notified` has the old CHECK; starting the app widens it, once."""
    old = SCHEMA.replace(", 'notified'", "")
    assert old != SCHEMA
    c = sqlite3.connect(db_path)
    c.executescript(old)
    c.execute(
        "INSERT INTO items (kind, state, title, source, body, created_at, updated_at)"
        " VALUES ('notice', 'unread', 't', 'manual', 'b', 'T0', 'T0')"
    )
    for type_ in ("created", "comment"):
        c.execute(
            "INSERT INTO events (item_id, type, actor, created_at) VALUES (1, ?, 'sayori', 'T0')",
            (type_,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        c.execute(
            "INSERT INTO events (item_id, type, actor, created_at)"
            " VALUES (1, 'notified', 'sayori', 'T0')"
        )
    c.commit()
    c.close()
    before = snapshot(db_path)

    app = create_app(db_path)
    assert snapshot(db_path) == before
    c = TestClient(app, headers=INTERNAL)
    assert c.post("/internal/items/1/notified").json()["first"] is True
    create_app(db_path)  # a second start keeps the rows
    assert c.post("/internal/items/1/notified").json()["first"] is False
    rows = snapshot(db_path)[2]
    assert [(r[0], r[2]) for r in rows] == [(1, "created"), (2, "comment"), (3, "notified")]
    raw = sqlite3.connect(db_path)
    for sql in ("UPDATE events SET body='x'", "DELETE FROM events"):
        with pytest.raises(sqlite3.DatabaseError):
            raw.execute(sql)
    with pytest.raises(sqlite3.IntegrityError):
        raw.execute(
            "INSERT INTO events (item_id, type, actor, created_at) VALUES (1, 'x', 'sayori', 'T')"
        )
    raw.close()


# --- latest and comments (#27)


def set_created_at(db_path, i, value):
    c = sqlite3.connect(db_path)
    try:
        c.execute("UPDATE items SET created_at = ? WHERE id = ?", (value, i))
        c.commit()
    finally:
        c.close()


def latest(client, prefix):
    return client.get("/internal/items/latest", params={"key_prefix": prefix})


def test_latest_returns_newest_with_events(client, db_path):
    old = make(client, kind="notice", dedupe_key="digest:2026-12-14:evening")
    new = make(client, kind="notice", dedupe_key=DIGEST_KEY)
    older = make(client, kind="notice", dedupe_key="digest:2026-12-13:morning")
    set_created_at(db_path, old, "2026-12-14T09:00:00.000000+00:00")
    set_created_at(db_path, new, "2026-12-15T00:00:00.000000+00:00")
    set_created_at(db_path, older, "2026-12-13T00:00:00.000000+00:00")  # largest id, oldest
    client.post(f"/internal/items/{new}/comments", json={"body": "until T"})
    r = latest(client, "digest:")
    assert r.status_code == 200
    assert r.json() == item(client, new)
    assert r.json()["id"] == new and r.json()["dedupe_key"] == DIGEST_KEY
    assert [(e["type"], e["actor"], e["body"]) for e in r.json()["events"]] == [
        ("created", "sayori", None),
        ("comment", "sayori", "until T"),
    ]
    assert all("created_at" in e for e in r.json()["events"])
    assert latest(client, "digest:2026-12-14").json()["id"] == old
    assert latest(client, DIGEST_KEY).json()["id"] == new  # the whole key is a prefix too


def test_latest_same_created_at_takes_larger_id(client, db_path):
    a = make(client, kind="notice", dedupe_key="digest:a")
    b = make(client, kind="notice", dedupe_key="digest:b")
    for i in (a, b):
        set_created_at(db_path, i, "2026-12-15T00:00:00.000000+00:00")
    assert latest(client, "digest:").json()["id"] == max(a, b)


def test_latest_skips_newer_digest_missed(client, db_path):
    digest = make(client, kind="notice", dedupe_key=DIGEST_KEY)
    missed = make(client, kind="notice", dedupe_key="digest-missed:2026-12-15:evening")
    set_created_at(db_path, digest, "2026-12-15T00:00:00.000000+00:00")
    set_created_at(db_path, missed, "2026-12-15T09:00:00.000000+00:00")
    assert latest(client, "digest:").json()["id"] == digest
    assert latest(client, "digest-missed:").json()["id"] == missed
    assert latest(client, "digest").json()["id"] == missed  # both match: the newer one


def test_latest_404_and_422(client):
    make(client, kind="notice", dedupe_key="other:1")
    assert latest(client, "digest:").status_code == 404
    assert latest(client, "other:12").status_code == 404  # longer than the key
    assert latest(client, "ther:").status_code == 404  # not the start of the key
    assert client.get("/internal/items/latest").status_code == 422
    assert client.get("/internal/items/latest?key_prefix=").status_code == 422
    assert latest(client, "other:").status_code == 200


def test_latest_percent_and_underscore_are_literal(client):
    colon = make(client, kind="notice", dedupe_key="digest:1")
    for prefix in ("digest_", "digest%", "%", "_", "d%", "______", "%:1"):
        assert latest(client, prefix).status_code == 404, prefix
    under = make(client, kind="notice", dedupe_key="digest_1")
    percent = make(client, kind="notice", dedupe_key="digest%1")
    assert latest(client, "digest_").json()["id"] == under
    assert latest(client, "digest%").json()["id"] == percent
    assert latest(client, "digest:").json()["id"] == colon
    assert latest(client, "DIGEST:").status_code == 404  # case counts


def test_latest_ignores_items_without_dedupe_key(client):
    make(client, kind="notice")
    make(client)
    for prefix in ("digest:", "N", "n", "None", "null", "%", "_", " "):
        assert latest(client, prefix).status_code == 404, prefix
    keyed = make(client, kind="notice", dedupe_key="n1")
    make(client, kind="notice")  # newer, no key
    assert latest(client, "n").json()["id"] == keyed


def test_latest_needs_the_key(client, anon):
    make(client, kind="notice", dedupe_key=DIGEST_KEY)
    url = "/internal/items/latest?key_prefix=digest:"
    assert anon.get(url).status_code == 401
    assert anon.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert anon.get(url, headers=INTERNAL).status_code == 200


def test_by_key_latest_still_returns_that_item(client):
    assert client.get("/internal/items/by-key/latest").status_code == 404
    i = make(client, kind="notice", dedupe_key="latest")
    r = client.get("/internal/items/by-key/latest")
    assert r.status_code == 200 and r.json() == item(client, i)
    assert r.json()["dedupe_key"] == "latest"


def comment_rows(db_path, i):
    c = sqlite3.connect(db_path)
    try:
        return c.execute(
            "SELECT type, actor, body FROM events WHERE item_id = ? AND type = 'comment'"
            " ORDER BY id",
            (i,),
        ).fetchall()
    finally:
        c.close()


@pytest.mark.parametrize(
    ("kind", "state"),
    [("notice", "unread"), ("notice", "read"), ("approval", "awaiting_go"), ("approval", "closed")],
)
def test_comments_adds_one_row_and_keeps_item(client, db_path, kind, state):
    i = make(client, kind=kind)
    other = make(client, kind=kind)
    if state == "read":
        assert client.post(f"/api/items/{i}/read").status_code == 200
    if state == "closed":
        assert client.post(f"/api/items/{i}/close").status_code == 200
    before = snapshot(db_path)
    shown = item(client, i)
    assert shown["state"] == state
    r = client.post(f"/internal/items/{i}/comments", json={"body": "collected until T1"})
    assert r.status_code == 200
    assert r.json() == item(client, i)
    assert r.json()["state"] == state and r.json()["updated_at"] == shown["updated_at"]
    assert r.json()["events"][:-1] == shown["events"]
    last = r.json()["events"][-1]
    assert (last["type"], last["actor"], last["body"]) == (
        "comment",
        "sayori",
        "collected until T1",
    )
    after = snapshot(db_path)
    assert after[0] == before[0]  # the items rows, with state and updated_at
    assert after[1] == before[1]
    assert after[2][:-1] == before[2] and len(after[2]) == len(before[2]) + 1
    assert comment_rows(db_path, i) == [("comment", "sayori", "collected until T1")]
    assert comment_rows(db_path, other) == []
    # Each call adds one more row (unlike `notified`).
    assert (
        client.post(f"/internal/items/{i}/comments", json={"body": "x" * 4000}).status_code == 200
    )
    assert [b for _, _, b in comment_rows(db_path, i)] == ["collected until T1", "x" * 4000]
    assert snapshot(db_path)[0] == before[0]


def test_comments_404_422_401(client, anon, db_path):
    i = make(client, kind="notice")
    before = snapshot(db_path)
    assert client.post("/internal/items/999/comments", json={"body": "c"}).status_code == 404
    url = f"/internal/items/{i}/comments"
    assert client.post(url).status_code == 422
    for bad in ({}, {"body": ""}, {"body": "x" * 4001}, {"body": None}, {"body": 1}):
        assert client.post(url, json=bad).status_code == 422, bad
    assert anon.post(url, json={"body": "c"}).status_code == 401
    assert (
        anon.post(url, json={"body": "c"}, headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )
    assert snapshot(db_path) == before
    assert anon.post(url, json={"body": "c"}, headers=INTERNAL).status_code == 200


def test_comment_body_not_logged(client, caplog):
    caplog.set_level(logging.DEBUG)
    i = make(client, kind="notice", dedupe_key=DIGEST_KEY)
    assert (
        client.post(f"/internal/items/{i}/comments", json={"body": SECRET + "c"}).status_code == 200
    )
    assert (
        client.post("/internal/items/999/comments", json={"body": SECRET + "n"}).status_code == 404
    )
    assert (
        client.post(f"/internal/items/{i}/comments", json={"body": SECRET * 400}).status_code == 422
    )
    assert SECRET + "c" in latest(client, "digest:").text  # stored and returned
    assert caplog.records  # something was logged, so the check below is not empty
    assert SECRET not in caplog.text


def test_bodies_not_logged(client, caplog):
    caplog.set_level(logging.DEBUG)
    i = make(client, body=SECRET + "b", draft=SECRET + "d")
    client.put(f"/api/items/{i}/draft", json={"base_version": 1, "body": SECRET + "e"})
    client.post(f"/api/items/{i}/returns", json={"base_version": 2, "instruction": SECRET + "r"})
    client.post(f"/internal/items/{i}/revisions", json={"base_version": 2, "body": SECRET + "n"})
    client.put(f"/api/items/{i}/draft", json={"base_version": 9, "body": SECRET + "bad"})
    client.put(f"/api/items/{i}/draft", json={"base_version": "x", "body": SECRET + "bad"})
    assert SECRET not in caplog.text


def test_readme_lists_routes(db_path):
    create_app(db_path)
    readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"`(GET|POST|PUT|DELETE) (/[^`\s?]+)", readme))
    actual = {
        (m, r.path)
        for r in (
            *auth.router.routes,
            *api.browser.routes,
            *api.internal.routes,
            *api.muse.routes,
            *worker_api.browser.routes,
            *worker_api.internal.routes,
            *talk_api.browser.routes,
            *talk_api.internal.routes,
            *hosts_api.browser.routes,
            *hosts_api.internal.routes,
            *hosts_api.host.routes,
        )
        for m in getattr(r, "methods", ())
        if r.path.startswith(("/api", "/internal", "/muse", "/hosts"))
    }
    assert documented == actual
    assert "SAYORI_INBOX_DB" in readme
