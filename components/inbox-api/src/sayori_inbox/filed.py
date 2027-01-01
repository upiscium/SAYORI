"""Which topic each reply is of, and which message it answers (docs/talk/DESIGN.md, section 5.2).

The talk role says it with each reply. The owner presses a wrong one and names the right one: only
the name changes, never the reply. Each naming is a new row, and the newest one of a reply holds,
so what was wrong can be counted: `python -m sayori_inbox.filed` prints it.
"""

import json
import os
import random
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

from .db import DB_ENV, DEFAULT_DB_PATH, transaction
from .queries import _connect
from .service import Invalid, NotFound
from .topics import FILED, KEY, _key, called

SAMPLES = 20
# The notes of a topic (key) in a turn (turn, turn) that a fix by the owner took away.
TAKEN = (
    "key = ? AND turn = ? AND dropped_at IN (SELECT f.created_at FROM talk_filed f"
    " JOIN talk_messages m ON m.id = f.reply WHERE m.turn = ? AND f.by = 'owner')"
)


def _of(conn: sqlite3.Connection, reply: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM talk_filed WHERE reply = ? ORDER BY id DESC LIMIT 1", (reply,)
    ).fetchone()


def _file(conn: sqlite3.Connection, at: float, reply: int, name: str, by: str) -> None:
    conn.execute(
        "INSERT INTO talk_filed (reply, key, name, by, created_at) VALUES (?, ?, ?, ?, ?)",
        (reply, _key(name), name, by, at),
    )


def keep(
    conn: sqlite3.Connection,
    at: float,
    reply: int,
    topic: str | None,
    answers: list[int],
    did: list[int],
) -> None:
    """`answers`: the messages it is for. `did`: what the turn started, by number, that is told of
    in it. With no topic it stands under the one of the reply before, and that is kept too."""
    conn.execute(
        "INSERT INTO talk_replies (reply, answers, did) VALUES (?, ?, ?)",
        (reply, json.dumps(answers), json.dumps(did)),
    )
    if topic is not None and not KEY.search(topic) and _key(topic):
        _file(conn, at, reply, called(conn, topic), "model")
        return
    before = conn.execute(
        f"SELECT name FROM ({FILED}) WHERE reply < ? ORDER BY reply DESC LIMIT 1",  # noqa: S608
        (reply,),
    ).fetchone()
    if before is not None:
        _file(conn, at, reply, before["name"], "carried")


def tells(conn: sqlite3.Connection, key: str, did: list[int]) -> None:
    """The reply with this key was sent before that was started."""
    row = conn.execute(
        "SELECT r.reply, r.did FROM talk_replies r JOIN talk_messages m ON m.id = r.reply"
        " WHERE m.key = ?",
        (key,),
    ).fetchone()
    if row is not None:
        whole = json.dumps(sorted({*json.loads(row["did"]), *did}))
        conn.execute("UPDATE talk_replies SET did = ? WHERE reply = ?", (whole, row["reply"]))


def of(conn: sqlite3.Connection, replies: list[int]) -> dict[int, dict[str, Any]]:
    marks = ", ".join("?" * len(replies))
    rows = conn.execute(
        f"SELECT * FROM talk_replies WHERE reply IN ({marks})",  # noqa: S608
        replies,
    ).fetchall()
    out = {}
    for row in rows:
        filed = _of(conn, row["reply"])
        out[row["reply"]] = {
            "topic": "" if filed is None else filed["name"],
            "new": filed is not None and _first(conn, filed),
            "answers": json.loads(row["answers"]),
            "did": json.loads(row["did"]),
        }
    return out


def _first(conn: sqlite3.Connection, filed: sqlite3.Row) -> bool:
    """Whether the topic began with this reply."""
    return (
        conn.execute(
            f"SELECT 1 FROM ({FILED}) WHERE key = ? AND reply < ? UNION ALL"  # noqa: S608
            " SELECT 1 FROM talk_topics WHERE key = ? AND dropped_at IS NULL AND turn <"
            " (SELECT turn FROM talk_messages WHERE id = ?) LIMIT 1",
            (filed["key"], filed["reply"], filed["key"], filed["reply"]),
        ).fetchone()
        is None
    )


def fix(path: str, now: float, reply: int, name: str) -> str:
    """The owner says which topic it is of. A note that was written under the wrong one in that
    turn is taken back, unless another reply of the turn is of that topic. Returns the name."""
    if KEY.search(name) or not _key(name):
        raise Invalid("not a name")
    with transaction(path) as conn:
        row = conn.execute(
            "SELECT m.turn FROM talk_replies r JOIN talk_messages m ON m.id = r.reply"
            " WHERE r.reply = ?",
            (reply,),
        ).fetchone()
        if row is None:
            raise NotFound(reply)
        old, name = _of(conn, reply), called(conn, name)
        if old is not None and old["key"] == _key(name):
            return name
        # Pressed by mistake and put back: the notes the first press took away come back too.
        conn.execute(
            f"UPDATE talk_topics SET dropped_at = NULL WHERE {TAKEN}",  # noqa: S608
            (_key(name), row["turn"], row["turn"]),
        )
        _file(conn, now, reply, name, "owner")
        if old is not None and not _in_turn(conn, row["turn"], old["key"]):
            conn.execute(
                "UPDATE talk_topics SET dropped_at = ?"
                " WHERE key = ? AND turn = ? AND dropped_at IS NULL",
                (now, old["key"], row["turn"]),
            )
        return name


def _in_turn(conn: sqlite3.Connection, turn: int, key: str) -> bool:
    return (
        conn.execute(
            f"SELECT 1 FROM ({FILED}) f JOIN talk_messages m ON m.id = f.reply"  # noqa: S608
            " WHERE m.turn = ? AND f.key = ? LIMIT 1",
            (turn, key),
        ).fetchone()
        is not None
    )


def fixed(conn: sqlite3.Connection, turn: int) -> list[dict[str, Any]]:
    """What the owner put right since the last turn, to be told to Claude once, with this one."""
    new = conn.execute(
        "SELECT reply, min(id) AS first FROM talk_filed WHERE by = 'owner' AND told IS NULL"
        " GROUP BY reply ORDER BY reply"
    ).fetchall()
    out = []
    for row in new:
        now = _of(conn, row["reply"])
        assert now is not None
        was = conn.execute(
            "SELECT key, name FROM talk_filed WHERE reply = ? AND id < ? ORDER BY id DESC LIMIT 1",
            (row["reply"], row["first"]),
        ).fetchone()
        if was is not None and was["key"] == now["key"]:
            continue  # and put back again
        said = conn.execute(
            "SELECT turn, substr(text, 1, 60) AS text FROM talk_messages WHERE id = ?",
            (row["reply"],),
        ).fetchone()
        note = (
            was
            and conn.execute(
                f"SELECT now, next FROM talk_topics WHERE {TAKEN} ORDER BY id DESC LIMIT 1",  # noqa: S608
                (was["key"], said["turn"], said["turn"]),
            ).fetchone()
        )
        name = None if was is None else was["name"]
        told = None if note is None else dict(note)
        out.append({"reply": said["text"], "was": name, "now": now["name"], "note": told})
    conn.execute(
        "UPDATE talk_filed SET told = ? WHERE by = 'owner' AND told IS NULL",
        (turn,),
    )
    return out


def untold(conn: sqlite3.Connection, turn: int) -> None:
    """The turn was cut: whether Claude heard of what it was told is not known."""
    conn.execute("UPDATE talk_filed SET told = NULL WHERE told = ?", (turn,))


def counts(path: str) -> dict[str, Any]:
    """How often the topic was wrong, as far as the owner pressed it, and what else went wrong."""
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT r.reply, m.text, r.answers,"
            " (SELECT by FROM talk_filed WHERE reply = r.reply ORDER BY id LIMIT 1) AS by,"
            " (SELECT key FROM talk_filed WHERE reply = r.reply ORDER BY id LIMIT 1) AS first,"
            " n.key, n.name"
            " FROM talk_replies r JOIN talk_messages m ON m.id = r.reply"
            f" LEFT JOIN ({FILED}) n ON n.reply = r.reply ORDER BY r.reply"  # noqa: S608
        ).fetchall()
        filed = [r for r in rows if r["key"] is not None]
        names = {r["key"]: r["name"] for r in filed}
        keys = sorted(names)
        alike = [
            (names[a], names[b]) for a in keys for b in keys if a != b and len(a) > 1 and a in b
        ]
        some = sorted(random.sample(filed, min(SAMPLES, len(filed))), key=lambda r: r["reply"])
        samples = []
        for r in some:
            ids = json.loads(r["answers"])
            said = (
                ids
                and conn.execute(
                    "SELECT text FROM talk_messages WHERE id = ?", (ids[-1],)
                ).fetchone()
            )
            samples.append((r["name"], said["text"] if said else "", r["text"]))
        return {
            "filed": len(filed),
            "fixed": sum(r["first"] != r["key"] for r in filed),
            "unmarked": sum(r["by"] in (None, "carried") for r in rows),
            "replies": len(rows),
            "alike": alike,
            "samples": samples,
        }


def report(found: dict[str, Any]) -> str:
    def short(text: str) -> str:
        line = " ".join(text.split())
        return line[:60] + "…" if len(line) > 60 else line

    share = f"（{found['fixed'] / found['filed']:.0%}）" if found["filed"] else ""
    lines = [
        f"話題の付いた返事のうち、本人が直した返事：{found['fixed']} / {found['filed']}{share}",
        f"印の無かった返事：{found['unmarked']} / {found['replies']}",
        f"名前の似た話題（同じ話かもしれない）：{len(found['alike'])} 組",
        *(f"- {a} ／ {b}" for a, b in found["alike"]),
        f"\n見て確かめる返事（{len(found['samples'])} 件）：",
        *(
            f"- 話題：{name}\n  あなた：{short(said)}\n  返事：{short(text)}"
            for name, said, text in found["samples"]
        ),
    ]
    return "\n".join(lines)


def main() -> int:
    path = Path(os.environ.get(DB_ENV, DEFAULT_DB_PATH))
    if not path.is_file():
        print("no database", file=sys.stderr)  # connecting would make an empty one
        return 1
    print(report(counts(str(path))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
