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
from sayori_inbox.db import held_open, transaction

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


def test_a_copy_is_one_file_that_can_be_looked_at(client, db_path, tmp_path):
    add(client, "before")
    with held_open(db_path):
        copy = take(Path(db_path))
    box = tmp_path / "box"
    box.mkdir()
    (box / "copy").write_bytes(copy)
    db = sqlite3.connect(f"{(box / 'copy').as_uri()}?mode=ro", uri=True)
    assert db.execute("SELECT count(*) FROM items").fetchone() == (1,)
    assert [p.name for p in box.iterdir()] == ["copy"]
    db.close()


def test_what_is_only_in_the_log_is_copied_and_kept(client, db_path, tmp_path):
    """The inbox was killed: what was answered for last is in the log, not in the file."""
    add(client, "before")
    left = tmp_path / "left"
    left.mkdir()
    with held_open(db_path):
        add(client, "last")
        for end in ("", "-wal"):
            shutil.copy(db_path + end, left / f"t.sqlite3{end}")
    path = left / "t.sqlite3"
    assert (left / "t.sqlite3-wal").stat().st_size > 0
    copy = take(path)
    _, kept = restore(copy, path, NOW)
    assert sorted(p.name for p in left.iterdir()) == ["t.sqlite3", kept.name]
    for file in (path, kept):
        db = sqlite3.connect(file)
        assert db.execute("SELECT count(*) FROM items").fetchone() == (2,)
        db.close()


@pytest.mark.parametrize("mode", ["DELETE", "WAL"])
def test_a_write_that_was_cut_off_reaches_neither_database(client, db_path, tmp_path, mode):
    add(client, "before")
    copy = take(Path(db_path))
    add(client, "after")
    # The files as a power cut in the middle of a large write leaves them.
    cut = tmp_path / "cut"
    cut.mkdir()
    side = {"DELETE": "-journal", "WAL": "-wal"}[mode]
    db = sqlite3.connect(db_path, isolation_level=None)
    assert db.execute(f"PRAGMA journal_mode = {mode}").fetchone() == (mode.lower(),)
    db.execute("PRAGMA cache_size = 1")
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE items SET body = 'half'")
    db.execute("CREATE TABLE filler (x)")
    db.executemany("INSERT INTO filler VALUES (?)", [("x" * 5000,)] * 200)
    for end in ("", side):
        shutil.copy(db_path + end, cut / f"t.sqlite3{end}")
    db.execute("ROLLBACK")
    db.close()
    path = cut / "t.sqlite3"
    assert (cut / f"t.sqlite3{side}").stat().st_size > 1000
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
    for end in ("-journal", "-wal", "-shm"):
        Path(db_path + end).write_bytes(b"left behind")
    _, kept = restore(copy, Path(db_path), NOW)
    assert not [p.name for p in Path(db_path).parent.glob("t.sqlite3-*")]
    assert kept.read_bytes() == b"damaged" * 2000
    assert titles(client) == {"before"}


def test_the_log_of_a_damaged_database_is_not_read_into_the_new_one(client, db_path, tmp_path):
    left = tmp_path / "left"
    left.mkdir()
    path = left / "t.sqlite3"
    add(client, "before")
    copy = take(Path(db_path))
    with held_open(db_path):
        add(client, "last")
        shutil.copy(db_path + "-wal", left / "t.sqlite3-wal")
    log = (left / "t.sqlite3-wal").read_bytes()
    path.write_bytes(b"damaged" * 2000)
    _, kept = restore(copy, path, NOW)
    assert not [p.name for p in left.glob("t.sqlite3-*")]
    assert kept.with_name(kept.name + "-wal").read_bytes() == log
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("SELECT count(*) FROM items").fetchone() == (1,)
    db.close()


@pytest.mark.parametrize("at", [18, 47])
def test_a_database_with_a_damaged_head_can_be_replaced(client, db_path, tmp_path, at):
    """SQLite calls these a failure to operate, not a damaged file."""
    add(client, "before")
    copy = take(Path(db_path))
    path = tmp_path / "head.sqlite3"
    path.write_bytes(copy[:at] + b"\xff" + copy[at + 1 :])
    items, kept = restore(copy, path, NOW)
    assert (items, kept.read_bytes()[at]) == (1, 0xFF)


def test_a_schema_that_is_no_text_can_be_replaced(client, db_path, tmp_path):
    copy = take(Path(db_path))
    path = tmp_path / "schema.sqlite3"
    path.write_bytes(copy.replace(b"CREATE TABLE items", b"CREATE TABL\xff items"))
    assert restore(copy, path, NOW)[0] == 0


def test_a_disk_that_cannot_be_written_changes_nothing(client, db_path, tmp_path):
    """The log cannot be brought into the file (here: no file may grow). Both stay as they are."""
    left = tmp_path / "left"
    left.mkdir()
    copy = take(Path(db_path))
    with held_open(db_path):
        for n in range(20):
            add(client, f"{n}-" + "x" * 90)
        for end in ("", "-wal"):
            shutil.copy(db_path + end, left / f"t.sqlite3{end}")
    path = left / "t.sqlite3"
    code = (
        "import resource, signal, sys; from pathlib import Path;"
        "from datetime import datetime, UTC;"
        "from sayori_inbox import backup;"
        "signal.signal(signal.SIGXFSZ, signal.SIG_IGN);"
        "size = int(sys.argv[2]); real = backup._settle\n"
        "def settle(p): resource.setrlimit(resource.RLIMIT_FSIZE, (size, size)); real(p)\n"
        "backup._settle = settle\n"
        "try: backup.restore(sys.stdin.buffer.read(), Path(sys.argv[1]), datetime.now(UTC))\n"
        "except backup.BackupError as exc: print(exc)"
    )
    command = [sys.executable, "-c", code, str(path), str(path.stat().st_size // 2)]
    done = subprocess.run(command, input=copy, capture_output=True)
    assert b"cannot be written" in done.stdout, done
    assert not list(left.glob("*.before-*"))
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert db.execute("SELECT count(*) FROM items").fetchone() == (20,)
    db.close()


def test_a_database_in_use_is_not_replaced(client, db_path, monkeypatch):
    add(client, "before")
    copy = take(Path(db_path))
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0.1}))
    for use in (transaction, held_open):  # in the middle of a write; running, and quiet
        with use(db_path), pytest.raises(BackupError, match="still running"):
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
