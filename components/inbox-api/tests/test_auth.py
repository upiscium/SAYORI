import logging
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import BROWSER, INTERNAL, INTERNAL_TOKEN, ORIGIN, PASSPHRASE
from fastapi.testclient import TestClient

from sayori_inbox import sessions
from sayori_inbox.app import create_app
from sayori_inbox.passphrase import hash_passphrase, verify_passphrase

ROOT = Path(__file__).parent.parent
DAY = 24 * 60 * 60
NOTICE = {"kind": "notice", "title": "t", "source": "manual", "body": "b"}
APPROVAL = {"kind": "approval", "title": "t", "source": "manual", "body": "b", "draft": "v1"}


def login(c, passphrase=PASSPHRASE, headers=BROWSER):
    return c.post("/api/session", json={"passphrase": passphrase}, headers=headers)


def dump(db_path):
    """Every value of every table, as text."""
    c = sqlite3.connect(db_path)
    try:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {t: repr(c.execute(f"SELECT * FROM {t}").fetchall()) for t in tables}  # noqa: S608
    finally:
        c.close()


# --- login and the cookie


def test_login_sets_cookie_attributes(anon):
    r = login(anon)
    assert r.status_code == 204
    cookie = r.headers["set-cookie"]
    attrs = [a.strip().lower() for a in cookie.split(";")]
    assert attrs[0].startswith(f"{sessions.COOKIE_NAME}=")
    assert "httponly" in attrs and "samesite=strict" in attrs and "path=/" in attrs
    assert f"max-age={90 * DAY}" in attrs
    assert "secure" not in attrs
    assert len(anon.cookies[sessions.COOKIE_NAME]) >= 43  # token_urlsafe(32)
    assert anon.get("/api/items").status_code == 200


def test_cookie_secure_only_when_enabled(db_path, monkeypatch):
    def attrs():
        r = login(TestClient(create_app(db_path)))
        assert r.status_code == 204
        return [a.strip().lower() for a in r.headers["set-cookie"].split(";")]

    assert "secure" not in attrs()
    monkeypatch.setenv("SAYORI_INBOX_COOKIE_SECURE", "false")
    assert "secure" not in attrs()
    monkeypatch.setenv("SAYORI_INBOX_COOKIE_SECURE", "true")
    assert "secure" in attrs()


def test_wrong_passphrase_is_401_without_cookie(anon):
    r = login(anon, "wrong")
    assert r.status_code == 401
    assert "set-cookie" not in r.headers
    assert anon.get("/api/items").status_code == 401


def test_each_login_gets_a_different_value(anon):
    values = set()
    for _ in range(3):
        assert login(anon).status_code == 204
        values.add(anon.cookies[sessions.COOKIE_NAME])
    assert len(values) == 3


@pytest.mark.parametrize("body", [{}, {"passphrase": 1}, {"passphrase": PASSPHRASE, "x": 1}, []])
def test_malformed_login_is_422(anon, body):
    r = anon.post("/api/session", json=body, headers=BROWSER)
    assert r.status_code == 422
    assert PASSPHRASE not in r.text


# --- protection of /api/*


def test_api_without_session_is_401(anon):
    assert anon.get("/api/items").status_code == 401
    assert anon.get("/api/items/1").status_code == 401
    assert anon.get("/api/nothing-here").status_code == 401
    assert anon.post("/api/items/1/read", headers=BROWSER).status_code == 401
    assert anon.delete("/api/session", headers=BROWSER).status_code == 401
    anon.cookies.set(sessions.COOKIE_NAME, "made-up-value")
    assert anon.get("/api/items").status_code == 401
    assert anon.get("/healthz").status_code == 200


def test_expired_session_is_401(anon, clock):
    assert login(anon).status_code == 204
    clock.advance(90 * DAY - 1)
    assert anon.get("/api/items").status_code == 200
    clock.advance(1)
    assert anon.get("/api/items").status_code == 401


def test_logout_invalidates_only_that_session(db_path, clock):
    app = create_app(db_path, clock=clock)
    a, b = TestClient(app), TestClient(app)
    assert login(a).status_code == 204 and login(b).status_code == 204
    value = a.cookies[sessions.COOKIE_NAME]
    r = a.delete("/api/session", headers=BROWSER)
    assert r.status_code == 204
    assert a.get("/api/items").status_code == 401
    # The old value is dead on the server, not only removed from the browser.
    a.cookies.set(sessions.COOKIE_NAME, value)
    assert a.get("/api/items").status_code == 401
    assert b.get("/api/items").status_code == 200


# --- what the database holds


def test_db_has_no_session_value_and_no_passphrase(client, db_path):
    value = client.cookies[sessions.COOKIE_NAME]
    tables = dump(db_path)
    assert "sessions" in tables and tables["sessions"] != "[]"
    for text in tables.values():
        assert value not in text
        assert PASSPHRASE not in text
    c = sqlite3.connect(db_path)
    (stored,) = c.execute("SELECT token_hash FROM sessions").fetchone()
    c.close()
    assert stored == sessions._digest(value) and re.fullmatch(r"[0-9a-f]{64}", stored)


# --- Origin


@pytest.mark.parametrize(
    "origin", [None, "http://evil.test", "null", ORIGIN + ".evil.test", "https://inbox.test"]
)
def test_mutations_need_allowed_origin(db_path, clock, origin):
    app = create_app(db_path, clock=clock)
    c = TestClient(app, headers=INTERNAL)
    assert login(c).status_code == 204
    n = c.post("/internal/items", json=NOTICE).json()["id"]
    a = c.post("/internal/items", json=APPROVAL).json()["id"]
    r = c.post("/internal/items", json=APPROVAL | {"dedupe_key": "r"}).json()["id"]
    c.post(f"/api/items/{r}/returns", json={"base_version": 1, "instruction": "x"}, headers=BROWSER)
    before = dump(db_path)
    h = {} if origin is None else {"Origin": origin}
    reqs = [
        c.post(f"/api/items/{n}/read", headers=h),
        c.put(f"/api/items/{a}/draft", json={"base_version": 1, "body": "z"}, headers=h),
        c.post(f"/api/items/{a}/returns", json={"base_version": 1, "instruction": "z"}, headers=h),
        c.delete(f"/api/items/{r}/returns/current", headers=h),
        c.post(f"/api/items/{a}/go", json={"base_version": 1}, headers=h),
        c.post(f"/api/items/{a}/close", headers=h),
        c.delete("/api/session", headers=h),
        c.post("/api/session", json={"passphrase": PASSPHRASE}, headers=h),
    ]
    assert [x.status_code for x in reqs] == [403] * len(reqs)
    assert dump(db_path) == before
    assert c.get("/api/items").status_code == 200  # reads need no Origin; session still valid
    # The same requests pass with an allowed Origin.
    assert c.post(f"/api/items/{n}/read", headers=BROWSER).status_code == 200
    assert (
        c.post(f"/api/items/{a}/go", json={"base_version": 1}, headers=BROWSER).status_code == 200
    )
    assert dump(db_path) != before


def test_no_allowed_origins_closes_mutations(db_path, monkeypatch):
    monkeypatch.delenv("SAYORI_INBOX_ALLOWED_ORIGINS")
    assert login(TestClient(create_app(db_path))).status_code == 403


def test_second_listed_origin_is_allowed(anon):
    assert login(anon, headers={"Origin": "http://other.test"}).status_code == 204


# --- limit on failed logins


def test_five_failures_block_for_15_minutes(anon, clock):
    for _ in range(4):
        assert login(anon, "wrong").status_code == 401
    assert login(anon).status_code == 204  # success resets the count
    for _ in range(5):
        assert login(anon, "wrong").status_code == 401
    r = login(anon)
    assert r.status_code == 429 and "set-cookie" not in r.headers
    assert login(anon, "wrong").status_code == 429
    clock.advance(15 * 60 - 1)
    assert login(anon).status_code == 429  # attempts while blocked did not extend the block
    clock.advance(1)
    assert login(anon).status_code == 204
    # After the block the count starts again from zero.
    for _ in range(4):
        assert login(anon, "wrong").status_code == 401
    assert login(anon).status_code == 204


def test_block_is_per_source(db_path, clock):
    app = create_app(db_path, clock=clock)
    one = TestClient(app, client=("10.0.0.1", 50000))
    two = TestClient(app, client=("10.0.0.2", 50000))
    for _ in range(5):
        assert login(one, "wrong").status_code == 401
    assert login(one).status_code == 429
    assert login(two).status_code == 204


# --- /internal/*


def test_internal_needs_the_key(anon, db_path):
    before = dump(db_path)
    for headers in (
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Bearer " + INTERNAL_TOKEN + "x"},
        {"Authorization": "Bearer "},
        {"Authorization": INTERNAL_TOKEN},
        {"Authorization": "Basic " + INTERNAL_TOKEN},
        {"Authorization": "Bearer ключ".encode()},
    ):
        assert anon.post("/internal/items", json=NOTICE, headers=headers).status_code == 401
        assert anon.get("/internal/items", headers=headers).status_code == 401
        assert anon.get("/internal/returns", headers=headers).status_code == 401
        assert anon.post("/internal/items/1/sent", headers=headers).status_code == 401
        assert anon.get("/internal/items/by-key/k", headers=headers).status_code == 401
        assert anon.post("/internal/items/1/notified", headers=headers).status_code == 401
        assert anon.get("/internal/items/latest?key_prefix=k", headers=headers).status_code == 401
        assert anon.get("/internal/items/latest", headers=headers).status_code == 401
        assert (
            anon.post("/internal/items/1/comments", json={"body": "c"}, headers=headers).status_code
            == 401
        )
        assert anon.get("/internal/nothing-here", headers=headers).status_code == 401
    assert dump(db_path) == before
    assert anon.post("/internal/items", json=NOTICE, headers=INTERNAL).status_code == 201


def test_session_does_not_open_internal(anon):
    assert login(anon).status_code == 204
    assert anon.post("/internal/items", json=NOTICE, headers=BROWSER).status_code == 401
    # ... and the key does not open /api/*.
    assert TestClient(anon.app, headers=INTERNAL).get("/api/items").status_code == 401


@pytest.mark.parametrize("value", [None, "", "  "])
def test_internal_is_503_without_configured_key(db_path, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SAYORI_INBOX_INTERNAL_TOKEN")
    else:
        monkeypatch.setenv("SAYORI_INBOX_INTERNAL_TOKEN", value)
    c = TestClient(create_app(db_path))
    for headers in ({}, INTERNAL, {"Authorization": "Bearer "}, {"Authorization": "Bearer"}):
        assert c.post("/internal/items", json=NOTICE, headers=headers).status_code == 503
        assert c.get("/internal/items", headers=headers).status_code == 503
        assert c.get("/internal/returns", headers=headers).status_code == 503
    assert dump(db_path)["items"] == "[]"


# --- missing passphrase hash


@pytest.mark.parametrize("value", [None, "", "not-a-hash"])
def test_missing_hash_login_503_api_401(db_path, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SAYORI_INBOX_PASSPHRASE_HASH")
    else:
        monkeypatch.setenv("SAYORI_INBOX_PASSPHRASE_HASH", value)
    c = TestClient(create_app(db_path))
    for p in (PASSPHRASE, "", "not-a-hash"):
        r = login(c, p)
        assert r.status_code == 503 and "set-cookie" not in r.headers
    assert c.get("/api/items").status_code == 401
    assert c.post("/api/items/1/read", headers=BROWSER).status_code == 401


# --- the hash command


def test_cli_hash_allows_login(db_path, monkeypatch):
    secret = "cli passphrase ✓ 合言葉"
    p = subprocess.run(
        [sys.executable, "-m", "sayori_inbox.passphrase"],
        input=secret + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    lines = p.stdout.splitlines()
    assert len(lines) == 1 and lines[0].startswith("scrypt:")
    assert secret not in p.stdout and secret not in p.stderr
    monkeypatch.setenv("SAYORI_INBOX_PASSPHRASE_HASH", lines[0])
    c = TestClient(create_app(db_path))
    assert login(c, "wrong").status_code == 401
    assert login(c, PASSPHRASE).status_code == 401
    assert login(c, secret).status_code == 204
    assert c.get("/api/items").status_code == 200


def test_cli_rejects_empty_passphrase():
    p = subprocess.run(
        [sys.executable, "-m", "sayori_inbox.passphrase"], input=b"\n", capture_output=True
    )
    assert p.returncode != 0 and p.stdout == b""


def test_hash_is_salted():
    a, b = hash_passphrase("x", n=2**4), hash_passphrase("x", n=2**4)
    assert a != b and verify_passphrase("x", a) and verify_passphrase("x", b)
    assert not verify_passphrase("y", a)


# --- secrets stay out of logs and responses


def test_secrets_not_in_logs_or_responses(db_path, clock, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    c = TestClient(create_app(db_path, clock=clock))
    wrong = "WRONG-PASSPHRASE-MARKER"
    responses = [
        login(c, wrong),
        c.post("/api/session", json={"passphrase": PASSPHRASE, "x": 1}, headers=BROWSER),
        c.post("/api/session", json={"passphrase": [wrong]}, headers=BROWSER),
        c.post("/api/session", content='{"passphrase": "' + wrong, headers=BROWSER),
        login(c, PASSPHRASE, headers={}),
        login(c),
    ]
    value = c.cookies[sessions.COOKIE_NAME]
    responses += [
        c.get("/api/items"),
        c.post("/api/items/1/read"),
        c.post(
            "/internal/items", json=NOTICE, headers={"Authorization": "Bearer WRONG-KEY-MARKER"}
        ),
        c.post("/internal/items", json=NOTICE, headers=INTERNAL),
        c.get("/internal/items", headers=INTERNAL),
        c.delete("/api/session", headers=BROWSER),
        c.get("/api/items"),
    ]
    for _ in range(6):
        responses.append(login(c, wrong))
    assert responses[-1].status_code == 429
    out, err = capfd.readouterr()
    for secret in (PASSPHRASE, wrong, value, INTERNAL_TOKEN, "WRONG-KEY-MARKER"):
        assert secret not in caplog.text
        assert secret not in out and secret not in err
        for r in responses:
            assert secret not in r.text
    assert "login failed" in caplog.text  # the log is really being captured


# --- README


def test_readme_env_vars_match_implementation():
    pattern = r"SAYORI_INBOX_[A-Z0-9_]+"
    src = "".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "src" / "sayori_inbox").glob("*.py")
    )
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    used = set(re.findall(pattern, src))
    assert set(re.findall(pattern, readme)) == used
    assert {
        "SAYORI_INBOX_PASSPHRASE_HASH",
        "SAYORI_INBOX_COOKIE_SECURE",
        "SAYORI_INBOX_ALLOWED_ORIGINS",
        "SAYORI_INBOX_INTERNAL_TOKEN",
        "SAYORI_INBOX_DB",
    } == used
    assert "python -m sayori_inbox.passphrase" in readme
