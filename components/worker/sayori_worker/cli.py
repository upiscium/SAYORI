"""sayori-worker: put a task in, run it, and take up the answers (every minute)."""

import argparse
import asyncio
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any

from . import session, workspace
from .config import Config, ConfigError, load
from .inbox import Conflict, Inbox, InboxError
from .workspace import WorkspaceError

# A task in `running` with no process for this long has lost its worker.
LOST_AFTER_SECONDS = 180


def launch(config: Config, project: str, task_id: int) -> None:
    """Start the run on its own, so it outlives the timer unit that starts it.

    `{repo}` in the launcher is the project's own folder: its shell comes from there, never from
    the worktree, which the worker can change.
    """
    repo = str(config.project(project).repo)
    command = [
        *(part.replace("{repo}", repo) for part in config.launcher),
        sys.executable,
        "-m",
        "sayori_worker",
        "run",
        str(task_id),
    ]
    subprocess.Popen(  # noqa: S603
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _find(tasks: list[dict[str, Any]], task_id: int) -> dict[str, Any] | None:
    return next((t for t in tasks if t["id"] == task_id), None)


def run(config: Config, inbox: Inbox, task_id: int) -> str:
    """One run. Every way out but a stop for the owner ends the task."""
    with workspace.lock(config, task_id) as mine:
        if not mine:
            return "busy"
        task = _find(inbox.active_tasks(), task_id)
        if task is None or task["state"] != "running":
            return "not running"
        try:
            project = config.project(task["worker"]["project"])
            resume = task["worker"]["session_id"]
            if resume is None:
                workspace.prepare(config, project, task_id)
            session.clean_environment()
            out = asyncio.run(session.run(config, project, inbox, task, resume))
            if out.kind == "done":
                stat = workspace.commit(config, task_id, task["title"])
                if stat is not None:
                    where = workspace.branch(task_id)
                    out = session.Outcome(
                        "done",
                        f"{out.text}\n\n---\n手元のブランチ {where} に commit しました"
                        f"（push はしていません）。\n\n{stat}",
                    )
        except (WorkspaceError, ConfigError) as exc:
            out = session.Outcome("failed", str(exc))
        except Exception as exc:  # noqa: BLE001 — whatever happened, the owner must hear of it
            out = session.Outcome("failed", f"作業役が止まりました（{type(exc).__name__}）。")
        if out.kind == "stopped":
            return "stopped"
        try:
            inbox.finish(task_id, out.kind, out.text)
        except Conflict:
            inbox.finish(task_id, "failed", "答えを渡していない質問が残ったまま終わりました。")
            return "failed"
        return out.kind


def _age(stamp: str) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(stamp)).total_seconds()


def tick(config: Config, inbox: Inbox) -> list[int]:
    """Take up the answers and look for lost workers. Returns the tasks it started."""
    ready = {ask["worker"]["task_id"] for ask in inbox.answered()}
    started = []
    for task_id in sorted(ready):
        # Resume only when every ask of the task is answered: the session has one next step.
        task = _find(inbox.active_tasks(), task_id)
        if task is None:
            continue
        asks = task["worker"]["asks"]
        if any(a["state"] in ("needs_answer", "awaiting_go") for a in asks):
            continue
        with workspace.lock(config, task_id) as free:
            if not free:  # the worker that asked has not gone yet
                continue
            took = [inbox.resumed(a["id"]) for a in asks if a["state"] == "answered"]
        if any(took):
            launch(config, task["worker"]["project"], task_id)
            started.append(task_id)
    for task in inbox.active_tasks():
        if task["state"] == "running" and _age(task["updated_at"]) > LOST_AFTER_SECONDS:
            with workspace.lock(config, task["id"]) as free:
                if free:
                    inbox.finish(task["id"], "failed", "作業役が途中で居なくなりました。")
    return started


def dispatch(config: Config, inbox: Inbox, project: str, text: str) -> int:
    config.project(project)
    task_id = inbox.create_task(text, project)["id"]
    launch(config, project, task_id)
    return task_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sayori-worker")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("dispatch", help="作業を 1 つ始める（依頼文は標準入力）")
    new.add_argument("project")
    commands.add_parser("run", help="1 回分を動かす（内部用）").add_argument("task", type=int)
    commands.add_parser("tick", help="答えの入った作業を再開する（1 分ごと）")
    args = parser.parse_args(argv)
    try:
        config = load()
        inbox = Inbox(config.inbox_url, config.inbox_token)
        if args.command == "dispatch":
            print(dispatch(config, inbox, args.project, sys.stdin.read().strip()))
        elif args.command == "run":
            print(run(config, inbox, args.task))
        else:
            tick(config, inbox)
    except (ConfigError, InboxError, WorkspaceError) as exc:
        print(f"sayori-worker: {exc}", file=sys.stderr)
        return 1
    return 0
