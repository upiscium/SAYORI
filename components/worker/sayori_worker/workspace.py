"""The worktree of a task, and the git the program runs outside the sandbox."""

import fcntl
import os
import re
import shlex
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import Config, Project

SETUP_TIMEOUT = 1200
# What `setup` reads: a change to one of these needs other dependencies than the base has.
DEPENDENCY_FILES = re.compile(
    r"(^|/)(pyproject\.toml|uv\.(lock|toml)|setup\.(py|cfg)|\.python-version|[^/]*requirements[^/]*"
    r"|package(-lock)?\.json|npm-shrinkwrap\.json|\.npmrc|pnpm-lock\.yaml|yarn\.lock"
    r"|Cargo\.(toml|lock)|go\.(mod|sum)|flake\.(nix|lock))$"
)


class WorkspaceError(Exception):
    """The message is shown to the owner in the inbox: it has no output of commands."""


def _run(args: list[str], cwd: Path, timeout: int = 120, env: dict[str, str] | None = None) -> str:
    try:
        done = subprocess.run(  # noqa: S603
            args,
            cwd=cwd,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceError(f"{args[0]} を実行できませんでした（{type(exc).__name__}）") from None
    if done.returncode != 0:
        raise WorkspaceError(f"{args[0]} が失敗しました（終了コード {done.returncode}）")
    # As it is: `text=True` would turn a CR inside a line or a name into the end of it.
    return done.stdout.decode(errors="replace")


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


def _repo_git(project: Project, *args: str) -> str:
    return _run(["git", "-c", "core.hooksPath=/dev/null", *args], project.repo)


def _refresh(project: Project) -> None:
    """Bring a base like `origin/main` up to date, or a change merged since is not seen."""
    remote, _, name = project.base.partition("/")
    if not name or remote not in _repo_git(project, "remote").split():
        return
    what = f"+refs/heads/{name}:refs/remotes/{remote}/{name}"
    command = ["git", "-c", "core.hooksPath=/dev/null", "fetch", "-q", "--no-tags"]
    command += ["--no-recurse-submodules", "--no-auto-maintenance", remote, what]
    try:
        _run(command, project.repo, env=os.environ | {"GIT_TERMINAL_PROMPT": "0"})
    except WorkspaceError:
        pass  # no network: what is here is what the task starts from


def _on_top(project: Project, base: str, ref: str) -> str:
    """The tree of `base` with the one commit of `ref`. Fails when it does not fit."""
    return _repo_git(
        project, "merge-tree", "--write-tree", f"--merge-base={ref}~1", base, ref
    ).strip()


def _merged(project: Project, base: str, ref: str) -> bool:
    """Whether the change of `ref` was in the base at some point, as after a squash merge.

    What the base took back or went on to change since then must not come again.
    """
    names = _repo_git(project, "diff", "--name-only", "--no-renames", "-z", f"{ref}~1", ref)
    paths = [n for n in names.split("\0") if n]
    since = _repo_git(
        project,
        "--literal-pathspecs",
        "rev-list",
        "--first-parent",
        f"{ref}~1..{base}",
        "--",
        *paths,
    )
    for commit in since.split():
        try:
            tree = _on_top(project, commit, ref)
        except WorkspaceError:
            continue
        if tree == _repo_git(project, "rev-parse", f"{commit}^{{tree}}").strip():
            return True
    return False


def _keep_left(config: Config, project: Project, base: str, after: int) -> None:
    """Commit what the task before left in its worktree: one that failed did not come to that."""
    if not (config.task_dir(after) / "git-dir").exists() or not config.worktree(after).exists():
        return
    ref = f"refs/heads/{branch(after)}"
    if not _repo_git(project, "for-each-ref", "--format=%(refname)", ref).strip():
        return
    if _repo_git(project, "rev-list", "--count", ref, f"^{base}").strip() != "0":
        return
    with lock(config, after) as free:
        if free and commit(config, after, unchanged_too=True) is not None:
            _left_file(config, after).touch()


def _left_file(config: Config, task_id: int) -> Path:
    """There when the change of this task was committed for the next one: nobody saw it yet."""
    return config.task_dir(task_id) / "left"


def _carry(project: Project, base: str, after: int) -> str | None:
    """The files of `base` with the change of the task before on top, as a git tree.

    None when there is nothing to put on top, or it was merged before. Only git's own data is
    written: nothing of that change is on disk yet, and nothing of it runs.
    """
    ref = f"refs/heads/{branch(after)}"
    if not _repo_git(project, "for-each-ref", "--format=%(refname)", ref).strip():
        return None
    count = _repo_git(project, "rev-list", "--count", ref, f"^{base}").strip()
    if count == "0":
        return None
    if count != "1":
        raise WorkspaceError(
            f"前の作業のブランチ {branch(after)} に commit が {count} つあるため、"
            "続きを始めていません。"
            "先に merge してから、新しい作業として頼んでください"
        )
    if _merged(project, base, ref):
        return None
    try:
        tree = _on_top(project, base, ref)
    except WorkspaceError:
        raise WorkspaceError(
            "前の作業の変更を、今の元のブランチに重ねられませんでした（同じ所が変わっていると起きます）。"
            "前の変更を merge してから（済んでいればそのまま）、新しい作業として頼んでください"
        ) from None
    changed = _repo_git(project, "diff", "--name-only", "--no-renames", "-z", base, tree)
    names = [n for n in changed.split("\0") if n]
    if any(DEPENDENCY_FILES.search(n) for n in names):
        raise WorkspaceError(
            "前の作業が依存の設定を変えているため、続きを始めていません。先に merge してください"
        )
    return tree if names else None


def _carried_file(config: Config, task_id: int) -> Path:
    return config.task_dir(task_id) / "carried"


def carried(config: Config, task_id: int) -> int | None:
    """The task whose change is in this worktree from the start, if any."""
    file = _carried_file(config, task_id)
    return int(file.read_text(encoding="utf-8").split()[0]) if file.exists() else None


def prepare(config: Config, project: Project, task_id: int, after: int | None = None) -> None:
    """Make the worktree and put the dependencies in, once, before the worker runs.

    `after`: the task this one goes on from. Its change comes last: `setup` runs outside the
    sandbox, so it must never see what a worker wrote.
    """
    _refresh(project)
    base = _repo_git(project, "rev-parse", "--verify", f"{project.base}^{{commit}}").strip()
    change = None
    if after is not None:
        _keep_left(config, project, base, after)
        change = _carry(project, base, after)
    tree = config.worktree(task_id)
    task = config.task_dir(task_id)
    tree.parent.mkdir(parents=True, exist_ok=True)
    (task / "tmp").mkdir(parents=True, exist_ok=True)
    _repo_git(project, "worktree", "add", "-q", "-b", branch(task_id), str(tree), base)
    place = _run(["git", "rev-parse", "--absolute-git-dir"], tree).strip()
    (task / "git-dir").write_text(place, encoding="utf-8")
    _refuse_nested(config, task_id)
    for command in project.setup:
        # Copies: uv would link its cache in, and a change to such a file changes the cache too.
        _run(["bash", "-c", command], tree, SETUP_TIMEOUT, os.environ | {"UV_LINK_MODE": "copy"})
    _refuse_shared(tree)
    if change is not None:
        try:  # a file `setup` wrote again as it was is no change
            git(config, task_id, "update-index", "-q", "--refresh")
        except WorkspaceError:
            pass  # there is a real one: the next step stops if it is in the way
        git(config, task_id, "read-tree", "-m", "-u", base, change)
        _carried_file(config, task_id).write_text(f"{after} {change}", encoding="utf-8")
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


def snapshot(config: Config, task_id: int) -> str:
    """A name for the files as they are. What git has as staged stays as it was."""
    _refuse_nested(config, task_id)
    before = git(config, task_id, "write-tree").strip()
    try:
        git(config, task_id, "add", "--all")
        _refuse_nested(config, task_id)
        return git(config, task_id, "write-tree").strip()
    finally:
        git(config, task_id, "read-tree", before)


def commit(config: Config, task_id: int, unchanged_too: bool = False) -> str | None:
    """Commit what changed, on this host only. Returns the short stat, or None for no change.

    Only the change of the task before, as it came, is no change either, but for `unchanged_too`
    and when that task failed before its own commit: then this is the first that shows it.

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
    file = _carried_file(config, task_id)
    before = carried(config, task_id)
    if not unchanged_too and before is not None and not _left_file(config, before).exists():
        if (
            file.read_text(encoding="utf-8").split()[1]
            == git(config, task_id, "write-tree").strip()
        ):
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
