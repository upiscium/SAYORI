"""Checks a worker comes back for by itself (docs/worker/DESIGN.md, section 3.7)."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from conftest import BROWSER
from fastapi.testclient import TestClient
from test_worker import answer, ask, finish, get, push, resume, state, task

from sayori_inbox.app import create_app

TOOL = "mcp__musubi__check_later"
COMMAND = "gh pr checks 1"


def check(client, task_id, call="toolu_c1", expect=201, **more):
    body = {"task_id": task_id, "tool_use_id": call, "after_minutes": 60, "what": "CI の結果"}
    r = client.post("/internal/worker/checks", json=body | {"done_when": "成功か失敗"} | more)
    assert r.status_code == expect, r.text
    return r.json().get("id")


def due(client):
    return [c["id"] for c in client.get("/internal/worker/checks/due").json()]


def take(client, i, expect=200):
    r = client.post(f"/internal/worker/checks/{i}/resumed")
    assert r.status_code == expect, r.text
    return r.json().get("first")


def made(client, i, expect=200):
    r = client.post(f"/internal/worker/checks/{i}/done")
    assert r.status_code == expect, r.text


def move(db_path, minutes, table="worker_checks", column="due_at"):
    """Put a time `minutes` before now."""
    then = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat(timespec="microseconds")
    with sqlite3.connect(db_path) as c:
        c.execute(f"UPDATE {table} SET {column} = ?", (then,))  # noqa: S608


def row(client, i):
    return next(x for x in client.get("/api/items").json()["items"] if x["id"] == i)


def allow(client, task_id, call, **input):
    i = ask(client, task_id, call, TOOL, input or {"command": COMMAND})
    answer(client, i, {"allow": True})
    resume(client, i)
    return i


def test_check_waits_for_its_time_and_is_taken_once(client, db_path):
    t = task(client)
    c = check(client, t)
    assert check(client, t, expect=200) == c  # the same call again
    assert state(client, t) == "waiting"
    assert due(client) == []
    take(client, c, expect=409)
    finish(client, t, expect=409)  # a check is still to come

    move(db_path, 1)
    assert due(client) == [c]
    assert take(client, c) is True
    assert take(client, c) is False
    assert (due(client), state(client, t)) == ([], "running")
    finish(client, t)


def test_a_failed_task_closes_its_check(client, db_path):
    t = task(client)
    c = check(client, t)
    finish(client, t, "failed", "やめた")
    move(db_path, 30)
    assert get(client, t)["worker"]["checks"][0]["state"] == "closed"
    assert (due(client), get(client, t)["worker"]["check_late"]) == ([], False)
    take(client, c, expect=409)


def test_one_thing_to_wait_for_at_a_time(client):
    t = task(client)
    # A worker that makes another call never heard that the first was stored.
    c1 = check(client, t)
    c2 = check(client, t, "toolu_c2")
    checks = get(client, t)["worker"]["checks"]
    assert [(c["id"], c["state"]) for c in checks] == [(c1, "closed"), (c2, "scheduled")]
    push(client, t, "toolu_q")
    assert [c["state"] for c in get(client, t)["worker"]["checks"]] == ["closed", "closed"]
    other = task(client)
    push(client, other)
    check(client, other, "toolu_c3", expect=409)
    check(client, other, "toolu_c1", expect=409)  # the call of another task


@pytest.mark.parametrize(
    "more",
    [
        {"after_minutes": 9},
        {"after_minutes": 7 * 24 * 60 + 1},
        {"after_minutes": "60"},
        {"what": " "},
        {"command": ""},
        {"extra": 1},
    ],
)
def test_bad_checks_are_refused(client, more):
    t = task(client)
    check(client, t, expect=422, **more)
    assert state(client, t) == "running"


def test_a_command_needs_the_go_for_the_very_same_text(client, db_path):
    t = task(client)
    check(client, t, command=COMMAND, expect=403)
    assert state(client, t) == "running"
    refused = ask(client, t, "toolu_a0", TOOL, {"command": COMMAND})
    answer(client, refused, {"allow": False})
    resume(client, refused)
    check(client, t, command=COMMAND, expect=403)
    # Allowed as something else to run, once: not as a check.
    once = ask(client, t, "toolu_b", "Bash", {"command": COMMAND})
    answer(client, once, {"allow": True})
    resume(client, once)
    check(client, t, command=COMMAND, expect=403)

    allow(client, t, "toolu_c1")
    c = check(client, t, command=COMMAND)
    move(db_path, 1)
    take(client, c)
    check(client, t, "toolu_c2", command=COMMAND + " ", expect=403)
    check(client, t, "toolu_c2", command=COMMAND)  # again, without asking
    check(client, task(client), "toolu_c3", command=COMMAND, expect=403)  # another task


def test_the_human_is_asked_after_twelve_checks(client, db_path):
    t = task(client)
    for n in range(12):
        c = check(client, t, f"toolu_n{n}")
        move(db_path, 1)
        take(client, c)
    check(client, t, "toolu_n12", expect=403)
    allow(client, t, "toolu_n12", what="もう 1 回")
    c = check(client, t, "toolu_n12")
    move(db_path, 1)
    take(client, c)
    check(client, t, "toolu_n13", expect=403)  # the go was for that one


def test_a_missed_check_shows_without_anyone_reporting_it(client, db_path):
    first, t = task(client), task(client)
    newest = task(client)
    c = check(client, t)
    move(db_path, 9)
    assert row(client, t)["check_late"] is False
    move(db_path, 11)
    assert row(client, t)["check_late"] is True
    assert get(client, t)["worker"]["check_late"] is True
    assert [i["id"] for i in client.get("/api/items").json()["items"]] == [t, newest, first]

    take(client, c)  # late, but taken: the worker is on it
    assert row(client, t)["check_late"] is False
    move(db_path, 61, column="updated_at")
    assert [row(client, i)["check_late"] for i in (first, t)] == [False, True]
    made(client, c)  # however long the worker goes on after it
    move(db_path, 61, column="updated_at")
    assert row(client, t)["check_late"] is False


def test_a_failure_names_only_the_checks_that_were_not_made(client, db_path):
    for steps, missed in (((), True), ((take,), True), ((take, made), False)):
        t = task(client)
        c = check(client, t, f"toolu_{len(steps)}")
        move(db_path, 1)
        for step in steps:
            step(client, c)
        finish(client, t, "failed")
        assert (
            "確認が抜けています：\n- CI の結果" in get(client, t)["events"][-1]["body"]
        ) is missed
        assert row(client, t)["check_late"] is False


def test_a_task_that_is_done_names_a_check_with_no_record(client, db_path):
    t = task(client)
    c = check(client, t)
    move(db_path, 1)
    take(client, c)
    finish(client, t)
    text = get(client, t)["events"][-1]["body"]
    assert text == "結果を渡した記録の無い確認：\n- CI の結果\n\n直した"


def test_only_a_check_that_was_taken_is_made(client):
    c = check(client, task(client))
    made(client, c, expect=409)
    made(client, c + 1, expect=404)


def test_the_command_is_shown_last_with_what_a_go_means(client):
    t = task(client)
    hidden = {"command": "gh pr‮ checks", "what": "見る\nだけ", "description": "無害"}
    i = ask(client, t, tool=TOOL, input=hidden)
    shown = get(client, i)["worker"]["shown"]
    assert shown.startswith("後で確かめるためのコマンド。許可すると、この作業の間は")
    assert shown.endswith("（ここから最後まで全部）：\ngh pr⟦U+202E⟧ checks")
    assert '"description": "無害"' in shown
    assert "見る\\nだけ" in shown


def test_a_check_past_the_limit_says_so(client):
    i = ask(client, task(client), tool=TOOL, input={"what": "CI"})
    shown = get(client, i)["worker"]["shown"]
    assert shown.startswith("この作業の確認が上限の回数に達しました。") and '"CI"' in shown


def test_checks_need_the_internal_key(db_path, clock):
    anon = TestClient(create_app(db_path, clock=clock), headers=BROWSER)
    assert anon.post("/internal/worker/checks", json={}).status_code == 401
    assert anon.get("/internal/worker/checks/due").status_code == 401
    assert anon.post("/internal/worker/checks/1/resumed").status_code == 401
    assert anon.post("/internal/worker/checks/1/done").status_code == 401


def test_publishing_does_not_drop_a_check_to_come(client):
    """The worker never heard that its check was stored: its work must not end as done."""
    t = task(client)
    check(client, t)
    body = {"task_id": t, "tool_use_id": "publish-1", "tool": "publish", "input": {}}
    assert client.post("/internal/worker/asks", json=body).status_code == 409
    finish(client, t, expect=409)
    finish(client, t, "failed", "x")
    assert "確認が抜けています" in get(client, t)["worker"]["result"]
