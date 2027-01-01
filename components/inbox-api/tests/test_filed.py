"""The topic of each reply (docs/talk/DESIGN.md, section 5.2)."""

import sqlite3

import pytest
from test_talk import read, say, start, take

from sayori_inbox import filed, topics


def end(client, *replies, expect=200, **more):
    """End the turn. Each reply: (text, topic, the messages it answers, what it tells of)."""
    names = ("text", "topic", "answers", "did")
    given = [dict(zip(names, (*r, *(None, [], [])[len(r) - 1 :]), strict=True)) for r in replies]
    body = {"session_id": start(client), "sdk_id": "abc-1", "model": "sonnet", "context": 9}
    r = client.post("/internal/talk/finish", json=body | {"replies": given} | more)
    assert r.status_code == expect, r.text


def talked(client, text, *replies, n=1):
    first = say(client, text, n)
    turn = take(client)
    end(client, *replies)
    return first, turn


def replies(client):
    return [m for m in read(client)["messages"] if m["role"] == "claude"]


def fix(client, reply, name, expect=200):
    r = client.post(f"/api/talk/messages/{reply}/topic", json={"name": name})
    assert r.status_code == expect, r.text
    return r.json().get("topic")


def write(client, name, now="途中", seen=None):
    body = {"name": name, "now": now, "next": "続ける", "seen": seen}
    return client.post("/internal/talk/topic", json=body).json()


def note(client, name):
    r = client.get("/internal/talk/topic", params={"name": name})
    return r.json()["now"] if r.status_code == 200 else None


def test_one_turn_with_two_replies(client):
    first = say(client, "目次を付けて")
    second = say(client, "机の配線は？", 2)
    take(client)
    end(client, ("始めました", "ブログ", [first]), ("裏まで", "机の配線", [second, 999]))
    seen = read(client)["messages"]
    assert [(m["text"], m["topic"], m["answers"], m["turn"]) for m in seen] == [
        ("目次を付けて", None, [], first),
        ("机の配線は？", None, [], first),
        ("始めました", "ブログ", [first], first),
        ("裏まで", "机の配線", [second], first),
    ]
    assert client.get("/api/talk/topics").json() == ["ブログ", "机の配線"]


def test_all_of_the_replies_are_kept_or_none(client, db_path):
    say(client, "a")
    take(client)
    body = {"session_id": 99, "sdk_id": "abc-1", "model": "sonnet", "context": 9}
    given = [{"text": "a", "topic": None, "answers": [], "did": []}] * 2
    r = client.post("/internal/talk/finish", json=body | {"replies": given})
    assert r.status_code == 409 and replies(client) == []
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT count(*) FROM talk_replies").fetchone() == (0,)


@pytest.mark.parametrize(
    "bad",
    [
        {"text": "a"},  # and replies as well
        {"replies": []},  # nor was there one before
        {"late": {"1": [11]}},
        {"replies": [{"text": "", "topic": None, "answers": [], "did": []}]},
        {"replies": [{"text": "a", "topic": "あ" * 41, "answers": [], "did": []}]},
        {"replies": [{"text": "a", "topic": "二\n行", "answers": [], "did": []}]},
        {"replies": [{"text": "a", "topic": None, "answers": [], "did": [11]}]},
        {"replies": [{"text": "a"}]},
    ],
)
def test_what_is_no_answer(client, bad):
    say(client, "a")
    take(client)
    end(client, ("a",), expect=422, **bad)


def test_a_talk_role_of_the_version_before(client):
    talked(client, "a", ("はい", "ブログ"))
    say(client, "b", 2)
    take(client)
    body = {"session_id": start(client), "sdk_id": "abc-1", "model": "sonnet", "context": 9}
    assert client.post("/internal/talk/finish", json=body | {"text": "はい"}).status_code == 200
    old = replies(client)[-1]
    assert (old["text"], old["topic"], old["answers"]) == ("はい", None, [])
    fix(client, old["id"], "ブログ", expect=404)


def test_a_reply_with_no_mark_goes_on_with_the_topic_before(client, db_path):
    talked(client, "a", ("はい",))  # nothing before it
    talked(client, "b", ("はい", "ブログ"), n=2)
    fix(client, replies(client)[-1]["id"], "机の配線")
    talked(client, "c", ("はい",), ("鍵", "ghp_abcdefghijklmnop"), n=3)
    assert [m["topic"] for m in replies(client)] == ["", "机の配線", "机の配線", "机の配線"]
    found = filed.counts(db_path)
    assert (found["replies"], found["filed"], found["unmarked"], found["fixed"]) == (4, 3, 3, 1)


def test_a_topic_keeps_the_name_it_began_with(client):
    talked(client, "a", ("はい", "SAYORI の画面"))
    talked(client, "b", ("はい", "ｓａｙｏｒｉの画面"), n=2)
    say(client, "c", 3)
    take(client)
    assert write(client, "sayoriの画面")["name"] == "SAYORI の画面"
    end(client, ("はい", "旅行"))
    assert [m["topic"] for m in replies(client)] == ["SAYORI の画面", "SAYORI の画面", "旅行"]
    assert client.get("/api/talk/topics").json() == ["SAYORI の画面", "旅行"]


def test_whether_a_topic_is_new(client):
    say(client, "a")
    take(client)
    write(client, "旅行")
    end(client, ("はい", "A"))
    talked(client, "b", ("はい", "A"), ("はい", "旅行"), ("はい", "B"), n=2)
    assert [m["new"] for m in replies(client)] == [True, False, False, True]
    fix(client, replies(client)[0]["id"], "B")
    assert [m["new"] for m in replies(client)] == [True, True, False, False]


def test_the_owner_puts_a_topic_right(client, clock):
    first, turn = talked(client, "図の色が見分けにくい", ("広げます", "SAYORI の画面"))
    assert turn["fixed"] == []
    (reply,) = replies(client)
    clock.advance(1)
    assert fix(client, reply["id"], " 研究の面談 ") == "研究の面談"
    (now,) = replies(client)
    assert now == reply | {"topic": "研究の面談"}  # and nothing else of it changes
    assert client.get("/api/talk/topics").json() == ["研究の面談"]
    fix(client, first, "旅行", expect=404)
    fix(client, reply["id"], "  ", expect=422)
    fix(client, reply["id"], "ghp_abcdefghijklmnop", expect=422)
    # Claude hears of it once, with the next message.
    _, turn = talked(client, "次", ("はい", "研究の面談"), n=2)
    told = {"reply": "広げます", "was": "SAYORI の画面", "now": "研究の面談", "note": None}
    assert turn["fixed"] == [told]
    assert talked(client, "その次", ("はい", "旅行"), n=3)[1]["fixed"] == []


def test_only_where_it_ended_is_told(client, clock):
    talked(client, "a", ("一", "A"), ("二", "B"))
    one, two = (m["id"] for m in replies(client))
    for reply, name in ((one, "B"), (one, "C"), (two, "C"), (two, "B"), (one, "C")):
        clock.advance(1)
        fix(client, reply, name)
    _, turn = talked(client, "b", ("はい", "A"), n=2)
    assert [(f["was"], f["now"]) for f in turn["fixed"]] == [("A", "C")]
    fix(client, one, "A")
    assert [(f["was"], f["now"]) for f in talked(client, "c", ("x",), n=3)[1]["fixed"]] == [
        ("C", "A")
    ]


def test_a_note_under_the_wrong_topic_goes_with_the_fix(client, clock):
    say(client, "a")
    take(client)
    seen = write(client, "画面", "前の中身")["seen"]
    end(client, ("はい", "画面"))
    clock.advance(1)
    say(client, "図の色", 2)
    take(client)
    write(client, "画面", "図の色を広げる", seen)
    end(client, ("はい", "画面"))
    reply = replies(client)[-1]["id"]
    clock.advance(1)
    fix(client, reply, "面談")
    assert (note(client, "画面"), note(client, "面談")) == ("前の中身", None)
    clock.advance(1)
    fix(client, reply, "画面")  # pressed by mistake
    assert note(client, "画面") == "図の色を広げる"
    clock.advance(1)
    fix(client, reply, "面談")
    say(client, "次", 3)
    (told,) = take(client)["fixed"]
    assert told["note"] == {"now": "図の色を広げる", "next": "続ける"}
    client.post("/internal/talk/cut")  # nobody knows whether Claude heard it
    assert talked(client, "その次", ("はい", "面談"), n=4)[1]["fixed"] == [told]


def test_a_note_claude_took_back_itself_does_not_come_back(client, clock):
    say(client, "a")
    take(client)
    write(client, "画面")
    client.post("/internal/talk/topic/back", json={"name": "画面"})
    end(client, ("はい", "画面"))
    reply = replies(client)[0]["id"]
    clock.advance(1)
    fix(client, reply, "面談")
    assert talked(client, "b", ("x", "画面"), n=2)[1]["fixed"][0]["note"] is None
    clock.advance(1)
    fix(client, reply, "画面")
    assert note(client, "画面") is None and replies(client)[0]["new"] is True


def test_a_note_stays_when_another_reply_of_the_turn_is_of_its_topic(client, clock):
    say(client, "a")
    take(client)
    write(client, "画面", "中身")
    end(client, ("一", "画面"), ("二", "画面"))
    one, two = (m["id"] for m in replies(client))
    fix(client, one, "面談")
    assert note(client, "画面") == "中身"
    clock.advance(1)
    fix(client, two, "面談")
    assert note(client, "画面") is None
    clock.advance(1)
    fix(client, one, "画面")  # the note went with the other one, and is of this topic too
    assert note(client, "画面") == "中身"


def test_a_name_is_one_claude_can_write_in_a_mark(client):
    talked(client, "a", ("はい", "A"))
    assert fix(client, replies(client)[0]["id"], "旅行〔春〕") == "旅行（春）"
    say(client, "b", 2)
    take(client)
    assert write(client, "旅行〔春〕")["name"] == "旅行（春）"


def test_the_page_does_not_read_all_that_was_ever_said(client, db_path):
    talked(client, "a", ("はい", "A"))
    with sqlite3.connect(db_path) as conn:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM talk_messages WHERE turn = 1 AND role = 'claude'"
        ).fetchall()
    assert "talk_messages_turn" in plan[0][-1]


def start_work(client, key):
    body = {"text": f"作業 {key}", "project": "P", "dedupe_key": key}
    return client.post("/internal/worker/tasks", json=body).json()["id"]


def test_what_was_done_stands_with_the_reply_that_tells_of_it(client):
    first = say(client, "a")
    take(client)
    one, two, three = (start_work(client, f"talk-{first}-{n}") for n in (1, 2, 3))
    end(client, ("一", "A", [], [2]), ("二", "B", [], [1]))
    human, a, b = read(client)["messages"]
    assert [[d["id"] for d in m["did"]] for m in (human, a, b)] == [[three], [two], [one]]
    # Also when the message itself is on the page before.
    b = read(client, "?limit=1")["messages"][0]
    assert [d["id"] for d in b["did"]] == [one]


def test_a_new_session_hears_all_the_names_and_the_topic_of_each_reply(client):
    say(client, "a")
    take(client)
    write(client, "終わった話", "済み")
    end(client, ("一", "A"), ("二", "B"))
    told = client.get("/internal/talk/handover").json()
    assert sorted(told["topics"]["names"]) == ["A", "B", "終わった話"]
    assert [m["topic"] for m in told["recent"]] == [None, "A", "B"]


def test_the_names_are_not_without_end(client, monkeypatch):
    monkeypatch.setattr(topics, "NAMES", 2)
    talked(client, "a", *(("はい", f"話題 {n}") for n in range(3)))
    assert len(client.get("/api/talk/topics").json()) == 2


def test_the_count_that_is_printed(client, db_path, monkeypatch, capsys):
    first = say(client, "色が見分けにくい\n図の方")
    take(client)
    end(client, ("広げます" * 30, "図の色", [first]), ("はい", "図", [first]))
    fix(client, replies(client)[0]["id"], "面談の図")
    monkeypatch.setenv("SAYORI_INBOX_DB", str(db_path))
    assert filed.main() == 0
    out = capsys.readouterr().out
    assert "本人が直した返事：1 / 2（50%）" in out and "印の無かった返事：0 / 2" in out
    assert "- 話題：面談の図\n  あなた：色が見分けにくい 図の方\n  返事：広げます" in out
    monkeypatch.setenv("SAYORI_INBOX_DB", str(db_path) + "-none")
    assert filed.main() == 1


def test_names_that_may_be_one_topic(client, db_path):
    talked(client, "a", *(("はい", n) for n in ("研究の面談", "面談", "机", "机の配線")))
    assert filed.counts(db_path)["alike"] == [("面談", "研究の面談")]
    assert "0 / 0" in filed.report(filed.counts(db_path) | {"fixed": 0, "filed": 0})


def send(client, turn, *replies, expect=200):
    names = ("n", "text", "topic", "answers", "did")
    given = [dict(zip(names, r, strict=True)) for r in replies]
    body = {"turn": turn, "model": "sonnet", "replies": given}
    r = client.post("/internal/talk/reply", json=body)
    assert r.status_code == expect, r.text


def test_a_reply_that_is_sent_before_the_end(client):
    first = say(client, "資料を探して")
    take(client)
    client.put("/internal/talk/live", json={"text": "探しま"})
    one = (1, "探します", "面談", [first], [])
    send(client, first, one)
    send(client, first, one)  # its answer did not arrive
    seen = read(client)
    assert [(m["text"], m["state"], m["topic"], m["turn"]) for m in seen["messages"]] == [
        ("資料を探して", "working", None, first),
        ("探します", "done", "面談", first),
    ]
    assert seen["live"] == ""
    second = say(client, "牛乳も", 2)
    joined = client.post("/internal/talk/join", json={"after": first, "model": "sonnet"})
    assert [m["id"] for m in joined.json()["messages"]] == [second]
    task = start_work(client, f"talk-{first}-1")
    end(client, ("足しました", "買い物", [second]), read=second, late={"1": [1], "7": [2]})
    seen = read(client)["messages"]
    assert [m["text"] for m in seen] == ["資料を探して", "探します", "牛乳も", "足しました"]
    assert [[d["id"] for d in m["did"]] for m in seen] == [[], [task], [], []]
    assert take(client) is None


def test_what_was_sent_stays_when_the_turn_is_cut(client):
    first = say(client, "a")
    take(client)
    send(client, first, (1, "い", "A", [first], []))
    client.put("/internal/talk/live", json={"text": "書きかけ"})
    client.post("/internal/talk/cut")
    assert [(m["text"], m["state"]) for m in read(client)["messages"]] == [
        ("a", "cut"),
        ("い", "done"),
        ("書きかけ", "cut"),
    ]
    send(client, first, (2, "遅れて", "A", [first], []), expect=409)


def test_a_reply_that_arrives_late_is_not_of_the_next_turn(client):
    first = say(client, "a")
    take(client)
    client.post("/internal/talk/cut")
    second = say(client, "b", 2)
    take(client)
    send(client, first, (1, "a への返事", "A", [first], []), expect=409)
    end(client, ("b への返事", "B", [second]))
    assert [m["text"] for m in read(client)["messages"]] == ["a", "b", "b への返事"]


def test_a_reply_nobody_heard_of_is_not_kept_twice_by_a_cut(client):
    first = say(client, "a")
    take(client)
    send(client, first, (1, "い", "A", [first], []))
    client.put("/internal/talk/live", json={"text": "い\n\n書きかけ"})
    client.post("/internal/talk/cut")
    assert [m["text"] for m in read(client)["messages"]] == ["a", "い", "書きかけ"]


def test_a_turn_can_end_with_what_was_sent_before(client):
    first = say(client, "a")
    take(client)
    send(client, first, (1, "い", "A", [first], []))
    end(client)
    assert [(m["text"], m["state"]) for m in read(client)["messages"]] == [
        ("a", "done"),
        ("い", "done"),
    ]
    say(client, "b", 2)
    take(client)
    end(client, expect=422)
    assert read(client)["messages"][-1]["state"] == "working"
