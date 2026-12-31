"""The talk with the owner (docs/talk/DESIGN.md)."""

import sqlite3
import threading
import time

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient

from sayori_inbox import db, talk
from sayori_inbox.app import create_app


def say(client, text, n=1, expect=201, **more):
    r = client.post("/api/talk/messages", json={"text": text, "key": f"press-{n:04}"} | more)
    assert r.status_code == expect, r.text
    return r.json()["id"]


LIVE = {"text": "途中"}


def take(client):
    return client.post("/internal/talk/take", json={}).json()["turn"]


def start(client, model="sonnet", why="first"):
    body = {"model": model, "handover": "引き継ぎ", "why": why}
    return client.post("/internal/talk/sessions", json=body).json()["id"]


def finish(client, session, text="はい", expect=200, **more):
    body = {"session_id": session, "sdk_id": "abc-1", "model": "sonnet", "context": 9000}
    r = client.post("/internal/talk/finish", json=body | {"text": text} | more)
    assert r.status_code == expect, r.text


def decide(client, text, quote, expect=200):
    r = client.post("/internal/talk/decisions", json={"text": text, "quote": quote})
    assert r.status_code == expect, r.text
    return r.json().get("id")


def read(client, query=""):
    return client.get("/api/talk" + query).json()


def talked(client, text, answer="はい", n=1):
    say(client, text, n)
    take(client)
    finish(client, start(client), answer)


def test_a_turn(client, clock):
    say(client, "おはよう")
    turn = take(client)
    assert [m["text"] for m in turn["messages"]] == ["おはよう"] and turn["session"] is None
    s = start(client)
    client.put("/internal/talk/live", json={"text": "おはようご"})
    seen = read(client)
    assert (seen["live"], seen["here"]) == ("おはようご", True)
    finish(client, s, "おはようございます")
    seen = read(client)
    assert [(m["role"], m["text"], m["state"]) for m in seen["messages"]] == [
        ("human", "おはよう", "done"),
        ("claude", "おはようございます", "done"),
    ]
    assert (seen["live"], seen["model"], seen["more"]) == ("", "sonnet", False)

    clock.advance(300)
    say(client, "次", 2, model="opus")
    turn = take(client)
    assert turn["messages"][0]["model"] == "opus"
    assert turn["session"] == {
        "id": s,
        "sdk_id": "abc-1",
        "model": "sonnet",
        "context": 9000,
        "idle_seconds": 300,
    }


def test_the_same_press_is_one_message(client):
    first = say(client, "作業を頼む")
    assert say(client, "作業を頼む", expect=200) == first
    assert len(read(client)["messages"]) == 1


def test_one_turn_at_a_time_and_what_came_meanwhile_goes_together(client):
    say(client, "一つ目", 1)
    take(client)
    say(client, "二つ目", 2)
    say(client, "三つ目", 3)
    assert client.post("/internal/talk/take", json={}).status_code == 409
    finish(client, start(client))
    assert [m["text"] for m in take(client)["messages"]] == ["二つ目", "三つ目"]


def join(client, after, model="sonnet", expect=200):
    r = client.post("/internal/talk/join", json={"after": after, "model": model})
    assert r.status_code == expect, r.text
    return r.json().get("messages")


def test_what_comes_meanwhile_can_join_the_turn(client):
    first = say(client, "日付は入れない")
    take(client)
    assert join(client, first) == []
    second = say(client, "やっぱり、日付は小さく出す", 2)
    third = say(client, "色は青", 3, model="sonnet")
    assert [m["id"] for m in join(client, first)] == [second, third]
    assert join(client, first) == []  # nothing came since
    assert client.post(f"/api/talk/messages/{second}/withdraw").status_code == 409
    decide(client, "日付は小さく", "日付は小さく出す")  # it is what the owner said in this turn
    finish(client, start(client), "まとめた返事", read=third)
    seen = read(client)["messages"]
    assert [(m["text"], m["state"], m["turn"]) for m in seen] == [
        ("日付は入れない", "done", first),
        ("やっぱり、日付は小さく出す", "done", first),
        ("色は青", "done", first),
        ("まとめた返事", "done", first),
    ]
    assert [len(m["decisions"]) for m in seen] == [0, 1, 0, 0]
    assert take(client) is None


def test_what_joined_and_was_not_read_waits_again(client):
    first = say(client, "一つ目")
    take(client)
    second = say(client, "二つ目", 2)
    join(client, first)  # and the talk role did not hear the answer
    third = say(client, "三つ目", 3)
    assert [m["id"] for m in join(client, first)] == [second, third]  # so it is told again
    s = start(client)
    finish(client, s, read=first)
    assert [(m["state"], m["turn"]) for m in read(client)["messages"]] == [
        *(("done", first), ("queued", None), ("queued", None), ("done", first))
    ]
    assert client.post(f"/api/talk/messages/{third}/withdraw").status_code == 200
    assert [m["id"] for m in take(client)["messages"]] == [second]
    client.post("/internal/talk/cut")
    assert [m["state"] for m in read(client)["messages"]] == ["done", "cut", "withdrawn", "done"]


def test_what_was_never_part_of_the_turn_is_not_ended_with_it(client):
    first = say(client, "一つ目")
    take(client)
    say(client, "二つ目", 2)
    finish(client, start(client), read=first)
    assert [m["text"] for m in take(client)["messages"]] == ["二つ目"]


def test_a_message_for_another_model_waits_for_the_next_turn(client):
    first = say(client, "一つ目")
    take(client)
    say(client, "二つ目", 2, model="opus")
    assert join(client, first) == []
    say(client, "三つ目", 3)  # and what comes after it does not overtake it
    assert join(client, first) == []
    finish(client, start(client), read=first)
    assert [m["text"] for m in take(client)["messages"]] == ["二つ目", "三つ目"]


def test_joining_after_the_turn_takes_nothing_away(client):
    talked(client, "一つ目")
    say(client, "二つ目", 2)
    join(client, 1, expect=409)  # a call that came late
    assert [m["text"] for m in take(client)["messages"]] == ["二つ目"]


def test_joining_reads_the_database_only_when_something_came(client, monkeypatch):
    first = say(client, "一つ目")
    take(client)
    monkeypatch.setattr(talk, "join", lambda *_: pytest.fail("read for nothing"))
    assert join(client, first) == []


def test_what_belongs_to_one_turn(client):
    first = say(client, "一つ目")
    take(client)
    second = say(client, "二つ目", 2)  # comes in while the first is answered
    third = say(client, "三つ目", 3)
    s = start(client)
    finish(client, s, "一つ目の返事")
    take(client)
    client.put("/internal/talk/live", json=LIVE)
    client.post("/internal/talk/cut")
    say(client, "四つ目", 4)
    assert [(m["text"], m["turn"]) for m in read(client)["messages"]] == [
        ("一つ目", first),
        ("二つ目", second),
        ("三つ目", second),
        ("一つ目の返事", first),
        ("途中", second),
        ("四つ目", None),
    ]
    assert third != second


def test_the_open_questions_of_the_workers_come_along(client):
    t = client.post("/internal/worker/tasks", json={"text": "x", "project": "P"}).json()["id"]
    body = {"task_id": t, "tool_use_id": "a", "tool": "Bash", "input": {"command": "ls"}}
    ask = client.post("/internal/worker/asks", json=body).json()["id"]
    assert [(a["id"], a["state"]) for a in read(client)["asks"]] == [(ask, "awaiting_go")]
    client.post(f"/api/worker/asks/{ask}/answer", json={"allow": True})
    assert read(client)["asks"] == []


def test_a_turn_that_was_cut_is_not_run_again(client):
    say(client, "作業を頼む")
    take(client)
    s = start(client)
    client.put("/internal/talk/live", json={"text": "作業 12 を"})
    assert client.post("/internal/talk/cut").json() == {"messages": 1}
    assert take(client) is None
    finish(client, s, expect=409)  # an answer that comes too late
    assert [(m["text"], m["state"]) for m in read(client)["messages"]] == [
        ("作業を頼む", "cut"),
        ("作業 12 を", "cut"),
    ]
    assert client.post("/internal/talk/cut").json() == {"messages": 0}
    say(client, "どうなった？", 2)
    assert take(client)["session"] is None  # and the session ended with it
    assert client.get("/internal/talk/handover").json()["recent"][-1]["state"] == "cut"


def test_a_decision_needs_the_words_of_this_turn(client):
    talked(client, "全部公開してよい", n=1)
    say(client, "日付は入れない方向にする", 2)
    decide(client, "公開する", "全部公開してよい", expect=422)  # nobody's turn
    take(client)
    decide(client, "公開する", "全部公開してよい", expect=422)  # said before
    decide(client, "公開する", "公開", expect=422)
    decide(client, "x", "日", expect=422)  # too short to mean anything
    i = decide(client, "日付を入れない", "日付は入れない")
    assert decide(client, "日付を入れない", "日付は入れない") == i
    finish(client, start(client))
    decide(client, "日付を入れない", "日付は入れない", expect=422)

    (kept,) = client.get("/api/talk/decisions").json()
    assert (kept["text"], kept["quote"]) == ("日付を入れない", "日付は入れない")
    assert read(client)["messages"][2]["decisions"] == [
        {"id": i, "text": "日付を入れない", "dropped": False}
    ]
    for _ in range(2):
        assert client.post(f"/api/talk/decisions/{i}/drop").status_code == 200
    assert client.get("/internal/talk/handover").json()["decisions"] == []
    assert read(client)["messages"][2]["decisions"][0]["dropped"] is True
    assert client.post("/api/talk/decisions/99/drop").status_code == 404


def test_what_a_new_session_is_told(client):
    for n in range(7):
        talked(client, f"話 {n}", f"答え {n}", n + 1)
    task = {"text": "表示を直す\n細かい中身", "project": "P"}
    t = client.post("/internal/worker/tasks", json=task).json()["id"]
    say(client, "まだ答えていない文", 9)
    told = client.get("/internal/talk/handover").json()
    assert [m["text"] for m in told["recent"]] == [
        text for n in range(2, 7) for text in (f"話 {n}", f"答え {n}")
    ]
    assert told["open"] == [
        {"id": t, "kind": "worker_task", "state": "running", "title": "表示を直す"}
    ]


def test_older_messages(client):
    for n in range(4):
        talked(client, f"話 {n}", n=n + 1)
    newest = read(client, "?limit=3")
    assert newest["more"] is True and len(newest["messages"]) == 3
    older = read(client, f"?limit=50&before={newest['messages'][0]['id']}")
    assert older["more"] is False and len(older["messages"]) == 5


@pytest.mark.parametrize(
    ("word", "n"), [("予定", 1), ("0%に", 1), ("%x", 0), ("a_b", 0), ("api", 1), ("\\", 0)]
)
def test_search(client, word, n):
    talked(client, "予定の色は100%にしない。API は変えない。axb")
    found = client.get("/internal/talk/search", params={"word": word}).json()
    assert len(found) == n


def test_search_shows_what_is_around_the_word(client):
    talked(client, "あ" * 500 + "目印" + "い" * 500)
    (found,) = client.get("/internal/talk/search", params={"word": "目印"}).json()
    assert "目印" in found["text"] and len(found["text"]) == 240


def test_a_request_is_handed_on_once(client):
    body = {"text": "牛乳を買うってタスクに入れて", "key": "talk-1-1"}
    ids = {client.post("/internal/talk/requests", json=body).json()["id"] for _ in range(2)}
    assert len(ids) == 1
    item = client.get(f"/api/items/{ids.pop()}").json()
    assert (item["kind"], item["state"], item["body"]) == ("request", "requested", body["text"])
    assert item["source"] == "manual"


def test_a_task_the_talk_role_did_can_be_undone(client):
    i = say(client, "牛乳を買うって覚えといて")
    take(client)
    action = {"kind": "task_create", "target": "a.md", "summary": "タスク「牛乳を買う」を足した"}
    body = {"text": "牛乳を買うって覚えといて", "key": f"talk-{i}-1", "result": "足しました。"}
    body |= {"actions": [action | {"before": {"x": 1}}]}
    ids = {client.post("/internal/talk/done", json=body).json()["id"] for _ in range(2)}
    assert len(ids) == 1
    assert client.get("/internal/requests").json() == []  # nothing for the runner to do
    (thing,) = did(client)
    assert (thing["state"], thing["what"]) == ("done", ["タスク「牛乳を買う」を足した"])
    assert client.post(thing["undo"]).status_code == 200
    (waiting,) = client.get("/internal/requests").json()
    assert waiting["actions"][0]["before"] == {"x": 1}


def test_nothing_is_offered_for_what_was_put_away(client):
    i = say(client, "牛乳を買うって覚えといて")
    take(client)
    action = {"kind": "task_create", "target": "a.md", "summary": "タスク「牛乳を買う」を足した"}
    body = {"text": "牛乳", "key": f"talk-{i}-1", "result": "足しました。", "actions": [action]}
    n = client.post("/internal/talk/done", json=body).json()["id"]
    assert did(client)[0]["undo"] == f"/api/items/{n}/undo"
    assert client.post(f"/api/items/{n}/archive").status_code == 200
    (thing,) = did(client)
    assert thing["undo"] is None and "archived_at" not in thing


def test_what_came_late_is_no_part_of_the_next_answer(client):
    talked(client, "1 つ目")
    client.put("/internal/talk/live", json=LIVE)
    say(client, "2 つ目", 2)
    take(client)
    assert read(client)["live"] == ""
    client.post("/internal/talk/cut")
    assert [m["text"] for m in read(client)["messages"]] == ["1 つ目", "はい", "2 つ目"]


def test_what_is_left_of_the_plan(client, clock):
    def known():
        limits = read(client)["limits"].items()
        return {k: v and (v["used"], v["state"]) for k, v in limits}

    def put(**windows):
        assert client.put("/internal/talk/limits", json=windows).status_code == 200

    assert known() == {"five_hour": None, "seven_day": None}
    day = {"used": 0.41, "resets_at": clock.now + 400_000}
    five = {"used": 0.23, "resets_at": clock.now + 3000}
    put(five_hour=five, seven_day=day)
    said = clock.now
    assert known() == {"five_hour": (0.23, "now"), "seven_day": (0.41, "now")}
    clock.advance(3000)  # it started again, and nobody has said how much is used since
    assert known() == {"five_hour": (0.23, "reset"), "seven_day": (0.41, "now")}
    assert read(client)["limits"]["five_hour"]["seen_at"] == said
    put(five_hour=five | {"resets_at": clock.now + 18_000}, seven_day=day)
    clock.advance(3601)
    assert known() == {"five_hour": (0.23, "old"), "seven_day": (0.41, "now")}
    clock.advance(24 * 3600)
    assert known() == {"five_hour": (0.23, "reset"), "seven_day": (0.41, "old")}


def test_a_limit_that_the_last_answer_did_not_name_is_old(client, clock):
    def states():
        return {k: v and v["state"] for k, v in read(client)["limits"].items()}

    day = {"used": 0.41, "resets_at": clock.now + 400_000}
    five = {"used": 0.23, "resets_at": clock.now + 9000}
    client.put("/internal/talk/limits", json={"seven_day": day})
    assert states() == {"five_hour": None, "seven_day": "now"}
    client.put("/internal/talk/limits", json={"five_hour": five, "seven_day": day})
    said = clock.now
    clock.advance(10)
    client.put("/internal/talk/limits", json={"seven_day": day})
    assert states() == {"five_hour": "old", "seven_day": "now"}
    assert read(client)["limits"]["five_hour"]["seen_at"] == said
    clock.advance(10)
    client.put("/internal/talk/limits", json={})
    assert states() == {"five_hour": "old", "seven_day": "old"}
    client.put("/internal/talk/limits", json={"five_hour": five, "seven_day": day})
    assert states() == {"five_hour": "now", "seven_day": "now"}


def test_waiting_ends_when_a_message_comes(client):
    take(client)  # after a start it looks once
    said = threading.Timer(0.3, say, (client, "起きて"))
    said.start()
    began = time.monotonic()
    turn = client.post("/internal/talk/take", json={"wait": 8}).json()["turn"]
    assert turn["messages"][0]["text"] == "起きて" and time.monotonic() - began < 4
    said.join()


@pytest.mark.parametrize("path", ["/internal/talk/take", "/internal/talk/cut"])
def test_a_talk_role_that_died_while_it_waited_takes_nothing(client, path):
    take(client)
    dead = []
    body = {"wait": 8}
    old = threading.Thread(
        target=lambda: dead.append(client.post("/internal/talk/take", json=body).json())
    )
    began = time.monotonic()
    old.start()
    time.sleep(0.3)
    client.post(path, json={})  # the new one
    old.join()
    assert dead == [{"turn": None}] and time.monotonic() - began < 4
    say(client, "起きて")
    assert take(client)["messages"][0]["text"] == "起きて"


def test_waiting_reads_the_database_only_when_something_came(client, monkeypatch):
    take(client)
    monkeypatch.setattr(talk, "take", lambda *_: pytest.fail("read for nothing"))
    assert client.post("/internal/talk/take", json={"wait": 0.01}).json() == {"turn": None}


def test_a_database_that_is_locked_loses_no_message(db_path, clock, monkeypatch):
    app = create_app(db_path, clock=clock)
    c = TestClient(app, headers={**BROWSER, **INTERNAL}, raise_server_exceptions=False)
    c.post("/api/session", json={"passphrase": PASSPHRASE})
    say(c, "消えないで")

    def locked(*_):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(talk, "take", locked)
        assert c.post("/internal/talk/take", json={}).status_code == 500
    assert take(c)["messages"][0]["text"] == "消えないで"


def test_the_screen_knows_when_the_talk_role_is_away(client, clock):
    assert read(client)["here"] is True  # a restart of the inbox alone shows nothing
    for heard in (lambda: take(client), lambda: client.put("/internal/talk/live", json=LIVE)):
        clock.advance(talk.HERE_SECONDS + 1)
        assert read(client)["here"] is False
        heard()
        assert read(client)["here"] is True


def test_what_waited_too_long_is_not_done_by_itself(client, clock):
    say(client, "明日の15時に歯医者", 1)
    clock.advance(talk.STALE_SECONDS + 1)
    say(client, "戻った？", 2)
    assert [m["text"] for m in take(client)["messages"]] == ["戻った？"]
    assert [m["state"] for m in read(client)["messages"]] == ["cut", "working"]


def test_what_nobody_read_can_be_taken_back(client):
    i = say(client, "牛乳を買うって覚えといて")
    assert client.post(f"/api/talk/messages/{i}/withdraw").status_code == 200
    assert take(client) is None
    assert client.post(f"/api/talk/messages/{i}/withdraw").status_code == 409
    assert client.post("/api/talk/messages/99/withdraw").status_code == 404
    j = say(client, "別の話", 2)
    take(client)
    assert client.post(f"/api/talk/messages/{j}/withdraw").status_code == 409


def did(client, n=0):
    return read(client)["messages"][n]["did"]


def test_what_was_started_is_shown_and_can_be_taken_back(client):
    i = say(client, "牛乳と、並びを直して")
    take(client)
    body = {"text": "牛乳を買う", "key": f"talk-{i}-1"}
    r = client.post("/internal/talk/requests", json=body).json()["id"]
    order = {"text": "並びを直す", "project": "P", "dedupe_key": f"talk-{i}-2"}
    t = client.post("/internal/worker/tasks", json=order).json()["id"]
    request, work = did(client)
    assert (request["id"], request["state"], request["undo"]) == (r, "requested", None)
    assert (work["id"], work["undo"]) == (t, f"/api/worker/tasks/{t}/cancel")

    action = {"kind": "task_create", "target": "a.md", "summary": "タスク「牛乳を買う」を足した"}
    result = {"expected_state": "requested", "outcome": "done", "text": "済んだ"}
    done = client.post(f"/internal/requests/{r}/results", json=result | {"actions": [action]})
    assert done.status_code == 200, done.text
    request = did(client)[0]
    assert (request["state"], request["what"]) == ("done", ["タスク「牛乳を買う」を足した"])
    for thing in did(client):
        assert client.post(thing["undo"]).status_code == 200, thing
    assert [(d["state"], d["undo"]) for d in did(client)] == [
        ("undo_requested", None),
        ("closed", None),
    ]


def test_it_is_behind_the_gate(anon, client):
    body = {"text": "a", "key": "press-0001"}
    assert anon.post("/api/talk/messages", json=body, headers=BROWSER).status_code == 401
    assert anon.get("/api/talk").status_code == 401
    assert anon.post("/internal/talk/take", json={}).status_code == 401
    r = client.post("/api/talk/messages", json=body, headers={"Origin": "http://evil.test"})
    assert r.status_code == 403


def test_a_file_from_before_gets_the_tables_and_keeps_what_it_has(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    start = db.SCHEMA.index("CREATE TABLE IF NOT EXISTS talk_sessions")
    end = db.SCHEMA.index("CREATE INDEX IF NOT EXISTS worker_checks_task")
    with sqlite3.connect(path) as conn:
        conn.executescript(db.SCHEMA[:start] + db.SCHEMA[end:])
        conn.execute("INSERT INTO worker_projects VALUES ('P')")
    conn.close()
    for _ in range(2):
        db.init_db(path)
    assert talk.post(path, 1.0, "press-0001", "a", None) == (1, True)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM worker_projects").fetchall() == [("P",)]
    conn.close()
