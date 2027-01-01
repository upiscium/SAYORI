"""What the human writes to a worker task that goes on (docs/worker/DESIGN.md, 3.8)."""

import itertools

import pytest
from test_talk import say as talk_say
from test_worker import ANSWERS, answer, ask, finish, get, resume, state, task

keys = itertools.count()


def say(client, i, text=None, expect=200, **more):
    body = {"key": f"browser-{next(keys)}"} | ({} if text is None else {"text": text}) | more
    r = client.post(f"/api/worker/tasks/{i}/texts", json=body)
    assert r.status_code == expect, r.text
    return r.json()["worker"]["texts"][-1]["id"] if expect == 200 else None


def take(client, i, close=False):
    r = client.post(f"/internal/worker/tasks/{i}/texts/take", json={"close": close})
    assert r.status_code == 200, r.text
    return [t["text"] for t in r.json()["texts"]]


def read(client, i, *ids):
    r = client.post(f"/internal/worker/tasks/{i}/texts/read", json={"ids": ids})
    assert r.status_code == 200, r.text


def publish(client, i, expect=201):
    body = {"task_id": i, "tool_use_id": f"publish-{i}", "tool": "publish"}
    body |= {"input": {"title": "x"}, "ahead": True}
    r = client.post("/internal/worker/asks", json=body)
    assert r.status_code == expect, r.text


def test_a_text_is_given_until_it_is_read(client):
    i = task(client)
    first = say(client, i, "幅が狭い時も見て")
    assert get(client, i)["worker"]["texts"][0]["given_at"] is None
    assert take(client, i) == take(client, i) == ["幅が狭い時も見て"]
    second = say(client, i, "色はそのまま")
    read(client, i, first, second)  # the second was never given
    assert take(client, i) == ["色はそのまま"]
    seen = get(client, i)["worker"]["texts"]
    assert [t["read_at"] is not None for t in seen] == [True, False]
    assert [t["via"] for t in seen] == ["browser", "browser"] and state(client, i) == "running"


def test_a_text_can_be_taken_back_until_the_worker_has_it(client):
    i = task(client)
    first, second = say(client, i, "a"), say(client, i, "b")
    for _ in range(2):
        r = client.post(f"/api/worker/texts/{first}/withdraw")
        assert r.status_code == 200 and r.json()["id"] == i
    assert take(client, i) == ["b"]
    assert client.post(f"/api/worker/texts/{second}/withdraw").status_code == 409
    assert client.post("/api/worker/texts/99/withdraw").status_code == 404
    switch = say(client, i, ahead=True)
    assert client.post(f"/api/worker/texts/{switch}/withdraw").status_code == 404


def test_the_same_press_is_kept_once(client):
    i, other = task(client), task(client)
    body = {"key": "press-0001", "text": "a"}
    for _ in range(2):
        assert client.post(f"/api/worker/tasks/{i}/texts", json=body).status_code == 200
    assert take(client, i) == ["a"]
    assert client.post(f"/api/worker/tasks/{other}/texts", json=body).status_code == 409


def test_nothing_comes_in_between_the_last_look_and_the_end(client):
    i = task(client)
    first = say(client, i, "a")
    assert take(client, i, close=True) == ["a"]
    assert get(client, i)["worker"]["end"] is None  # it goes on with that one
    read(client, i, first)
    assert take(client, i, close=True) == []
    assert get(client, i)["worker"]["end"]["closed"] is True
    say(client, i, "b", expect=409)
    say(client, i, ahead=False)  # the switch still works: nobody was asked yet
    finish(client, i)
    say(client, i, ahead=True, expect=409)
    assert get(client, i)["events"][-1]["body"] == "直した"


def test_what_nobody_read_is_named_in_the_result(client):
    i = task(client)
    say(client, i, "一行目\n二行目")
    client.post(f"/api/worker/texts/{say(client, i, 'いらない')}/withdraw")
    finish(client, i, "failed", "作業役が止まりました。")
    text = get(client, i)["events"][-1]["body"]
    assert text == "作業役が読む前に終わった文：\n- 一行目\n  二行目\n\n作業役が止まりました。"


def test_the_switch_holds_against_the_worker(client):
    """The worker asks to go ahead with what it knew a moment before."""
    i = task(client)
    say(client, i, ahead=True)
    say(client, i, ahead=False)
    publish(client, i, expect=422)
    say(client, i, ahead=True)
    publish(client, i)
    say(client, i, ahead=False, expect=409)


def test_the_switch_is_over_once_the_human_is_asked(client):
    i = task(client)
    client.put(f"/internal/worker/tasks/{i}/end", json={"ahead": False, "choice": True})
    asked = ask(client, i, f"publish-{i}", "publish", {"title": "x"})
    assert get(client, i)["worker"]["end"]["settled"] is True
    say(client, i, ahead=True, expect=409)
    answer(client, asked, {"allow": False})


def test_a_text_waits_while_the_task_waits(client):
    i = task(client)
    asked = ask(client, i)
    say(client, i, "色はそのまま")
    assert state(client, i) == "waiting"
    answer(client, asked, ANSWERS)
    resume(client, asked)
    assert take(client, i) == ["色はそのまま"]


def test_how_it_ends_is_shown(client):
    i = task(client)
    assert get(client, i)["worker"]["end"] is None
    for ahead in (True, False):
        body = {"ahead": ahead, "choice": True}
        assert client.put(f"/internal/worker/tasks/{i}/end", json=body).status_code == 200
        end = get(client, i)["worker"]["end"]
        assert end == {
            "ahead": ahead,
            "choice": True,
            "closed": False,
            "settled": False,
            "until": None,
        }
    say(client, i, ahead=True)  # before the worker's program saw it
    assert get(client, i)["worker"]["end"]["ahead"] is True
    say(client, i, "先に見せて")
    client.put(f"/internal/worker/tasks/{i}/end", json={"ahead": False, "choice": True})
    assert get(client, i)["worker"]["end"]["ahead"] is False


@pytest.mark.parametrize(
    "body",
    [{}, {"text": "a", "ahead": True}, {"text": " "}, {"ahead": "yes"}, {"text": "x" * 4001}],
)
def test_one_of_the_two(client, body):
    i = task(client)
    r = client.post(f"/api/worker/tasks/{i}/texts", json={"key": "press-0001"} | body)
    assert r.status_code == 422


@pytest.mark.parametrize("text", ["\u200b", "a\0"])
def test_a_text_nobody_can_read(client, text):
    i = task(client)
    say(client, i, text, expect=422)
    assert get(client, i)["worker"]["texts"] == []


def test_a_number_no_task_has(client):
    big = 2**64
    say(client, big, "a", expect=422)
    assert client.post(f"/api/worker/texts/{big}/withdraw").status_code == 422


def test_an_order_that_did_not_start_takes_a_text_too(client):
    client.put("/internal/worker/projects", json={"names": ["SAYORI"]})
    order = {"text": "直して", "project": "SAYORI", "key": "order-0001"}
    i = client.post("/api/worker/tasks", json=order).json()["id"]
    say(client, i, "青で")
    client.post(f"/internal/worker/tasks/{i}/start")
    assert take(client, i) == ["青で"]
    client.post(f"/api/worker/tasks/{i}/cancel")
    say(client, i, "b", expect=409)


def test_the_talk_hands_over_only_texts_and_the_reply_tells_of_it(client):
    i = task(client)
    talk_say(client, "41 は狭い時も見て")
    turn = client.post("/internal/talk/take", json={"wait": 0}).json()["turn"]
    first = turn["messages"][0]["id"]
    where = f"/internal/worker/tasks/{i}/texts"
    for bad in ({"ahead": True}, {"text": "a", "ahead": True}, {"text": "a", "key": "own-1-1"}):
        assert client.post(where, json={"key": f"talk-{first}-1"} | bad).status_code == 422
    body = {"key": f"talk-{first}-1", "text": "41 は狭い時も見て"}
    assert client.post(where, json=body).json()["created"] is True
    assert client.post(where, json=body).json()["created"] is False

    def did():
        (message,) = client.get("/api/talk").json()["messages"]
        (one,) = message["did"]
        return one

    one = did()
    assert (one["id"], one["text"], one["state"]) == (i, "unread", "running")
    assert one["title"] == f"作業 {i} に伝えた：41 は狭い時も見て"
    assert client.post(one["undo"]).status_code == 200
    assert (did()["text"], did()["undo"]) == ("withdrawn", None)
