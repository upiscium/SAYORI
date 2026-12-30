"""A copy of the database, and the way back (docs/backup/DESIGN.md).

`python -m sayori_inbox.backup take [FILE]` writes a consistent copy to standard output; the inbox
may be in use. `python -m sayori_inbox.backup restore` reads a copy from standard input and puts it
in place of the database; stop the inbox first. The database it replaces is kept beside it.

Both run inside the inbox-api image, so the host needs nothing but Docker.
"""

import os
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .db import DB_ENV, DEFAULT_DB_PATH


class BackupError(Exception):
    """The copy cannot be made or used. The text never carries what is in the database."""


def take(path: Path) -> bytes:
    """SQLite's own backup API: a plain copy of a file in use can be half of a write."""
    if not path.is_file():
        raise BackupError("no database")  # connecting would make an empty one
    with (
        closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=rw", uri=True, timeout=30)) as db,
        closing(sqlite3.connect(":memory:")) as copy,
    ):
        db.backup(copy)
        check(copy)
        data = copy.serialize()
    # The copy says of itself that it has a write-ahead log beside it (bytes 18 and 19 of the
    # file format). It has none: without this, looking at it would leave two files next to it.
    return data[:18] + b"\1\1" + data[20:] if data[18:20] == b"\2\2" else data


def check(db: sqlite3.Connection) -> int:
    """Return how many items it has, or raise: damaged, or not a database of the inbox."""
    try:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise BackupError("damaged")
        return db.execute("SELECT count(*) FROM items").fetchone()[0]
    except sqlite3.Error as exc:
        raise BackupError(f"not usable ({type(exc).__name__})") from None


def _settle(path: Path) -> None:
    """Let SQLite finish what a write that was cut off left in the journal, and bring in what is
    still in the write-ahead log, so that the file alone is the whole database. That takes the
    file for itself: with the inbox still running it fails. One too damaged is kept as it is."""
    try:
        with closing(sqlite3.connect(path, isolation_level=None, timeout=30)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ROLLBACK")
            db.execute("PRAGMA journal_mode = DELETE")  # the inbox sets WAL again when it starts
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc):
            raise BackupError("the inbox is still running") from None
        log = path.with_name(path.name + "-wal")
        if log.exists() and log.stat().st_size:
            # The disk is full, or fails. The file may be half written now, and is whole only
            # with its log: they must not be parted.
            raise BackupError("the database there cannot be written (is the disk full?)") from None
    except (sqlite3.DatabaseError, UnicodeDecodeError):  # the second: from a damaged schema
        pass


def restore(data: bytes, path: Path, now: datetime) -> tuple[int, Path | None]:
    """Put `data` in place of the database at `path`. Returns the number of items, and where
    the database it replaced is now. Nothing is touched unless `data` can be used."""
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    try:
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        with closing(sqlite3.connect(new)) as db:
            items = check(db)
        kept = None
        if path.exists():
            _settle(path)
            kept = path.with_name(f"{path.name}.before-{now.astimezone(UTC):%Y%m%dT%H%M%SZ}")
            if kept.exists():
                raise BackupError("restored a moment ago; try again")
            # A second name for the same file, so that there is a database at `path` all the time:
            # the inbox would start with an empty one.
            kept.hardlink_to(path)
            # A journal that is still there goes with it: it would be played into the new database.
            for end in ("-journal", "-wal", "-shm"):
                side = path.with_name(path.name + end)
                if side.exists():
                    side.rename(kept.with_name(kept.name + end))
        new.replace(path)
    finally:
        new.unlink(missing_ok=True)
    return items, kept


def main(argv: Sequence[str]) -> int:
    path = Path(os.environ.get(DB_ENV) or DEFAULT_DB_PATH)
    try:
        if argv[:1] == ["take"] and len(argv) <= 2:
            sys.stdout.buffer.write(take(Path(argv[1]) if len(argv) == 2 else path))
            sys.stdout.buffer.flush()
        elif list(argv) == ["restore"]:
            items, kept = restore(sys.stdin.buffer.read(), path, datetime.now(UTC))
            print(f"restored: {items} items")
            if kept is not None:
                print(f"the database before this: {kept}")
        else:
            print("usage: python -m sayori_inbox.backup take [FILE] | restore", file=sys.stderr)
            return 2
    except (BackupError, sqlite3.Error, OSError) as exc:
        reason = str(exc) if isinstance(exc, BackupError) else type(exc).__name__
        print(f"backup: {reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
