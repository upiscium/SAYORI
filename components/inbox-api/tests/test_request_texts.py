"""What the owner writes in the talk right after a request joins that request."""

import pytest
from test_inbox import item
from test_requests import DELETE, bring, result
from test_talk import say

LINE = {"kind": "ledger_add", "target": "2027-01.md", "summary": "支出 本 1200 円を入れた"}
EVENT = {"kind": "calendar_create", "target": "ev-1", "summary": "歯医者を入れた"}
STARTED, UNSURE = "sayori-ask-started", "sayori-ask-unsure"


def request(client, text="本を1200円、家計簿に", key="talk-1-1"):
    r = client.post("/internal/talk/requests", json={"text": text, "key": key})
    return r.json()["id"]


def add(client, i, text="PayPayで", key="talk-2-1", expect=200):
    r = client.post(f"/internal/talk/requests/{i}/texts", json={"text": text, "key": key})
    assert r.status_code == expect, r.text
    return r.json().get("how")


def mark(client, i, body):
    return client.post(f"/internal/items/{i}/comments", json={"body": body}).json()


def talk(client, i):
    kinds = ("asked", "answered")
    return [(e["type"], e["body"]) for e in item(client, i)["events"] if e["type"] in kinds]


def test_before_the_run_both_are_read_at_once(client):
    i, other = request(client), request(client, "別の用件", "talk-1-2")
    assert add(client, i) == "before"
    first, second = client.get("/internal/requests").json()
    assert (first["id"], second["id"]) == (i, other)  # its place in the queue stays
    assert [e["body"] for e in first["events"] if e["type"] == "asked"] == [
        "本を1200円、家計簿に",
        "PayPayで",
    ]
    # And the mark of the runner answers with all that was written up to it.
    bodies = [e["body"] for e in mark(client, i, STARTED)["events"]]
    assert bodies.index("PayPayで") < bodies.index(STARTED)


def test_a_repeated_key_adds_it_once_and_says_the_same(client):
    i = request(client)
    assert [add(client, i), add(client, i)] == ["before", "before"]
    assert len(talk(client, i)) == 2
    mark(client, i, STARTED)
    assert add(client, i) == "before"
    assert add(client, request(client, "x", "talk-1-9"), expect=409) is None


def test_the_answer_to_a_question(client):
    i = request(client)
    mark(client, i, STARTED)
    result(client, i, "requested", "needs_answer", text="支払い方法は？")
    assert add(client, i) == "answer"
    assert item(client, i)["state"] == "requested"
    assert talk(client, i)[1:] == [("answered", "支払い方法は？"), ("asked", "PayPayで")]


def test_during_the_run_it_waits_and_answers_the_question_that_comes(client):
    i = request(client)
    mark(client, i, STARTED)
    assert add(client, i) == "running"
    # Nothing the runner reads has changed: it is not started a second time.
    (waiting,) = client.get("/internal/requests").json()
    assert [e["type"] for e in waiting["events"]] == ["asked", "comment"]
    r = result(client, i, "requested", "needs_answer", text="支払い方法は？")
    assert (r["applied"], r["texts"], r["item"]["state"]) == (True, "again", "requested")
    assert talk(client, i)[1:] == [("answered", "支払い方法は？"), ("asked", "PayPayで")]
    assert result(client, i, "requested", "done", [LINE])["texts"] == "applied"  # used up
    assert item(client, i)["state"] == "done"


def test_during_the_run_it_goes_on_from_what_can_be_changed(client):
    i = request(client, "明日の15時に歯医者")
    mark(client, i, STARTED)
    assert [add(client, i, "やっぱり16時", f"talk-2-{n}") for n in (1, 2)] == ["running"] * 2
    assert result(client, i, "requested", "done", [EVENT])["texts"] == "again"
    assert [t for t, _ in talk(client, i)] == ["asked", "answered", "asked", "asked"]
    for outcome in ("failed", "needs_answer"):
        i = request(client, "歯医者", f"talk-3-{outcome}")
        mark(client, i, STARTED)
        add(client, i, "明日の15時", f"talk-4-{outcome}")
        assert result(client, i, "requested", outcome)["texts"] == "again"


@pytest.mark.parametrize(
    ("outcome", "actions", "unsure", "state"),
    [
        ("done", [LINE], False, "done"),
        ("failed", None, True, "failed"),
        ("done", [EVENT], True, "done"),
        ("needs_answer", None, True, "needs_answer"),
        ("needs_go", [DELETE], False, "awaiting_go"),
    ],
)
def test_what_came_too_late_is_never_done_and_the_result_says_so(
    client, outcome, actions, unsure, state
):
    i = request(client)
    mark(client, i, STARTED)
    assert add(client, i) == "running"
    if unsure:
        mark(client, i, UNSURE)
    r = result(client, i, "requested", outcome, actions)
    assert (r["applied"], r["texts"], r["item"]["state"]) == (True, "unused", state)
    assert talk(client, i)[-1][1].startswith("結果の文\n\n処理の間に届いた文は、使っていません")
    assert "「PayPayで」" in talk(client, i)[-1][1]
    assert ("取り消す" in talk(client, i)[-1][1]) == (actions == [LINE])
    if state != "awaiting_go":
        assert client.get("/internal/requests").json() == []


def test_what_takes_no_text_says_why(client):
    i = request(client)
    mark(client, i, STARTED)
    result(client, i, "requested", "done", [LINE])
    assert add(client, i) == "recorded"
    assert (item(client, i)["state"], len(talk(client, i))) == ("done", 2)
    for state, how in (
        ("awaiting_go", "go"),
        ("go_given", "go"),
        ("undo_requested", "go"),
        ("undone", "over"),
        ("closed", "over"),
    ):
        i = bring(client, state)
        assert (add(client, i), item(client, i)["state"]) == (how, state)
    for state, how in (("done", "after"), ("failed", "after")):
        i = bring(client, state)
        assert (add(client, i, key=f"talk-9-{state}"), item(client, i)["state"]) == (
            how,
            "requested",
        )
    i = bring(client, "failed")
    client.post(f"/api/items/{i}/archive")
    assert add(client, i) == "over"
    i = bring(client, "needs_answer")
    mark(client, i, UNSURE)
    assert add(client, i) == "unsure"
    # The owner may still answer on the screen, and with that the mark is of the past.
    assert client.post(f"/api/items/{i}/followups", json={"text": "1"}).status_code == 200
    assert add(client, i) == "before"


def test_only_a_request_takes_it(client):
    notice = {"kind": "notice", "title": "t", "source": "manual", "body": "b"}
    n = client.post("/internal/items", json=notice).json()["id"]
    add(client, n, expect=404)
    add(client, 999, expect=404)
    add(client, request(client), " ", expect=422)


def test_it_stands_below_the_reply_as_the_whole_request(client):
    say(client, "本を1200円、家計簿に")
    client.post("/internal/talk/take", json={})
    i = request(client)
    mark(client, i, STARTED)
    for n, text in ((2, "PayPayで"), (3, "あと食費で")):
        add(client, i, text, f"talk-1-{n}")

    def did():
        return client.get("/api/talk").json()["messages"][0]["did"][1]

    assert (did()["id"], did()["state"], did()["undo"]) == (i, "requested", None)
    assert did()["title"] == f"用件 {i} に足した：PayPayで"
    result(client, i, "requested", "needs_answer")
    mark(client, i, STARTED)
    result(client, i, "requested", "done", [LINE])
    assert (did()["state"], did()["what"]) == ("done", [LINE["summary"]])
    assert did()["undo"] == f"/api/items/{i}/undo"


def test_below_the_reply_it_says_that_it_came_too_late(client):
    say(client, "本を1200円、家計簿に。現金で")
    client.post("/internal/talk/take", json={})
    i = request(client)
    mark(client, i, STARTED)
    add(client, i, "やっぱりPayPay", "talk-1-2")
    result(client, i, "requested", "done", [LINE])
    first, second = client.get("/api/talk").json()["messages"][0]["did"]
    assert (first["state"], first["what"]) == ("done", [LINE["summary"]])
    assert (second["state"], second["what"], second["undo"]) == ("failed", [], None)
    assert second["title"] == f"用件 {i} に間に合わなかった：やっぱりPayPay"
