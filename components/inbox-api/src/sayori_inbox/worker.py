"""Worker tasks and their questions (docs/worker/DESIGN.md, sections 3 and 4).

A task is one piece of work a worker does; an ask is one tool call the worker stopped at: a
question (`needs_answer`) or an operation that needs GO (`awaiting_go`). Every mutation is one
transaction, like in `service`.
"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

from . import shown
from .db import now, transaction
from .queries import STEP, STEP_REPORT, _connect, worker_details
from .service import Conflict, Invalid, NotFound, _event, _get, _set_state


class NeedsGo(Exception):
    """The human must allow this call first (answered with 403)."""


QUESTION_TOOL = "AskUserQuestion"
OPEN_ASK_STATES = ("needs_answer", "awaiting_go")
# An ask the worker has not taken up yet: the task cannot be done while one is left.
UNFINISHED_ASK_STATES = (*OPEN_ASK_STATES, "answered")
ACTIVE_TASK_STATES = ("running", "waiting")
ENDED_TASK_STATES = ("done", "failed")
# How far apart and how far ahead a check may be, and how many a task has without asking.
CHECK_MINUTES = (10, 7 * 24 * 60)
MAX_CHECKS = 12


def _marks(values: tuple[str, ...]) -> str:
    return ", ".join("?" for _ in values)


def _insert_item(
    conn: sqlite3.Connection,
    kind: str,
    state: str,
    title: str,
    body: str,
    key: str | None,
    source: str = "sayori",
) -> int:
    ts = now()
    cur = conn.execute(
        "INSERT INTO items (kind, state, title, source, body, dedupe_key, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, state, title, source, body, key, ts, ts),
    )
    assert cur.lastrowid is not None
    return cur.lastrowid


def _task(conn: sqlite3.Connection, item_id: int, states: tuple[str, ...]) -> sqlite3.Row:
    item = _get(conn, item_id)
    if item["kind"] != "worker_task":
        raise Conflict("not a worker task")
    if item["state"] not in states:
        raise Conflict(f"invalid transition from {item['state']}")
    return item


def _ask(conn: sqlite3.Connection, item_id: int) -> tuple[sqlite3.Row, sqlite3.Row]:
    item = _get(conn, item_id)
    if item["kind"] != "worker_ask":
        raise Conflict("not a worker ask")
    row = conn.execute("SELECT * FROM worker_asks WHERE item_id = ?", (item_id,)).fetchone()
    return item, row


def _unfinished(conn: sqlite3.Connection, task_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT i.id FROM items i JOIN worker_asks a ON a.item_id = i.id"
        f" WHERE a.task_id = ? AND i.state IN ({_marks(UNFINISHED_ASK_STATES)}) ORDER BY i.id",  # noqa: S608
        (task_id, *UNFINISHED_ASK_STATES),
    ).fetchall()
    return [r["id"] for r in rows]


def _scheduled(conn: sqlite3.Connection, task_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM worker_checks WHERE task_id = ? AND state = 'scheduled'", (task_id,)
    ).fetchone()
    return row is not None


def _drop_scheduled(conn: sqlite3.Connection, task_id: int) -> None:
    """The worker goes on, so it does not wait for a check: it never heard that one was stored."""
    conn.execute(
        "UPDATE worker_checks SET state = 'closed', updated_at = ?"
        " WHERE task_id = ? AND state = 'scheduled'",
        (now(), task_id),
    )


def _check_after(conn: sqlite3.Connection, after: int | None, project: str) -> None:
    """The task this one starts from has ended, and is of the same project."""
    if after is None:
        return
    _task(conn, after, ENDED_TASK_STATES)
    before = conn.execute("SELECT project FROM worker_tasks WHERE item_id = ?", (after,)).fetchone()
    if before["project"] != project:
        raise Invalid("the task before is of another project")


def create_task(
    path: str, text: str, project: str, key: str | None, after: int | None = None
) -> tuple[int, bool]:
    """Return (item_id, created). A repeated key returns the task that is there."""
    dedupe_key = None if key is None else "worker:" + key
    with transaction(path) as conn:
        if dedupe_key is not None:
            row = conn.execute(
                "SELECT id FROM items WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
            if row is not None:
                return row["id"], False
        _check_after(conn, after, project)
        title = text.splitlines()[0][:40]
        item_id = _insert_item(conn, "worker_task", "running", title, text, dedupe_key)
        conn.execute(
            "INSERT INTO worker_tasks (item_id, project, after_task_id) VALUES (?, ?, ?)",
            (item_id, project, after),
        )
        _event(conn, item_id, "created", "sayori")
        return item_id, True


def set_projects(path: str, names: list[str]) -> None:
    """The projects the worker has: what the human can choose from on the screen."""
    with transaction(path) as conn:
        conn.execute("DELETE FROM worker_projects")
        conn.executemany("INSERT INTO worker_projects (name) VALUES (?)", [(n,) for n in names])


def projects(path: str) -> list[str]:
    with closing(_connect(path)) as conn:
        return [r["name"] for r in conn.execute("SELECT name FROM worker_projects ORDER BY name")]


def order_task(
    path: str, text: str, project: str, key: str, after: int | None = None
) -> tuple[int, bool]:
    """A task the human asks for on the screen. It waits for the worker's timer to take it.

    `after`: a task of the same project that has ended, whose change this one starts from.
    """
    dedupe_key = "order:" + key
    with transaction(path) as conn:
        row = conn.execute("SELECT id FROM items WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
        if row is not None:
            return row["id"], False
        known = conn.execute("SELECT 1 FROM worker_projects WHERE name = ?", (project,)).fetchone()
        if known is None:
            raise Invalid("unknown project")
        _check_after(conn, after, project)
        title = shown.title(text.splitlines()[0][:40])
        item_id = _insert_item(conn, "worker_task", "requested", title, text, dedupe_key, "manual")
        conn.execute(
            "INSERT INTO worker_tasks (item_id, project, after_task_id) VALUES (?, ?, ?)",
            (item_id, project, after),
        )
        _event(conn, item_id, "created", "human")
        return item_id, True


def start_task(path: str, task_id: int) -> bool:
    """The worker takes an ordered task. True only for the call that did it, so it runs once."""
    with transaction(path) as conn:
        item = _task(conn, task_id, ("requested", *ACTIVE_TASK_STATES))
        if item["state"] != "requested":
            return False
        _set_state(conn, task_id, "running")
        return True


def note_active(path: str, task_id: int) -> None:
    """The worker did something just now. The state and `updated_at` stay as they are."""
    with transaction(path) as conn:
        _task(conn, task_id, ("running",))
        conn.execute("UPDATE worker_tasks SET active_at = ? WHERE item_id = ?", (now(), task_id))


def going_out(conn: sqlite3.Connection, task_id: int) -> bool:
    """The human allowed the change to go to GitHub: from here on it cannot be taken back."""
    rows = conn.execute(
        "SELECT answer FROM worker_asks WHERE task_id = ? AND tool = ? AND answer IS NOT NULL",
        (task_id, shown.PUBLISH_TOOL),
    )
    return any(json.loads(r["answer"]).get("allow") is True for r in rows)


# --- what the human says to a task that goes on


def _unread(conn: sqlite3.Connection, task_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, text, created_at FROM worker_texts WHERE task_id = ? AND text IS NOT NULL"
        " AND read_at IS NULL AND withdrawn_at IS NULL ORDER BY id",
        (task_id,),
    )
    return [dict(r) for r in rows]


def _closed(conn: sqlite3.Connection, task_id: int) -> bool:
    row = conn.execute("SELECT closed_at FROM worker_ends WHERE task_id = ?", (task_id,)).fetchone()
    return row is not None and row["closed_at"] is not None


def say(
    path: str,
    task_id: int,
    key: str,
    via: str,
    text: str | None = None,
    ahead: bool | None = None,
    until: str | None = None,
) -> tuple[int, bool]:
    """Keep a text for the worker, or how the human set the switch. Return (id, created).

    `until`: the switch in its newer form, how far the task may go. Its row in `worker_texts` says
    what the version before understands of it.

    A text is refused once the worker has ended, for nobody would read it. The switch works until
    the human is asked, or the change goes out.
    """
    with transaction(path) as conn:
        row = conn.execute("SELECT id, task_id FROM worker_texts WHERE key = ?", (key,)).fetchone()
        if row is not None:
            if row["task_id"] != task_id:
                raise Conflict("the key belongs to another task")
            return row["id"], False
        _task(conn, task_id, ("requested", *ACTIVE_TASK_STATES))
        if until is not None:
            ahead = until == "pr"
        if text is not None and _closed(conn, task_id):
            raise Conflict("the worker has ended")
        if (
            ahead is not None
            and conn.execute(
                "SELECT 1 FROM worker_asks WHERE task_id = ? AND tool = ?",
                (task_id, shown.PUBLISH_TOOL),
            ).fetchone()
        ):
            raise Conflict("it is settled already")
        cur = conn.execute(
            "INSERT INTO worker_texts (task_id, key, via, text, ahead, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, key, via, text, ahead, ts := now()),
        )
        assert cur.lastrowid is not None
        if until is not None:
            conn.execute(
                "INSERT INTO worker_untils (task_id, text_id, until, created_at)"
                " VALUES (?, ?, ?, ?)",
                (task_id, cur.lastrowid, until, ts),
            )
        return cur.lastrowid, True


def withdraw_text(path: str, text_id: int) -> int:
    """Take a text back that the worker did not get yet. Returns its task."""
    with transaction(path) as conn:
        row = conn.execute("SELECT * FROM worker_texts WHERE id = ?", (text_id,)).fetchone()
        if row is None or row["text"] is None:
            raise NotFound(text_id)
        if row["given_at"] is not None:
            raise Conflict("it is read already")
        conn.execute(
            "UPDATE worker_texts SET withdrawn_at = ? WHERE id = ? AND withdrawn_at IS NULL",
            (now(), text_id),
        )
        return row["task_id"]


def read_texts(path: str, task_id: int, ids: list[int]) -> None:
    """The worker went on with these."""
    with transaction(path) as conn:
        _task(conn, task_id, ACTIVE_TASK_STATES)
        ts = now()
        for text_id in ids:
            conn.execute(
                "UPDATE worker_texts SET read_at = ? WHERE id = ? AND task_id = ?"
                " AND given_at IS NOT NULL AND read_at IS NULL",
                (ts, text_id, task_id),
            )


def take_texts(path: str, task_id: int, close: bool = False) -> list[dict[str, Any]]:
    """What the worker has not read. It is given again until it did, so that nothing is lost with
    a worker that dies.

    `close`: the worker has ended. When nothing is left for it, no text is taken from here on: in
    one step, so that none can come in between.
    """
    with transaction(path) as conn:
        _task(conn, task_id, ACTIVE_TASK_STATES)
        ts = now()
        left = _unread(conn, task_id)
        for text in left:
            conn.execute(
                "UPDATE worker_texts SET given_at = ? WHERE id = ? AND given_at IS NULL",
                (ts, text["id"]),
            )
        if close and not left:
            conn.execute(
                "INSERT INTO worker_ends (task_id, ahead, choice, updated_at, closed_at)"
                " VALUES (?, 0, 0, ?, ?)"
                " ON CONFLICT (task_id) DO UPDATE SET closed_at = excluded.closed_at",
                (task_id, ts, ts),
            )
        return left


def set_end(path: str, task_id: int, ahead: bool, choice: bool, until: str | None = None) -> None:
    """What the worker's program made of the human's words, for the screen."""
    with transaction(path) as conn:
        _task(conn, task_id, ACTIVE_TASK_STATES)
        if until is not None:
            ts = now()
            done = conn.execute(
                "UPDATE worker_untils SET until = ?, created_at = ?"
                " WHERE task_id = ? AND text_id IS NULL",
                (until, ts, task_id),
            )
            if not done.rowcount:
                conn.execute(
                    "INSERT INTO worker_untils (task_id, until, created_at) VALUES (?, ?, ?)",
                    (task_id, until, ts),
                )
        conn.execute(
            "INSERT INTO worker_ends (task_id, ahead, choice, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (task_id) DO UPDATE SET ahead = excluded.ahead, choice = excluded.choice,"
            " updated_at = excluded.updated_at",
            (task_id, ahead, choice, now()),
        )


def note_step(path: str, task_id: int, report: str, next_: list[str]) -> None:
    """The worker answered, and goes on without a question. The human can read both here."""
    lines = "\n".join("- " + " ".join(n.split()) for n in next_)
    with transaction(path) as conn:
        _task(conn, task_id, ACTIVE_TASK_STATES)
        _event(conn, task_id, "comment", "sayori", f"{STEP}{lines}{STEP_REPORT}{report}")


def _asks_first(conn: sqlite3.Connection, task_id: int) -> bool:
    """The human set the switch to a question, and not back."""
    row = conn.execute(
        "SELECT ahead FROM worker_texts WHERE task_id = ? AND ahead IS NOT NULL"
        " ORDER BY id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return row is not None and not row["ahead"]


def cancel_task(path: str, task_id: int) -> None:
    """Take a task back. Its worker looks for this every few seconds and stops: nothing of it
    goes to GitHub, and what it changed stays in its own folder."""
    with transaction(path) as conn:
        _task(conn, task_id, ("requested", *ACTIVE_TASK_STATES))
        if going_out(conn, task_id):
            raise Conflict("the change goes to GitHub already")
        conn.execute(
            "UPDATE worker_checks SET state = 'closed', updated_at = ?"
            " WHERE task_id = ? AND state IN ('scheduled', 'resumed')",
            (now(), task_id),
        )
        for ask_id in _unfinished(conn, task_id):
            _set_state(conn, ask_id, "closed")
            _event(conn, ask_id, "closed", "human", "the task was taken back")
        _set_state(conn, task_id, "closed")
        _event(conn, task_id, "closed", "human")


def set_session(path: str, task_id: int, session_id: str) -> None:
    """Record the worker's session. One task has one session: another one is refused."""
    with transaction(path) as conn:
        _task(conn, task_id, ACTIVE_TASK_STATES)
        row = conn.execute(
            "SELECT session_id FROM worker_tasks WHERE item_id = ?", (task_id,)
        ).fetchone()
        if row["session_id"] not in (None, session_id):
            raise Conflict("the task has another session")
        taken = conn.execute(
            "SELECT 1 FROM worker_tasks WHERE session_id = ? AND item_id != ?",
            (session_id, task_id),
        ).fetchone()
        if taken is not None:
            raise Conflict("the session belongs to another task")
        conn.execute(
            "UPDATE worker_tasks SET session_id = ? WHERE item_id = ?", (session_id, task_id)
        )


def finish_task(path: str, task_id: int, outcome: str, text: str) -> None:
    """`done` needs every ask taken up. `failed` closes what is left: nobody will take it up.

    A check that was to be made and was not is named in the result, however the task ended.
    """
    with transaction(path) as conn:
        _task(conn, task_id, ACTIVE_TASK_STATES)
        left = _unfinished(conn, task_id)
        if outcome == "done" and left:
            raise Conflict("the task has unfinished asks")
        if outcome == "done" and _scheduled(conn, task_id):
            raise Conflict("the task has a check to come")
        missed = conn.execute(
            "SELECT what FROM worker_checks WHERE task_id = ? AND state IN ('scheduled', 'resumed')"
            " ORDER BY id",
            (task_id,),
        ).fetchall()
        if missed:  # first, where a list that cuts the result still shows it
            head = "確認が抜けています" if outcome == "failed" else "結果を渡した記録の無い確認"
            text = f"{head}：\n" + "\n".join(f"- {r['what']}" for r in missed) + f"\n\n{text}"
        conn.execute(
            "UPDATE worker_checks SET state = 'closed', updated_at = ?"
            " WHERE task_id = ? AND state IN ('scheduled', 'resumed')",
            (now(), task_id),
        )
        if unread := _unread(conn, task_id):
            lines = "\n".join("- " + t["text"].replace("\n", "\n  ") for t in unread)
            text = f"作業役が読む前に終わった文：\n{lines}\n\n{text}"
        for ask_id in left:
            _set_state(conn, ask_id, "closed")
            _event(conn, ask_id, "closed", "sayori", "the task failed")
        _set_state(conn, task_id, outcome)
        _event(conn, task_id, "answered", "sayori", text)


def _ask_title(tool: str, tool_input: dict[str, Any]) -> str:
    if tool == QUESTION_TOOL:
        text = tool_input["questions"][0]["question"]
    elif tool == shown.PUBLISH_TOOL and isinstance(tool_input.get("title"), str):
        text = f"GitHub に出す：{tool_input['title']}"
    else:
        detail = tool_input.get("command") or tool_input.get("file_path") or ""
        text = f"{tool}: {detail.strip()}" if isinstance(detail, str) and detail else tool
    # The first line with text. More lines are announced, so a title never looks like the whole.
    lines = [line.strip() for line in text.splitlines() if line.strip()] or [tool]
    rest = f" …ほか {len(lines) - 1} 行" if len(lines) > 1 else ""
    first = lines[0] if len(lines[0]) <= 80 else lines[0][:79] + "…"
    return shown.title(first) + rest


def create_ask(
    path: str,
    task_id: int,
    tool_use_id: str,
    tool: str,
    tool_input: dict[str, Any],
    ahead: bool = False,
) -> tuple[int, bool]:
    """Return (item_id, created). The tool call is the key: the same call is stored once.

    `ahead`: the human allowed it with the order. It is kept as allowed and taken up, so nobody is
    asked, and from here on the task cannot be taken back: one that was before is a 409.
    """
    with transaction(path) as conn:
        row = conn.execute(
            "SELECT item_id, task_id FROM worker_asks WHERE tool_use_id = ?", (tool_use_id,)
        ).fetchone()
        if row is not None:
            if row["task_id"] != task_id:
                raise Conflict("the tool call belongs to another task")
            return row["item_id"], False
        _task(conn, task_id, ACTIVE_TASK_STATES)
        if tool == shown.PUBLISH_TOOL and _scheduled(conn, task_id):
            raise Conflict("the task has a check to come")  # its work is not over
        if ahead and _unfinished(conn, task_id):
            raise Conflict("the task waits for something else")
        if ahead and _asks_first(conn, task_id):
            raise Invalid("the human wants to be asked")
        _drop_scheduled(conn, task_id)
        state = "needs_answer" if tool == QUESTION_TOOL else "awaiting_go"
        if ahead:
            state = "resumed"
        item_id = _insert_item(conn, "worker_ask", state, _ask_title(tool, tool_input), "", None)
        conn.execute(
            "INSERT INTO worker_asks (item_id, task_id, tool_use_id, tool, input, answer)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                item_id,
                task_id,
                tool_use_id,
                tool,
                json.dumps(tool_input, ensure_ascii=False),
                json.dumps({"allow": True, "ahead": True}) if ahead else None,
            ),
        )
        _event(conn, item_id, "created", "sayori")
        if ahead:
            _event(conn, item_id, "answered", "sayori", "頼む文の「Draft PRまで」で許可")
            return item_id, True
        _set_state(conn, task_id, "waiting")
        return item_id, True


def _check_answer(tool: str, tool_input: dict[str, Any], answer: dict[str, Any]) -> None:
    if tool != QUESTION_TOOL:
        if "allow" not in answer:
            raise Invalid("this ask takes allow")
        return
    if "answers" not in answer:
        raise Invalid("this ask takes answers")
    if set(answer["answers"]) != {q["question"] for q in tool_input["questions"]}:
        raise Invalid("answers do not match the questions")


def _answer_text(answer: dict[str, Any]) -> str:
    if "answers" in answer:
        return "\n".join(answer["answers"].values())
    if answer["allow"]:
        return "許可"
    return "却下" + (f"：{answer['reason']}" if answer.get("reason") else "")


def answer_ask(path: str, ask_id: int, answer: dict[str, Any], via: str) -> bool:
    """Store the human's answer. False when one was there already: the first one stands.

    A late answer is kept as a comment and changes nothing else.
    """
    with transaction(path) as conn:
        item, ask = _ask(conn, ask_id)
        _check_answer(ask["tool"], json.loads(ask["input"]), answer)
        if item["state"] not in OPEN_ASK_STATES:
            _event(conn, ask_id, "comment", "human", "使わなかった答え：" + _answer_text(answer))
            return False
        conn.execute(
            "UPDATE worker_asks SET answer = ?, answered_via = ? WHERE item_id = ?",
            (json.dumps(answer, ensure_ascii=False), via, ask_id),
        )
        _set_state(conn, ask_id, "answered")
        _event(conn, ask_id, "answered", "human", _answer_text(answer))
        return True


def mark_resumed(path: str, ask_id: int) -> bool:
    """The worker takes the answer up. True only for the call that did it, so it runs once."""
    with transaction(path) as conn:
        item, ask = _ask(conn, ask_id)
        if item["state"] == "resumed":
            return False
        if item["state"] != "answered":
            raise Conflict(f"invalid transition from {item['state']}")
        _set_state(conn, ask_id, "resumed")
        if not _unfinished(conn, ask["task_id"]) and not _scheduled(conn, ask["task_id"]):
            _set_state(conn, ask["task_id"], "running")
        return True


# --- checks: a task that goes on by itself at a time


def _allowed_checks(conn: sqlite3.Connection, task_id: int) -> list[tuple[str, dict[str, Any]]]:
    """The `check_later` calls of the task that the human allowed: (tool_use_id, input)."""
    rows = conn.execute(
        "SELECT tool_use_id, tool, input, answer FROM worker_asks"
        " WHERE task_id = ? AND answer IS NOT NULL",
        (task_id,),
    ).fetchall()
    return [
        (r["tool_use_id"], json.loads(r["input"]))
        for r in rows
        if shown.is_check(r["tool"]) and json.loads(r["answer"]).get("allow") is True
    ]


def create_check(
    path: str,
    task_id: int,
    tool_use_id: str,
    after_minutes: int,
    what: str,
    done_when: str,
    command: str | None,
) -> tuple[dict[str, Any], bool]:
    """Return (check, created). The tool call is the key: the same call is stored once.

    `NeedsGo` when the human must allow the call first: a command they have not allowed for this
    task, or more checks than a task has by itself.
    """
    with transaction(path) as conn:
        row = conn.execute(
            "SELECT * FROM worker_checks WHERE tool_use_id = ?", (tool_use_id,)
        ).fetchone()
        if row is not None:
            if row["task_id"] != task_id:
                raise Conflict("the tool call belongs to another task")
            return dict(row), False
        _task(conn, task_id, ACTIVE_TASK_STATES)
        if _unfinished(conn, task_id):
            raise Conflict("the task already waits")
        allowed = _allowed_checks(conn, task_id)
        if command is not None and all(i.get("command") != command for _, i in allowed):
            raise NeedsGo("the command is not allowed for this task")
        made = conn.execute(
            "SELECT COUNT(*) FROM worker_checks WHERE task_id = ?", (task_id,)
        ).fetchone()[0]
        if made >= MAX_CHECKS and all(call != tool_use_id for call, _ in allowed):
            raise NeedsGo("the task has used its checks")
        _drop_scheduled(conn, task_id)
        ts = now()
        due = datetime.fromisoformat(ts) + timedelta(minutes=after_minutes)
        cur = conn.execute(
            "INSERT INTO worker_checks (task_id, tool_use_id, due_at, what, done_when, command,"
            " state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)",
            (
                task_id,
                tool_use_id,
                due.isoformat(timespec="microseconds"),
                what,
                done_when,
                command,
                ts,
                ts,
            ),
        )
        _set_state(conn, task_id, "waiting")
        row = conn.execute("SELECT * FROM worker_checks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row), True


def take_check(path: str, check_id: int) -> bool:
    """The worker takes a due check up. True only for the call that did it, so it runs once."""
    with transaction(path) as conn:
        row = conn.execute("SELECT * FROM worker_checks WHERE id = ?", (check_id,)).fetchone()
        if row is None:
            raise NotFound(check_id)
        if row["state"] in ("resumed", "done"):
            return False
        _task(conn, row["task_id"], ACTIVE_TASK_STATES)
        ts = now()
        if row["state"] != "scheduled" or row["due_at"] > ts:
            raise Conflict("the check is not due")
        conn.execute(
            "UPDATE worker_checks SET state = 'resumed', updated_at = ? WHERE id = ?",
            (ts, check_id),
        )
        _set_state(conn, row["task_id"], "running")
        return True


def finish_check(path: str, check_id: int) -> None:
    """The worker has what the check gave. Before this, the check counts as not made."""
    with transaction(path) as conn:
        row = conn.execute("SELECT state FROM worker_checks WHERE id = ?", (check_id,)).fetchone()
        if row is None:
            raise NotFound(check_id)
        if row["state"] not in ("resumed", "done"):
            raise Conflict(f"invalid transition from {row['state']}")
        conn.execute(
            "UPDATE worker_checks SET state = 'done', updated_at = ? WHERE id = ?",
            (now(), check_id),
        )


# --- reading


def due_checks(path: str) -> list[dict[str, Any]]:
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT * FROM worker_checks WHERE state = 'scheduled' AND due_at <= ?"
            " ORDER BY due_at, id",
            (now(),),
        ).fetchall()
        return [dict(r) for r in rows]


def list_items(path: str, kind: str, states: tuple[str, ...]) -> list[dict[str, Any]]:
    """Items of one worker kind in these states, the oldest first, with their details."""
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            f"SELECT * FROM items WHERE kind = ? AND state IN ({_marks(states)}) ORDER BY id",  # noqa: S608
            (kind, *states),
        ).fetchall()
        return [dict(r) | {"worker": worker_details(conn, r["id"], kind)} for r in rows]


def get(path: str, item_id: int, kind: str) -> dict[str, Any]:
    with closing(_connect(path)) as conn:
        row = conn.execute(
            "SELECT * FROM items WHERE id = ? AND kind = ?", (item_id, kind)
        ).fetchone()
        if row is None:
            raise NotFound(item_id)
        return dict(row) | {"worker": worker_details(conn, item_id, kind)}
