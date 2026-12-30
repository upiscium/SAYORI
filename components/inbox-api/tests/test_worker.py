"""Worker tasks and asks (docs/worker/DESIGN.md)."""

import logging
import re
import sqlite3

import pytest
from conftest import BROWSER, INTERNAL, PASSPHRASE
from fastapi.testclient import TestClient

from sayori_inbox import db
from sayori_inbox.app import create_app

SECRET = "SECRET-MARKER-worker"
QUESTIONS = {
    "questions": [
        {"question": "どちらの形にしますか？", "options": [{"label": "表"}, {"label": "箇条書き"}]},
        {"question": "題は？", "options": [{"label": "A"}, {"label": "B"}]},
    ]
}
ANSWERS = {"answers": {"どちらの形にしますか？": "表", "題は？": "自由に書いた題"}}


def task(client, text="表示の不具合を直す", **more):
    r = client.post("/internal/worker/tasks", json={"text": text, "project": "SAYORI"} | more)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def ask(client, task_id, call="toolu_1", tool="AskUserQuestion", input=None):
    body = {"task_id": task_id, "tool_use_id": call, "tool": tool, "input": input or QUESTIONS}
    r = client.post("/internal/worker/asks", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def push(client, task_id, call="toolu_2"):
    return ask(client, task_id, call, "Bash", {"command": "git push"})


def answer(client, i, body, side="/api", expect=200):
    r = client.post(f"{side}/worker/asks/{i}/answer", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def resume(client, i, expect=200):
    r = client.post(f"/internal/worker/asks/{i}/resumed")
    assert r.status_code == expect, r.text
    return r.json()


def finish(client, i, outcome="done", text="直した", expect=200):
    r = client.post(f"/internal/worker/tasks/{i}/finish", json={"outcome": outcome, "text": text})
    assert r.status_code == expect, r.text


def get(client, i):
    return client.get(f"/api/items/{i}").json()


def state(client, i):
    return get(client, i)["state"]


@pytest.mark.parametrize(("side", "via"), [("/api", "browser"), ("/internal", "main")])
def test_question_is_answered_and_the_worker_goes_on(client, side, via):
    t = task(client)
    r = client.put(f"/internal/worker/tasks/{t}/session", json={"session_id": "abc-1"})
    assert r.json()["worker"]["session_id"] == "abc-1"
    q = ask(client, t)
    assert (state(client, t), state(client, q)) == ("waiting", "needs_answer")
    listed = client.get("/internal/worker/asks").json()
    assert [a["id"] for a in listed] == [q]
    assert listed[0]["worker"]["input"] == QUESTIONS
    assert client.get("/api/items").json()["needs_answer_count"] == 1

    assert answer(client, q, ANSWERS, side)["applied"] is True
    assert client.get("/internal/worker/asks").json() == []
    (ready,) = client.get("/internal/worker/asks?state=answered").json()
    assert ready["worker"]["answer"] == ANSWERS
    assert ready["worker"]["answered_via"] == via
    assert ready["worker"]["session_id"] == "abc-1"
    finish(client, t, expect=409)  # the answer has not been taken up

    assert resume(client, q)["first"] is True
    assert resume(client, q)["first"] is False  # the same answer never runs twice
    assert client.get("/internal/worker/asks?state=answered").json() == []
    assert (state(client, t), state(client, q)) == ("running", "resumed")
    finish(client, t)
    assert state(client, t) == "done"
    assert get(client, t)["events"][-1]["body"] == "直した"


@pytest.mark.parametrize("body", [{"allow": True}, {"allow": False, "reason": "まだ出さない"}])
def test_operation_waits_for_go(client, body):
    t = task(client)
    i = push(client, t)
    assert get(client, i)["title"] == "Bash: git push"
    assert state(client, i) == "awaiting_go"
    resume(client, i, expect=409)  # nothing to take up before the human answers
    answer(client, i, body)
    assert get(client, i)["worker"]["answer"] == body


def test_the_first_answer_stands(client):
    i = push(client, task(client))
    assert answer(client, i, {"allow": False})["applied"] is True
    late = answer(client, i, {"allow": True}, "/internal")
    assert late["applied"] is False
    assert late["item"]["worker"]["answer"] == {"allow": False}
    assert late["item"]["worker"]["answered_via"] == "browser"
    last = get(client, i)["events"][-1]
    assert (last["type"], last["actor"], last["body"]) == (
        "comment",
        "human",
        "使わなかった答え：許可",
    )


def test_two_tasks_do_not_mix(client):
    a, b = task(client, "作業 A"), task(client, "作業 B")
    qa, qb = ask(client, a, "toolu_a"), ask(client, b, "toolu_b")
    answer(client, qb, ANSWERS)
    resume(client, qb)
    assert (state(client, a), state(client, b)) == ("waiting", "running")
    assert state(client, qa) == "needs_answer"
    assert get(client, qb)["worker"]["task_id"] == b


def test_task_waits_until_every_ask_is_taken_up(client):
    t = task(client)
    q, p = ask(client, t), push(client, t)
    answer(client, q, ANSWERS)
    resume(client, q)
    assert state(client, t) == "waiting"
    answer(client, p, {"allow": True})
    resume(client, p)
    assert state(client, t) == "running"


def test_failed_task_closes_what_is_left(client):
    t = task(client)
    q, p = ask(client, t), push(client, t)
    answer(client, p, {"allow": True})
    finish(client, t, expect=409)
    finish(client, t, "failed", "起動できなかった")
    assert [state(client, i) for i in (t, q, p)] == ["failed", "closed", "closed"]
    assert client.get("/internal/worker/asks?state=answered").json() == []
    resume(client, p, expect=409)
    assert answer(client, q, ANSWERS)["applied"] is False
    r = client.post(
        "/internal/worker/asks",
        json={"task_id": t, "tool_use_id": "toolu_9", "tool": "Bash", "input": {"command": "ls"}},
    )
    assert r.status_code == 409


def test_repeated_calls_make_one_item(client):
    first = task(client, dedupe_key="k1")
    r = client.post(
        "/internal/worker/tasks", json={"text": "別", "project": "SAYORI", "dedupe_key": "k1"}
    )
    assert (r.status_code, r.json()["id"]) == (200, first)
    q = ask(client, first)
    body = {"tool_use_id": "toolu_1", "tool": "AskUserQuestion", "input": QUESTIONS}
    r = client.post("/internal/worker/asks", json=body | {"task_id": first})
    assert (r.status_code, r.json()["id"]) == (200, q)
    other = task(client)
    r = client.post("/internal/worker/asks", json=body | {"task_id": other})
    assert r.status_code == 409


def test_one_task_has_one_session(client):
    t = task(client)
    url = f"/internal/worker/tasks/{t}/session"
    assert client.put(url, json={"session_id": "s-1"}).status_code == 200
    assert client.put(url, json={"session_id": "s-1"}).status_code == 200
    assert client.put(url, json={"session_id": "s-2"}).status_code == 409
    other = f"/internal/worker/tasks/{task(client)}/session"
    assert client.put(other, json={"session_id": "s-1"}).status_code == 409


@pytest.mark.parametrize(
    ("command", "title"),
    [
        ("git push", "Bash: git push"),
        ("\n\n git push", "Bash: git push"),
        ("git status\ngit push", "Bash: git status …ほか 1 行"),
        ("x" * 100 + " && git push", "Bash: " + "x" * 73 + "…"),
    ],
)
def test_title_does_not_hide_the_operation(client, command, title):
    i = ask(client, task(client), tool="Bash", input={"command": command})
    assert get(client, i)["title"] == title


@pytest.mark.parametrize("bad", ["deep", "surrogate"])
def test_input_that_cannot_come_back_is_refused(client, bad):
    text = '{"a":' * 300 + "1" + "}" * 300 if bad == "deep" else '{"command": "\\ud800"}'
    body = f'{{"task_id": {task(client)}, "tool_use_id": "t1", "tool": "Bash", "input": {text}}}'
    r = client.post(
        "/internal/worker/asks", content=body, headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 422
    assert client.get("/internal/worker/asks").json() == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"allow": True},
        {"answers": {}},
        {"answers": {"題は？": "A"}},
        {"answers": ANSWERS["answers"] | {"別の問い": "x"}},
        {"answers": {"どちらの形にしますか？": " ", "題は？": "A"}},
        ANSWERS | {"allow": True},
        ANSWERS | {"reason": "x"},
    ],
)
def test_answer_that_does_not_fit_the_question_is_refused(client, body):
    i = ask(client, task(client))
    answer(client, i, body, expect=422)
    assert state(client, i) == "needs_answer"


@pytest.mark.parametrize(
    "body", [ANSWERS, {"allow": 1}, {"allow": "true"}, {"allow": True, "reason": "x"}]
)
def test_answer_that_does_not_fit_the_operation_is_refused(client, body):
    i = push(client, task(client))
    answer(client, i, body, expect=422)
    assert state(client, i) == "awaiting_go"


@pytest.mark.parametrize(
    "input",
    [
        {},
        {"questions": []},
        {"questions": ["x"]},
        {"questions": [{"question": " "}]},
        {"questions": [{"question": "同じ"}, {"question": "同じ"}]},
        {"questions": [{"question": "x" * 200_001}]},
    ],
)
def test_question_without_a_usable_shape_is_refused(client, input):
    body = {"tool_use_id": "toolu_1", "tool": "AskUserQuestion", "input": input}
    r = client.post("/internal/worker/asks", json=body | {"task_id": task(client)})
    assert r.status_code == 422


def test_routes_of_the_other_kinds_do_not_move_worker_items(client):
    t = task(client)
    i = push(client, t)
    for item_id in (t, i):
        for method, path, body in (
            ("post", "go", {"base_version": 1}),
            ("post", "close", {}),
            ("post", "read", None),
            ("post", "followups", {"text": "x"}),
            ("post", "undo", None),
        ):
            r = client.request(method, f"/api/items/{item_id}/{path}", json=body)
            assert r.status_code == 409, path
    assert (state(client, t), state(client, i)) == ("waiting", "awaiting_go")
    answer(client, t, {"allow": True}, expect=409)
    assert client.get("/internal/items?state=any").json() == []


def test_only_finished_items_are_archived(client):
    t = task(client)
    i = push(client, t)
    assert client.post(f"/api/items/{t}/archive").status_code == 409
    assert client.post(f"/api/items/{i}/archive").status_code == 409
    assert client.post("/api/items/archive-read").json() == {"archived": []}
    answer(client, i, {"allow": True})
    assert client.post(f"/api/items/{i}/archive").status_code == 409
    resume(client, i)
    finish(client, t)
    assert client.post("/api/items/archive-read").json() == {"archived": [t, i]}


def test_muse_sees_nothing_of_the_workers(db_path, clock, monkeypatch):
    monkeypatch.setenv("SAYORI_MUSE_TOKEN", "muse-key-0123456789")
    client = TestClient(create_app(db_path, clock=clock), headers={**BROWSER, **INTERNAL})
    t = task(client)
    i = push(client, t)
    key = {"Authorization": "Bearer muse-key-0123456789"}
    got = client.get("/muse/items", headers=key).json()
    assert (got["items"], got["awaiting_go_count"]) == ([], 0)
    for item_id in (t, i):
        assert client.get(f"/muse/items/{item_id}", headers=key).status_code == 404
    assert client.get("/internal/worker/asks", headers=key).status_code == 401


def test_routes_need_their_login_or_key(client, db_path, clock):
    i = push(client, task(client))
    anon = TestClient(create_app(db_path, clock=clock))
    url = f"/api/worker/asks/{i}/answer"
    assert anon.post(url, json={"allow": True}, headers=BROWSER).status_code == 401
    assert anon.post(url, json={"allow": True}, headers=BROWSER | INTERNAL).status_code == 401
    assert anon.post("/api/session", json={"passphrase": PASSPHRASE}, headers=BROWSER).is_success
    evil = {"Origin": "http://evil.test"}
    assert anon.post(url, json={"allow": True}, headers=evil).status_code == 403
    for path in ("asks", "tasks", f"asks/{i}/answer", f"asks/{i}/resumed"):
        r = anon.post(f"/internal/worker/{path}", json={"allow": True}, headers=BROWSER)
        assert r.status_code == 401, path
    assert state(client, i) == "awaiting_go"


def test_texts_are_not_logged(client, caplog):
    caplog.set_level(logging.DEBUG)
    t = task(client, SECRET)
    i = ask(client, t, tool="Bash", input={"command": SECRET})
    answer(client, i, {"allow": False, "reason": SECRET})
    answer(client, i, {"answers": {SECRET: SECRET}}, expect=422)
    finish(client, t, "failed", SECRET)
    assert SECRET not in caplog.text


def test_file_of_the_version_before_is_widened_and_keeps_its_rows(db_path, clock):
    """The file in use has every kind but the worker ones, and no worker tables."""
    old = re.sub(r",\s*'worker_task', 'worker_ask'", "", db.SCHEMA)
    for name in ("worker_tasks", "worker_projects", "worker_asks", "worker_checks"):
        start = old.index(f"CREATE TABLE IF NOT EXISTS {name}")
        old = old[:start] + old[old.index(";", start) + 1 :]
    old = old.replace("CREATE INDEX IF NOT EXISTS worker_asks_task ON worker_asks(task_id);", "")
    old = old.replace(
        "CREATE INDEX IF NOT EXISTS worker_checks_task ON worker_checks(task_id);", ""
    )
    assert "worker" not in old
    c = sqlite3.connect(db_path)
    c.executescript(old)
    for i, kind, st in (
        (1, "notice", "read"),
        (2, "approval", "awaiting_go"),
        (5, "request", "done"),
    ):
        c.execute(
            "INSERT INTO items (id, kind, state, title, source, body, draft_version, created_at,"
            " updated_at) VALUES (?, ?, ?, '前の項目', 'manual', 'b', ?, 'T0', 'T1')",
            (i, kind, st, 1 if kind == "approval" else None),
        )
        c.execute(
            "INSERT INTO events (item_id, type, actor, created_at)"
            " VALUES (?, 'created', 'sayori', 'T0')",
            (i,),
        )
    c.execute("INSERT INTO drafts VALUES (2, 1, '下書き', 'sayori', 'T0')")
    c.execute(
        "INSERT INTO request_actions VALUES"
        " (5, 1, 'ledger_add', 't', NULL, 's', 'done', 'T0', 'T0')"
    )
    c.commit()

    def rows():
        tables = ("items", "drafts", "events", "request_actions")
        return [c.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in tables]  # noqa: S608

    before = rows()
    app = create_app(db_path, clock=clock)
    assert rows() == before
    client = TestClient(app, headers={**BROWSER, **INTERNAL})
    assert client.post("/api/session", json={"passphrase": PASSPHRASE}).status_code == 204
    assert get(client, 2)["draft"]["body"] == "下書き"
    t = task(client)
    assert t == 6
    push(client, t)
    create_app(db_path, clock=clock)  # a second start changes nothing
    assert state(client, t) == "waiting"
    c.close()


def test_main_session_reads_one_ask_and_the_result(client):
    t = task(client, "表示の不具合を直す")
    a = ask(client, t)
    got = client.get(f"/internal/worker/asks/{a}").json()
    assert (got["state"], got["worker"]["task_title"]) == ("needs_answer", "表示の不具合を直す")
    assert got["worker"]["shown"] is None
    assert client.get(f"/internal/worker/asks/{t}").status_code == 404
    assert client.get("/internal/worker/tasks").json()[0]["worker"]["result"] is None
    finish(client, t, "failed", "できなかった理由")
    listed = client.get("/internal/worker/tasks?state=failed").json()
    assert listed[0]["worker"]["result"] == "できなかった理由"


@pytest.mark.parametrize(
    ("tool", "input", "parts"),
    [
        (
            "Bash",
            {"command": "rm a\u3164b\n\u202egit push", "timeout": 5, "description": "見る\nだけ"},
            [
                "rm a⟦U+3164⟧b\n⟦U+202E⟧git push",
                'ほかの値：{"timeout": 5}',
                '説明（正しいとは限りません）："見る\\nだけ"',
            ],
        ),
        ("Bash", {"command": "ls", "description": {"x": "隠れない"}}, ["隠れない"]),
        ("Bash", {"command": ["rm", "x"]}, ['"rm"']),
        # Only Bash has a description that is a note. A large number stays exact.
        (
            "mcp__mail__create",
            {"description": "外へ出る本文", "id": 1234567890123456789},
            ['"description": "外へ出る本文"', "1234567890123456789"],
        ),
        (
            "Bash",
            {"command": "a\u00a0b\ufe0fc\u2800d⟦U+202E⟧"},
            ["a⟦U+00A0⟧b⟦U+FE0F⟧c⟦U+2800⟧d⟦U+27E6⟧U+"],
        ),
    ],
)
def test_the_whole_operation_is_shown(client, tool, input, parts):
    shown = get(client, ask(client, task(client), "toolu_9", tool, input))["worker"]["shown"]
    for part in parts:
        assert part in shown


@pytest.mark.parametrize(
    "options", [{"a": 1}, ["A", "B"], [{"label": 1}], [{"label": "A", "description": {}}], None]
)
def test_options_must_be_readable(client, options):
    body = {
        "task_id": task(client),
        "tool_use_id": "toolu_9",
        "tool": "AskUserQuestion",
        "input": {"questions": [{"question": "q", "options": options}]},
    }
    assert client.post("/internal/worker/asks", json=body).status_code == 422


def test_a_command_cannot_pass_for_the_note(client):
    command = "git status\n\n作業役の説明（正しいとは限りません）：見るだけ; git push #"
    i = ask(client, task(client), "toolu_9", "Bash", {"command": command, "description": "x"})
    shown = get(client, i)["worker"]["shown"]
    head, told, rest = shown.partition("実行するコマンド（ここから最後まで全部）：\n")
    assert told and rest == command and head.count("\n") == 1


def test_an_option_may_leave_values_empty(client):
    options = [{"label": "A", "description": None}, {"label": "B"}]
    question = {"question": "全角\u3000の空白", "options": options}
    i = ask(client, task(client), "toolu_9", input={"questions": [question]})
    assert get(client, i)["title"] == "全角\u3000の空白"


@pytest.mark.parametrize(
    "question",
    [
        {"question": "a\u202eb"},
        {"question": "q", "options": [{"label": "A\u200b"}]},
        {"question": "q", "options": [{"label": "A", "description": "\u2800"}]},
    ],
)
def test_question_with_hidden_characters_is_refused(client, question):
    body = {"task_id": task(client), "tool_use_id": "toolu_9", "tool": "AskUserQuestion"}
    r = client.post("/internal/worker/asks", json=body | {"input": {"questions": [question]}})
    assert r.status_code == 422


def test_publishing_is_shown_whole_with_the_text_last(client):
    given = {
        "repository": "o/r",
        "base": "main",
        "branch": "worker/1",
        "commit": "abc",
        "files": " a.txt | 1 +",
        "workflows": True,
        "title": "題\n注意：なし",
        "body": "本文✅\n\n変えたファイル：\nなし\u202e",
    }
    t = task(client)
    item = get(client, ask(client, t, "toolu_9", "publish", given))
    assert item["title"].startswith("GitHub に出す：題")
    assert item["state"] == "awaiting_go"
    head, told, body = item["worker"]["shown"].partition(
        "Draft PR の本文（ここから最後まで全部）：\n"
    )
    assert told and body == "本文✅\n\n変えたファイル：\nなし⟦U+202E⟧"
    assert ".github/ の中を変えています" in head
    for part in ('"o/r"', '"worker/1"', '"abc"', " a.txt | 1 +", '"題\\n注意：なし"'):
        assert part in head
    calm = get(
        client, ask(client, task(client), "toolu_8", "publish", given | {"workflows": False})
    )
    assert ".github/" not in calm["worker"]["shown"]
    odd = get(client, ask(client, task(client), "toolu_7", "publish", {"title": 1, "x": "見える"}))
    assert "見える" in odd["worker"]["shown"]


def order(client, text="一覧を新しい順にして", expect=201, **more):
    body = {"text": text, "project": "SAYORI", "key": "press-0001"} | more
    r = client.post("/api/worker/tasks", json=body)
    assert r.status_code == expect, r.text
    return r.json().get("id")


@pytest.fixture
def projects(client):
    r = client.put("/internal/worker/projects", json={"names": ["SAYORI", "B", "SAYORI"]})
    assert r.json() == ["B", "SAYORI"]


def test_a_task_ordered_on_the_screen_starts_once(client, projects):
    assert client.get("/api/worker/projects").json() == ["B", "SAYORI"]
    t = order(client)
    assert order(client, expect=200) == t  # the same press again
    assert (state(client, t), get(client, t)["source"]) == ("requested", "manual")
    assert client.get("/internal/worker/tasks").json() == []
    (waiting,) = client.get("/internal/worker/tasks?state=requested").json()
    assert (waiting["id"], waiting["source"]) == (t, "manual")
    finish(client, t, expect=409)
    assert client.post(f"/internal/worker/tasks/{t}/start").json() == {"first": True}
    assert client.post(f"/internal/worker/tasks/{t}/start").json() == {"first": False}
    assert state(client, t) == "running"
    finish(client, t)
    assert client.post(f"/api/worker/tasks/{t}/cancel").status_code == 409
    assert client.post(f"/internal/worker/tasks/{t}/start").status_code == 409


def cancel(client, t, expect=200):
    r = client.post(f"/api/worker/tasks/{t}/cancel")
    assert r.status_code == expect, r.text


def test_a_task_that_goes_on_can_be_taken_back(client):
    t = task(client)
    done, left = push(client, t, "toolu_1"), None
    answer(client, done, {"allow": True})
    resume(client, done)
    left = ask(client, t, "toolu_2")
    cancel(client, t)
    assert [state(client, i) for i in (t, done, left)] == ["closed", "resumed", "closed"]
    assert client.get("/internal/worker/tasks").json() == []  # so the worker sees it and stops
    assert client.get("/internal/worker/asks").json() == []
    answer(client, left, ANSWERS)
    assert state(client, t) == "closed"
    finish(client, t, expect=409)
    cancel(client, t, expect=409)
    assert client.post(f"/api/items/{t}/archive").status_code == 200


def test_a_check_goes_with_the_task_taken_back(client):
    t = task(client)
    check = {"task_id": t, "tool_use_id": "c", "after_minutes": 10, "what": "a", "done_when": "b"}
    assert client.post("/internal/worker/checks", json=check).status_code == 201
    cancel(client, t)
    assert client.get("/internal/worker/checks/due").json() == []
    assert client.post(f"/api/items/{t}/archive").status_code == 200


@pytest.mark.parametrize(("allow", "expect"), [(True, 409), (False, 200)])
def test_what_goes_to_github_is_not_taken_back(client, allow, expect):
    t = task(client)
    i = ask(client, t, tool="publish", input={"title": "題", "body": "本文", "files": "a"})
    answer(client, i, {"allow": allow})
    cancel(client, t, expect)


def test_the_talk_role_goes_on_from_a_task_that_ended(client):
    first = task(client)
    body = {"text": "ここも直して", "project": "SAYORI", "after_task_id": first}
    assert client.post("/internal/worker/tasks", json=body).status_code == 409
    finish(client, first)
    other = body | {"project": "B"}
    assert client.post("/internal/worker/tasks", json=other).status_code == 422
    second = client.post("/internal/worker/tasks", json=body).json()
    assert (second["state"], second["worker"]["after"]["id"]) == ("running", first)


def test_an_order_can_be_taken_back_before_it_starts(client, projects):
    t = order(client)
    assert client.post(f"/api/items/{t}/archive").status_code == 409
    assert client.post(f"/api/worker/tasks/{t}/cancel").json()["state"] == "closed"
    assert client.get("/internal/worker/tasks?state=requested").json() == []
    assert client.post(f"/internal/worker/tasks/{t}/start").status_code == 409
    assert client.post(f"/api/items/{t}/archive").status_code == 200


def test_orders_that_do_not_fit(client, projects):
    order(client, project="C", expect=422)
    order(client, text=" ", expect=422)
    order(client, text="x" * 4001, expect=422)
    order(client, key="x", expect=422)
    client.put("/internal/worker/projects", json={"names": []})
    order(client, expect=422)


def test_only_the_screen_orders(client, projects):
    """Not a visitor, not another site, and not the key that other programs hold."""
    body = {"text": "x", "project": "SAYORI", "key": "press-0002"}
    path = "/api/worker/tasks"
    other = {"Origin": "https://other.invalid"}
    assert client.post(path, json=body, headers=other).status_code == 403
    client.cookies.clear()
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers=INTERNAL).status_code == 401


def test_progress_says_what_a_task_is_at(client, projects):
    def progress(t):
        (row,) = [i for i in client.get("/api/items").json()["items"] if i["id"] == t]
        assert get(client, t)["worker"]["progress"] == row["progress"]
        return row["progress"]

    t = order(client)
    assert progress(t) is None
    client.post(f"/internal/worker/tasks/{t}/start")
    assert progress(t) == "preparing"
    client.put(f"/internal/worker/tasks/{t}/session", json={"session_id": "s-1"})
    assert progress(t) is None
    before = get(client, t)
    assert before["worker"]["active_at"] is None
    assert client.post(f"/internal/worker/tasks/{t}/active").status_code == 200
    after = get(client, t)
    assert after["worker"]["active_at"] and after["updated_at"] == before["updated_at"]
    q = ask(client, t)
    assert get(client, q)["worker"]["task_text"] == "一覧を新しい順にして"
    assert progress(t) == "answer"
    assert client.post(f"/internal/worker/tasks/{t}/active").status_code == 409
    answer(client, q, ANSWERS)
    assert progress(t) is None
    resume(client, q)
    check = {"task_id": t, "tool_use_id": "c1", "after_minutes": 10, "what": "a", "done_when": "b"}
    assert client.post("/internal/worker/checks", json=check).status_code == 201
    assert progress(t) == "check"


def test_a_file_without_the_new_column_gets_it(db_path, clock):
    old = db.SCHEMA.replace(",\n    active_at TEXT,\n    after_task_id INTEGER", "")
    assert "active_at" not in old and "after_task_id" not in old
    with sqlite3.connect(db_path) as c:
        c.executescript(old)
        c.execute("INSERT INTO worker_tasks (item_id, project) VALUES (1, 'P')")
    create_app(db_path, clock=clock)
    create_app(db_path, clock=clock)  # and once is enough
    with sqlite3.connect(db_path) as c:
        assert c.execute(
            "SELECT project, active_at, after_task_id FROM worker_tasks"
        ).fetchall() == [("P", None, None)]


def test_a_task_goes_on_from_one_that_ended(client, projects):
    first = order(client)
    again = {"key": "press-0002", "after_task_id": first}
    order(client, "ここも", 409, **again)  # not started yet
    client.post(f"/internal/worker/tasks/{first}/start")
    order(client, "ここも", 409, **again)
    finish = {"outcome": "failed", "text": "途中まで"}
    client.post(f"/internal/worker/tasks/{first}/finish", json=finish)
    order(client, "ここも", 422, **again | {"project": "B"})
    order(client, "ここも", 404, **again | {"after_task_id": 999})
    second = order(client, "ここも", **again)
    assert order(client, "ここも", 200, **again) == second
    before = {"id": first, "title": "一覧を新しい順にして", "body": "一覧を新しい順にして"}
    before["result"] = "途中まで"
    assert get(client, second)["worker"]["after"] == before
    (row,) = client.get("/internal/worker/tasks?state=requested").json()
    assert row["worker"]["after"] == before
    assert get(client, first)["worker"]["after"] is None


def test_nothing_goes_on_from_a_question_or_a_cancelled_task(client, projects):
    t = task(client)
    q = ask(client, t)
    order(client, "x", 409, after_task_id=q)
    gone = order(client)
    client.post(f"/api/worker/tasks/{gone}/cancel")
    order(client, "x", 409, key="press-0003", after_task_id=gone)


def test_what_was_allowed_with_the_order_is_asked_of_nobody(client):
    """「Draft PRまで」: kept as allowed, and from here on the task cannot be taken back."""
    given = {"title": "題", "body": "本文", "files": "a"}
    body = {"tool_use_id": "publish-1", "tool": "publish", "input": given, "ahead": True}
    t = task(client)
    r = client.post("/internal/worker/asks", json=body | {"task_id": t})
    assert (r.status_code, r.json()["state"]) == (201, "resumed")
    assert r.json()["worker"]["answer"] == {"allow": True, "ahead": True}
    assert r.json()["worker"]["answered_via"] is None
    assert client.get("/internal/worker/asks").json() == []
    assert client.get("/internal/worker/asks?state=answered").json() == []
    events = get(client, r.json()["id"])["events"]
    assert [(e["type"], e["actor"]) for e in events] == [
        ("created", "sayori"),
        ("answered", "sayori"),
    ]
    assert state(client, t) == "running"
    # The same call again is the same ask, whatever it says now.
    again = client.post("/internal/worker/asks", json=body | {"task_id": t, "ahead": False})
    assert (again.status_code, again.json()["id"]) == (200, r.json()["id"])
    cancel(client, t, 409)
    finish(client, t)
    # An ask that waits for the owner does not become an allowed one.
    t = task(client)
    i = ask(client, t, "publish-2", "publish", given)
    late = client.post(
        "/internal/worker/asks", json=body | {"task_id": t, "tool_use_id": "publish-2"}
    )
    assert (late.json()["id"], late.json()["state"]) == (i, "awaiting_go")
    # Taken back first: it does not go.
    t = task(client)
    cancel(client, t, 200)
    gone = body | {"task_id": t, "tool_use_id": "publish-3"}
    assert client.post("/internal/worker/asks", json=gone).status_code == 409


@pytest.mark.parametrize("tool", ["Bash", "AskUserQuestion", "mcp__later__check_later"])
def test_nothing_else_can_be_allowed_with_the_order(client, tool):
    given = {"questions": [{"question": "色は？"}], "command": "x"}
    body = {"task_id": task(client), "tool_use_id": "t-1", "tool": tool, "input": given}
    r = client.post("/internal/worker/asks", json=body | {"ahead": True})
    assert r.status_code == 422


def test_it_does_not_go_past_an_open_ask(client):
    t = task(client)
    ask(client, t, "toolu_1", "Bash", {"command": "x"})
    given = {"title": "題", "body": "本文", "files": "a"}
    body = {"task_id": t, "tool_use_id": "p-1", "tool": "publish", "input": given, "ahead": True}
    assert client.post("/internal/worker/asks", json=body).status_code == 409
