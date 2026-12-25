"""The worktree of a task, and the git the program runs outside the sandbox."""

import fcntl
import os
import shlex
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import Config, Project

SETUP_TIMEOUT = 1200


class WorkspaceError(Exception):
    """The message is shown to the owner in the inbox: it has no output of commands."""


def _run(args: list[str], cwd: Path, timeout: int = 120, env: dict[str, str] | None = None) -> str:
    try:
        done = subprocess.run(  # noqa: S603
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceError(f"{args[0]} を実行できませんでした（{type(exc).__name__}）") from None
    if done.returncode != 0:
        raise WorkspaceError(f"{args[0]} が失敗しました（終了コード {done.returncode}）")
    return done.stdout


def git_dir(config: Config, task_id: int) -> Path:
    """Where git keeps this worktree, as noted when it was made (before any worker ran)."""
    return Path((config.task_dir(task_id) / "git-dir").read_text(encoding="utf-8"))


def git(config: Config, task_id: int, *args: str) -> str:
    """git on the worktree, whatever its `.git` file says now, and without hooks."""
    tree = config.worktree(task_id)
    return _run(
        [
            "git",
            f"--git-dir={git_dir(config, task_id)}",
            f"--work-tree={tree}",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "commit.gpgsign=false",
            # git runs inside a nested repository to look at it, with the settings found there.
            "-c",
            "diff.ignoreSubmodules=all",
            "-c",
            "diff.submodule=short",
            "-c",
            "submodule.recurse=false",
            *args,
        ],
        tree,
    )


def branch(task_id: int) -> str:
    return f"worker/{task_id}"


def prepare(config: Config, project: Project, task_id: int) -> None:
    """Make the worktree and put the dependencies in, once, before the worker runs."""
    tree = config.worktree(task_id)
    task = config.task_dir(task_id)
    tree.parent.mkdir(parents=True, exist_ok=True)
    (task / "tmp").mkdir(parents=True, exist_ok=True)
    _run(
        ["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "-q"]
        + ["-b", branch(task_id), str(tree), project.base],
        project.repo,
    )
    place = _run(["git", "rev-parse", "--absolute-git-dir"], tree).strip()
    (task / "git-dir").write_text(place, encoding="utf-8")
    _refuse_nested(config, task_id)
    for command in project.setup:
        # Copies: uv would link its cache in, and a change to such a file changes the cache too.
        _run(["bash", "-c", command], tree, SETUP_TIMEOUT, os.environ | {"UV_LINK_MODE": "copy"})
    _refuse_shared(tree)
    write_test_script(config, project, task_id)


def _refuse_shared(tree: Path) -> None:
    """Stop at a file that has another name outside the worktree.

    The sandbox goes by names: writing to such a file here would change it there as well.
    """
    seen: dict[tuple[int, int], list[int]] = {}
    for folder, _, files in os.walk(tree):
        for name in files:
            info = os.lstat(os.path.join(folder, name))
            if info.st_nlink > 1:
                seen.setdefault((info.st_dev, info.st_ino), [info.st_nlink, 0])[1] += 1
    if any(links > here for links, here in seen.values()):
        raise WorkspaceError(
            "作業の準備で入れた依存が、作業場所の外のファイルとつながっています"
            "（ハードリンク）。setup のコマンドを、コピーで入れる形にしてください"
        )


def write_test_script(config: Config, project: Project, task_id: int) -> None:
    lines = [
        "#!/usr/bin/env bash",
        "# 登録したテストを名前で走らせる。worktree の外にあり、作業役は変えられない。",
        "set -euo pipefail",
        'export UV_CACHE_DIR="${TMPDIR:-/tmp}/uv-cache" UV_OFFLINE=1',
        'case "${1:-}" in',
        *(f"  {shlex.quote(n)}) {command} ;;" for n, command in project.tests.items()),
        '  *) echo "unknown test" >&2; exit 2 ;;',
        "esac",
    ]
    script = test_script(config, task_id)
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script.chmod(0o755)


def test_script(config: Config, task_id: int) -> Path:
    return config.task_dir(task_id) / "worker-test"


def test_commands(config: Config, project: Project, task_id: int) -> list[str]:
    return [f"{test_script(config, task_id)} {name}" for name in project.tests]


def _refuse_nested(config: Config, task_id: int) -> None:
    """Stop at a repository inside the worktree: its settings would run outside the sandbox."""
    listed = git(config, task_id, "ls-files", "--stage")
    if any(line.startswith("160000 ") for line in listed.splitlines()):
        raise WorkspaceError(
            "作業場所の中に別の git リポジトリがあるため、commit していません"
            "（submodule は扱えません）"
        )


def commit(config: Config, task_id: int) -> str | None:
    """Commit what changed, on this host only. Returns the short stat, or None for no change.

    The message says nothing of the request: the branch may go to a public place later.
    """
    _refuse_nested(config, task_id)  # `add` looks into the ones git knows already
    git(config, task_id, "add", "--all")
    try:
        _refuse_nested(config, task_id)
    except WorkspaceError:
        # Forget it again, or the next plain `git status` of the owner would look into it.
        git(config, task_id, "read-tree", "HEAD")
        raise
    if not git(config, task_id, "diff", "--cached", "--name-only").strip():
        return None
    message = f"作業 {task_id} の変更\n\nCo-Authored-By: Claude <noreply@anthropic.com>"
    git(config, task_id, "commit", "-q", "-m", message)
    return git(
        config,
        task_id,
        "-c",
        "core.quotePath=false",
        "show",
        "--stat=300,250",
        "--summary",
        "--format=",
        "HEAD",
    ).strip()


@contextmanager
def lock(config: Config, task_id: int) -> Iterator[bool]:
    """Held while a worker of this task runs. Yields False when another process holds it."""
    folder = config.task_dir(task_id)
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)
