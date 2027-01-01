"""The Claude Code sessions of each host that wait for the owner (docs/waiting/DESIGN.md).

Only how things are now: a report replaces what is known of its host, so an answered session
goes away with the next one. Times are epoch seconds from the app's clock.
"""

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from typing import Any

from . import shown
from .db import transaction

SILENT_SECONDS = 10 * 60  # reports come every minute
KEEP_ENDED_SECONDS = 24 * 60 * 60
WAITING = ("question", "permission", "reply")
ENDED = ("finished", "failed")
NAME_MAX = 60  # after the unseen characters are written out, so a notice stays small
QUESTIONS = ("input needed", "dialog open")
PERMISSIONS = ("permission prompt", "sandbox request", "worker request")
REMOTE_ID = re.compile(r"session_[A-Za-z0-9]{1,100}")
ABOUT_MAX = 40  # a sentence, in the place of a name
STATES_OLD_SECONDS = 60 * 60  # they come every 5 minutes
# The head of a state file (docs/waiting/DESIGN.md, 14): only these two are read here.
_STATE_FIELD = re.compile(r"^(updated_at|updated_by|next_action):[ \t]*(.*)$", re.MULTILINE)
_SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_UNNAMED_TOPIC = re.compile(r"session-[0-9a-f]{8}")


def _state(session: dict[str, Any], before: str | None) -> str | None:
    """What a session is doing, in our words. None: values this program does not know."""
    status, state = session.get("status"), session.get("state")
    if status == "waiting":
        reason = session.get("waiting_for")
        if reason in QUESTIONS:
            return "question"
        return "permission" if reason in PERMISSIONS else "reply"
    if state == "blocked":
        return "reply"
    if state == "failed":
        # The list also has those that failed long ago. One that was so when first seen is no news.
        return "old" if before in (None, "old") else "failed"
    # Between two steps it drives itself, a session is idle and still working.
    if status == "busy" or state == "working":
        return "busy"
    # Stopped: by the owner, or because the host was off for long. The list does not say which.
    if status == "idle" or state == "stopped" or (status is None and state == "done"):
        # One that was idle when first seen was left alone before.
        if before in (None, "idle", "old"):
            return "idle"
        return before if before in ENDED else "finished"
    return None


def _weight(session: dict[str, Any]) -> int:
    """The same conversation can be in the list twice. The one that waits counts, then one that
    is open now: a background session that ended stays in the list when it is taken up again."""
    status, blocked = session.get("status"), session.get("state") == "blocked"
    if status == "waiting" or (status and blocked):
        return 3
    return 2 if status else int(blocked)


def report(
    path: str,
    now: float,
    host: str,
    sessions: list[dict[str, Any]] | None,
    partial: bool = False,
) -> dict[str, Any]:
    """Take in the whole list of a host. `None`: the host could not read its own list, so what
    was known stays. `partial`: some entries are missing from `sessions`, so none is taken for
    gone. A session whose values are unknown keeps its row. In both cases the list counts as not
    read: "nothing waits" must not be said when it is not known."""
    with transaction(path) as conn:
        conn.execute(
            "INSERT INTO waiting_hosts (host, first_at, reported_at) VALUES (?, ?, ?)"
            " ON CONFLICT (host) DO UPDATE SET reported_at = excluded.reported_at",
            (host, now, now),
        )
        if sessions is None:
            return {"sessions": 0, "read": False}
        old = {
            r["session_id"]: r
            for r in conn.execute(
                "SELECT session_id, state, name FROM waiting_sessions WHERE host = ?", (host,)
            )
        }
        by_id: dict[str, dict[str, Any]] = {}
        for session in sorted(sessions, key=_weight):
            by_id[session["id"]] = session
        read = not partial
        for session_id, session in by_id.items():
            row = old.get(session_id)
            before = row["state"] if row else None
            state = _state(session, before)
            if state is None:
                read = False
                continue
            # Once its process is gone, the host no longer knows what a session was called.
            name = _short(session.get("name")) or (row["name"] if row else "")
            _put(conn, now, host, session | {"name": name}, state, before)
        for gone in () if partial else old.keys() - by_id.keys():
            conn.execute(
                "DELETE FROM waiting_sessions WHERE host = ? AND session_id = ?", (host, gone)
            )
        if read:
            conn.execute(
                "UPDATE waiting_hosts SET list_at = ?, told_at = NULL WHERE host = ?", (now, host)
            )
    return {"sessions": len(by_id), "read": read}


def put_states(
    path: str, now: float, host: str, states: dict[str, str] | None, partial: bool
) -> None:
    """Take in the state files of a host in place of those it sent before. `None`: it could not
    read them, so what is known stays, and gets old. With nothing known it is old at once."""
    with transaction(path) as conn:
        if states is None:
            conn.execute(
                "INSERT OR IGNORE INTO host_state_lists (host, at, partial) VALUES (?, 0, 1)",
                (host,),
            )
            return
        conn.execute(
            "INSERT OR REPLACE INTO host_state_lists (host, at, partial) VALUES (?, ?, ?)",
            (host, now, partial),
        )
        conn.execute("DELETE FROM host_states WHERE host = ?", (host,))
        conn.executemany(
            "INSERT INTO host_states (host, name, text) VALUES (?, ?, ?)",
            [(host, name, text) for name, text in states.items()],
        )


def states(path: str, hosts: list[str]) -> list[dict[str, Any]]:
    """What each host sent last. One that never sent any is not there."""
    with closing(sqlite3.connect(path, timeout=10)) as conn:
        lists = conn.execute("SELECT host, at, partial FROM host_state_lists").fetchall()
        rows = conn.execute("SELECT host, name, text FROM host_states ORDER BY name").fetchall()
    return [
        {
            "host": host,
            "at": _iso(at),
            "partial": bool(partial),
            "states": [{"name": n, "text": t} for h, n, t in rows if h == host],
        }
        for host, at, partial in sorted(lists)
        if host in hosts
    ]


def _short(text: str | None) -> str:
    return shown.title(text or "")[:NAME_MAX]


def _put(
    conn: sqlite3.Connection,
    now: float,
    host: str,
    session: dict[str, Any],
    state: str,
    before: str | None,
) -> None:
    remote = session.get("remote_id") or ""
    values = {
        "host": host,
        "session_id": session["id"],
        "name": session["name"],
        "folder": _short(session.get("folder")),
        "remote_id": remote if REMOTE_ID.fullmatch(remote) else None,
        "state": state,
        "now": now,
    }
    if state == before:
        conn.execute(
            "UPDATE waiting_sessions SET name = :name, folder = :folder, remote_id = :remote_id"
            " WHERE host = :host AND session_id = :session_id",
            values,
        )
        return
    conn.execute(
        "INSERT OR REPLACE INTO waiting_sessions"
        " (host, session_id, name, folder, remote_id, state, since)"
        " VALUES (:host, :session_id, :name, :folder, :remote_id, :state, :now)",
        values,
    )


def put_away(path: str, now: float, host: str, session_id: str, since: str) -> bool:
    """Take an ended session off the list, until it does something again. Nothing is done to the
    session itself. False: it is no longer as the owner saw it (`since`), so it stays."""
    with transaction(path) as conn:
        row = conn.execute(
            "SELECT state, since FROM waiting_sessions WHERE host = ? AND session_id = ?",
            (host, session_id),
        ).fetchone()
        # One that waits is never put away: an answer and the next question within a minute look
        # like one wait, so the new question would be hidden too.
        if row is None or row["state"] not in ENDED or _iso(row["since"]) != since:
            return False
        conn.execute(
            "DELETE FROM session_marks WHERE name = '' AND put_away < ?",
            (now - KEEP_ENDED_SECONDS,),
        )
        conn.execute(
            "INSERT INTO session_marks (host, session_id, put_away) VALUES (?, ?, ?)"
            " ON CONFLICT (host, session_id) DO UPDATE SET put_away = excluded.put_away",
            (host, session_id, row["since"]),
        )
    return True


def take_back(path: str, host: str, session_id: str) -> None:
    with transaction(path) as conn:
        conn.execute(
            "UPDATE session_marks SET put_away = NULL WHERE host = ? AND session_id = ?",
            (host, session_id),
        )


def give_name(path: str, host: str, session_id: str, name: str) -> bool:
    """The name the owner gives wins over what the host calls the session. Empty: takes it away.
    False: no such session."""
    with transaction(path) as conn:
        key = (host, session_id)
        if not conn.execute(
            "SELECT 1 FROM waiting_sessions WHERE host = ? AND session_id = ?", key
        ).fetchone():
            return False
        conn.execute(
            "INSERT INTO session_marks (host, session_id, name) VALUES (?, ?, ?)"
            " ON CONFLICT (host, session_id) DO UPDATE SET name = excluded.name",
            (*key, _short(" ".join(name.split()))),
        )
    return True


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "-", text.lower()).strip("-")


def _automatic(name: str, folder: str) -> bool:
    """Whether a name says no more than the folder: none, or `<folder>-d7` of Claude Code."""
    if name in ("", folder):
        return True
    return re.fullmatch(re.escape(_plain(folder)) + r"-[0-9a-z]{2}", _plain(name)) is not None


def _works(conn: sqlite3.Connection, now: float) -> dict[tuple[str, str], tuple[str, str]]:
    """What each session works on, from the state files its host sent: the topic of the file and
    its next step. Of several files of one session the newest counts."""
    found: dict[tuple[str, str], tuple[datetime, str, str]] = {}
    for row in conn.execute(
        "SELECT s.host, s.name, substr(s.text, 1, 4000) AS text FROM host_states s"
        " JOIN host_state_lists l ON l.host = s.host WHERE l.at > ?",
        (now - STATES_OLD_SECONDS,),
    ):
        head = row["text"].split("---\n", 2)
        fields = dict(_STATE_FIELD.findall(head[1])) if len(head) == 3 else {}
        session = _SESSION.match(fields.get("updated_by", ""))
        try:
            written = datetime.fromisoformat(fields.get("updated_at", "").strip())
        except ValueError:
            continue
        if session is None or written.tzinfo is None:
            continue
        key = (row["host"], session.group())
        step = fields.get("next_action", "").strip().strip('"')
        if key not in found or written > found[key][0]:
            found[key] = (written, row["name"].rpartition("/")[2], step)
    return {key: (topic, step) for key, (_, topic, step) in found.items()}


def _about(work: tuple[str, str] | None, folder: str) -> str | None:
    """The topic names the work, unless it was made from the name of the session."""
    topic, step = work or ("", "")
    if topic and not _automatic(topic, folder) and not _UNNAMED_TOPIC.fullmatch(topic):
        return _short(topic)
    if step in ("", "null"):
        return None
    step = shown.title(step)
    return step if len(step) <= ABOUT_MAX else step[: ABOUT_MAX - 1] + "…"


def _iso(seconds: float | None) -> str | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC).isoformat()


def view(path: str, now: float, hosts: list[str], started: float = 0.0) -> dict[str, Any]:
    """What waits, what ended in the last 24 hours, and whether each host can be believed.

    `hosts`: the hosts that have a key now. A host whose key was taken away is not shown.
    `started`: when this program began to listen; before that no host could be heard.
    """
    with transaction(path) as conn:
        known = {r["host"]: r for r in conn.execute("SELECT * FROM waiting_hosts")}
        rows = conn.execute(
            "SELECT s.host, s.session_id, s.folder, s.remote_id, s.state, s.since, s.told_at,"
            " coalesce(nullif(m.name, ''), s.name) AS name"
            " FROM waiting_sessions s LEFT JOIN session_marks m"
            " ON m.host = s.host AND m.session_id = s.session_id ORDER BY s.since, s.session_id"
        ).fetchall()
    sessions = [
        {
            "host": r["host"],
            "id": r["session_id"],
            "name": r["name"] or r["folder"] or "名前の無いセッション",
            "folder": r["folder"],
            "state": r["state"],
            "since": _iso(r["since"]),
            "url": f"https://claude.ai/code/{r['remote_id']}" if r["remote_id"] else None,
            "told": r["told_at"] is not None,
        }
        for r in rows
        if r["host"] in hosts
    ]
    ended = [
        s
        for s, r in zip(sessions, (r for r in rows if r["host"] in hosts), strict=True)
        if s["state"] in ENDED and now - r["since"] < KEEP_ENDED_SECONDS
    ]
    return {
        "hosts": [_host(name, known.get(name), sessions, now, started) for name in hosts],
        "waiting": [s for s in sessions if s["state"] in WAITING],
        "ended": ended[::-1],
    }


def screen(path: str, now: float, seen: dict[str, Any]) -> dict[str, Any]:
    """`view` for the owner's screen: what was put away stands apart, and a session whose name
    tells nothing has what it works on. The runner gets neither: nothing of it goes to the phone,
    and the digest still finds the sessions that were put away."""
    with transaction(path) as conn:
        marks = {
            (r["host"], r["session_id"]): r for r in conn.execute("SELECT * FROM session_marks")
        }
        works = _works(conn, now)

    def shown_as(session: dict[str, Any]) -> dict[str, Any]:
        key = (session["host"], session["id"])
        given = key in marks and marks[key]["name"] != ""
        about = None
        if not given and _automatic(session["name"], session["folder"]):
            about = _about(works.get(key), session["folder"])
        return session | {"given": given, "about": about}

    def away(session: dict[str, Any]) -> bool:
        mark = marks.get((session["host"], session["id"]))
        return mark is not None and _iso(mark["put_away"]) == session["since"]

    return seen | {
        "waiting": [shown_as(s) for s in seen["waiting"]],
        "ended": [shown_as(s) for s in seen["ended"] if not away(s)],
        "put_away": [shown_as(s) for s in seen["ended"] if away(s)],
    }


def _host(
    name: str, row: Any, sessions: list[dict[str, Any]], now: float, started: float
) -> dict[str, Any]:
    """`trouble`: `new` has never reported, `silent` stopped, `unreadable` cannot read its list."""
    reported_at = row["reported_at"] if row else None
    list_at = row["list_at"] if row else None
    trouble = None
    if reported_at is None:
        trouble = "new"
    elif now - reported_at >= SILENT_SECONDS:
        trouble = "silent"
    elif list_at is None or list_at < reported_at:
        trouble = "unreadable"
    return {
        "host": name,
        "trouble": trouble,
        "reported_at": _iso(reported_at),
        "list_at": _iso(list_at),
        # Since when nothing is known of the host, for the notice. Not from before this program
        # listened: after a restart a host gets its time to report before the phone rings.
        "unknown_since": None if row is None else _iso(max(list_at or row["first_at"], started)),
        # Something was going on when the host was last heard: its silence matters.
        "open": any(s["host"] == name and s["state"] in (*WAITING, "busy") for s in sessions),
        "told": row is not None and row["told_at"] is not None,
    }


def told(path: str, now: float, sessions: list[dict[str, str]], hosts: list[str]) -> None:
    """Remember what the owner's phone was told. A session that began to wait anew since then
    (`since` differs) is left as not told."""
    with transaction(path) as conn:
        for session in sessions:
            key = (session["host"], session["id"])
            row = conn.execute(
                "SELECT since FROM waiting_sessions WHERE host = ? AND session_id = ?", key
            ).fetchone()
            if row is not None and _iso(row["since"]) == session["since"]:
                conn.execute(
                    "UPDATE waiting_sessions SET told_at = ? WHERE host = ? AND session_id = ?",
                    (now, *key),
                )
        for host in hosts:
            conn.execute("UPDATE waiting_hosts SET told_at = ? WHERE host = ?", (now, host))
