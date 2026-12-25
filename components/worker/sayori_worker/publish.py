"""Put a finished task on GitHub: a push of its one commit and a Draft PR, after the owner's GO.

The program does it, not the worker, and only what the owner saw: the commit is named by its hash,
and the title and the text are the ones that were shown.
"""

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

from . import workspace
from .config import Config, Project
from .inbox import Inbox, InboxError, stored
from .workspace import WorkspaceError

TOOL = "publish"
TITLE_MAX = 70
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


def propose(
    config: Config, project: Project, inbox: Inbox, task_id: int, title: str, report: str, stat: str
) -> str | None:
    """Ask the owner. None when it was asked, else why this change stays on this host."""
    if project.github is None:
        return "このプロジェクトには、GitHub の相手が登録されていません。"
    head = workspace.git(config, task_id, "rev-parse", "HEAD").strip()
    # What GitHub does not have yet would go with it, and the owner sees this one commit only.
    new = workspace.git(config, task_id, "rev-list", "--count", head, "--not", "--remotes")
    if new.strip() != "1":
        return "元のブランチに、まだ GitHub に無い commit があります。"
    changed = workspace.git(
        config, task_id, "diff", "--name-only", "--no-renames", "-z", f"{head}~1", head
    )
    asked = {
        "repository": project.github,
        "base": project.base.removeprefix("origin/"),
        "branch": workspace.branch(task_id),
        "commit": head,
        "files": stat,
        "workflows": any(name.startswith(".github/") for name in changed.split("\0")),
        "title": " ".join(title.split())[:TITLE_MAX] or f"作業 {task_id} の変更",
        "body": f"{report}\n\n{FOOTER}",
    }
    saved = {"asked": asked, "report": report}
    _file(config, task_id).write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    try:
        _ask(inbox, task_id, asked)
    except InboxError:
        _file(config, task_id).unlink()
        return "GitHub に出すかを、受信箱で聞けませんでした。"
    return None


def _gh(args: list[str], cwd: Path, text: str) -> str | None:
    """The output, or None when it failed. Its error text is left out: it may name an account."""
    try:
        done = subprocess.run(  # noqa: S603
            ["gh", *args], cwd=cwd, input=text, capture_output=True, text=True, timeout=120
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def url(repository: str) -> str:
    return f"https://github.com/{repository}.git"


def settle(config: Config, inbox: Inbox, task_id: int) -> tuple[str, str]:
    """Do what the owner answered. Returns how the task ends, and the text for the owner."""
    saved = json.loads(_file(config, task_id).read_text(encoding="utf-8"))
    asked, report = saved["asked"], saved["report"]
    kept = f"変更は手元のブランチ {asked['branch']} にあります。\n\n{asked['files']}"
    ask = _ask(inbox, task_id, asked)
    answer = ask["worker"]["answer"] or {}
    if ask["state"] != "resumed" or ask["worker"]["input"] != asked:
        return (
            "failed",
            f"{report}\n\n---\n本人が見た内容と違うため、GitHub に出していません。{kept}",
        )
    if answer.get("allow") is not True:
        reason = f"（{answer['reason']}）" if answer.get("reason") else ""
        return "done", f"{report}\n\n---\n却下されたので、GitHub に出していません{reason}。{kept}"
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
        return "failed", f"{report}\n\n---\nGitHub に出せませんでした（{exc}）。{kept}"
    link = _gh(
        ["pr", "create", "--draft", "--repo", asked["repository"], "--base", asked["base"]]
        + ["--head", asked["branch"], "--title", asked["title"], "--body-file", "-"],
        config.task_dir(task_id),
        asked["body"],
    )
    if link is None:
        return (
            "failed",
            f"{report}\n\n---\nブランチ {asked['branch']} は GitHub に出しましたが、"
            f"Draft PR を作れませんでした。\n\n{asked['files']}",
        )
    return "done", f"{report}\n\n---\nDraft PR を出しました：{link}\n\n{asked['files']}"
