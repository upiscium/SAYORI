"""The talk with the owner (docs/talk/DESIGN.md): what was said, what was decided, and the Claude
sessions behind it.

Messages the owner wrote wait as `queued`. The talk role takes all that wait as one turn
(`working`), may add to it what is written meanwhile (`join`), and ends it with an answer (`done`)
or without one (`cut`). A turn that was cut is never run again by itself: it may have started a
worker already.
"""

import sqlite3
import threading
from contextlib import closing
from typing import Any

from . import filed
from .db import transaction
from .queries import _connect, task_end, worker_steps
from .service import Conflict, Invalid, NotFound
from .worker import ACTIVE_TASK_STATES, OPEN_ASK_STATES, _marks, going_out

HERE_SECONDS = 60  # the talk role is heard every few seconds, also while it answers
# What waited this long is not done by itself: the owner may have asked for it elsewhere since.
STALE_SECONDS = 10 * 60
MAX_STARTS = 10  # what one turn can start (the talk role keeps to it)
RECENT = 10  # messages a new session gets word for word
DECISIONS = 20
OPEN_ITEMS = 30
FOUND = 10


class Hub:
    """What is kept in memory only: a restart loses nothing that matters.

    The talk role waits here and not at the database, so that waiting costs no reads.
    """

    def __init__(self, now: float) -> None:
        self._changed = threading.Condition()
        self._ringing = True  # after a start, something may wait already
        self._caller = 0
        self.live = ""  # the answer as far as it is written
        self.seen = now  # as if it had been here: a restart of the inbox is no news

    def ring(self) -> None:
        with self._changed:
            self._ringing = True
            self._changed.notify_all()

    def leave(self) -> int:
        """Whoever waits goes away with nothing: a talk role that died may still seem to wait,
        and what it took would have no answer."""
        with self._changed:
            self._caller += 1
            self._changed.notify_all()
            return self._caller

    def wait(self, seconds: float) -> bool:
        """Only the newest caller hears that something came."""
        with self._changed:
            me = self.leave()
            self._changed.wait_for(lambda: self._ringing or self._caller != me, seconds)
            if self._caller != me or not self._ringing:
                return False
            self._ringing = False
            return True

    def rang(self) -> bool:
        """Whether something came, without waiting for it."""
        with self._changed:
            rang, self._ringing = self._ringing, False
            return rang

    def here(self, now: float) -> bool:
        return now - self.seen <= HERE_SECONDS


def _session(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM talk_sessions WHERE ended_why IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()


def _working(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM talk_messages WHERE state = 'working' ORDER BY id"
    ).fetchall()


def post(path: str, now: float, key: str, text: str, model: str | None) -> tuple[int, bool]:
    """Return (id, created). The screen sends again with the same key when no answer came."""
    with transaction(path) as conn:
        row = conn.execute("SELECT id FROM talk_messages WHERE key = ?", (key,)).fetchone()
        if row is not None:
            return row["id"], False
        cur = conn.execute(
            "INSERT INTO talk_messages (key, role, text, state, model, created_at)"
            " VALUES (?, 'human', ?, 'queued', ?, ?)",
            (key, text, model, now),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid, True


def take(path: str, now: float) -> dict[str, Any] | None:
    """All that waits, as one turn. None when nothing waits.

    There is one talk role, and it asks only when it has no turn: one that goes on now was left
    by a role that died, and must be cut first.
    """
    with transaction(path) as conn:
        if _working(conn):
            raise Conflict("a turn goes on")
        conn.execute(
            "UPDATE talk_messages SET state = 'cut' WHERE state = 'queued' AND created_at < ?",
            (now - STALE_SECONDS,),
        )
        rows = conn.execute(
            "SELECT id, text, model FROM talk_messages WHERE state = 'queued' ORDER BY id"
        ).fetchall()
        if not rows:
            return None
        conn.execute(
            "UPDATE talk_messages SET state = 'working', turn = ? WHERE state = 'queued'",
            (rows[0]["id"],),
        )
        session = _session(conn)
        return {
            "messages": [dict(r) for r in rows],
            "session": None
            if session is None
            else {k: session[k] for k in ("id", "sdk_id", "model", "context")}
            | {"idle_seconds": max(0.0, now - session["last_at"])},
            "fixed": filed.fixed(conn, rows[0]["id"]),
        }


def join(path: str, after: int, model: str) -> list[dict[str, Any]]:
    """Add all that waits to the turn that goes on. Returns what the turn holds after the message
    `after`, the last one the talk role knows: also what it was told before and did not hear.

    Who chose another model gets it with the next answer, so then nothing is added.
    """
    with transaction(path) as conn:
        working = _working(conn)
        if not working:
            raise Conflict("no such turn")
        waiting = conn.execute("SELECT model FROM talk_messages WHERE state = 'queued'").fetchall()
        if all(m["model"] in (None, model) for m in waiting):
            conn.execute(
                "UPDATE talk_messages SET state = 'working', turn = ? WHERE state = 'queued'",
                (working[0]["turn"],),
            )
        return [
            {k: m[k] for k in ("id", "text", "model")} for m in _working(conn) if m["id"] > after
        ]


def withdraw(path: str, message_id: int) -> None:
    """The owner takes back what nobody has read yet, to ask for it elsewhere."""
    with transaction(path) as conn:
        row = conn.execute("SELECT state FROM talk_messages WHERE id = ?", (message_id,)).fetchone()
        if row is None:
            raise NotFound(message_id)
        if row["state"] != "queued":
            raise Conflict(f"invalid transition from {row['state']}")
        conn.execute("UPDATE talk_messages SET state = 'withdrawn' WHERE id = ?", (message_id,))


def start_session(path: str, now: float, model: str, handover: str, why: str) -> int:
    """`why`: what ended the session before, if there was one."""
    with transaction(path) as conn:
        conn.execute("UPDATE talk_sessions SET ended_why = ? WHERE ended_why IS NULL", (why,))
        cur = conn.execute(
            "INSERT INTO talk_sessions (model, handover, started_at, last_at) VALUES (?, ?, ?, ?)",
            (model, handover, now, now),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid


def _reply_key(turn: int, n: int) -> str:
    return f"reply/{turn}/{n}"  # the key of a message of the owner cannot hold a slash


def _reply(
    conn: sqlite3.Connection,
    now: float,
    model: str,
    working: list[sqlite3.Row],
    replies: list[dict[str, Any]],
) -> list[int]:
    """Write replies of the turn. One with a number (`n`) is written once, however often it is
    sent: the talk role sends it again when it did not hear that it was."""
    turn, session = working[0]["turn"], _session(conn)
    ids = {m["id"] for m in working}
    out = []
    for reply in replies:
        key = None if reply.get("n") is None else _reply_key(turn, reply["n"])
        cur = conn.execute(
            "INSERT INTO talk_messages"
            " (key, role, text, state, model, turn, session_id, created_at)"
            " VALUES (?, 'claude', ?, 'done', ?, ?, ?, ?)"
            " ON CONFLICT (key) DO NOTHING RETURNING id",
            (key, reply["text"], model, turn, session and session["id"], now),
        ).fetchone()
        if cur is None:
            continue
        out.append(cur["id"])
        if "topic" in reply:  # else the talk role is of the version before
            answers = [i for i in reply["answers"] if i in ids]
            filed.keep(conn, now, cur["id"], reply["topic"], answers, reply["did"])
    return out


def reply(path: str, now: float, turn: int, model: str, replies: list[dict[str, Any]]) -> None:
    """What is answered so far, before the turn goes on. It stays, however the turn ends."""
    with transaction(path) as conn:
        working = _working(conn)
        if not working or working[0]["turn"] != turn:
            raise Conflict("no such turn")
        _reply(conn, now, model, working, replies)


def finish(
    path: str,
    now: float,
    session_id: int,
    sdk_id: str,
    model: str,
    context: int,
    replies: list[dict[str, Any]],
    read: int | None = None,
    late: dict[int, list[int]] | None = None,
) -> int:
    """The turn is answered, with one reply for each topic. Returns the id of the last one.

    `read`: the last message Claude was given. What was added after it waits again. `late`: what
    was started after a reply that tells of it was sent, by the number of that reply.
    """
    with transaction(path) as conn:
        session = _session(conn)
        working = _working(conn)
        if session is None or session["id"] != session_id or not working:
            raise Conflict("no such turn")
        if read is not None:
            conn.execute(
                "UPDATE talk_messages SET state = 'queued', turn = NULL"
                " WHERE state = 'working' AND id > ?",
                (max(read, working[0]["id"]),),
            )
        conn.execute(
            "UPDATE talk_messages SET state = 'done', session_id = ? WHERE state = 'working'",
            (session_id,),
        )
        _reply(conn, now, model, working, replies)
        turn = working[0]["turn"]
        for n, did in (late or {}).items():
            filed.tells(conn, _reply_key(turn, n), did)
        last = conn.execute(
            "SELECT max(id) AS id FROM talk_messages WHERE turn = ? AND role = 'claude'", (turn,)
        ).fetchone()["id"]
        if last is None:
            raise Invalid("no reply in this turn")
        conn.execute(
            "UPDATE talk_sessions SET sdk_id = ?, model = ?, context = ?, last_at = ? WHERE id = ?",
            (sdk_id, model, context, now, session_id),
        )
        return last


def cut(path: str, now: float, text: str = "") -> int:
    """The turn ended with no whole answer. `text` is what was written of it.

    The session ends with it: one that fails once may fail each time. Returns how many messages
    were cut off.
    """
    with transaction(path) as conn:
        working = _working(conn)
        conn.execute("UPDATE talk_messages SET state = 'cut' WHERE state = 'working'")
        if working:
            conn.execute("UPDATE talk_sessions SET ended_why = 'cut' WHERE ended_why IS NULL")
            filed.untold(conn, working[0]["turn"])
            # A part of it that is a reply already, and the talk role did not hear that it is.
            for sent in conn.execute(
                "SELECT text FROM talk_messages WHERE turn = ? AND role = 'claude' ORDER BY id",
                (working[0]["turn"],),
            ).fetchall():
                text = text.removeprefix(sent["text"]).lstrip("\n")
            if text:
                conn.execute(
                    "INSERT INTO talk_messages (role, text, state, turn, created_at)"
                    " VALUES ('claude', ?, 'cut', ?, ?)",
                    (text, working[0]["turn"], now),
                )
        return len(working)


def decide(path: str, now: float, text: str, quote: str) -> int:
    """Keep a decision, with the owner's own words from this very turn: a model, or a text it
    read, cannot make one up."""
    with transaction(path) as conn:
        said = next((m for m in _working(conn) if quote in m["text"]), None)
        if said is None:
            raise Invalid("the quote is not in what the owner said now")
        row = conn.execute(
            "SELECT id FROM talk_decisions WHERE message_id = ? AND text = ?", (said["id"], text)
        ).fetchone()
        if row is not None:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO talk_decisions (message_id, text, quote, created_at) VALUES (?, ?, ?, ?)",
            (said["id"], text, quote, now),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid


def drop_decision(path: str, now: float, decision_id: int) -> None:
    """The owner takes it back. It stays in the record, and goes to no session any more."""
    with transaction(path) as conn:
        n = conn.execute(
            "UPDATE talk_decisions SET dropped_at = coalesce(dropped_at, ?) WHERE id = ?",
            (now, decision_id),
        ).rowcount
        if n == 0:
            raise NotFound(decision_id)


def _undo(conn: sqlite3.Connection, item: sqlite3.Row, done: bool) -> str | None:
    """Where the screen sends the one press that takes it back. None: there is nothing to."""
    if item["kind"] == "worker_task":
        stops = item["state"] in ("requested", *ACTIVE_TASK_STATES)
        if stops and not going_out(conn, item["id"]):
            return f"/api/worker/tasks/{item['id']}/cancel"
    elif item["state"] == "done" and done and item["archived_at"] is None:
        return f"/api/items/{item['id']}/undo"
    elif item["state"] == "awaiting_go":
        return f"/api/items/{item['id']}/close"
    return None


def _far(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    """How far a task may go, whether that can still be changed, and what it went on with."""
    end = task_end(conn, item["id"])
    if end is None or end["until"] is None:
        return {}
    going = item["state"] in ACTIVE_TASK_STATES
    steps = worker_steps(conn, item["id"]) if going and not end["settled"] else []
    return {
        "until": end["until"],
        "choice": end["choice"],
        "open": going and not end["settled"],
        "goes_on": steps[-1]["next"] if steps else [],
    }


def _request(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    """What was done of it, and how that is taken back."""
    actions = conn.execute(
        "SELECT summary, state FROM request_actions WHERE item_id = ? ORDER BY seq",
        (item["id"],),
    ).fetchall()
    done = any(a["state"] == "done" for a in actions)
    return {"what": [a["summary"] for a in actions], "undo": _undo(conn, item, done)}


def _did(conn: sqlite3.Connection, turn: int) -> dict[int, dict[str, Any]]:
    """What the turn started, by number. The key of each item says so."""
    numbers = range(1, MAX_STARTS + 1)
    keys = [f"{kind}:talk-{turn}-{n}" for n in numbers for kind in ("worker", "talk")]
    rows = conn.execute(
        "SELECT id, kind, state, title, archived_at, dedupe_key FROM items"
        f" WHERE dedupe_key IN ({_marks(tuple(keys))}) ORDER BY id",  # noqa: S608
        keys,
    ).fetchall()
    out = {}
    for item in rows:
        seen = {k: item[k] for k in ("id", "kind", "state", "title")}
        number = int(item["dedupe_key"].rpartition("-")[2])
        if item["kind"] == "worker_task":
            seen |= _far(conn, item)
        out[number] = seen | _request(conn, item)
    return out | _told(conn, turn) | _added(conn, turn)


def _added(conn: sqlite3.Connection, turn: int) -> dict[int, dict[str, Any]]:
    """The texts the turn added to requests, by number: each stands for the whole request."""
    keys = [f"talk-{turn}-{n}" for n in range(1, MAX_STARTS + 1)]
    rows = conn.execute(
        "SELECT t.key, t.text, t.used, i.* FROM request_texts t JOIN items i ON i.id = t.item_id"
        f" WHERE t.key IN ({_marks(tuple(keys))})",  # noqa: S608
        keys,
    ).fetchall()
    out = {}
    for row in rows:
        seen = {k: row[k] for k in ("id", "kind", "state")}
        if row["used"] == 0:
            seen |= {"state": "failed", "what": [], "undo": None}
            title = f"用件 {row['id']} に間に合わなかった：{row['text']}"
        else:
            title = f"用件 {row['id']} に足した：{row['text']}"
            seen |= _request(conn, row)
        out[int(row["key"].rpartition("-")[2])] = seen | {"title": title}
    return out


def _told(conn: sqlite3.Connection, turn: int) -> dict[int, dict[str, Any]]:
    """The texts the turn handed to workers, by number."""
    keys = [f"talk-{turn}-{n}" for n in range(1, MAX_STARTS + 1)]
    rows = conn.execute(
        "SELECT t.*, i.state FROM worker_texts t JOIN items i ON i.id = t.task_id"
        f" WHERE t.key IN ({_marks(tuple(keys))})",  # noqa: S608
        keys,
    ).fetchall()
    out = {}
    for text in rows:
        stands = "withdrawn" if text["withdrawn_at"] else "read" if text["given_at"] else "unread"
        out[int(text["key"].rpartition("-")[2])] = {
            "id": text["task_id"],
            "kind": "worker_task",
            "state": text["state"],
            "title": f"作業 {text['task_id']} に伝えた：{text['text']}",
            "what": [],
            "text": stands,
            "undo": f"/api/worker/texts/{text['id']}/withdraw"
            if stands == "unread" and text["state"] in ("requested", *ACTIVE_TASK_STATES)
            else None,
        }
    return out


def _place(conn: sqlite3.Connection, messages: list[dict[str, Any]]) -> None:
    """Put the topic to each reply, and what was started below the reply that tells of it. What no
    reply tells of stands with the first message of the turn."""
    turns = {m["turn"] for m in messages if m["turn"] is not None}
    for turn in turns:
        replies = conn.execute(
            "SELECT id FROM talk_messages WHERE turn = ? AND role = 'claude'", (turn,)
        ).fetchall()
        known = filed.of(conn, [r["id"] for r in replies])
        did = _did(conn, turn)
        told = {n for one in known.values() for n in one["did"]}
        for m in messages:
            if m["id"] == turn:
                m["did"] = [one for n, one in did.items() if n not in told]
            elif m["id"] in known:
                mine = known[m["id"]]
                m |= {k: mine[k] for k in ("topic", "new", "answers")}
                m["did"] = [one for n, one in did.items() if n in mine["did"]]


def page(path: str, limit: int, before: int | None = None) -> dict[str, Any]:
    """The newest messages (or those before one), oldest first, with what was decided and what
    was started in each, and what the workers ask."""
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT id, role, text, state, model, turn, created_at FROM talk_messages"
            " WHERE ? IS NULL OR id < ? ORDER BY id DESC LIMIT ?",
            (before, before, limit + 1),
        ).fetchall()
        messages = [
            dict(r) | {"decisions": [], "did": [], "topic": None, "new": False, "answers": []}
            for r in reversed(rows[:limit])
        ]
        _place(conn, messages)
        if messages:
            by_id = {m["id"]: m for m in messages}
            for d in conn.execute(
                "SELECT id, message_id, text, dropped_at FROM talk_decisions"
                " WHERE message_id BETWEEN ? AND ? ORDER BY id",
                (messages[0]["id"], messages[-1]["id"]),
            ):
                by_id[d["message_id"]]["decisions"].append(
                    {"id": d["id"], "text": d["text"], "dropped": d["dropped_at"] is not None}
                )
        session = _session(conn)
        asks = conn.execute(
            "SELECT id, state, title, created_at FROM items WHERE kind = 'worker_ask'"
            f" AND archived_at IS NULL AND state IN ({_marks(OPEN_ASK_STATES)}) ORDER BY id",  # noqa: S608
            OPEN_ASK_STATES,
        ).fetchall()
        return {
            "messages": messages,
            "asks": [dict(r) for r in asks],
            "more": len(rows) > limit,
            "model": None if session is None else session["model"],
        }


def decisions(path: str) -> list[dict[str, Any]]:
    """What the owner decided and did not take back, newest first."""
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT id, text, quote, created_at FROM talk_decisions"
            " WHERE dropped_at IS NULL ORDER BY id DESC LIMIT ?",
            (DECISIONS,),
        )
        return [dict(r) for r in rows]


def handover(path: str) -> dict[str, Any]:
    """What a new session is told, as it is stored. The talk role words it."""
    with closing(_connect(path)) as conn:
        recent = conn.execute(
            "SELECT id, role, text, state FROM talk_messages WHERE state IN ('done', 'cut')"
            " ORDER BY id DESC LIMIT ?",
            (RECENT,),
        ).fetchall()
        topic = filed.of(conn, [r["id"] for r in recent])
        # Titles only: what is in them is asked for when it is needed.
        states = (*OPEN_ASK_STATES, "requested", *ACTIVE_TASK_STATES)
        items = conn.execute(
            "SELECT id, kind, state, title FROM items WHERE archived_at IS NULL"
            f" AND kind IN ('worker_ask', 'worker_task', 'request') AND state IN ({_marks(states)})"  # noqa: S608
            " ORDER BY id DESC LIMIT ?",
            (*states, OPEN_ITEMS),
        ).fetchall()
        return {
            "recent": [
                dict(r) | {"topic": topic.get(r["id"], {}).get("topic")} for r in reversed(recent)
            ],
            "open": [dict(r) for r in items],
            "decisions": decisions(path),
        }


def search(path: str, word: str) -> list[dict[str, Any]]:
    """The newest messages that hold the word, with what stands around it."""
    pattern = "".join("\\" + c if c in "\\%_" else c for c in word)
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT id, role, created_at,"
            " substr(text, max(1, instr(lower(text), lower(?)) - 60), 240) AS text"
            " FROM talk_messages WHERE state IN ('done', 'cut') AND text LIKE ? ESCAPE '\\'"
            " ORDER BY id DESC LIMIT ?",
            (word, f"%{pattern}%", FOUND),
        )
        return [dict(r) for r in rows]
