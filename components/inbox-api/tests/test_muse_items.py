"""What 澪 may put into the inbox and read from it (`/muse/items*`), and what the runner
reads about her items (`/internal/items*`)."""

import sqlite3

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient

from sayori_inbox import db
from sayori_inbox.app import create_app

MUSE_TOKEN = "MUSE-TOKEN-MARKER-abcdef"
MUSE = {"Authorization": f"Bearer {MUSE_TOKEN}"}
NOTICE = {"kind": "notice", "title": "調べた結果", "body": "本文"}
APPROVAL = {"kind": "approval", "title": "返信の案", "body": "用件", "draft": "下書き v1"}


@pytest.fixture
def app(db_path, clock, monkeypatch):
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", MUSE_TOKEN)
    c = TestClient(create_app(db_path, clock=clock))
    assert (
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code == 204
    )
    return c


def put(app, body, expect=201):
    r = app.post("/muse/items", json=body, headers=MUSE)
    assert r.status_code == expect, r.text
    return r.json()


def test_a_notice_and_an_approval_arrive_like_any_other_item(app):
    notice = put(app, NOTICE)
    assert notice == {"id": notice["id"], "kind": "notice", "state": "unread", "created": True}
    approval = put(app, APPROVAL | {"source_ref": "https://example.test/x"})
    assert approval["state"] == "awaiting_go"
    seen = app.get(f"/api/items/{approval['id']}").json()
    assert (seen["source"], seen["source_ref"]) == ("muse", "https://example.test/x")
    assert (seen["draft"]["body"], seen["draft_version"]) == ("下書き v1", 1)
    # The owner works on it as on any item that waits for GO.
    edit = app.put(
        f"/api/items/{approval['id']}/draft",
        json={"base_version": 1, "body": "直した"},
        headers=BROWSER,
    )
    assert edit.status_code == 200
    go = app.post(f"/api/items/{approval['id']}/go", json={"base_version": 2}, headers=BROWSER)
    assert go.json()["state"] == "go_given"


def test_she_cannot_choose_the_source_and_her_key_gets_a_prefix(app):
    assert (
        app.post("/muse/items", json=NOTICE | {"source": "gmail"}, headers=MUSE).status_code == 422
    )
    assert (
        app.post("/muse/items", json=NOTICE | {"actor": "human"}, headers=MUSE).status_code == 422
    )
    app.post(
        "/internal/items",
        headers=INTERNAL,
        json={
            "kind": "notice",
            "title": "まとめ",
            "source": "sayori",
            "body": "b",
            "dedupe_key": "digest:1",
        },
    )
    first = put(app, NOTICE | {"dedupe_key": "digest:1"})
    again = put(app, NOTICE | {"dedupe_key": "digest:1", "title": "別の題"}, expect=200)
    assert again == first | {"created": False}
    stored = app.get(f"/internal/items/{first['id']}", headers=INTERNAL).json()
    assert (stored["dedupe_key"], stored["title"]) == ("muse:digest:1", "調べた結果")


@pytest.mark.parametrize(
    "body",
    [
        NOTICE | {"draft": "x"},
        {k: v for k, v in APPROVAL.items() if k != "draft"},
        NOTICE | {"title": ""},
        NOTICE | {"title": "題" * 201},
        NOTICE | {"body": "本" * 20001},
        APPROVAL | {"draft": ""},
        NOTICE | {"dedupe_key": "has space"},
        NOTICE | {"source_ref": "http://example.test/x"},
        NOTICE | {"source_ref": "javascript:alert(1)"},
        NOTICE | {"kind": "other"},
    ],
)
def test_an_item_not_in_the_form_is_refused(app, body):
    assert app.post("/muse/items", json=body, headers=MUSE).status_code == 422


def test_at_most_50_items_a_day(app, db_path):
    for n in range(50):
        put(app, NOTICE | {"dedupe_key": f"n{n}"})
    r = app.post("/muse/items", json=NOTICE, headers=MUSE)
    assert (r.status_code, r.json()) == (429, {"detail": "too many items today"})
    # Items of other makers do not count, and neither do hers from more than a day ago.
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE items SET created_at = '2020-01-01T00:00:00.000000+00:00' WHERE id = 1")
    conn.commit()
    conn.close()
    put(app, NOTICE)


def test_what_she_reads_is_the_inbox_without_the_archive(app):
    app.post(
        "/internal/items",
        headers=INTERNAL,
        json={
            "kind": "notice",
            "title": "朝のまとめ",
            "source": "sayori",
            "body": "まとめの本文",
            "source_ref": "https://x.test/1",
        },
    )
    approval = put(app, APPROVAL)["id"]
    hidden = put(app, NOTICE | {"title": "片付けた"})["id"]
    assert app.post(f"/api/items/{hidden}/archive", headers=BROWSER).status_code == 200
    listed = app.get("/muse/items", headers=MUSE).json()
    assert (listed["awaiting_go_count"], listed["unread_count"]) == (1, 1)
    assert [i["title"] for i in listed["items"]] == ["返信の案", "朝のまとめ"]
    assert set(listed["items"][0]) == {
        "id",
        "kind",
        "state",
        "title",
        "source",
        "created_at",
        "updated_at",
    }
    one = app.get(f"/muse/items/{approval}", headers=MUSE).json()
    assert (one["body"], one["draft"], one["draft_version"]) == ("用件", "下書き v1", 1)
    assert [e["type"] for e in one["events"]] == ["created"]
    assert set(one["events"][0]) == {"type", "actor", "created_at"}
    assert app.get(f"/muse/items/{hidden}", headers=MUSE).status_code == 404
    assert app.get("/muse/items/9999", headers=MUSE).status_code == 404


def test_she_cannot_go_close_edit_or_archive(app):
    item = put(app, APPROVAL)["id"]
    tries = [
        ("post", f"/muse/items/{item}/go", {"base_version": 1}),
        ("post", f"/muse/items/{item}/close", {}),
        ("put", f"/muse/items/{item}/draft", {"base_version": 1, "body": "x"}),
        ("post", f"/muse/items/{item}/archive", None),
        ("post", f"/muse/items/{item}/revisions", {"base_version": 1, "body": "x"}),
        ("post", f"/muse/items/{item}/sent", None),
    ]
    plain = TestClient(app.app)  # no login: only her token
    for method, path, body in tries:
        r = getattr(app, method)(path, json=body, headers=MUSE)
        assert r.status_code in (404, 405), path
        via_api = getattr(plain, method)(
            path.replace("/muse/", "/api/"), json=body, headers=MUSE | BROWSER
        )
        assert via_api.status_code == 401, path
    assert app.get(f"/api/items/{item}").json()["state"] == "awaiting_go"


def test_the_item_routes_need_her_token(app):
    plain = TestClient(app.app)
    assert plain.post("/muse/items", json=NOTICE).status_code == 401
    assert plain.get("/muse/items").status_code == 401
    assert plain.get("/muse/items", headers=INTERNAL).status_code == 401


# --- what the runner reads


def test_the_runner_finds_her_items_by_state_source_kind_and_time(app):
    old = put(app, NOTICE | {"title": "前の知らせ"})["id"]
    cut = app.get(f"/internal/items/{old}", headers=INTERNAL).json()["created_at"]
    new = put(app, NOTICE | {"title": "新しい知らせ"})["id"]
    waiting = put(app, APPROVAL)["id"]
    app.post(
        "/internal/items",
        headers=INTERNAL,
        json={
            "kind": "approval",
            "title": "メールの返信",
            "source": "gmail",
            "body": "b",
            "draft": "d",
        },
    )

    def ids(**params):
        r = app.get("/internal/items", params=params, headers=INTERNAL)
        assert r.status_code == 200, r.text
        return [i["id"] for i in r.json()]

    assert ids() == []  # as before: the items GO was given to
    assert ids(state="awaiting_go", source="muse") == [waiting]
    assert ids(state="any", source="muse", kind="notice") == [old, new]
    assert ids(state="any", source="muse", kind="notice", created_after=cut) == [new]
    rows = app.get(
        "/internal/items", params={"state": "awaiting_go", "source": "muse"}, headers=INTERNAL
    ).json()
    assert rows[0]["draft"]["body"] == "下書き v1"
    bad = app.get(
        "/internal/items",
        params={"state": "any", "created_after": "2026-12-19T00:00:00"},
        headers=INTERNAL,
    )
    assert bad.status_code == 422
    assert app.get("/internal/items/9999", headers=INTERNAL).status_code == 404
    full = app.get(f"/internal/items/{waiting}", headers=INTERNAL).json()
    assert [e["type"] for e in full["events"]] == ["created"]


# --- a file made before 澪 was a source


def test_an_older_file_takes_her_items_and_keeps_its_rows(db_path, clock, monkeypatch):
    old_schema = db.SCHEMA.replace(", 'muse'))", "))")
    assert old_schema != db.SCHEMA
    conn = sqlite3.connect(db_path)
    conn.executescript(old_schema)
    conn.execute(
        "INSERT INTO items (kind, state, title, source, body, draft_version, dedupe_key,"
        " created_at, updated_at) VALUES ('approval', 'awaiting_go', '前からの項目',"
        " 'gmail', 'b', 1, 'gmail:t1', 't0', 't0')"
    )
    conn.execute(
        "INSERT INTO items (kind, state, title, source, body, created_at, updated_at)"
        " VALUES ('notice', 'unread', '消える項目', 'manual', 'b', 't1', 't1')"
    )
    conn.execute("INSERT INTO drafts VALUES (1, 1, '前からの下書き', 'sayori', 't0')")
    conn.execute(
        "INSERT INTO events (item_id, type, actor, created_at) VALUES (1, 'created',"
        " 'sayori', 't0')"
    )
    conn.execute("DELETE FROM items WHERE id = 2")  # the counter must not give id 2 again
    conn.commit()
    conn.close()
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", MUSE_TOKEN)
    app = TestClient(create_app(db_path, clock=clock))
    created = put(app, NOTICE)
    assert created["id"] == 3
    kept = app.get("/internal/items/1", headers=INTERNAL).json()
    assert (kept["title"], kept["dedupe_key"], kept["draft"]["body"]) == (
        "前からの項目",
        "gmail:t1",
        "前からの下書き",
    )
    assert [e["type"] for e in kept["events"]] == ["created"]
    # A second start changes nothing.
    again = TestClient(create_app(db_path, clock=clock))
    assert again.get("/internal/items/1", headers=INTERNAL).json() == kept
    conn = sqlite3.connect(db_path)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert "items_new" not in names
