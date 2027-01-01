"""Put a finished task on GitHub: a push of its one commit and a Draft PR, after the owner's GO.

The GO comes at the end, or came with the order (「Draft PRまで」, see `ahead`). In that case the
program looks for what should not be in public first, and asks after all when it finds something.

The program does it, not the worker, and only what the owner saw: the commit is named by its hash,
and the title and the text are the ones that were shown.
"""

import asyncio
import json
import re
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import ahead, later, leaks, onward, workspace
from .config import Config, Project
from .inbox import Conflict, Inbox, InboxError, NeedsGo, Refused, stored
from .policy import QUESTION_TOOL
from .workspace import WorkspaceError

TOOL = "publish"
TITLE_MAX = 70
MAX_TRIES = 3
RETRY_SECONDS = 900  # the launcher may build a shell first
WHY = "聞く理由"  # the name under which the owner sees it
MAX_ADDED = 400_000  # characters the check reads
# What counts from the moment it is out (CI and what it puts in), and what this check is made of.
GUARDED = re.compile(
    r"(^|/)(\.github|\.kumiki|\.claude|deploy|nix)/"
    r"|(^|/)(\.env[^/]*|\.gitattributes|\.gitmodules|\.mcp\.json|CODEOWNERS|[Jj]ustfile"
    r"|Dockerfile[^/]*|action\.ya?ml|(docker-)?compose[^/]*\.ya?ml)$"
    r"|(^|/)sayori_worker/(ahead|onward|leaks|publish|policy|hook)\.py$|(^|/)sayori_inbox/auth\.py$"
)
# The state of the CI of a Draft PR, and nothing beside it: no pipe, no second command, no `--jq`.
# The repository must be named: else gh takes one from where it runs.
CI = re.compile(
    r"gh pr checks [0-9]{1,9}(?: --required)?(?: --json [A-Za-z,]{1,100})?"
    r" (?:--repo|-R) ([\w.-]+/[\w.-]+)",
    re.ASCII,
)
DONE = "Draft PR を出しました"
FOOTER = "🤖 作業役（Claude）が作った変更です。"


def _file(config: Config, task_id: int) -> Path:
    return config.task_dir(task_id) / "publish.json"


def _call(task_id: int) -> str:
    return f"{TOOL}-{task_id}"  # one for a task


def waiting(config: Config, task_id: int) -> bool:
    """The work is over, and the owner was asked whether it goes to GitHub."""
    return _file(config, task_id).exists()


def _ask(
    inbox: Inbox, task_id: int, asked: dict[str, Any], went_ahead: bool = False
) -> dict[str, Any]:
    """Store the ask, or read the one that is there: the inbox keeps one for a call."""
    more = {"ahead": True} if went_ahead else {}
    return asyncio.run(stored(lambda: inbox.ask(task_id, _call(task_id), TOOL, asked, **more)))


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
    return {
        "repository": project.github,
        "base": project.base.removeprefix(f"{known}/"),
        "branch": workspace.branch(task_id),
        "commit": head,
        "files": stat,
        "workflows": any(n.startswith(".github/") for n in _names(config, task_id, head)),
        "title": _title(title) or f"作業 {task_id} の変更",
        "body": f"{report}\n\n{FOOTER}".replace("\0", ""),
    }


def _names(config: Config, task_id: int, commit: str) -> list[str]:
    names = workspace.git(
        config, task_id, "diff", "--name-only", "--no-renames", "-z", f"{commit}~1", commit
    )
    return [n for n in names.split("\0") if n]


def _added(config: Config, task_id: int, commit: str) -> Iterator[tuple[str, str]]:
    """Every line the commit adds, with its place, and what else of the commit is in public."""
    names = _names(config, task_id, commit)
    for name in names:
        yield "ファイルの名前", name
        # `--text`: a `.gitattributes` of the worker could else make git leave the lines out.
        diff = workspace.git(
            config,
            task_id,
            *("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--text"),
            *("--unified=0", f"{commit}~1", commit, "--", f":(top,literal){name}"),
        )
        number, inside = 0, False
        for line in diff.split("\n"):
            head = re.match(r"@@ -\S+ \+(\d+)", line)
            if head:
                number, inside = int(head[1]), True
            elif inside and line.startswith("+"):
                yield f"{name} の {number} 行目", line[1:]
                number += 1
    for line in workspace.git(config, task_id, "log", "-1", "--format=%B", commit).split("\n"):
        yield "commit の文", line


def _people(config: Config, task_id: int, *what: str) -> set[str]:
    return set(
        workspace.git(config, task_id, "log", "--format=%an <%ae>%n%cn <%ce>", *what).split("\n")
    ) - {""}


def _only_ci(command: Any, repository: str) -> bool:
    """Whether this command does nothing but read the CI of the repository the change goes to.
    What it prints is on GitHub already, in the same place."""
    found = CI.fullmatch(command) if isinstance(command, str) else None
    return found is not None and found[1].lower() == repository.lower()


def _reached_out(inbox: Inbox, task: dict[str, Any], repository: str) -> bool:
    """The owner let the worker do something outside its sandbox: what it saw there may be in the
    text in a form no program knows."""
    for check in task["worker"].get("checks", []):
        if check.get("command") and not _only_ci(check["command"], repository):
            return True
    for ask in task["worker"]["asks"]:
        worker = inbox.get_ask(ask["id"])["worker"]
        if worker["tool"] == QUESTION_TOOL or (worker["answer"] or {}).get("allow") is not True:
            continue
        runs = worker["tool"] in ("Bash", later.TOOL)
        if not (runs and _only_ci(worker["input"].get("command"), repository)):
            return True
    return False


def _second_thought(inbox: Inbox, task: dict[str, Any]) -> bool:
    """The owner wrote of going out in an answer to the worker, after the order."""
    for ask in task["worker"]["asks"]:
        answer = inbox.get_ask(ask["id"])["worker"]["answer"] or {}
        # With the questions: 「GitHub に出してよいですか？」「いいえ」.
        texts = [answer.get("reason") or ""]
        texts += [f"{q}\n{a}" for q, a in (answer.get("answers") or {}).items()]
        if any(map(ahead.takes_back, texts)):
            return True
    return False


def _why_ask(
    config: Config, inbox: Inbox, task: dict[str, Any], asked: dict[str, Any]
) -> str | None:
    """Why this change does not go without a look of the owner. None: it goes."""
    task_id, commit = task["id"], asked["commit"]
    if config.hidden is None:
        return "この使い方は、設定で止まっています"
    if onward.of(config, inbox, task_id) == onward.REPORT:
        return "「調べるだけ」に変わっています"
    if _reached_out(inbox, task, asked["repository"]):
        return "作業の途中で、隔離の外の操作を許可しています"
    if _second_thought(inbox, task):
        return "作業の途中の答えに、出す前に見たい、または出さない、と読める所がありました"
    # Also when it changed nothing: the worker was told its report.
    before = (task["worker"].get("after") or {}).get("id") or workspace.carried(config, task_id)
    if before is not None and not _went_out(config, before):
        return f"前の作業 {before} の続きで、その結果はまだ GitHub に出ていません"
    guarded = [
        n
        for n in _names(config, task_id, commit)
        if GUARDED.search(n) or workspace.DEPENDENCY_FILES.search(n)
    ]
    if guarded:
        return "出した時点で効くものか、守りの部分を変えています（" + "、".join(guarded[:5]) + "）"
    if not _people(config, task_id, "-1", commit) <= _people(config, task_id, f"{commit}~1"):
        return "commit に付く名前かメールアドレスが、このリポジトリで初めてのものです"
    if any(re.search(r"[\ufffd\x00-\x1f]", n) for n in _names(config, task_id, commit)):
        return "名前を読めないファイルが入っています"
    counts = workspace.git(
        config, task_id, "diff", "--numstat", "--no-renames", "-z", f"{commit}~1", commit
    )
    if any(c.startswith("-\t") for c in counts.split("\0")):
        return "文として読めないファイル（画像など）が入っています"
    lines = list(_added(config, task_id, commit))
    # git looks for NUL at the start only. The other is what is left of a text that is not UTF-8.
    if any("\0" in line or "\ufffd" in line for _, line in lines):
        return "文として読めないファイルが入っています"
    if sum(len(line) + 1 for _, line in lines) > MAX_ADDED:
        return "変更が大きく、全部は調べられません"
    lines += [("題", asked["title"])]
    lines += [("本文", line) for line in asked["body"].split("\n")]
    found = leaks.find(lines, config.hidden)
    return "公開してよいか分からないものがあります：" + "／".join(found) if found else None


def _went_out(config: Config, task_id: int) -> bool:
    if not waiting(config, task_id):
        return False
    return _load(config, task_id).get("ended", ["", ""])[1].startswith(DONE)


def goes(config: Config, task_id: int) -> bool:
    """It was allowed with the order: there is nothing to wait for."""
    return waiting(config, task_id) and _load(config, task_id).get("ahead") is True


def _save(config: Config, task_id: int, saved: dict[str, Any]) -> None:
    """In one step: a half-written file would lose the report."""
    file = _file(config, task_id)
    new = file.with_suffix(".new")
    new.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    new.replace(file)


def _load(config: Config, task_id: int) -> dict[str, Any]:
    return json.loads(_file(config, task_id).read_text(encoding="utf-8"))


def _said(config: Config, inbox: Inbox, task_id: int) -> str | None:
    try:
        return ahead.of(config, inbox, task_id)
    except InboxError:  # `settle` looks again, and nothing goes out before that
        return ahead.noted(config, task_id)


def propose(
    config: Config,
    project: Project,
    inbox: Inbox,
    task: dict[str, Any],
    title: str,
    report: str,
    stat: str,
    state: onward.State | None = None,
) -> str | None:
    """Ask the owner, or note that it goes without. None when that is done, else why this change
    stays on this host."""
    task_id = task["id"]
    try:
        asked = _asked(config, project, task_id, title, report, stat)
    except WorkspaceError as exc:
        return f"GitHub に出す準備ができませんでした（{exc}）。"
    if isinstance(asked, str):
        return asked
    # For the owner only: the title and the body are all that goes out.
    state = state or onward.State()
    asked |= {onward.WENT: state.went} if state.went else {}
    asked |= {onward.LEFT: state.left} if state.left else {}
    free = False
    said = _said(config, inbox, task_id)
    # The owner wrote it, so they hear why they are asked after all.
    if said not in (None, ahead.NOT_ASKED):
        why: str | None = said
        if said == ahead.GO:
            try:
                why = _why_ask(config, inbox, task, asked)
            except Exception as exc:  # noqa: BLE001 — a check that fails has found nothing out
                why = f"出す前の検査が動きませんでした（{type(exc).__name__}）"
        free = why is None
        if why is not None:
            asked[WHY] = f"「Draft PRまで」とありましたが、聞きます。{why}"
    saved = {"asked": asked, "report": report, "tries": 0, "ahead": free}
    saved["around"] = list(onward.around(state))
    _save(config, task_id, saved)
    if free and (said := _said(config, inbox, task_id)) != ahead.GO:  # while it was checked
        asked[WHY], free = f"「Draft PRまで」とありましたが、聞きます。{said}", False
        _save(config, task_id, saved | {"ahead": False})
    try:
        try:
            _ask(inbox, task_id, asked, free)
        except Refused:
            if not free:
                raise
            _save(config, task_id, saved | {"ahead": False})  # an inbox of the version before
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


def _hold(
    config: Config, inbox: Inbox, task_id: int, saved: dict[str, Any], why: str
) -> dict[str, Any]:
    """Ask after all, unless the inbox has it as allowed already."""
    asked = saved["asked"] | {WHY: f"「Draft PRまで」とありましたが、聞きます。{why}"}
    if _ask(inbox, task_id, asked)["worker"]["input"] == saved["asked"]:
        return saved
    saved = saved | {"asked": asked, "ahead": False}
    _save(config, task_id, saved)
    return saved


def settle(config: Config, inbox: Inbox, task_id: int) -> tuple[str, str] | None:
    """Do what the owner answered. Returns how the task ends and the text for the owner, or None
    while there is no answer. Safe to do again: it may have stopped half way."""
    saved = _load(config, task_id)
    wanted = "ended" not in saved and saved.get("ahead") is True
    if wanted and (said := ahead.of(config, inbox, task_id)) != ahead.GO:
        saved = _hold(config, inbox, task_id, saved, said or "")  # taken back since it was checked
    if "ended" not in saved:
        try:
            ended = _settle(config, inbox, task_id, saved["asked"], saved.get("ahead") is True)
        except Refused:
            if saved.get("ahead") is not True:
                raise
            # The owner pressed 「出す前に聞く」 just now. Or the inbox was put back to the version
            # before, which cannot take it as allowed.
            why = ahead.of(config, inbox, task_id)
            why = "受信箱が前の版でした" if why in (None, ahead.GO) else why
            saved = _hold(config, inbox, task_id, saved, why)
            ended = _settle(config, inbox, task_id, saved["asked"], False)
        if ended is None:
            return None
        # First, so a report that is cut still says it.
        kind, what = ended
        head, tail = saved.get("around", ["", ""])
        report = f"{saved['asked']['files']}\n\n---\n{saved['report']}"
        saved["ended"] = [kind, onward.fit(f"{what}\n\n{head}".strip(), report, tail)]
        _save(config, task_id, saved)
    kind, text = saved["ended"]
    return kind, text


def _settle(
    config: Config, inbox: Inbox, task_id: int, asked: dict[str, Any], went_ahead: bool
) -> tuple[str, str] | None:
    kept = f"変更は手元のブランチ {asked['branch']} にあります。"
    ask = _ask(inbox, task_id, asked, went_ahead)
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
            "--no-follow-tags",  # a tag that is only here would go out unseen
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
    how = "（「Draft PRまで」と頼まれていたので、聞かずに）" if answer.get("ahead") else ""
    return "done", f"{DONE}{how}：{link}"
