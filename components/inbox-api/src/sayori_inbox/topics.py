"""Short notes of the talk, one for each topic (docs/talk/DESIGN.md, section 5.1).

Where it stands and what comes next, as the talk role sees it. Each writing is a new row, and the
newest one that was not taken back holds: a note under the wrong topic can always be undone. What
the owner said is not in the note. It is read from the record of the talk, word for word.
"""

import re
import sqlite3
import unicodedata
from contextlib import closing
from typing import Any

from .db import transaction
from .queries import _connect
from .service import Conflict, Invalid, NotFound

OPEN = 10  # topics a new session is told of
LISTED = 50
NAMES = 200  # of all the topics, for a new session: enough for all, and not without end
TURNS = 3  # whose words come with a topic
SAID_CHARS = 300
DECISIONS = 10

# The known forms only. The rules of the talk role are what keeps the others out.
KEY = re.compile(
    r"-----BEGIN |\b(gh[a-z]_|github_pat_|glpat-|sk-|xox[a-z]-|tskey-|AKIA|eyJ)[\w-]{10}",
    re.ASCII,  # else Japanese right before a key is taken for a part of the word
)

HOLDS = (
    "SELECT * FROM talk_topics t WHERE dropped_at IS NULL AND NOT EXISTS (SELECT 1 FROM"
    " talk_topics n WHERE n.key = t.key AND n.dropped_at IS NULL AND n.id > t.id)"
)

# The topic each reply is of now (`filed.py`).
FILED = (
    "SELECT * FROM talk_filed f WHERE NOT EXISTS"
    " (SELECT 1 FROM talk_filed n WHERE n.reply = f.reply AND n.id > f.id)"
)


def _key(name: str) -> str:
    """Names that look the same are one topic."""
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def _newest(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM talk_topics WHERE key = ? AND dropped_at IS NULL ORDER BY id DESC LIMIT 1",
        (_key(name),),
    ).fetchone()


def called(conn: sqlite3.Connection, name: str) -> str:
    """A topic keeps the name it began with."""
    row = (
        _newest(conn, name)
        or conn.execute(
            f"SELECT name FROM ({FILED}) WHERE key = ? ORDER BY id LIMIT 1",  # noqa: S608
            (_key(name),),
        ).fetchone()
    )
    return name if row is None else row["name"]


def _names(conn: sqlite3.Connection) -> list[str]:
    """All the topics that have a note or a reply, the one used last first."""
    rows = conn.execute(
        "SELECT name, max(created_at) FROM"
        f" (SELECT key, name, created_at FROM ({HOLDS}) UNION ALL"  # noqa: S608
        f" SELECT key, name, created_at FROM ({FILED}))"
        " GROUP BY key ORDER BY max(created_at) DESC, key LIMIT ?",
        (NAMES,),
    )
    return [r["name"] for r in rows]


def names(path: str) -> list[str]:
    with closing(_connect(path)) as conn:
        return _names(conn)


def _note(row: sqlite3.Row) -> dict[str, Any]:
    seen = {k: row[k] for k in ("name", "now", "next", "created_at")}
    return seen | {"seen": row["id"]}


def _turn(conn: sqlite3.Connection) -> int:
    """Notes are written in an answer to the owner only."""
    row = conn.execute("SELECT turn FROM talk_messages WHERE state = 'working' LIMIT 1").fetchone()
    if row is None:
        raise Conflict("no turn goes on")
    return row["turn"]


def write(
    path: str, at: float, name: str, now: str, next_: str, seen: int | None
) -> dict[str, Any]:
    """Write the note of a topic anew. `seen`: the note it is made from. With an empty `next_` the
    topic is over: a new session is not told of it, and it goes on when it is written again.

    A note the writer has not read is not written over: it comes back instead (`written` false).
    So nothing is lost by a session that knows the name only, and a wrong topic is noticed.
    """
    if KEY.search(f"{name}\n{now}\n{next_}"):
        raise Invalid("looks like a key")
    with transaction(path) as conn:
        turn, old = _turn(conn), _newest(conn, name)
        if old is not None and old["id"] != seen:
            return {"written": False, "note": _note(old)}
        last = conn.execute(
            "SELECT key FROM talk_topics WHERE dropped_at IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        name = called(conn, name)
        out: dict[str, Any] = {"written": True, "name": name, "new": old is None}
        if old is None:
            out["others"] = [r["name"] for r in _open(conn, LISTED)]
        out["changed"] = last is None or last["key"] != _key(name)
        cur = conn.execute(
            "INSERT INTO talk_topics (key, name, now, next, turn, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_key(name), name, now, next_, turn, at),
        )
        return out | {"seen": cur.lastrowid}


def back(path: str, at: float, name: str) -> dict[str, Any]:
    """Take back what was last written of a topic: all of that turn, because an answer that was
    begun anew may have written twice. It stays in the record."""
    with transaction(path) as conn:
        _turn(conn)
        old = _newest(conn, name)
        if old is None:
            raise NotFound(name)
        conn.execute(
            "UPDATE talk_topics SET dropped_at = ?"
            " WHERE key = ? AND turn = ? AND dropped_at IS NULL",
            (at, old["key"], old["turn"]),
        )
        now = _newest(conn, name)
        return {"dropped": _note(old), "note": None if now is None else _note(now)}


def _open(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    return conn.execute(f"{HOLDS} AND next != '' ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def handover(path: str) -> dict[str, Any]:
    """The topics that go on, newest first, how many more there are, and the names of all."""
    with closing(_connect(path)) as conn:
        (n,) = conn.execute(f"SELECT count(*) FROM ({HOLDS} AND next != '')").fetchone()  # noqa: S608
        rows = _open(conn, OPEN)
        more = n - len(rows)
        return {"open": [_note(r) for r in rows], "more": more, "names": _names(conn)}


def listed(path: str) -> list[dict[str, Any]]:
    """All the names, those that are over too."""
    with closing(_connect(path)) as conn:
        rows = conn.execute(f"{HOLDS} ORDER BY id DESC LIMIT ?", (LISTED,)).fetchall()
        return [_note(r) for r in rows]


def read(path: str, name: str) -> dict[str, Any]:
    """The note, with what the owner wrote and decided in the turns it was written in."""
    with closing(_connect(path)) as conn:
        row = _newest(conn, name)
        if row is None:
            raise NotFound(name)
        turns = "SELECT turn FROM talk_topics WHERE key = ? AND dropped_at IS NULL"
        said = conn.execute(
            "SELECT substr(text, 1, ?) AS text, length(text) > ? AS cut, created_at"
            " FROM talk_messages WHERE role = 'human' AND state IN ('done', 'cut') AND turn IN"
            f" ({turns} GROUP BY turn ORDER BY turn DESC LIMIT ?) ORDER BY id",  # noqa: S608
            (SAID_CHARS, SAID_CHARS, row["key"], TURNS),
        ).fetchall()
        decided = conn.execute(
            "SELECT d.text, d.quote FROM talk_decisions d JOIN talk_messages m"
            " ON m.id = d.message_id WHERE d.dropped_at IS NULL"
            f" AND m.turn IN ({turns}) ORDER BY d.id DESC LIMIT ?",  # noqa: S608
            (row["key"], DECISIONS),
        ).fetchall()
        return _note(row) | {"said": [dict(r) for r in said], "decided": [dict(r) for r in decided]}
