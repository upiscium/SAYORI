"""Taking a copy of the database while it is used, and putting one back (docs/backup/DESIGN.md)."""

import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sayori_inbox.backup import BackupError, restore, take
from sayori_inbox.db import transaction

NOW = datetime(2026, 12, 27, 14, 30, tzinfo=UTC)


def add(client, name):
    body = {"kind": "notice", "title": name, "source": "manual", "body": "本文", "dedupe_key": name}
    assert client.post("/internal/items", json=body).status_code in (200, 201)


def titles(client):
    return {i["title"] for i in client.get("/api/items").json()["items"]}


def test_what_came_after_the_copy_is_gone_and_the_rest_is_back(client, db_path):
    add(client, "before")
    copy = take(Path(db_path))
    add(client, "after")
    items, kept = restore(copy, Path(db_path), NOW)
    assert items == 1
    assert titles(client) == {"before"}  # the same login still works: sessions are in the copy
    # And back again: what was replaced can be read with the same command.
    assert kept.name == "t.sqlite3.before-20261227T143000Z"
    restore(take(kept), Path(db_path), NOW.replace(minute=31))
    assert titles(client) == {"before", "after"}


def test_a_copy_taken_during_writes_is_whole(client, db_path):
    """Every write adds two rows that belong together. No copy may hold one of a pair."""
    with transaction(db_path) as db:
        db.execute("CREATE TABLE pairs (n INTEGER, side TEXT, filler TEXT)")
    stop = threading.Event()

    def write():
        n = 0
        while not stop.is_set():
            n += 1
            with transaction(db_path) as db:
                for side in "ab":
                    db.execute("INSERT INTO pairs VALUES (?, ?, ?)", (n, side, "x" * 5000))

    writer = threading.Thread(target=write)
    writer.start()
    try:
        copies = [take(Path(db_path)) for _ in range(20)]
    finally:
        stop.set()
        writer.join()
    for copy in copies:
        db = sqlite3.connect(":memory:")
        db.deserialize(copy)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        odd = "SELECT count(*) FROM (SELECT n FROM pairs GROUP BY n HAVING count(*) != 2)"
        assert db.execute(odd).fetchone() == (0,)
        db.close()


@pytest.mark.parametrize("what", ["empty", "text", "cut", "other"])
def test_a_copy_that_cannot_be_used_changes_nothing(client, db_path, what):
    add(client, "before")
    good = take(Path(db_path))
    other = sqlite3.connect(":memory:")
    other.execute("CREATE TABLE elsewhere (n)")
    data = {"empty": b"", "text": b"x" * 9000, "cut": good[: len(good) // 2]}
    data["other"] = other.serialize()
    with pytest.raises(BackupError):
        restore(data[what], Path(db_path), NOW)
    assert titles(client) == {"before"}
    assert sorted(p.name for p in Path(db_path).parent.iterdir()) == ["t.sqlite3"]


def test_a_write_that_was_cut_off_reaches_neither_database(client, db_path, tmp_path):
    add(client, "before")
    copy = take(Path(db_path))
    add(client, "after")
    # The files as a power cut in the middle of a large write leaves them.
    cut = tmp_path / "cut"
    cut.mkdir()
    db = sqlite3.connect(db_path, isolation_level=None)
    db.execute("PRAGMA cache_size = 1")
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE items SET body = 'half'")
    db.execute("CREATE TABLE filler (x)")
    db.executemany("INSERT INTO filler VALUES (?)", [("x" * 5000,)] * 200)
    for end in ("", "-journal"):
        shutil.copy(db_path + end, cut / f"t.sqlite3{end}")
    db.execute("ROLLBACK")
    db.close()
    path = cut / "t.sqlite3"
    assert (cut / "t.sqlite3-journal").stat().st_size > 1000
    _, kept = restore(copy, path, NOW)
    assert sorted(p.name for p in cut.iterdir()) == ["t.sqlite3", kept.name]
    for file, count in ((path, 1), (kept, 2)):
        db = sqlite3.connect(file)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        rows = db.execute("SELECT count(*), sum(body = 'half') FROM items").fetchone()
        assert rows == (count, 0)
        db.close()


def test_a_damaged_database_can_be_replaced_and_is_kept(client, db_path):
    add(client, "before")
    copy = take(Path(db_path))
    Path(db_path).write_bytes(b"damaged" * 2000)
    Path(db_path + "-journal").write_bytes(b"left behind")
    _, kept = restore(copy, Path(db_path), NOW)
    assert not Path(db_path + "-journal").exists()
    assert kept.read_bytes() == b"damaged" * 2000
    assert titles(client) == {"before"}


def test_a_database_in_use_is_not_replaced(client, db_path, monkeypatch):
    add(client, "before")
    copy = take(Path(db_path))
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0.1}))
    with transaction(db_path), pytest.raises(BackupError, match="still running"):
        restore(copy, Path(db_path), NOW)
    assert titles(client) == {"before"}


def test_a_missing_database_can_be_restored_but_not_copied(client, db_path):
    add(client, "before")
    copy = take(Path(db_path))
    Path(db_path).unlink()
    with pytest.raises(BackupError):
        take(Path(db_path))
    assert not Path(db_path).exists()  # looking did not make an empty one
    assert restore(copy, Path(db_path), NOW) == (1, None)
    assert titles(client) == {"before"}


def test_command_line(client, db_path):
    add(client, "before")

    def run(*argv, data=b""):
        env = {**os.environ, "SAYORI_INBOX_DB": db_path}
        command = [sys.executable, "-m", "sayori_inbox.backup", *argv]
        return subprocess.run(command, input=data, env=env, capture_output=True)

    taken = run("take")
    assert taken.returncode == 0 and taken.stdout.startswith(b"SQLite format 3\0")
    done = run("restore", data=taken.stdout)
    assert done.returncode == 0 and b"restored: 1 items" in done.stdout
    refused = run("restore", data=b"broken" * 2000)
    assert refused.returncode == 1 and b"Traceback" not in refused.stderr
    assert run("take", "/nowhere").returncode == 1
    assert run().returncode == 2
    assert titles(client) == {"before"}
