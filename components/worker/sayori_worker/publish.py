"""Put a finished task on GitHub: a push of its one commit and a Draft PR, after the owner's GO.

The program does it, not the worker, and only what the owner saw: the commit is named by its hash,
and the title and the text are the ones that were shown.
"""

import asyncio
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from . import workspace
from .config import Config, Project
from .inbox import Conflict, Inbox, InboxError, NeedsGo, Refused, stored
from .workspace import WorkspaceError

TOOL = "publish"
TITLE_MAX = 70
MAX_TRIES = 3
RETRY_SECONDS = 900  # the launcher may build a shell first
FOOTER = "🤖 作業役（Claude）が作った変更です。"


def _file(config: Config, task_id: int) -> Path:
    return config.task_dir(task_id) / "publish.json"


def _call(task_id: int) -> str:
    return f"{TOOL}-{task_id}"  # one for a task


def waiting(config: Config, task_id: int) -> bool:
    """The work is over, and the owner was asked whether it goes to GitHub."""
    return _file(config, task_id).exists()


def _ask(inbox: Inbox, task_id: int, asked: dict[str, Any]) -> dict[str, Any]:
    """Store the ask, or read the one that is there: the inbox keeps one for a call."""
    return asyncio.run(stored(lambda: inbox.ask(task_id, _call(task_id), TOOL, asked)))


def _known(config: Config, task_id: int, repository: str) -> str | None:
    """The remote that is this repository: only what it has is on GitHub already."""
    places = {url(repository), url(repository).removesuffix(".git")}
    for prefix in ("git@github.com:", "ssh://git@github.com/"):
        places |= {prefix + repository, f"{prefix}{repository}.git"}
    for name in workspace.git(config, task_id, "remote").split():
        if workspace.git(config, task_id, "remote", "get-url", name).strip() in places:
            return name
    return None


def _title(text: str) -> str:
    plain = "".join(c for c in " ".join(text.split()) if c.isprintable())
    return plain[:TITLE_MAX].strip()


def _asked(
    config: Config, project: Project, task_id: int, title: str, report: str, stat: str
) -> dict[str, Any] | str:
    """What the owner is shown, or why this change stays on this host."""
    if project.github is None:
        return "このプロジェクトには、GitHub の相手が登録されていません。"
    known = _known(config, task_id, project.github)
    if known is None:
        return "元のリポジトリの remote に、登録された GitHub の相手がありません。"
    head = workspace.git(config, task_id, "rev-parse", "HEAD").strip()
    # What GitHub does not have yet would go with it, and the owner sees this one commit only.
    new = workspace.git(config, task_id, "rev-list", "--count", head, "--not", f"--remotes={known}")
    if new.strip() != "1":
        return "元のブランチに、まだ GitHub に無い commit があります。"
    changed = workspace.git(
        config, task_id, "diff", "--name-only", "--no-renames", "-z", f"{head}~1", head
    )
    return {
        "repository": project.github,
        "base": project.base.removeprefix(f"{known}/"),
        "branch": workspace.branch(task_id),
        "commit": head,
        "files": stat,
        "workflows": any(name.startswith(".github/") for name in changed.split("\0")),
        "title": _title(title) or f"作業 {task_id} の変更",
        "body": f"{report}\n\n{FOOTER}".replace("\0", ""),
    }


def _save(config: Config, task_id: int, saved: dict[str, Any]) -> None:
    """In one step: a half-written file would lose the report."""
    file = _file(config, task_id)
    new = file.with_suffix(".new")
    new.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    new.replace(file)


def _load(config: Config, task_id: int) -> dict[str, Any]:
    return json.loads(_file(config, task_id).read_text(encoding="utf-8"))


def propose(
    config: Config, project: Project, inbox: Inbox, task_id: int, title: str, report: str, stat: str
) -> str | None:
    """Ask the owner. None when it was asked, else why this change stays on this host."""
    try:
        asked = _asked(config, project, task_id, title, report, stat)
    except WorkspaceError as exc:
        return f"GitHub に出す準備ができませんでした（{exc}）。"
    if isinstance(asked, str):
        return asked
    _save(config, task_id, {"asked": asked, "report": report, "tries": 0})
    try:
        _ask(inbox, task_id, asked)
    except (Conflict, NeedsGo, Refused):
        _file(config, task_id).unlink()
        return "GitHub に出すかを、受信箱で聞けませんでした。"
    except InboxError:
        pass  # it does not answer now: the tick takes the task up again and asks then
    return None


def retry(config: Config, task_id: int) -> str:
    """For a task whose program is gone: `start` it again, `wait` for that one, or it is `over`."""
    saved = _load(config, task_id)
    if saved["tries"] and time.time() - _file(config, task_id).stat().st_mtime < RETRY_SECONDS:
        return "wait"
    if saved["tries"] >= MAX_TRIES:
        return "over"
    _save(config, task_id, saved | {"tries": saved["tries"] + 1})
    return "start"


def given_up(config: Config, task_id: int) -> str:
    saved = _load(config, task_id)
    branch = saved["asked"]["branch"]
    return (
        "GitHub に出す処理が途中で止まりました。ブランチか Draft PR が出ているかもしれません"
        f"（{saved['asked']['repository']} の {branch}）。\n\n---\n{saved['report']}"
    )


def _gh(args: list[str], cwd: Path, text: str = "") -> str | None:
    """The output, or None when it failed. Its error text is left out: it may name an account."""
    try:
        done = subprocess.run(  # noqa: S603
            ["gh", *args], cwd=cwd, input=text, capture_output=True, text=True, timeout=120
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def url(repository: str) -> str:
    return f"https://github.com/{repository}.git"


def settle(config: Config, inbox: Inbox, task_id: int) -> tuple[str, str] | None:
    """Do what the owner answered. Returns how the task ends and the text for the owner, or None
    while there is no answer. Safe to do again: it may have stopped half way."""
    saved = _load(config, task_id)
    if "ended" not in saved:
        ended = _settle(config, inbox, task_id, saved["asked"])
        if ended is None:
            return None
        # First, so a report that is cut still says it.
        kind, what = ended
        saved["ended"] = [kind, f"{what}\n\n{saved['asked']['files']}\n\n---\n{saved['report']}"]
        _save(config, task_id, saved)
    kind, text = saved["ended"]
    return kind, text


def _settle(
    config: Config, inbox: Inbox, task_id: int, asked: dict[str, Any]
) -> tuple[str, str] | None:
    kept = f"変更は手元のブランチ {asked['branch']} にあります。"
    ask = _ask(inbox, task_id, asked)
    if ask["worker"]["input"] != asked:
        return "failed", f"本人が見た内容と違うため、GitHub に出していません。{kept}"
    if ask["state"] != "resumed":
        return None
    answer = ask["worker"]["answer"] or {}
    if answer.get("allow") is not True:
        reason = f"（{answer['reason']}）" if answer.get("reason") else ""
        return "done", f"却下されたので、GitHub に出していません{reason}。{kept}"
    try:
        workspace.git(
            config,
            task_id,
            # Only gh's sign-in, whatever helper the owner's own settings name.
            "-c",
            "credential.helper=",
            "-c",
            "credential.helper=!gh auth git-credential",
            "push",
            "-q",
            url(asked["repository"]),
            f"{asked['commit']}:refs/heads/{asked['branch']}",
        )
    except WorkspaceError as exc:
        return "failed", f"GitHub に出せませんでした（{exc}）。{kept}"
    where = ["--repo", asked["repository"], "--head", asked["branch"]]
    folder = config.task_dir(task_id)
    # One may be there from a try that stopped half way.
    link = _gh(
        ["pr", "list", *where, "--state", "all", "--json", "url", "--jq", '.[0].url // ""'], folder
    ) or _gh(
        ["pr", "create", *where, "--draft", "--base", asked["base"], "--title", asked["title"]]
        + ["--body-file", "-"],
        folder,
        asked["body"],
    )
    if not link:
        return (
            "failed",
            f"ブランチ {asked['branch']} は GitHub に出しましたが、Draft PR を作れませんでした。",
        )
    return "done", f"Draft PR を出しました：{link}"
