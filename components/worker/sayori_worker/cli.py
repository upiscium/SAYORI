"""sayori-worker: put a task in, run it, and take up answers and due checks (every minute)."""

import argparse
import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Coroutine
from datetime import UTC, datetime
from typing import Any

from . import ahead, onward, publish, session, workspace
from .config import Config, ConfigError, load
from .inbox import Conflict, Inbox, InboxError, TalkInbox
from .workspace import WorkspaceError

# A task in `running` with no process for this long has lost its worker.
# Long enough for the launcher to build the shell the worker runs in.
LOST_AFTER_SECONDS = 900
# A launcher that cannot start says so at once; one that stays is the worker itself.
LAUNCH_WAIT_SECONDS = 3
FINISH_WAITS = (2, 10, 60)
# How often a worker looks whether the owner took its task back.
LOOK_SECONDS = 5


class TakenBack(Exception):
    """The owner closed the task: nothing of it goes on."""


def launch(config: Config, inbox: Inbox, project: str, task_id: int) -> bool:
    """Start the run on its own, so it outlives the timer unit that starts it. False: it failed.

    `{repo}` in the launcher is the project's own folder: its shell comes from there, never from
    the worktree, which the worker can change.
    """
    repo = str(config.project(project).repo)
    command = [
        *(part.replace("{repo}", repo) for part in config.launcher),
        sys.executable,
        "-m",
        "sayori_worker",
        # The launcher may not pass the environment on: say which settings, and so which inbox.
        "--config",
        str(config.path),
        "run",
        str(task_id),
    ]
    env = dict(os.environ)
    runtime = f"/run/user/{os.getuid()}"
    if "XDG_RUNTIME_DIR" not in env and os.path.isdir(runtime):
        env["XDG_RUNTIME_DIR"] = runtime  # systemd-run needs it; a background session has none
    try:
        started = subprocess.Popen(  # noqa: S603
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        if started.wait(LAUNCH_WAIT_SECONDS) == 0:
            return True
        reason = f"終了コード {started.returncode}"
    except subprocess.TimeoutExpired:
        return True  # it runs
    except OSError as exc:
        reason = type(exc).__name__
    try:
        inbox.finish(task_id, "failed", f"作業役を起動できませんでした（{reason}）。")
    except Conflict:
        return True  # it did start, and ended the task itself
    return False


def _find(tasks: list[dict[str, Any]], task_id: int) -> dict[str, Any] | None:
    return next((t for t in tasks if t["id"] == task_id), None)


async def _while_wanted(
    config: Config, inbox: Inbox, task_id: int, work: Coroutine[Any, Any, Any]
) -> Any:
    job = asyncio.ensure_future(work)
    ended = False
    while not ended:
        ended = bool((await asyncio.wait({job}, timeout=LOOK_SECONDS))[0])  # then once more
        try:
            tasks = await asyncio.to_thread(inbox.active_tasks)
        except InboxError:
            continue  # it does not answer now: the work goes on
        task = _find(tasks, task_id)
        if task is None:
            job.cancel()  # and with it the CLI and what it runs
            await asyncio.gather(job, return_exceptions=True)
            raise TakenBack
        await asyncio.to_thread(onward.show, config, inbox, task)
    return job.result()


def _publish(config: Config, inbox: Inbox, task_id: int) -> str:
    """The worker has ended. What is left is the program's, and takes no model."""
    try:
        ended = publish.settle(config, inbox, task_id)
        if ended is None:
            return "stopped"
        _finish(inbox, task_id, session.Outcome(*ended))
    except InboxError:
        return "later"  # what was done is noted: the tick takes the task up again
    return ended[0]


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
            if publish.waiting(config, task_id):
                return _publish(config, inbox, task_id)
            if resume is None:
                before = task["worker"].get("after")
                workspace.prepare(config, project, task_id, before and before["id"])
            session.clean_environment()
            work = session.run(config, project, inbox, task, resume)
            out = asyncio.run(_while_wanted(config, inbox, task_id, work))
            if out.kind in ("done", "unchecked"):
                kind, title = "done" if out.kind == "done" else "failed", out.title
                state = onward.load(config, task_id)
                head, tail = onward.around(state)
                out = session.Outcome(kind, out.text)
                try:
                    stat = workspace.commit(config, task_id)
                except WorkspaceError as exc:
                    stat, out = None, session.Outcome("failed", f"{exc}\n\n---\n{out.text}")
                before = task["worker"].get("after")
                if stat is not None and before:
                    note = (
                        f"作業 {before['id']} の変更は入っていません"
                        "（重ねるものが無く、元のブランチから始めました）。"
                        if workspace.carried(config, task_id) is None
                        else f"作業 {before['id']} の変更も含みます"
                        "（前の Draft PR があれば、merge するのはどちらか一方だけです）。"
                    )
                    out = session.Outcome(out.kind, f"{note}\n\n{out.text}")
                if stat is None and out.kind == "done" and before:
                    # Or a "done" reads as if the change of the task before went out with it.
                    note = (
                        "この作業で変えた所は無いため、commit も GitHub に出すこともしていません。"
                    )
                    out = session.Outcome(out.kind, f"{out.text}\n\n---\n{note}")
                if stat is not None:
                    why = "済んでいないため、GitHub には出しません。"
                    if kind == "done":
                        why = publish.propose(
                            config, project, inbox, task, title, out.text, stat, state
                        )
                        if why is None and publish.goes(config, task_id):
                            return _publish(config, inbox, task_id)
                        if why is None:
                            return "stopped"
                    where = workspace.branch(task_id)
                    out = session.Outcome(
                        kind,
                        f"{out.text}\n\n---\n手元のブランチ {where} に commit しました"
                        f"（push はしていません）。{why}\n\n{stat}",
                    )
                out = session.Outcome(out.kind, onward.fit(head, out.text, tail))
        except TakenBack:
            return "taken back"
        except (WorkspaceError, ConfigError) as exc:
            out = session.Outcome("failed", str(exc))
        except Exception as exc:  # noqa: BLE001 — whatever happened, the owner must hear of it
            # Not the text of the error: it may repeat what the worker was working on.
            why = "サンドボックスが使えません" if "sandbox" in str(exc) else type(exc).__name__
            before = onward.lost(config, task_id)
            out = session.Outcome("failed", f"作業役が止まりました（{why}）。{before}")
        if out.kind == "stopped":
            return "stopped"
        try:
            _finish(inbox, task_id, out)
        except Conflict:
            if _find(inbox.active_tasks(), task_id) is None:
                return "taken back"  # just before it ended
            text = "待っている質問か確認が残ったまま終わりました。"
            _finish(inbox, task_id, session.Outcome("failed", f"{text}\n\n---\n{out.text}"))
            return "failed"
        return out.kind


def _finish(inbox: Inbox, task_id: int, out: session.Outcome) -> None:
    """The work is over and its result is only here: an inbox that restarts must not lose it."""
    for wait in FINISH_WAITS:
        try:
            return inbox.finish(task_id, out.kind, out.text)
        except Conflict:
            raise
        except InboxError:
            time.sleep(wait)
    inbox.finish(task_id, out.kind, out.text)


def _age(stamp: str) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(stamp)).total_seconds()


def _lost(task: dict[str, Any]) -> bool:
    return task["state"] == "running" and _age(task["updated_at"]) > LOST_AFTER_SECONDS


def _take_orders(config: Config, inbox: Inbox) -> list[int]:
    """Start what the owner ordered on the inbox screen, and say what can be ordered."""
    started = []
    try:
        inbox.set_projects(sorted(config.projects))
        for task in inbox.requested():
            if not inbox.start(task["id"]):
                continue
            if task["worker"]["project"] not in config.projects:
                inbox.finish(task["id"], "failed", "プロジェクトが設定から無くなっています。")
                continue
            # The owner wrote it on the screen, all of it. No other task says so of its text.
            said = ahead.said([task["body"]]) if task.get("source") == "manual" else None
            if said is not None:
                ahead.note(config, task["id"], said, task["created_at"])
            if config.onward is not None and task.get("source") == "manual":
                # No model read it. It may go as far as the change, and the screen says so.
                until = onward.first([task["body"]], onward.CHANGE, said)
                onward.note(config, task["id"], until or onward.CHANGE, task["created_at"])
            launch(config, inbox, task["worker"]["project"], task["id"])
            started.append(task["id"])
    except InboxError as exc:  # the checks still have their time
        print(f"sayori-worker: orders: {exc}", file=sys.stderr)
    return started


def tick(config: Config, inbox: Inbox) -> list[int]:
    """Take up the answers and look for lost workers. Returns the tasks it started."""
    answered = inbox.answered()
    ready = {ask["worker"]["task_id"] for ask in answered}
    started = []
    for task_id in sorted(ready):
        # Resume only when every ask of the task is answered: the session has one next step.
        task = _find(inbox.active_tasks(), task_id)
        if task is None:
            continue
        asks = task["worker"]["asks"]
        if any(a["state"] in ("needs_answer", "awaiting_go") for a in asks):
            continue
        if task["worker"]["project"] not in config.projects:
            inbox.finish(task_id, "failed", "プロジェクトが設定から無くなっています。")
            continue
        with workspace.lock(config, task_id) as free:
            if not free:  # the worker that asked has not gone yet
                continue
            if any(onward.narrows(a) for a in answered if a["worker"]["task_id"] == task_id):
                onward.narrow(config, task_id)
            took = [inbox.resumed(a["id"]) for a in asks if a["state"] == "answered"]
        if any(took):
            launch(config, inbox, task["worker"]["project"], task_id)
            started.append(task_id)
    again: list[dict[str, Any]] = []
    for task in filter(_lost, inbox.active_tasks()):
        with workspace.lock(config, task["id"]) as free:
            if free:
                # Again, now that no worker can be there: it may have stopped at a question.
                now = _find(inbox.active_tasks(), task["id"])
                if now is None or not _lost(now):
                    continue
                text = f"作業役が途中で居なくなりました。{onward.lost(config, task['id'])}"
                if publish.waiting(config, task["id"]):
                    next_step = publish.retry(config, task["id"])
                    if next_step == "start" and now["worker"]["project"] in config.projects:
                        again.append(now)
                    if next_step != "over":
                        continue
                    text = publish.given_up(config, task["id"])
                inbox.finish(task["id"], "failed", text)
    for task in again:  # with the lock let go: the run takes it
        launch(config, inbox, task["worker"]["project"], task["id"])
        started.append(task["id"])
    started += _take_orders(config, inbox)
    for task in inbox.active_tasks():
        onward.show(config, inbox, task)  # for those that wait, and have no worker to do it
    # Last: an inbox without checks must not keep the rest from being done.
    for check in inbox.due_checks():
        task = _find(inbox.active_tasks(), check["task_id"])
        if task is None:
            continue
        if task["worker"]["project"] not in config.projects:
            inbox.finish(task["id"], "failed", "プロジェクトが設定から無くなっています。")
            continue
        with workspace.lock(config, task["id"]) as free:
            try:
                took = free and inbox.take_check(check["id"])
            except InboxError as exc:  # the others still have their time
                print(f"sayori-worker: check {check['id']}: {exc}", file=sys.stderr)
                continue
        if took:
            launch(config, inbox, task["worker"]["project"], task["id"])
            started.append(task["id"])
    return started


def dispatch(
    config: Config,
    inbox: Inbox,
    project: str,
    text: str,
    key: str | None = None,
    after: int | None = None,
    said: str | None = None,
    until: str | None = None,
) -> tuple[int, bool]:
    """The number of the task, and whether its worker could be started.

    `said`: what `ahead` made of the owner's own words. Never of `text`, which a model wrote.
    `until`: how far it may go by itself (`onward.first`).
    """
    config.project(project)
    task = inbox.create_task(text, project, key, after)
    task_id = task["id"]
    if said is not None:
        ahead.note(config, task_id, said, task["created_at"])
    if until is not None and config.onward is not None:
        onward.note(config, task_id, until, task["created_at"])
        onward.show(config, inbox, task)  # now, so that the answer of the talk shows it
    return task_id, launch(config, inbox, project, task_id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sayori-worker")
    parser.add_argument("--config", help="設定のファイル")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("dispatch", help="作業を 1 つ始める（依頼文は標準入力）")
    new.add_argument("project")
    commands.add_parser("run", help="1 回分を動かす（内部用）").add_argument("task", type=int)
    commands.add_parser(
        "tick", help="答えの入った作業と、確認の時刻の来た作業を再開する（1 分ごと）"
    )
    commands.add_parser("mcp", help="メインの道具（MCP、標準入出力）")
    commands.add_parser("talk", help="会話役（画面からの話しかけに答え続ける）")
    args = parser.parse_args(argv)
    try:
        config = load(args.config)
        inbox = Inbox(config.inbox_url, config.inbox_token)
        if args.command == "dispatch":
            task_id, started = dispatch(config, inbox, args.project, sys.stdin.read().strip())
            print(task_id)
            return 0 if started else 1
        elif args.command == "run":
            print(run(config, inbox, args.task))
        elif args.command == "mcp":
            from .tools import server  # only here: the other commands do not need it

            server(config, inbox).run("stdio")
        elif args.command == "talk":
            from . import talk  # only here: the other commands do not need it

            return talk.serve(config, inbox, TalkInbox(config.inbox_url, config.inbox_token))
        else:
            tick(config, inbox)
    except (ConfigError, InboxError, WorkspaceError) as exc:
        print(f"sayori-worker: {exc}", file=sys.stderr)
        return 1
    return 0
