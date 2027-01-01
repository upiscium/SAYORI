"""Reports from the hosts and what the screen and the runner see (docs/waiting/DESIGN.md)."""

import sqlite3
from datetime import UTC, datetime

import pytest
from conftest import BROWSER, INTERNAL, INTERNAL_TOKEN, PASSPHRASE
from fastapi.testclient import TestClient

from sayori_inbox.app import create_app

TOKENS = {"one": "HOST-ONE-MARKER-" + "a" * 32, "two": "HOST-TWO-MARKER-" + "b" * 32}
MINUTE, HOUR = 60, 3600


@pytest.fixture
def app(db_path, clock, monkeypatch):
    monkeypatch.setenv("SAYORI_HOST_TOKENS", ", ".join(f"{k}={v}" for k, v in TOKENS.items()))
    return create_app(db_path, clock=clock)


@pytest.fixture
def web(app):
    c = TestClient(app, headers=BROWSER)
    assert c.post("/api/session", json={"passphrase": PASSPHRASE}).status_code == 204
    return c


def session(sid="s1", status="busy", **more):
    return {"id": sid, "name": f"name-{sid}", "folder": "work", "status": status} | more


ASKING = {"status": "waiting", "waiting_for": "input needed"}


@pytest.fixture
def send(app):
    c = TestClient(app)

    def _send(*sessions, host="one", unreadable=False, expect=200):
        r = c.post(
            "/hosts/report",
            json={"sessions": None if unreadable else list(sessions)},
            headers={"Authorization": f"Bearer {TOKENS[host]}"},
        )
        assert r.status_code == expect, r.text
        return r.json()

    return _send


def view(web):
    r = web.get("/api/hosts/waiting")
    assert r.status_code == 200
    return r.json()


def states(web):
    seen = view(web)
    return {s["id"]: s["state"] for s in seen["waiting"] + seen["ended"]}


def trouble(web):
    return {h["host"]: h["trouble"] for h in view(web)["hosts"]}


@pytest.mark.parametrize(
    ("values", "state"),
    [
        (ASKING, "question"),
        ({"status": "waiting", "waiting_for": "dialog open"}, "question"),
        ({"status": "waiting", "waiting_for": "permission prompt"}, "permission"),
        ({"status": "waiting", "waiting_for": "sandbox request"}, "permission"),
        ({"status": "waiting", "waiting_for": "worker request"}, "permission"),
        ({"status": "waiting", "waiting_for": "something new"}, "reply"),
        ({"status": "waiting"}, "reply"),
        ({"status": "waiting", "waiting_for": "worker request", "state": "blocked"},
         "permission"),
        ({"status": None, "state": "blocked"}, "reply"),
        ({"status": None, "state": "failed"}, None),
        ({"status": None, "state": "done"}, None),
        ({"status": None, "state": "stopped"}, None),
        ({"status": "idle", "state": "working"}, None),
        ({"status": "busy"}, None),
        ({"status": None, "state": "working"}, None),
        ({"status": "idle"}, None),
        ({"status": "idle", "state": "done"}, None),
    ],
)  # fmt: skip
def test_what_each_value_means_when_first_seen(web, send, values, state) -> None:
    assert send(session(**values)) == {"sessions": 1, "read": True}
    assert states(web) == ({} if state is None else {"s1": state})


def test_an_answered_session_goes_away_and_since_is_kept_meanwhile(web, send, clock) -> None:
    send(session(**ASKING))
    first = view(web)["waiting"][0]
    clock.advance(MINUTE)
    send(session(name="renamed", **ASKING))
    (again,) = view(web)["waiting"]
    assert (again["since"], again["name"]) == (first["since"], "renamed")
    clock.advance(MINUTE)
    send(session())
    assert view(web)["waiting"] == []


def test_a_session_that_stopped_working_is_shown_as_ended_for_a_day(web, send, clock) -> None:
    send(session(), session("old", "idle"))
    send(session(status="idle"), session("old", "idle"))
    assert states(web) == {"s1": "finished"}
    clock.advance(24 * HOUR - 1)
    send(session(status="idle"), session("old", "idle"))
    assert states(web) == {"s1": "finished"}
    clock.advance(1)
    assert states(web) == {}
    send(session(status="idle"))
    assert states(web) == {}


def test_a_background_session_between_two_steps_has_not_ended(web, send) -> None:
    send(session(state="working"))
    send(session(status="idle", state="working"))
    assert states(web) == {} and view(web)["hosts"][0]["open"] is True


def test_what_a_background_session_leaves_when_its_process_is_gone(web, send) -> None:
    send(*(session(s, state="working") for s in ("done", "failed", "stopped")))
    for _ in range(2):  # the names are no longer known, and it stays so
        send(*(session(s, None, state=s, name=None) for s in ("done", "failed", "stopped")))
        assert states(web) == {"done": "finished", "failed": "failed", "stopped": "finished"}
        names = {s["name"] for s in view(web)["ended"]}
        assert names == {"name-done", "name-failed", "name-stopped"}


def test_what_had_failed_before_it_was_first_seen_is_no_news(web, send) -> None:
    for _ in range(3):
        send(session(status=None, state="failed"))
        assert states(web) == {}


def test_a_partial_list_takes_nothing_for_gone(web, send, app, clock) -> None:
    send(session(**ASKING), session("s2", **ASKING))
    clock.advance(MINUTE)
    r = TestClient(app).post(
        "/hosts/report",
        json={"sessions": [session("s2")], "partial": True},
        headers={"Authorization": f"Bearer {TOKENS['one']}"},
    )
    assert r.json() == {"sessions": 1, "read": False}
    assert states(web) == {"s1": "question"} and trouble(web)["one"] == "unreadable"


def test_of_two_with_one_id_the_waiting_one_counts(web, send) -> None:
    for pair in ([ASKING, {"status": "idle"}], [{"status": "idle"}, ASKING]):
        send(*(session(**values) for values in pair))
        assert states(web) == {"s1": "question"}


def test_an_ended_entry_does_not_hide_the_conversation_taken_up_again(web, send) -> None:
    send(session())
    open_now = {"status": "busy"}
    for state in ("done", "blocked"):
        gone = {"status": None, "state": state}
        for pair in ([open_now, gone], [gone, open_now]):
            send(*(session(**values) for values in pair))
            assert states(web) == {}


def test_a_long_name_is_cut_after_it_is_written_out(web, send) -> None:
    send(session(name="\u202e" * 200, **ASKING))
    assert len(view(web)["waiting"][0]["name"]) == 60


def test_after_a_restart_silence_is_said_but_counted_anew_for_the_notice(
    db_path, send, clock
) -> None:
    send(session(**ASKING))
    clock.advance(HOUR)
    late = TestClient(create_app(db_path, clock=clock), headers=INTERNAL)

    def host():
        return late.get("/internal/hosts/waiting").json()["hosts"][0]

    seen = host()
    assert seen["trouble"] == "silent" and seen["unknown_since"] > seen["reported_at"]
    clock.advance(10 * MINUTE)
    assert host() == seen


def test_a_host_never_read_in_full_is_unknown_since_its_first_report(web, send, clock) -> None:
    send(unreadable=True)
    first = view(web)["hosts"][0]["unknown_since"]
    clock.advance(HOUR)
    send(unreadable=True)
    host = view(web)["hosts"][0]
    assert (host["trouble"], host["unknown_since"]) == ("unreadable", first)


def test_a_session_that_is_gone_from_the_list_is_gone(web, send) -> None:
    send(session(**ASKING), session("s2", **ASKING))
    send(session("s2", **ASKING))
    assert states(web) == {"s2": "question"}
    send()
    assert states(web) == {}


def test_a_host_changes_its_own_rows_only(web, send) -> None:
    send(session(**ASKING))
    send(session(**ASKING), host="two")
    send(host="two")
    assert [(s["host"], s["id"]) for s in view(web)["waiting"]] == [("one", "s1")]


def test_a_host_that_stops_reporting_is_said_and_its_rows_stay(web, send, clock) -> None:
    assert trouble(web) == {"one": "new", "two": "new"}
    send(session(**ASKING))
    assert trouble(web) == {"one": None, "two": "new"}
    clock.advance(10 * MINUTE - 1)
    assert trouble(web)["one"] is None
    clock.advance(1)
    assert trouble(web)["one"] == "silent"
    assert states(web) == {"s1": "question"}


def test_an_unreadable_list_is_not_an_empty_one(web, send, clock) -> None:
    send(session(**ASKING))
    before = view(web)["hosts"][0]["list_at"]
    clock.advance(MINUTE)
    assert send(unreadable=True) == {"sessions": 0, "read": False}
    host = view(web)["hosts"][0]
    assert (host["trouble"], host["list_at"]) == ("unreadable", before)
    assert states(web) == {"s1": "question"}
    clock.advance(MINUTE)
    send()
    assert trouble(web)["one"] is None and states(web) == {}


def test_unknown_values_keep_what_was_known(web, send, clock) -> None:
    send(session(**ASKING), session("s2"))
    clock.advance(MINUTE)
    assert send(session(status="pondering"), session("s2", **ASKING))["read"] is False
    assert states(web) == {"s1": "question", "s2": "question"}
    assert trouble(web)["one"] == "unreadable"


def test_the_link_is_made_only_from_a_right_id(web, send) -> None:
    send(
        session("a", remote_id="session_01Ab", **ASKING),
        session("b", remote_id="session_x/../../evil", **ASKING),
        session("c", remote_id="https://evil.test/", **ASKING),
        session("d", **ASKING),
    )
    urls = {s["id"]: s["url"] for s in view(web)["waiting"]}
    assert urls == {"a": "https://claude.ai/code/session_01Ab", "b": None, "c": None, "d": None}


def test_a_name_hides_nothing_and_falls_back_to_the_folder(web, send) -> None:
    send(session("a", name="x‮y", **ASKING), session("b", name=None, **ASKING))
    assert [s["name"] for s in view(web)["waiting"]] == ["x⟦U+202E⟧y", "work"]


# --- the way in ---


def test_only_a_host_token_opens_the_way_in(app, web) -> None:
    c = TestClient(app)
    body = {"sessions": []}
    assert c.post("/hosts/report", json=body).status_code == 401
    assert c.post("/hosts/report", json=body, headers=INTERNAL).status_code == 401
    assert web.post("/hosts/report", json=body).status_code == 401
    for path in ("/internal/hosts/waiting", "/internal/items", "/api/hosts/waiting", "/api/items"):
        r = c.get(path, headers={"Authorization": f"Bearer {TOKENS['one']}"})
        assert r.status_code == 401


def test_a_host_cannot_say_it_is_another(app, web) -> None:
    r = TestClient(app).post(
        "/hosts/report",
        json={"host": "two", "sessions": [session(**ASKING)]},
        headers={"Authorization": f"Bearer {TOKENS['one']}"},
    )
    assert r.status_code == 200
    assert view(web)["waiting"][0]["host"] == "one"


def test_limits(send) -> None:
    send(*(session(f"s{i}") for i in range(200)))
    send(*(session(f"s{i}") for i in range(201)), expect=422)
    send(*(session(f"s{i}", unknown="あ" * 1000) for i in range(200)), expect=413)
    send({"id": "../x"}, expect=422)


@pytest.mark.parametrize(
    ("setting", "names"),
    [
        ("", []),
        (f"one={'a' * 32}", ["one"]),
        (f"one={'a' * 31}", []),
        (f"One={'a' * 32}", []),
        (f"one={'a' * 32},one={'b' * 32}", []),
        (f"one={'a' * 32},two={'a' * 32}", []),
        (f"one={INTERNAL_TOKEN},two={'b' * 32}", ["two"]),
        ("nonsense", []),
    ],
)
def test_a_token_that_is_weak_or_shared_opens_nothing(
    db_path, clock, monkeypatch, caplog, setting, names
) -> None:
    monkeypatch.setenv("SAYORI_HOST_TOKENS", setting)
    app = create_app(db_path, clock=clock)
    assert list(app.state.settings.host_tokens) == names
    assert "a" * 31 not in caplog.text and INTERNAL_TOKEN not in caplog.text
    r = TestClient(app).post("/hosts/report", json={"sessions": []})
    assert r.status_code == (401 if names else 503)


def test_a_host_without_a_key_is_no_longer_shown(db_path, clock, send, monkeypatch) -> None:
    send(session(**ASKING))
    monkeypatch.setenv("SAYORI_HOST_TOKENS", f"two={TOKENS['two']}")
    r = TestClient(create_app(db_path, clock=clock)).get(
        "/internal/hosts/waiting", headers=INTERNAL
    )
    assert r.json()["waiting"] == [] and [h["host"] for h in r.json()["hosts"]] == ["two"]


# --- what the phone was told ---


def test_told_is_kept_for_one_wait(app, web, send, clock) -> None:
    runner = TestClient(app, headers=INTERNAL)

    def seen():
        return runner.get("/internal/hosts/waiting").json()["waiting"][0]

    def tell(wait):
        body = {"sessions": [{k: wait[k] for k in ("host", "id", "since")}]}
        assert runner.post("/internal/hosts/told", json=body).status_code == 200

    send(session(**ASKING))
    first = seen()
    assert first["told"] is False
    tell(first)
    clock.advance(MINUTE)
    send(session(**ASKING))
    assert seen()["told"] is True
    send(session())
    clock.advance(MINUTE)
    send(session(**ASKING))
    assert seen()["told"] is False
    tell(first)  # said late, about the wait before
    assert seen()["told"] is False


def test_told_of_a_silent_host_ends_with_the_next_list(app, send, clock) -> None:
    runner = TestClient(app, headers=INTERNAL)

    def host():
        return runner.get("/internal/hosts/waiting").json()["hosts"][0]

    send(session())
    assert (host()["open"], host()["told"]) == (True, False)
    runner.post("/internal/hosts/told", json={"hosts": ["one"]})
    assert host()["told"] is True
    send(unreadable=True)
    assert host()["told"] is True
    send(session(status="idle"))
    assert (host()["open"], host()["told"]) == (False, False)


def test_an_older_file_gets_the_tables(db_path, clock) -> None:
    create_app(db_path, clock=clock)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "INSERT INTO items (kind, state, title, source, body, created_at, updated_at)"
        " VALUES ('notice', 'unread', 'kept', 'manual', '', '2026', '2026');"
        "DROP TABLE waiting_hosts; DROP TABLE waiting_sessions; DROP TABLE session_marks;"
    )
    conn.close()
    create_app(db_path, clock=clock)
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT title FROM items").fetchall() == [("kept",)]
    assert conn.execute("SELECT count(*) FROM waiting_sessions").fetchone() == (0,)
    conn.close()


# --- the state files (section 14)


@pytest.fixture
def give(app):
    c = TestClient(app)

    def _give(states, host="one", expect=200, **more):
        r = c.post(
            "/hosts/report",
            json={"sessions": [], "states": states} | more,
            headers={"Authorization": f"Bearer {TOKENS[host]}"},
        )
        assert r.status_code == expect, r.text

    return _give


def kept(app):
    r = TestClient(app, headers=INTERNAL).get("/internal/hosts/states")
    assert r.status_code == 200
    return {h["host"]: h for h in r.json()["hosts"]}


def test_the_state_files_of_a_host_replace_its_own_only(app, send, give, clock) -> None:
    assert kept(app) == {}
    give([{"name": "a/x", "text": "X"}, {"name": "a/y", "text": "Y"}])
    give([{"name": "a/x", "text": "other"}], host="two", states_partial=True)
    first = kept(app)["one"]["at"]
    clock.advance(MINUTE)
    send(session())  # a report without them changes nothing
    assert kept(app)["one"]["at"] == first
    give(None)  # the host could not read them
    assert kept(app)["one"]["at"] == first
    give([{"name": "a/y", "text": "Y2"}])
    seen = kept(app)
    assert seen["one"]["states"] == [{"name": "a/y", "text": "Y2"}]
    assert seen["one"]["at"] > first and seen["one"]["partial"] is False
    assert seen["two"]["states"] == [{"name": "a/x", "text": "other"}]
    assert seen["two"]["partial"] is True
    give([])
    assert kept(app)["one"]["states"] == []


def test_a_host_that_never_could_read_them_is_known(app, give) -> None:
    give(None)
    assert kept(app)["one"] == {
        "host": "one",
        "at": "1970-01-01T00:00:00+00:00",
        "partial": True,
        "states": [],
    }


def test_the_state_files_are_for_the_runner_only(app, web, give) -> None:
    give([{"name": "a/x", "text": "STATE-MARKER"}])
    key = {"Authorization": f"Bearer {TOKENS['one']}"}
    for client, path, headers in (
        (web, "/internal/hosts/states", {}),
        (TestClient(app), "/internal/hosts/states", key),
        (web, "/api/hosts/states", {}),
        (TestClient(app), "/hosts/states", key),
    ):
        r = client.get(path, headers=headers)
        assert r.status_code in (401, 404), path
    assert "STATE-MARKER" not in web.get("/api/hosts/waiting").text


def test_limits_of_the_state_files(give) -> None:
    give([{"name": f"a/{n}", "text": "あ" * 10_000} for n in range(10)])  # as large as is sent
    give([{"name": "a/x", "text": "x" * 30_001}], expect=422)
    give([{"name": f"a/{n}", "text": "x" * 30_000} for n in range(20)], expect=413)


def test_the_state_files_of_a_host_without_a_key_are_not_given(
    db_path, clock, give, monkeypatch
) -> None:
    give([{"name": "a/x", "text": "X"}])
    monkeypatch.setenv("SAYORI_HOST_TOKENS", f"two={TOKENS['two']}")
    assert kept(create_app(db_path, clock=clock)) == {}


# --- names and putting away (section 15)

SID = "0123abcd-0000-4000-8000-00000000000a"
IDLE = {"status": "idle"}


def lists(web):
    seen = view(web)
    return {k: [s["id"] for s in seen[k]] for k in ("waiting", "ended", "put_away")}


def put_away(web, seen, expect=204, **more):
    wanted = {"host": "one"} | seen | more
    path = f"/api/hosts/{wanted['host']}/sessions/{wanted['id']}/archive"
    assert web.post(path, json={"since": wanted["since"]}).status_code == expect


def name_it(web, name, sid="s1", host="one", expect=204):
    r = web.put(f"/api/hosts/{host}/sessions/{sid}/name", json={"name": name})
    assert r.status_code == expect


def test_an_ended_session_is_put_away_and_taken_back(app, web, send, clock) -> None:
    send(session(), session("s2"))
    send(session(**IDLE), session("s2", **IDLE))
    (one,) = (s for s in view(web)["ended"] if s["id"] == "s1")
    put_away(web, one)
    for _ in range(2):  # the reports go on, and do not bring it back
        assert lists(web) == {"waiting": [], "ended": ["s2"], "put_away": ["s1"]}
        clock.advance(MINUTE)
        send(session(**IDLE), session("s2", **IDLE))
    # The runner still finds it: the digest takes the link of a session from there.
    inside = TestClient(app, headers=INTERNAL).get("/internal/hosts/waiting").json()
    assert {s["id"] for s in inside["ended"]} == {"s1", "s2"}
    assert web.delete("/api/hosts/one/sessions/s1/archive").status_code == 204
    assert set(lists(web)["ended"]) == {"s1", "s2"} and lists(web)["put_away"] == []
    put_away(web, one)
    clock.advance(24 * HOUR)
    assert lists(web) == {"waiting": [], "ended": [], "put_away": []}


@pytest.mark.parametrize("after", [ASKING, {"status": "waiting"}, {"state": "blocked"}])
def test_what_was_put_away_is_shown_when_it_waits(web, send, clock, after) -> None:
    send(session())
    send(session(**IDLE))
    put_away(web, view(web)["ended"][0])
    clock.advance(MINUTE)
    send(session(**({"status": None} | after)))
    assert lists(web) == {"waiting": ["s1"], "ended": [], "put_away": []}


def test_what_was_put_away_is_shown_when_it_ends_again(web, send, clock) -> None:
    send(session())
    send(session(**IDLE))
    put_away(web, view(web)["ended"][0])
    clock.advance(MINUTE)
    send(session())
    clock.advance(MINUTE)
    send(session(**IDLE))
    assert lists(web) == {"waiting": [], "ended": ["s1"], "put_away": []}


def test_only_the_end_that_was_seen_is_put_away(web, send, clock) -> None:
    send(session(**ASKING), session("s2"))
    send(session(**ASKING), session("s2", **IDLE))
    seen = view(web)
    put_away(web, seen["waiting"][0], expect=409)  # a wait never is
    old = seen["ended"][0]
    clock.advance(MINUTE)
    send(session(**ASKING), session("s2", **ASKING))
    put_away(web, old, expect=409)  # it began to wait before the press
    put_away(web, old, id="gone", expect=409)
    put_away(web, old, host="three", expect=404)
    assert lists(web)["waiting"] == ["s1", "s2"]


def test_it_is_put_away_on_its_own_host_and_while_the_host_is_silent(web, send, clock) -> None:
    for host in ("one", "two"):
        send(session(), host=host)
        send(session(**IDLE), host=host)
    clock.advance(HOUR)
    assert trouble(web)["one"] == "silent"
    put_away(web, view(web)["ended"][0], host="one")
    seen = view(web)
    assert [s["host"] for s in seen["ended"]] == ["two"]
    assert [s["host"] for s in seen["put_away"]] == ["one"]


def test_the_name_the_owner_gives_wins_and_stays(app, web, send, clock) -> None:
    send(session(name="work-d7", **ASKING))
    name_it(web, "  家計簿の\n直し ")
    for values in (ASKING, {}, IDLE):  # also when the row is written anew
        clock.advance(MINUTE)
        send(session(name="work-d7", **values))
    send()  # the host was restarted, and the session was taken up again
    send(session(name="work-e1", **ASKING))
    (seen,) = view(web)["waiting"]
    assert (seen["name"], seen["given"], seen["about"]) == ("家計簿の 直し", True, None)
    inside = TestClient(app, headers=INTERNAL).get("/internal/hosts/waiting").json()
    assert inside["waiting"][0]["name"] == "家計簿の 直し"  # what the phone says
    name_it(web, " ")
    (seen,) = view(web)["waiting"]
    assert (seen["name"], seen["given"]) == ("work-e1", False)


def test_a_name_and_an_end_are_kept_apart(web, send) -> None:
    send(session())
    send(session(**IDLE))
    name_it(web, "A")
    put_away(web, view(web)["ended"][0])
    name_it(web, "B")
    assert [s["name"] for s in view(web)["put_away"]] == ["B"]
    assert web.delete("/api/hosts/one/sessions/s1/archive").status_code == 204
    assert [s["name"] for s in view(web)["ended"]] == ["B"]


def test_limits_of_a_name(web, send) -> None:
    send(session(**ASKING))
    name_it(web, "x" * 61, expect=422)
    name_it(web, "x", sid="gone", expect=404)
    name_it(web, "x", host="three", expect=404)
    name_it(web, "x\u202ey")
    assert view(web)["waiting"][0]["name"] == "x⟦U+202E⟧y"


def test_only_the_owner_names_and_puts_away(app, web, send) -> None:
    send(session())
    send(session(**IDLE))
    since = view(web)["ended"][0]["since"]
    for client in (
        TestClient(app, headers=BROWSER),  # not logged in
        TestClient(app, headers={"Authorization": f"Bearer {TOKENS['one']}"}),
        TestClient(app, headers=INTERNAL),
    ):
        path = "/api/hosts/one/sessions/s1"
        assert client.post(f"{path}/archive", json={"since": since}).status_code in (401, 403)
        assert client.delete(f"{path}/archive").status_code in (401, 403)
        assert client.put(f"{path}/name", json={"name": "x"}).status_code in (401, 403)
    (seen,) = view(web)["ended"]
    assert seen["given"] is False


def state_file(clock, step="A か B かを決める", sid=SID, ago=0, by="（work-d7・haiku 要約）"):
    at = datetime.fromtimestamp(clock() - ago, UTC).isoformat()
    return (
        "---\nschema: claude-handoff.status/1\n"
        f'updated_at: {at}\nupdated_by: {sid}{by}\nstate: waiting_human\nnext_action: "{step}"\n'
        "---\n## 状況\nnext_action: 本文\nBODY-MARKER\n"
    )


def about(web):
    return {s["id"]: s["about"] for s in view(web)["waiting"]}


@pytest.mark.parametrize(
    ("name", "topic", "said"),
    [
        ("work-d7", "inbox-muse", "inbox-muse"),
        ("Work-07", "inbox-muse", "inbox-muse"),
        (None, "inbox-muse", "inbox-muse"),  # the folder stands for the name
        ("work-d7", "work-d7", "A か B かを決める"),  # made from the name of the session
        ("work-d7", "work-3f", "A か B かを決める"),  # of the one it took the work over from
        ("work-d7", "session-0123abcd", "A か B かを決める"),
        ("家計簿", "inbox-muse", None),
        ("work-log", "inbox-muse", None),
        ("workshop", "inbox-muse", None),
    ],
)
def test_a_name_that_tells_nothing_gets_what_is_worked_on(
    app, web, send, give, clock, name, topic, said
) -> None:
    give([{"name": f"key/{topic}", "text": state_file(clock)}])
    send(session(SID, name=name, **ASKING))
    (seen,) = view(web)["waiting"]
    assert (seen["about"], seen["name"]) == (said, name or "work")
    assert "BODY-MARKER" not in web.get("/api/hosts/waiting").text
    # The runner, and so the phone, gets the name only.
    inside = TestClient(app, headers=INTERNAL).get("/internal/hosts/waiting").json()
    assert "about" not in inside["waiting"][0]
    assert inside["waiting"][0]["name"] == (name or "work")


def test_the_newest_state_file_of_the_same_host_counts(web, send, give, clock) -> None:
    other = SID[:-1] + "b"
    give(
        [
            {"name": "k/work-d7", "text": state_file(clock, "新しい")},
            {"name": "k/work-d8", "text": state_file(clock, "古い", ago=HOUR)},
            {"name": "k/work-d9", "text": state_file(clock, "x" * 200, sid=other)},
        ]
    )
    give([{"name": "k/topic", "text": state_file(clock)}], host="two")
    send(
        session(SID, name="work-d7", **ASKING),
        session(other, name="work-d9", **ASKING),
        session("s1", name="work-aa", **ASKING),
    )
    assert about(web) == {SID: "新しい", other: "x" * 39 + "…", "s1": None}
    clock.advance(HOUR)  # the host sends them no more
    send(session(SID, name="work-d7", **ASKING))
    assert about(web) == {SID: None}


@pytest.mark.parametrize(
    "text",
    ["", "---\n", "---\n---\n", "---\nupdated_by: " + SID + "\n---\n",
     "---\nupdated_at: 昨日\nupdated_by: " + SID + "\nnext_action: x\n---\n",
     "---\nupdated_at: 2027-01-01T00:00:00\nupdated_by: " + SID + "\nnext_action: x\n---\n"],
)  # fmt: skip
def test_a_broken_state_file_says_nothing(web, send, give, text) -> None:
    give([{"name": "k/work-d7", "text": text}])
    send(session(SID, name="work-d7", **ASKING))
    assert about(web) == {SID: None}


def test_an_empty_step_says_nothing(web, send, give, clock) -> None:
    for step in ("", "null", "\u202e"):
        give([{"name": "k/work-d7", "text": state_file(clock, step)}])
        send(session(SID, name="work-d7", **ASKING))
        assert about(web) == {SID: "⟦U+202E⟧" if step == "\u202e" else None}
