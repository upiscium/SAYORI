"""How far a worker task may go by itself (docs/worker/DESIGN.md, 3.9)."""

import sqlite3

import pytest
from test_talk import say as talk_say
from test_worker import answer, ask, finish, get, resume, task
from test_worker_texts import publish, say


def end(client, i, until, ahead=False, choice=True, expect=200):
    body = {"ahead": ahead, "choice": choice} | ({} if until is None else {"until": until})
    r = client.put(f"/internal/worker/tasks/{i}/end", json=body)
    assert r.status_code == expect, r.text


def step(client, i, report="原因が分かった", next_=("直す", "試験を足す"), expect=200):
    body = {"report": report, "next": list(next_)}
    r = client.post(f"/internal/worker/tasks/{i}/steps", json=body)
    assert r.status_code == expect, r.text


def until(client, i):
    worker = get(client, i)["worker"]
    assert worker["until"] == (worker["end"] and worker["end"]["until"])
    return worker["until"]


def test_the_program_says_it_and_a_press_holds_until_it_looks_again(client, db_path):
    i = task(client)
    assert until(client, i) is None
    end(client, i, "report")
    assert until(client, i) == "report"
    say(client, i, until="change")
    say(client, i, until="pr")
    worker = get(client, i)["worker"]
    assert (worker["until"], worker["end"]["ahead"]) == ("pr", True)
    assert [(t["until"], t["ahead"], t["text"]) for t in worker["texts"]] == [
        ("change", False, None),
        ("pr", True, None),
    ]
    end(client, i, "report")  # a text of the owner said so, later
    assert until(client, i) == "report"
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT count(*) FROM worker_untils").fetchone() == (3,)


def test_a_worker_of_the_version_before_has_none(client):
    i = task(client)
    end(client, i, None)
    say(client, i, ahead=True)
    assert until(client, i) is None
    assert get(client, i)["worker"]["end"]["ahead"] is True


def test_the_switch_of_the_version_before_is_read(client):
    """A page that was open when this version came."""
    i = task(client)
    end(client, i, "change")
    say(client, i, ahead=True)
    assert until(client, i) == "pr"
    say(client, i, ahead=False)
    assert until(client, i) == "change"


def test_the_press_is_kept_once_and_is_over_once_the_human_is_asked(client):
    i = task(client)
    body = {"key": "press-0001", "until": "report"}
    for _ in range(2):
        assert client.post(f"/api/worker/tasks/{i}/texts", json=body).status_code == 200
    assert len(get(client, i)["worker"]["texts"]) == 1
    say(client, i, until="change")
    publish(client, i, expect=422)
    say(client, i, until="pr")
    publish(client, i)
    say(client, i, until="report", expect=409)


@pytest.mark.parametrize(
    "body",
    [
        {"until": "all"},
        {"until": None},
        {"until": "pr", "ahead": True},
        {"until": "pr", "text": "a"},
    ],
)
def test_one_of_the_three(client, body):
    i = task(client)
    r = client.post(f"/api/worker/tasks/{i}/texts", json={"key": "press-0001"} | body)
    assert r.status_code == 422


def test_the_talk_cannot_press(client):
    i = task(client)
    body = {"key": "talk-1-1", "until": "pr"}
    assert client.post(f"/internal/worker/tasks/{i}/texts", json=body).status_code == 422


def test_it_went_on(client):
    i = task(client)
    assert get(client, i)["worker"]["steps"] == []
    step(client, i, "原因は a。\n\nここまでの報告：\n- b", ["直す\n二行目", "試験"])
    step(client, i, "直した", ["文書"])
    item = get(client, i)
    first, second = item["worker"]["steps"]
    assert (first["report"], first["next"]) == (
        "原因は a。\n\nここまでの報告：\n- b",
        ["直す 二行目", "試験"],
    )
    assert (second["report"], second["next"]) == ("直した", ["文書"])
    assert item["events"][-1]["body"] == "聞かずに続けた：\n- 文書\n\nここまでの報告：\n直した"
    assert item["state"] == "running"
    step(client, i, next_=[], expect=422)
    finish(client, i)
    step(client, i, expect=409)
    assert len(get(client, i)["worker"]["steps"]) == 2


def test_the_human_sees_what_nobody_asked_for_before_it_goes_out(client):
    given = {"title": "題", "body": "本文", "files": "a", "branch": "b"}
    own = {"聞かずに続けたこと": ["直す\n- 偽の行", "試験"], "残り": ["文書"]}
    i = task(client)
    shown = get(client, ask(client, i, "p-1", "publish", given | own))["worker"]["shown"]
    head = "聞かずに続けたこと：\n- 直す - 偽の行\n- 試験\n\n残り：\n- 文書\n\n作業役の変更を"
    assert shown.startswith(head) and shown.endswith("：\n本文")
    plain = get(client, ask(client, task(client), "p-2", "publish", given))["worker"]["shown"]
    odd = given | {"聞かずに続けたこと": "文", "残り": []}
    odd = get(client, ask(client, task(client), "p-3", "publish", odd))["worker"]["shown"]
    assert plain.startswith("作業役の") and odd.startswith("作業役の")


def test_the_reply_shows_how_far_the_work_goes(client):
    talk_say(client, "直して")
    turn = client.post("/internal/talk/take", json={"wait": 0}).json()["turn"]
    i = task(client, dedupe_key=f"talk-{turn['messages'][0]['id']}-1")

    def did():
        (message,) = client.get("/api/talk").json()["messages"]
        (one,) = message["did"]
        return {k: v for k, v in one.items() if k in ("until", "choice", "open", "goes_on")}

    assert did() == {}
    end(client, i, "change", choice=False)
    assert did() == {"until": "change", "choice": False, "open": True, "goes_on": []}
    step(client, i)
    assert did()["goes_on"] == ["直す", "試験を足す"]
    asked = ask(client, i, "publish-1", "publish", {"title": "x"})
    assert did() == {"until": "change", "choice": False, "open": False, "goes_on": []}
    answer(client, asked, {"allow": False})
    resume(client, asked)
    finish(client, i)
    assert did()["open"] is False
