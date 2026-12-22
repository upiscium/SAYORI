"""The switch `SAYORI_MUSE_REQUESTS` for the requests 澪 makes (`/muse/requests*`, #79).

Off unless it is `true`: then those three routes are not found, after the key gate. Every other
route works the same either way.
"""

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient
from test_requests import ACT, snap

from sayori_inbox.app import create_app

MUSE_TOKEN = "MUSE-TOKEN-MARKER-abcdef"
MUSE = {"Authorization": f"Bearer {MUSE_TOKEN}"}
WRONG = {"Authorization": "Bearer wrong-key"}
NOTICE = {"kind": "notice", "title": "調べた結果", "body": "本文"}
OFF = [None, "", "false", "1", "yes", "on", "False"]
ON = ["true", " TRUE "]


def make(db_path, clock, monkeypatch, switch, token=MUSE_TOKEN):
    """An app on `db_path` with the switch set to `switch` (None: not set)."""
    if token is None:
        monkeypatch.delenv("SAYORI_MUSE_TOKEN", raising=False)
    else:
        monkeypatch.setenv("SAYORI_MUSE_TOKEN", token)
    if switch is None:
        monkeypatch.delenv("SAYORI_MUSE_REQUESTS", raising=False)
    else:
        monkeypatch.setenv("SAYORI_MUSE_REQUESTS", switch)
    c = TestClient(create_app(db_path, clock=clock))
    assert (
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).status_code == 204
    )
    return c


def asked_while_on(db_path, clock, monkeypatch):
    """A request 澪 made while the switch was on."""
    on = make(db_path, clock, monkeypatch, "true")
    r = on.post("/muse/requests", json={"text": "明日の天気を調べて"}, headers=MUSE)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def asking_routes(c, i, headers):
    return [
        c.post("/muse/requests", json={"text": "新しく頼む"}, headers=headers),
        c.get(f"/muse/requests/{i}", headers=headers),
        c.post(f"/muse/requests/{i}/followups", json={"text": "続き"}, headers=headers),
    ]


@pytest.mark.parametrize("switch", OFF)
def test_off_the_three_routes_are_not_found_and_change_nothing(db_path, clock, monkeypatch, switch):
    i = asked_while_on(db_path, clock, monkeypatch)
    # Bring it to a state where a followup would otherwise be taken.
    on = make(db_path, clock, monkeypatch, "true")
    body = {"expected_state": "requested", "outcome": "done", "text": "結果", "actions": [ACT]}
    assert (
        on.post(f"/internal/requests/{i}/results", json=body, headers=INTERNAL).status_code == 200
    )
    assert on.get(f"/muse/requests/{i}", headers=MUSE).json()["state"] == "done"

    off = make(db_path, clock, monkeypatch, switch)
    before = snap(db_path)
    refused = asking_routes(off, i, MUSE)
    assert [r.status_code for r in refused] == [404] * 3
    missing = off.get("/muse/requests/999999", headers=MUSE)
    for r in refused:
        assert r.json() == missing.json() == {"detail": "not found"}
        assert "明日の天気" not in r.text
    # A body that would not pass is also just not found: nothing tells the switch apart.
    assert off.post("/muse/requests", json={"text": ""}, headers=MUSE).status_code == 404
    assert snap(db_path) == before


@pytest.mark.parametrize("switch", ON)
def test_on_the_three_routes_work(db_path, clock, monkeypatch, switch):
    c = make(db_path, clock, monkeypatch, switch)
    r = c.post("/muse/requests", json={"text": "明日の天気を調べて"}, headers=MUSE)
    assert r.status_code == 201, r.text
    i = r.json()["id"]
    assert r.json()["state"] == "requested"
    got = c.get(f"/muse/requests/{i}", headers=MUSE)
    assert got.status_code == 200
    assert [t["body"] for t in got.json()["talk"]] == ["明日の天気を調べて"]
    body = {"expected_state": "requested", "outcome": "done", "text": "晴れ", "actions": [ACT]}
    assert c.post(f"/internal/requests/{i}/results", json=body, headers=INTERNAL).status_code == 200
    f = c.post(f"/muse/requests/{i}/followups", json={"text": "続き"}, headers=MUSE)
    assert f.status_code == 200, f.text
    assert f.json()["state"] == "requested"
    assert [t["body"] for t in f.json()["talk"]] == ["明日の天気を調べて", "晴れ", "続き"]


@pytest.mark.parametrize("switch", [None, "false"])
def test_off_the_key_gate_comes_first(db_path, clock, monkeypatch, switch):
    i = asked_while_on(db_path, clock, monkeypatch)
    off = make(db_path, clock, monkeypatch, switch)
    before = snap(db_path)
    assert [r.status_code for r in asking_routes(off, i, {})] == [401] * 3
    # Wrong keys are counted: five in a row and the source is turned away, even with the key.
    off = make(db_path, clock, monkeypatch, switch)
    assert [r.status_code for r in asking_routes(off, i, WRONG)] == [401] * 3
    assert [r.status_code for r in asking_routes(off, i, WRONG)][:2] == [401, 401]
    assert off.get(f"/muse/requests/{i}", headers=MUSE).status_code == 429
    assert snap(db_path) == before

    closed = make(db_path, clock, monkeypatch, switch, token=None)
    assert [r.status_code for r in asking_routes(closed, i, MUSE)] == [503] * 3
    assert snap(db_path) == before


@pytest.mark.parametrize("switch", [None, "false"])
def test_off_the_other_muse_routes_work(db_path, clock, monkeypatch, switch):
    c = make(db_path, clock, monkeypatch, switch)
    job = c.post(
        "/internal/muse/jobs", json={"kind": "draft", "request": {"q": 1}}, headers=INTERNAL
    )
    assert job.status_code == 201, job.text
    taken = c.post("/muse/jobs/take", headers=MUSE)
    assert taken.status_code == 200
    assert [t["ref"] for t in taken.json()] == [job.json()["ref"]]
    put = c.post("/muse/items", json=NOTICE, headers=MUSE)
    assert put.status_code == 201, put.text
    listed = c.get("/muse/items", headers=MUSE)
    assert listed.status_code == 200
    assert [x["id"] for x in listed.json()["items"]] == [put.json()["id"]]
    one = c.get(f"/muse/items/{put.json()['id']}", headers=MUSE)
    assert one.status_code == 200
    assert one.json()["title"] == "調べた結果"


@pytest.mark.parametrize("switch", [None, "false"])
def test_off_her_earlier_requests_go_on_through_the_other_routes(
    db_path, clock, monkeypatch, switch
):
    i = asked_while_on(db_path, clock, monkeypatch)
    off = make(db_path, clock, monkeypatch, switch)
    seen = off.get(f"/api/items/{i}")
    assert seen.status_code == 200
    assert (seen.json()["source"], seen.json()["state"]) == ("muse", "requested")
    opened = off.get("/internal/requests?state=open", headers=INTERNAL)
    assert opened.status_code == 200
    assert i in [r["id"] for r in opened.json()]
    body = {"expected_state": "requested", "outcome": "done", "text": "晴れ", "actions": [ACT]}
    r = off.post(f"/internal/requests/{i}/results", json=body, headers=INTERNAL)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is True
    assert off.get(f"/api/items/{i}").json()["state"] == "done"
