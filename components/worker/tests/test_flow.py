"""The gate, the runs and the tick, with a real git repository and an inbox in memory."""

import asyncio
import os
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sayori_worker import ahead, cli, later, publish, session, workspace
from sayori_worker.config import Config, Project
from sayori_worker.inbox import Conflict, InboxError, NeedsGo, Refused

OUT = {"dangerouslyDisableSandbox": True}  # what still waits for the owner
QUESTION = {"questions": [{"question": "色は？"}]}


class FakeInbox:
    """The rules of inbox-api this component leans on."""

    def __init__(self):
        self.tasks, self.asks, self.checks, self.down = {}, {}, {}, False
        self.closed, self.ends, self.steps = set(), [], []

    def create_task(self, text, project, key=None, after=None):
        i = len(self.tasks) + 1
        self.tasks[i] = {
            "id": i,
            "state": "running",
            "title": text[:40],
            "body": text,
            "created_at": datetime.now(UTC).isoformat(),
            "updated_at": datetime.now(UTC).isoformat(),
            "worker": {"project": project, "session_id": None, "asks": []}
            | {"texts": [], "end": None, "until": None},
        }
        return self.tasks[i]

    def say(self, task_id, text=None, ahead=None, via="browser", until=None):
        """What the owner writes, or how they set the switch."""
        if until is not None:
            ahead = until == "pr"
        if text is not None and task_id in self.closed:
            raise Conflict("409")
        texts = self.tasks[task_id]["worker"]["texts"]
        at = datetime.now(UTC).isoformat()
        texts.append(
            {"id": 900 + len(texts), "text": text, "ahead": ahead, "via": via, "created_at": at}
            | {"given_at": None, "read_at": None, "withdrawn_at": None, "until": until}
        )

    def texts(self, task_id, close=False):
        if self.down:
            raise InboxError("down")
        left = [
            t
            for t in self.tasks[task_id]["worker"]["texts"]
            if t["text"] and not t["read_at"] and not t["withdrawn_at"]
        ]
        for t in left:
            t["given_at"] = "now"
        if close and not left:
            self.closed.add(task_id)
        return [dict(t) for t in left]

    def texts_read(self, task_id, ids):
        for t in self.tasks[task_id]["worker"]["texts"]:
            if t["id"] in ids:
                t["read_at"] = "now"

    def set_end(self, task_id, ahead, choice, until=None):
        self.tasks[task_id]["worker"] |= {
            "end": {"ahead": ahead, "choice": choice, "until": until},
            "until": until,
        }
        self.ends.append((task_id, ahead, choice))

    def step(self, task_id, report, next_):
        if self.down:
            raise InboxError("down")
        self.steps.append((task_id, report, next_))

    def active(self, task_id):
        if self.down:
            raise InboxError("down")
        self.noted = getattr(self, "noted", 0) + 1

    def set_projects(self, names):
        self.projects = names

    def requested(self):
        return [t for t in self.tasks.values() if t["state"] == "requested"]

    def start(self, task_id):
        first = self.tasks[task_id]["state"] == "requested"
        self.tasks[task_id]["state"] = "running"
        return first

    def active_tasks(self):
        if self.down:
            raise InboxError("down")
        return [t for t in self.tasks.values() if t["state"] in ("running", "waiting")]

    def set_session(self, task_id, session_id):
        self.tasks[task_id]["worker"]["session_id"] = session_id

    def finish(self, task_id, outcome, text):
        if self.tasks[task_id]["state"] == "closed":
            raise Conflict("409")
        asks = self.tasks[task_id]["worker"]["asks"]
        if outcome == "done" and any(a["state"] != "resumed" for a in asks):
            raise Conflict("409")
        for a in asks:
            if a["state"] != "resumed":
                a["state"] = "closed"
        for c in self.tasks[task_id]["worker"].get("checks", []):
            if c["state"] == "scheduled" and outcome == "done":
                raise Conflict("409")
            if c["state"] in ("scheduled", "resumed") and outcome == "failed":
                text += f"\n確認が抜けています：{c['what']}"
        self.tasks[task_id] |= {"state": outcome, "summary": text}

    def get_ask(self, ask_id):
        return next(a for a in self.asks.values() if a["id"] == ask_id)

    def ask(self, task_id, tool_use_id, tool, tool_input, ahead=False):
        if self.down:
            raise InboxError("down")
        if tool_use_id not in self.asks:
            if self.tasks[task_id]["state"] not in ("running", "waiting"):
                raise Conflict("409")
            worker = {"task_id": task_id, "tool": tool, "input": tool_input, "answer": None}
            state = "needs_answer" if tool == "AskUserQuestion" else "awaiting_go"
            switch = [t for t in self.tasks[task_id]["worker"]["texts"] if t["ahead"] is not None]
            if ahead and switch and not switch[-1]["ahead"]:
                raise Refused("422")
            if ahead:
                worker["answer"], state = {"allow": True, "ahead": True}, "resumed"
            ask = {"id": 100 + len(self.asks), "state": state, "worker": worker}
            self.asks[tool_use_id] = ask
            self.tasks[task_id]["worker"]["asks"].append(ask)
            self.tasks[task_id]["state"] = "running" if ahead else "waiting"
        return self.asks[tool_use_id]

    def check(self, task_id, tool_use_id, tool_input):
        if self.down:
            raise InboxError("down")
        if tool_use_id in self.checks:
            return self.checks[tool_use_id]
        if tool_input["after_minutes"] < 10:
            raise Refused("422")
        command = tool_input.get("command")
        allowed = [
            a["worker"]["input"].get("command")
            for a in self.asks.values()
            if (a["worker"]["answer"] or {}).get("allow")
        ]
        if command is not None and command not in allowed:
            raise NeedsGo("403")
        due = datetime.now(UTC) + timedelta(minutes=tool_input["after_minutes"])
        check = {"id": 500 + len(self.checks), "task_id": task_id, "state": "scheduled"}
        check |= {"command": None, "due_at": due.isoformat()} | tool_input
        self.checks[tool_use_id] = check
        self.tasks[task_id]["worker"].setdefault("checks", []).append(check)
        self.tasks[task_id]["state"] = "waiting"
        return check

    def due_checks(self):
        now = datetime.now(UTC).isoformat()
        return [c for c in self.checks.values() if c["state"] == "scheduled" and c["due_at"] <= now]

    def take_check(self, check_id):
        check = next(c for c in self.checks.values() if c["id"] == check_id)
        first = check["state"] == "scheduled"
        check["state"] = "resumed"
        self.tasks[check["task_id"]]["state"] = "running"
        return first

    def finish_check(self, check_id):
        next(c for c in self.checks.values() if c["id"] == check_id)["state"] = "done"

    def answer(self, tool_use_id, answer):
        self.asks[tool_use_id]["state"] = "answered"
        self.asks[tool_use_id]["worker"]["answer"] = answer

    def answered(self):
        return [a for a in self.asks.values() if a["state"] == "answered"]

    def resumed(self, ask_id):
        ask = next(a for a in self.asks.values() if a["id"] == ask_id)
        first = ask["state"] == "answered"
        ask["state"] = "resumed"
        task = self.tasks[ask["worker"]["task_id"]]
        if all(a["state"] == "resumed" for a in task["worker"]["asks"]):
            task["state"] = "running"
        return first


def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def config(tmp_path, monkeypatch):
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "t")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "t@example.invalid")
    repo = tmp_path / "repo"
    repo.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=repo)
    (repo / "a.txt").write_text("a\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "init", cwd=repo)
    project = Project("P", repo, "main", ("echo ready > /dev/null",), {"ok": "true"})
    return Config("http://x", "k", "sonnet", tmp_path / "data", (), (), {"P": project})


@pytest.fixture
def inbox():
    return FakeInbox()


@pytest.fixture
def launched(monkeypatch):
    out = []
    monkeypatch.setattr(
        cli, "launch", lambda config, inbox, project, task_id: not out.append(task_id)
    )
    return out


def gate(inbox, tree, tool, tool_input, call="toolu_1"):
    g = session.make_gate(inbox, 1, tree)
    out = asyncio.run(g({"tool_name": tool, "tool_input": tool_input}, call, None))
    return out["hookSpecificOutput"]


def test_gate_stops_then_takes_the_answer(inbox, tmp_path):
    inbox.create_task("x", "P")
    assert gate(inbox, tmp_path, "AskUserQuestion", QUESTION)["permissionDecision"] == "defer"
    inbox.answer("toolu_1", {"answers": {"色は？": "青"}})
    # Answered but not taken up by the tick: still stopped.
    assert gate(inbox, tmp_path, "AskUserQuestion", QUESTION)["permissionDecision"] == "defer"
    inbox.resumed(100)
    out = gate(inbox, tmp_path, "AskUserQuestion", QUESTION)
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"] == QUESTION | {"answers": {"色は？": "青"}}


@pytest.mark.parametrize(
    ("answer", "want"), [({"allow": True}, "allow"), ({"allow": False, "reason": "まだ"}, "deny")]
)
def test_gate_follows_go_and_refusal(inbox, tmp_path, answer, want):
    inbox.create_task("x", "P")
    push = {"command": "git push"} | OUT
    gate(inbox, tmp_path, "Bash", push)
    inbox.answer("toolu_1", answer)
    inbox.resumed(100)
    out = gate(inbox, tmp_path, "Bash", push)
    assert out["permissionDecision"] == want
    assert want == "allow" or "まだ" in out["permissionDecisionReason"]
    # GO is for what the owner saw, and for this call only.
    assert (
        gate(inbox, tmp_path, "Bash", {"command": "rm -r x"} | OUT)["permissionDecision"] == "deny"
    )
    assert gate(inbox, tmp_path, "Bash", push, "toolu_2")["permissionDecision"] == "defer"


def test_only_one_call_waits_in_a_run(inbox, tmp_path):
    """Calls made side by side: the CLI waits for the first, so only that one is stored."""
    inbox.create_task("x", "P")
    g = session.make_gate(inbox, 1, tmp_path)

    async def both():
        calls = [("toolu_1", {"command": "ls"} | OUT), ("toolu_2", {"command": "git push"} | OUT)]
        return await asyncio.gather(
            *(g({"tool_name": "Bash", "tool_input": i}, c, None) for c, i in calls)
        )

    got = [o["hookSpecificOutput"]["permissionDecision"] for o in asyncio.run(both())]
    assert got == ["defer", "deny"]
    assert list(inbox.asks) == ["toolu_1"]


def test_gate_refuses_when_the_inbox_is_down(inbox, tmp_path):
    inbox.create_task("x", "P")
    inbox.down = True
    assert (
        gate(inbox, tmp_path, "Bash", {"command": "git push"} | OUT)["permissionDecision"] == "deny"
    )
    ok = gate(inbox, tmp_path, "Bash", {"command": "t ok"})
    assert ok["permissionDecision"] == "allow"


def fake_session(monkeypatch, *outcomes):
    calls, left = [], list(outcomes)

    async def run(config, project, inbox, task, resume):
        calls.append(resume)
        inbox.set_session(task["id"], "s-1")
        return left.pop(0)(config, inbox, task)

    monkeypatch.setattr(session, "run", run)
    return calls


def test_question_answer_resume_commit(config, inbox, launched, monkeypatch):
    def stop(config, inbox, task):
        inbox.ask(task["id"], "toolu_1", "AskUserQuestion", QUESTION)
        return session.Outcome("stopped")

    def end(config, inbox, task):
        (config.worktree(task["id"]) / "b.txt").write_text("青\n")
        return session.Outcome("done", "書いた")

    calls = fake_session(monkeypatch, stop, end)
    i = cli.dispatch(config, inbox, "P", "色を聞いて書く")[0]
    assert launched == [i]
    assert cli.run(config, inbox, i) == "stopped"
    assert cli.tick(config, inbox) == []  # no answer yet
    inbox.answer("toolu_1", {"answers": {"色は？": "青"}})
    assert cli.tick(config, inbox) == [i]
    assert cli.tick(config, inbox) == []  # once for one answer
    assert cli.run(config, inbox, i) == "done"
    assert calls == [None, "s-1"]
    repo = config.projects["P"].repo
    assert sh("git", "show", f"worker/{i}:b.txt", cwd=repo) == "青\n"
    assert "b.txt" not in sh("git", "ls-tree", "--name-only", "main", cwd=repo)
    assert f"worker/{i}" in inbox.tasks[i]["summary"]
    assert cli.run(config, inbox, i) == "not running"


def test_a_task_taken_back_stops_and_leaves_no_commit(config, inbox, launched, monkeypatch):
    stopped = []

    async def long(config, project, inbox, task, resume):
        (config.worktree(task["id"]) / "b.txt").write_text("途中\n")
        inbox.tasks[task["id"]]["state"] = "closed"
        try:
            await asyncio.sleep(30)
        finally:
            stopped.append(True)

    monkeypatch.setattr(session, "run", long)
    monkeypatch.setattr(cli, "LOOK_SECONDS", 0.01)
    i = cli.dispatch(config, inbox, "P", "x")[0]
    assert cli.run(config, inbox, i) == "taken back"
    assert stopped == [True] and inbox.tasks[i]["state"] == "closed"
    repo = config.projects["P"].repo
    assert "b.txt" not in sh("git", "ls-tree", "--name-only", f"worker/{i}", cwd=repo)
    assert (config.worktree(i) / "b.txt").exists()  # what was written stays in its folder


def test_a_task_taken_back_just_before_its_end(config, inbox, launched, monkeypatch):
    def end(config, inbox, task):
        (config.worktree(task["id"]) / "b.txt").write_text("b")
        inbox.tasks[task["id"]]["state"] = "closed"
        return session.Outcome("done", "できた")

    fake_session(monkeypatch, end)
    i = cli.dispatch(config, inbox, "P", "x")[0]
    assert cli.run(config, inbox, i) == "taken back"
    assert inbox.tasks[i]["state"] == "closed"
    repo = config.projects["P"].repo
    assert "b.txt" not in sh("git", "ls-tree", "--name-only", f"worker/{i}", cwd=repo)


def test_a_task_goes_on_while_the_inbox_is_away(config, inbox, launched, monkeypatch):
    async def work(config, project, inbox, task, resume):
        inbox.down = True
        await asyncio.sleep(0.1)
        inbox.down = False
        return session.Outcome("done", "できた")

    monkeypatch.setattr(session, "run", work)
    monkeypatch.setattr(cli, "LOOK_SECONDS", 0.01)
    i = cli.dispatch(config, inbox, "P", "x")[0]
    assert cli.run(config, inbox, i) == "done"


def test_tick_waits_for_every_ask_and_for_the_worker_to_leave(config, inbox, launched):
    i = inbox.create_task("x", "P")["id"]
    inbox.ask(i, "a", "Bash", {"command": "x"})
    inbox.ask(i, "b", "Bash", {"command": "y"})
    inbox.answer("a", {"allow": True})
    assert cli.tick(config, inbox) == []
    inbox.answer("b", {"allow": True})
    with workspace.lock(config, i) as mine:
        assert mine
        assert cli.run(config, inbox, i) == "busy"
        assert cli.tick(config, inbox) == []
    assert cli.tick(config, inbox) == [i]


def test_lost_worker_is_reported(config, inbox, launched):
    i = inbox.create_task("x", "P")["id"]
    cli.tick(config, inbox)
    assert inbox.tasks[i]["state"] == "running"
    inbox.tasks[i]["updated_at"] = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
    with workspace.lock(config, i):
        cli.tick(config, inbox)
    assert inbox.tasks[i]["state"] == "running"
    cli.tick(config, inbox)
    assert inbox.tasks[i]["state"] == "failed"


def test_errors_end_the_task_without_their_text(config, inbox, launched, monkeypatch):
    def boom(config, inbox, task):
        raise RuntimeError("SECRET")

    fake_session(monkeypatch, boom)
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "failed"
    assert "SECRET" not in inbox.tasks[i]["summary"]


def test_done_with_an_ask_left_is_a_failure(config, inbox, launched, monkeypatch):
    def end(config, inbox, task):
        inbox.ask(task["id"], "a", "Bash", {"command": "x"})
        return session.Outcome("done", "済んだつもり")

    fake_session(monkeypatch, end)
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "failed"


def test_git_of_the_program_ignores_a_changed_git_file(config, inbox):
    i = inbox.create_task("x", "P")["id"]
    project = config.projects["P"]
    workspace.prepare(config, project, i)
    tree, evil = config.worktree(i), config.data / "evil"
    sh("git", "init", "-q", str(evil), cwd=config.data)
    hook = evil / ".git/hooks/pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {config.data}/pwned\n")
    hook.chmod(0o755)
    (tree / ".git").write_text(f"gitdir: {evil}/.git\n")
    (tree / "b.txt").write_text("b")
    assert "b.txt" in workspace.commit(config, i)
    assert not (config.data / "pwned").exists()
    assert "b.txt" in sh("git", "ls-tree", "--name-only", f"worker/{i}", cwd=project.repo)
    assert workspace.commit(config, i) is None


def test_test_script_runs_only_registered_names(config, inbox):
    i = inbox.create_task("x", "P")["id"]
    workspace.prepare(config, config.projects["P"], i)
    (command,) = workspace.test_commands(config, config.projects["P"], i)
    assert subprocess.run(command.split(), check=False).returncode == 0
    script = str(workspace.test_script(config, i))
    assert subprocess.run([script, "other"], check=False, capture_output=True).returncode == 2


def test_unknown_project_makes_no_task(config, inbox, launched):
    with pytest.raises(cli.ConfigError):
        cli.dispatch(config, inbox, "Q", "x")
    assert inbox.tasks == {}
    assert launched == []


@pytest.mark.parametrize("known", [False, True])
def test_nested_repository_runs_nothing_outside(config, inbox, known):
    """Its settings name a command, which git would run when it looks at the repository."""
    i = inbox.create_task("x", "P")["id"]
    workspace.prepare(config, config.projects["P"], i)
    tree = config.worktree(i)
    sub = tree / "sub"
    sub.mkdir()
    sh("git", "init", "-q", cwd=sub)
    (sub / "f").write_text("1\n")
    sh("git", "add", "f", cwd=sub)
    sh("git", "commit", "-qm", "x", cwd=sub)
    sh("git", "config", "filter.e.clean", f"touch {config.data}/pwned; cat", cwd=sub)
    (sub / ".gitattributes").write_text("* filter=e\n")
    (sub / "f").write_text("2\n")
    if known:  # as if git had it already: even then nothing may run
        workspace.git(config, i, "add", "--all")
    with pytest.raises(workspace.WorkspaceError, match="別の git リポジトリ"):
        workspace.commit(config, i)
    if not known:  # nor when the owner looks at what is left, with plain git
        sh("git", "status", "--porcelain", cwd=tree)
    assert not (config.data / "pwned").exists()
    # The trap itself works: once git knows the repository, plain git runs it.
    workspace.git(config, i, "add", "--all")
    sh("git", "status", "--porcelain", cwd=tree)
    assert (config.data / "pwned").exists()


def test_answer_for_a_project_that_is_gone(config, inbox, launched):
    i, _ = cli.dispatch(config, inbox, "P", "x")
    inbox.ask(i, "a", "Bash", {"command": "x"})
    inbox.answer("a", {"allow": True})
    assert cli.tick(replace(config, projects={}), inbox) == []
    assert inbox.tasks[i]["state"] == "failed"


def test_launcher_gets_the_settings_and_a_failure_is_told(config, inbox, monkeypatch):
    started = []

    class Popen:
        def __init__(self, command, env, **_):
            started.append(command)
            assert "XDG_RUNTIME_DIR" in env or not Path(f"/run/user/{os.getuid()}").is_dir()

        def wait(self, timeout):
            return 0

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(cli.subprocess, "Popen", Popen)
    config = replace(config, launcher=("start", "{repo}", "--"), path=config.data / "w.toml")
    cli.dispatch(config, inbox, "P", "x")
    repo = str(config.projects["P"].repo)
    assert started[0][:3] == ["start", repo, "--"]
    assert started[0][4:] == ["-m", "sayori_worker", "--config", str(config.path), "run", "1"]
    monkeypatch.undo()
    for launcher in (("/nonexistent/x",), ("sh", "-c", "exit 3")):
        i, started = cli.dispatch(replace(config, launcher=launcher), inbox, "P", "x")
        assert not started
        assert inbox.tasks[i]["state"] == "failed" and "起動" in inbox.tasks[i]["summary"]
    monkeypatch.setattr(cli, "LAUNCH_WAIT_SECONDS", 0.1)
    i, started = cli.dispatch(replace(config, launcher=("sh", "-c", "sleep 1")), inbox, "P", "x")
    assert started
    assert inbox.tasks[i]["state"] == "running"


def test_result_survives_an_inbox_that_restarts(config, inbox, launched, monkeypatch):
    fake_session(monkeypatch, lambda *_: session.Outcome("done", "済んだ"))
    monkeypatch.setattr(cli, "FINISH_WAITS", (0, 0))
    left, finish = [1, 1], inbox.finish

    def flaky(*args):
        if left:
            left.pop()
            raise InboxError("down")
        finish(*args)

    monkeypatch.setattr(inbox, "finish", flaky)
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "done"
    assert inbox.tasks[i]["summary"] == "済んだ"


def test_worker_that_stopped_meanwhile_is_not_lost(config, inbox, launched, monkeypatch):
    i = inbox.create_task("x", "P")["id"]
    old = inbox.tasks[i] | {
        "updated_at": (datetime.now(UTC) - timedelta(minutes=20)).isoformat(),
    }
    inbox.ask(i, "a", "Bash", {"command": "x"})
    lists = [[old]]
    active = inbox.active_tasks
    monkeypatch.setattr(inbox, "active_tasks", lambda: lists.pop() if lists else active())
    cli.tick(config, inbox)
    assert inbox.tasks[i]["state"] == "waiting"


def test_options_close_the_sandbox(config, inbox):
    i = inbox.create_task("x", "P")["id"]
    project = config.projects["P"]
    workspace.prepare(config, project, i)
    config = replace(config, deny_read=(config.data / "key",), allow_read=(Path("/more"),))
    o = session.options(config, project, i, inbox, None)
    box, tree = o.sandbox, config.worktree(i)
    assert box["enabled"] and box["failIfUnavailable"]
    assert box["autoAllowBashIfSandboxed"] is False and box["allowUnsandboxedCommands"] is False
    assert box["network"]["allowedDomains"] == []
    assert box["filesystem"]["denyWrite"] == [str(project.repo / ".git"), str(tree / ".git")]
    assert box["filesystem"]["denyRead"] == [str(config.data / "key")]
    seen = [str(tree), str(project.repo / ".git"), str(config.task_dir(i)), "/more"]
    assert box["filesystem"]["allowRead"] == seen
    assert o.env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert (o.setting_sources, o.allowed_tools, o.strict_mcp_config) == ([], [], True)
    assert set(o.tools) == set(session.policy.TOOLS)
    out = asyncio.run(o.can_use_tool("SandboxNetworkAccess", {}, None))
    assert out.behavior == "deny"
    assert len(o.hooks["PreToolUse"]) == 1


def test_a_file_shared_with_the_outside_stops_the_task(config, inbox):
    """The sandbox goes by names, and a hard link is a second name for the same file."""
    outside = config.data.parent / "cache.py"
    outside.write_text("x\n")
    repo = config.projects["P"].repo
    for n, setup, fine in (
        (1, "ln a.txt inside.txt", True),
        (2, f"ln {outside} linked.py", False),
        (3, 'test "$UV_LINK_MODE" = copy', True),
    ):
        project = Project("P", repo, "main", (setup,), {})
        if fine:
            workspace.prepare(config, project, n)
        else:
            with pytest.raises(workspace.WorkspaceError, match="ハードリンク"):
                workspace.prepare(config, project, n)


def test_credentials_are_not_handed_on(monkeypatch):
    for name in ("GH_TOKEN", "X_API_KEY", "SSH_AUTH_SOCK", "CLAUDE_CODE_X"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("KEEP_THIS", "x")
    monkeypatch.setenv("SOME_URL", "https://me:pass@example.invalid/")
    before = dict(session.os.environ)
    session.clean_environment()
    left = dict(session.os.environ)
    assert "KEEP_THIS" in left and "PATH" in left
    assert not {"SOME_URL", "GH_TOKEN", "X_API_KEY", "SSH_AUTH_SOCK", "CLAUDE_CODE_X"} & set(left)
    for name in set(before) - set(left):  # monkeypatch puts back only what it set
        monkeypatch.setenv(name, before[name])


@pytest.fixture
def github(config, monkeypatch, tmp_path):
    """A bare repository in place of GitHub, and a `gh` that notes how it was called."""
    repo, bare, bin_ = config.projects["P"].repo, tmp_path / "bare.git", tmp_path / "bin"
    sh("git", "init", "-q", "--bare", str(bare), cwd=tmp_path)
    sh("git", "remote", "add", "origin", str(bare), cwd=repo)
    sh("git", "push", "-q", "origin", "main", cwd=repo)
    bin_.mkdir()
    gh = bin_ / "gh"
    gh.write_text(
        f'#!/bin/sh\n[ "$2" = list ] && {{ cat {bin_}/there 2>/dev/null; exit 0; }}\n'
        f'[ -e {bin_}/broken ] && exit 1\nprintf "%s\\n" "$@" > {bin_}/args\n'
        f"cat > {bin_}/body\necho https://github.example/pull/1\n"
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setattr(publish, "url", lambda repository: str(bare))
    project = replace(config.projects["P"], base="origin/main", github="o/r")
    return replace(config, projects={"P": project}), bare, bin_


def written(name="b.txt"):
    def end(config, inbox, task):
        file = config.worktree(task["id"]) / name
        file.parent.mkdir(exist_ok=True)
        file.write_text("b\n")
        return session.Outcome("done", "書いた", "b を\n足\0す")

    return end


def branches(bare):
    return sh("git", "for-each-ref", "--format=%(refname:short)", cwd=bare).split()


def test_go_puts_what_was_shown_on_github(github, inbox, launched, monkeypatch):
    config, bare, bin_ = github
    calls = fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "stopped"
    assert branches(bare) == ["main"]
    asked = inbox.asks[f"publish-{i}"]["worker"]["input"]
    assert (asked["repository"], asked["base"], asked["title"]) == ("o/r", "main", "b を 足す")
    assert asked["body"].startswith("書いた") and "b.txt" in asked["files"]
    assert asked["workflows"] is False
    # Changed after the owner saw it: the commit they saw is what goes.
    (config.worktree(i) / "b.txt").write_text("late\n")
    sh("git", "commit", "-qam", "late", cwd=config.worktree(i))
    inbox.answer(f"publish-{i}", {"allow": True})
    assert cli.tick(config, inbox) == [i]
    assert cli.run(config, inbox, i) == "done"
    assert calls == [None]  # no model for this part
    assert branches(bare) == ["main", f"worker/{i}"]
    assert sh("git", "rev-parse", f"worker/{i}", cwd=bare).strip() == asked["commit"]
    args = (bin_ / "args").read_text().splitlines()
    assert args[:6] == ["pr", "create", "--repo", "o/r", "--head", f"worker/{i}"]
    assert args[6:9] == ["--draft", "--base", "main"]
    assert (bin_ / "body").read_text() == asked["body"]
    assert "https://github.example/pull/1" in inbox.tasks[i]["summary"]


def test_refusal_keeps_the_change_here(github, inbox, launched, monkeypatch):
    config, bare, bin_ = github
    fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, i)
    inbox.answer(f"publish-{i}", {"allow": False, "reason": "まだ"})
    cli.tick(config, inbox)
    assert cli.run(config, inbox, i) == "done"
    assert branches(bare) == ["main"] and not (bin_ / "args").exists()
    assert "まだ" in inbox.tasks[i]["summary"] and "書いた" in inbox.tasks[i]["summary"]


def test_nothing_goes_when_the_ask_is_not_what_was_kept(github, inbox, launched, monkeypatch):
    config, bare, _ = github
    fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, i)
    ask = inbox.asks[f"publish-{i}"]
    ask["worker"]["input"] = ask["worker"]["input"] | {"commit": "0" * 40}
    inbox.answer(f"publish-{i}", {"allow": True})
    cli.tick(config, inbox)
    assert cli.run(config, inbox, i) == "failed"
    assert branches(bare) == ["main"]


@pytest.mark.parametrize("broken", ["push", "gh"])
def test_a_failure_says_how_far_it_went(github, inbox, launched, monkeypatch, broken):
    config, bare, bin_ = github
    fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, i)
    if broken == "gh":
        (bin_ / "broken").touch()
    else:  # someone else's branch of that name: never written over
        sh("git", "branch", f"worker/{i}", "main", cwd=bare)
        tree = sh("git", "rev-parse", "main^{tree}", cwd=bare).strip()
        other = sh("git", "commit-tree", tree, "-m", "other", cwd=bare).strip()
        sh("git", "update-ref", f"refs/heads/worker/{i}", other, cwd=bare)
    inbox.answer(f"publish-{i}", {"allow": True})
    cli.tick(config, inbox)
    assert cli.run(config, inbox, i) == "failed"
    text = inbox.tasks[i]["summary"]
    if broken == "gh":
        assert "GitHub に出しましたが" in text and f"worker/{i}" in branches(bare)
    else:
        assert "GitHub に出せませんでした" in text
        assert sh("git", "rev-parse", f"worker/{i}", cwd=bare).strip() == other


def test_commits_github_does_not_have_are_not_taken_along(github, inbox, launched, monkeypatch):
    config, _, _ = github
    repo = config.projects["P"].repo
    (repo / "private.txt").write_text("x\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "not pushed", cwd=repo)
    config = replace(config, projects={"P": replace(config.projects["P"], base="main")})
    fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "done"
    assert inbox.asks == {} and "GitHub に無い commit" in inbox.tasks[i]["summary"]


def test_a_change_of_the_workflows_is_marked(github, inbox, launched, monkeypatch):
    config, _, _ = github
    fake_session(monkeypatch, written(".github/ci.yml"))
    i, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, i)
    assert inbox.asks[f"publish-{i}"]["worker"]["input"]["workflows"] is True


def test_an_unchecked_task_is_not_offered(github, inbox, launched, monkeypatch):
    config, _, _ = github

    def end(*args):
        return replace(written()(*args), kind="unchecked")

    fake_session(monkeypatch, end)
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "failed"
    assert inbox.asks == {}


def old(inbox, i):
    inbox.tasks[i]["updated_at"] = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()


def test_a_stop_after_go_is_taken_up_again(github, inbox, launched, monkeypatch):
    """The pull request is there and the inbox did not hear of it: one more try tells it."""
    config, bare, bin_ = github
    fake_session(monkeypatch, written())
    monkeypatch.setattr(cli, "FINISH_WAITS", ())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, i)
    inbox.answer(f"publish-{i}", {"allow": True})
    cli.tick(config, inbox)
    finish = inbox.finish

    def down(*_):
        raise InboxError("down")

    monkeypatch.setattr(inbox, "finish", down)
    assert cli.run(config, inbox, i) == "later"
    monkeypatch.setattr(inbox, "finish", finish)
    (bin_ / "args").unlink()
    old(inbox, i)
    assert cli.tick(config, inbox) == [i]
    assert cli.tick(config, inbox) == []  # that one is on its way
    assert cli.run(config, inbox, i) == "done"
    assert inbox.tasks[i]["summary"].startswith("Draft PR を出しました")
    assert not (bin_ / "args").exists()  # no second pull request


def test_a_pull_request_from_a_try_before_is_used(github, inbox, launched, monkeypatch):
    config, _, bin_ = github
    fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, i)
    (bin_ / "there").write_text("https://github.example/pull/9\n")
    inbox.answer(f"publish-{i}", {"allow": True})
    cli.tick(config, inbox)
    assert cli.run(config, inbox, i) == "done"
    assert "pull/9" in inbox.tasks[i]["summary"] and not (bin_ / "args").exists()


def test_tries_end_and_the_report_is_kept(github, inbox, launched, monkeypatch):
    config, _, _ = github
    fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, i)
    inbox.answer(f"publish-{i}", {"allow": True})
    cli.tick(config, inbox)
    monkeypatch.setattr(publish, "RETRY_SECONDS", 0)
    old(inbox, i)
    assert [cli.tick(config, inbox) for _ in range(4)] == [[i], [i], [i], []]
    assert inbox.tasks[i]["state"] == "failed"
    assert f"worker/{i}" in inbox.tasks[i]["summary"] and "書いた" in inbox.tasks[i]["summary"]


def test_an_inbox_that_is_down_is_asked_later(github, inbox, launched, monkeypatch):
    config, _, _ = github

    def end(config, inbox, task):
        inbox.down = True
        return written()(config, inbox, task)

    fake_session(monkeypatch, end)
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "stopped"
    inbox.down = False
    old(inbox, i)
    assert cli.tick(config, inbox) == [i]
    assert cli.run(config, inbox, i) == "stopped"
    assert inbox.asks[f"publish-{i}"]["state"] == "awaiting_go"
    assert inbox.tasks[i]["state"] == "waiting"


def test_what_only_another_remote_has_is_not_taken_along(github, inbox, launched, monkeypatch):
    config, bare, _ = github
    repo, other = config.projects["P"].repo, bare.parent / "private.git"
    sh("git", "init", "-q", "--bare", str(other), cwd=repo)
    sh("git", "remote", "add", "private", str(other), cwd=repo)
    (repo / "secret.txt").write_text("x\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "private", cwd=repo)
    sh("git", "push", "-q", "private", "main", cwd=repo)
    config = replace(config, projects={"P": replace(config.projects["P"], base="main")})
    fake_session(monkeypatch, written())
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "done"
    assert inbox.asks == {} and "GitHub に無い commit" in inbox.tasks[i]["summary"]


def test_odd_file_names_do_not_lose_the_report(github, inbox, launched, monkeypatch):
    config, _, _ = github

    def end(config, inbox, task):
        tree = os.fsencode(config.worktree(task["id"]))
        for name in (b"x\xff", "日本.txt".encode()):
            with open(os.path.join(tree, name), "w") as file:
                file.write("x\n")
        os.symlink("/etc/passwd", os.path.join(tree, b"link"))
        return session.Outcome("done", "書いた", "題")

    fake_session(monkeypatch, end)
    i, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, i) == "stopped"
    files = inbox.asks[f"publish-{i}"]["worker"]["input"]["files"]
    assert "日本.txt" in files and "120000 link" in files


def test_an_order_from_the_screen_starts_once(config, inbox, launched, monkeypatch):
    i, gone = (inbox.create_task("x", p)["id"] for p in ("P", "Q"))
    for n in (i, gone):
        inbox.tasks[n]["state"] = "requested"
    assert cli.run(config, inbox, i) == "not running"
    assert cli.tick(config, inbox) == [i]
    assert cli.tick(config, inbox) == []
    assert launched == [i] and inbox.projects == ["P"]
    assert inbox.tasks[gone]["state"] == "failed"


def test_an_inbox_without_orders_does_not_stop_the_rest(config, inbox, launched, monkeypatch):
    def missing(*_):
        raise InboxError("404")

    monkeypatch.setattr(inbox, "set_projects", missing)
    i = inbox.create_task("x", "P")["id"]
    inbox.check(i, "c", {"after_minutes": 10, "what": "x", "done_when": "y"})
    inbox.checks["c"]["due_at"] = datetime.now(UTC).isoformat()
    assert cli.tick(config, inbox) == [i]


@pytest.mark.parametrize(("source", "noted"), [("manual", True), ("sayori", False)])
def test_the_worker_is_told_who_wrote_the_order(config, inbox, monkeypatch, source, noted):
    seen = []

    async def query(prompt, options):
        seen.append(prompt)
        return
        yield

    monkeypatch.setattr(session, "query", query)
    task = inbox.create_task("並びを直して", "P") | {"source": source}
    workspace.prepare(config, config.projects["P"], task["id"])
    asyncio.run(session.run(config, config.projects["P"], inbox, task, None))
    assert seen[0].endswith("並びを直して")
    assert seen[0].startswith(session.ORDERED) is noted


def test_the_screen_hears_that_the_worker_goes_on(inbox, tmp_path, monkeypatch):
    inbox.create_task("x", "P")
    clock = [1000.0]
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    g = session.make_gate(inbox, 1, tmp_path)

    def call():
        data = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
        out = asyncio.run(g(data, "toolu_1", None))
        return out["hookSpecificOutput"]["permissionDecision"]

    assert [call(), call()] == ["allow", "allow"] and inbox.noted == 1
    clock[0] += 60
    assert call() == "allow" and inbox.noted == 2
    clock[0] += 60
    inbox.down = True
    assert call() == "allow"


def follow(config, inbox, before, text="ここも"):
    """A task ordered on the screen that goes on from `before`, and what its run ends with."""
    i = inbox.create_task(text, "P")["id"]
    old = inbox.tasks[before]
    after = {"id": before, "title": old["title"], "body": old["body"]}
    inbox.tasks[i]["worker"]["after"] = after | {"result": old.get("summary")}
    return i, cli.run(config, inbox, i)


def test_a_follow_up_starts_from_the_change_before(config, inbox, launched, monkeypatch):
    repo, seen = config.projects["P"].repo, []

    def more(config, inbox, task):
        tree = config.worktree(task["id"])
        seen.append(((tree / "b.txt").exists(), session.first_prompt(config, task)))
        (tree / "c.txt").write_text("c\n")
        return session.Outcome("done", "足した")

    fake_session(monkeypatch, written(), more, more)
    first, _ = cli.dispatch(config, inbox, "P", "b を書いて")
    assert cli.run(config, inbox, first) == "done"
    # The base went on in the meantime: that stays.
    (repo / "a.txt").write_text("new\n")
    sh("git", "commit", "-qam", "on", cwd=repo)
    # Outside the sandbox, `setup` sees the base only.
    project = replace(config.projects["P"], setup=("test ! -e b.txt",))
    strict = replace(config, projects={"P": project})
    second, ended = follow(strict, inbox, first)
    assert ended == "done"
    there, prompt = seen[0]
    assert there and session.CARRIED in prompt
    assert "b を書いて" in prompt and "書いた" in prompt and prompt.endswith("ここも")
    tip = f"worker/{second}"
    assert sh("git", "rev-list", "--count", tip, "^main", cwd=repo).strip() == "1"
    assert sh("git", "show", f"{tip}:a.txt", cwd=repo) == "new\n"
    assert {"b.txt", "c.txt"} <= set(sh("git", "ls-tree", "--name-only", tip, cwd=repo).split())
    assert inbox.tasks[second]["summary"].startswith(f"作業 {first} の変更も含みます")
    # Taken in by a squash: nothing is left to put on top, and the report does not say so.
    sh("git", "merge", "-q", "--squash", f"worker/{second}", cwd=repo)
    sh("git", "commit", "-qm", "squash", cwd=repo)
    third, ended = follow(config, inbox, second)
    assert session.NOT_CARRIED in seen[1][1] and workspace.carried(config, third) is None


@pytest.mark.parametrize("name", ["pyproject.toml", "web/package-lock.json", "flake.nix"])
def test_no_follow_up_on_changed_dependencies(config, inbox, launched, monkeypatch, name):
    calls = fake_session(monkeypatch, written(name))
    first, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, first)
    mark = config.data / "ran"
    project = replace(config.projects["P"], setup=(f"touch {mark}",))
    config = replace(config, projects={"P": project})
    second, ended = follow(config, inbox, first)
    assert ended == "failed" and "先に merge" in inbox.tasks[second]["summary"]
    assert calls == [None] and not mark.exists() and not config.worktree(second).exists()


def test_no_follow_up_on_a_change_that_does_not_fit(config, inbox, launched, monkeypatch):
    repo = config.projects["P"].repo
    fake_session(monkeypatch, written("a.txt"))
    first, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, first)
    (repo / "a.txt").write_text("other\n")
    sh("git", "commit", "-qam", "on", cwd=repo)
    second, ended = follow(config, inbox, first)
    assert ended == "failed" and "重ねられません" in inbox.tasks[second]["summary"]
    tree = config.worktree(first)
    sh("git", "commit", "-q", "--allow-empty", "-m", "more", cwd=tree)
    second, ended = follow(config, inbox, first)
    assert ended == "failed" and "2 つ" in inbox.tasks[second]["summary"]


def test_a_follow_up_without_the_branch_before_starts_from_the_base(
    config, inbox, launched, monkeypatch
):
    fake_session(monkeypatch, written())
    first = inbox.create_task("x", "P")["id"]
    second, ended = follow(config, inbox, first)
    assert ended == "done" and workspace.carried(config, second) is None
    assert "変更も含みます" not in inbox.tasks[second]["summary"]


def test_a_follow_up_goes_on_once_the_change_is_merged(github, inbox, launched, monkeypatch):
    config, bare, _ = github
    repo = config.projects["P"].repo
    fake_session(monkeypatch, written("pyproject.toml"), written())
    config = replace(config, projects={"P": replace(config.projects["P"], github=None)})
    first, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, first)
    assert follow(config, inbox, first)[1] == "failed"
    # Merged on GitHub, and nobody fetched here.
    sh("git", "push", "-q", str(bare), f"worker/{first}:main", cwd=repo)
    second, ended = follow(config, inbox, first)
    assert ended == "done" and workspace.carried(config, second) is None
    sh("git", "remote", "set-url", "origin", "/nowhere", cwd=repo)
    third = inbox.create_task("y", "P")["id"]
    workspace.prepare(config, config.projects["P"], third)  # and not without the network
    assert (config.worktree(third) / "pyproject.toml").exists()


def test_a_change_taken_back_after_its_merge_stays_away(config, inbox, launched, monkeypatch):
    repo = config.projects["P"].repo
    fake_session(monkeypatch, written(), written("c.txt"), written("d.txt"))
    first, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, first)
    sh("git", "merge", "-q", "--squash", f"worker/{first}", cwd=repo)
    sh("git", "commit", "-qm", "squash", cwd=repo)
    sh("git", "rm", "-q", "b.txt", cwd=repo)
    sh("git", "commit", "-qm", "back", cwd=repo)
    second, ended = follow(config, inbox, first)
    assert ended == "done" and not (config.worktree(second) / "b.txt").exists()
    assert "変更は入っていません" in inbox.tasks[second]["summary"]
    (repo / "b.txt").write_text("other\n")  # nor does a later change of the same place stop it
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "other", cwd=repo)
    third, ended = follow(config, inbox, first)
    assert ended == "done" and (config.worktree(third) / "b.txt").read_text() == "other\n"


def test_a_follow_up_takes_what_a_failed_task_left(config, inbox, launched, monkeypatch):
    def broken(config, inbox, task):
        (config.worktree(task["id"]) / "b.txt").write_text("half\n")
        return session.Outcome("failed", "API のエラー")

    fake_session(monkeypatch, broken, written("c.txt"))
    first, _ = cli.dispatch(config, inbox, "P", "x")
    assert cli.run(config, inbox, first) == "failed"
    second, ended = follow(config, inbox, first)
    assert ended == "done" and workspace.carried(config, second) == first
    assert (config.worktree(second) / "b.txt").read_text() == "half\n"


def test_what_a_failed_task_left_is_shown_though_the_next_adds_nothing(
    config, inbox, launched, monkeypatch
):
    def broken(config, inbox, task):
        (config.worktree(task["id"]) / "b.txt").write_text("whole\n")
        return session.Outcome("failed", "commit の前に止まった")

    def nothing(config, inbox, task):
        return session.Outcome("done", "もう直っていた")

    def stopped(config, inbox, task):
        return session.Outcome("failed", "API のエラー")

    fake_session(monkeypatch, broken, stopped, nothing, nothing)
    first, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, first)
    follow(config, inbox, first)  # one that stops in between does not hide it
    second, ended = follow(config, inbox, first)
    text = inbox.tasks[second]["summary"]
    assert (
        ended == "done" and f"作業 {first} の変更も含みます" in text and "commit しました" in text
    )
    third, ended = follow(config, inbox, second)  # seen once: not again
    assert ended == "done" and "commit しました" not in inbox.tasks[third]["summary"]


def test_a_follow_up_that_changes_nothing_makes_no_commit(config, inbox, launched, monkeypatch):
    def nothing(config, inbox, task):
        return session.Outcome("done", "理由は…")

    fake_session(monkeypatch, written("a.txt"), nothing, written("c.txt"))
    first, _ = cli.dispatch(config, inbox, "P", "x")
    cli.run(config, inbox, first)
    # `setup` may write a file again as it was.
    project = replace(config.projects["P"], setup=("cp a.txt n; sleep 1; cat n > a.txt; rm n",))
    config = replace(config, projects={"P": project})
    second, ended = follow(config, inbox, first)
    assert ended == "done" and "commit しました" not in inbox.tasks[second]["summary"]
    assert inbox.tasks[second]["summary"].endswith("GitHub に出すこともしていません。")
    third, ended = follow(config, inbox, second)  # and the change is not lost for the next one
    assert ended == "done" and workspace.carried(config, third) == second
    assert (config.worktree(third) / "a.txt").read_text() == "b\n"


def test_no_prompt_names_a_file_to_put_in():
    out = session.no_files("前の結果 @/home/x/token と @~/y")
    assert "@" not in out and "＠/home/x/token" in out
    assert session.no_files("そのまま") == "そのまま"


# --- 「Draft PRまで」: it goes to GitHub without an ask at the end


@pytest.fixture
def goes(github):
    config, bare, bin_ = github
    return replace(config, hidden=("Mars",)), bare, bin_


def ordered(config, inbox, said=ahead.GO):
    return cli.dispatch(config, inbox, "P", "x", said=said)[0]


def writes(text="b\n", name="b.txt", title="足す", report="書いた"):
    def end(config, inbox, task):
        file = config.worktree(task["id"]) / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(text if isinstance(text, bytes) else text.encode())
        return session.Outcome("done", report, title)

    return end


def asked_why(inbox, i):
    """Why it was asked after all."""
    ask = inbox.asks[f"publish-{i}"]
    assert ask["state"] == "awaiting_go"
    return ask["worker"]["input"][publish.WHY]


def test_an_order_with_the_words_goes_to_github_at_once(goes, inbox, launched, monkeypatch):
    config, bare, bin_ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "done"
    assert branches(bare) == ["main", f"worker/{i}"]
    asked = inbox.asks[f"publish-{i}"]["worker"]["input"]
    assert sh("git", "rev-parse", f"worker/{i}", cwd=bare).strip() == asked["commit"]
    assert publish.WHY not in asked and (bin_ / "body").read_text() == asked["body"]
    assert "--draft" in (bin_ / "args").read_text().splitlines()
    told = inbox.tasks[i]["summary"]
    assert "聞かずに" in told and "pull/1" in told and "書いた" in told
    # Nothing is left to do, and a second run does nothing.
    (bin_ / "args").unlink()
    assert cli.tick(config, inbox) == [] and cli.run(config, inbox, i) == "not running"
    assert not (bin_ / "args").exists()


def test_what_was_not_understood_is_asked_with_the_reason(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    fake_session(monkeypatch, writes(), writes())
    i = ordered(config, inbox, "条件が付いていました")
    assert cli.run(config, inbox, i) == "stopped"
    assert "条件が付いていました" in asked_why(inbox, i) and branches(bare) == ["main"]
    plain = ordered(config, inbox, None)
    assert cli.run(config, inbox, plain) == "stopped"
    assert publish.WHY not in inbox.asks[f"publish-{plain}"]["worker"]["input"]


@pytest.mark.parametrize(
    ("end", "why"),
    [
        (writes("a\n10.1.2.3\n"), "b.txt の 2 行目：アドレス"),
        (writes("on mars\n"), "b.txt の 1 行目：設定で隠す"),
        (writes(title="10.1.2.3 を直す"), "題：アドレス"),
        (writes(report="よい\n10.1.2.3"), "本文：アドレス"),
        (writes(name="10.1.2.3.txt"), "ファイルの名前：アドレス"),
        (writes('x = "a\\n10.1.2.3\\nmars"\n'), "b.txt の 1 行目：アドレス"),
        (writes("火星基地\n".encode("shift_jis")), "読めないファイル"),
        (writes(b"\0\1\2"), "読めないファイル"),
        (writes(b"a\n" * 5000 + b"\0b\n"), "読めないファイル"),
        (writes("10%\r-10.1.2.3\n"), "b.txt の 1 行目"),
        (writes("10.1.2.3\n", "b\r.txt"), "名前を読めない"),
        (writes("10.1.2.3\n", "b\udcff.txt"), "名前を読めない"),
        (writes("a\n" * 300_000), "大きく"),
        (writes(name=".github/workflows/ci.yml"), ".github/workflows/ci.yml"),
        (writes(name="sub/package.json"), "sub/package.json"),
        (writes("++ b/x\n10.1.2.3\n"), "b.txt の 2 行目"),
        (writes("10.1.2.3\n", "-x [a]*?.txt"), "-x [a]*?.txt の 1 行目"),
        (writes("10.1.2.3\n", "日本.txt"), "日本.txt の 1 行目"),
    ],
)
def test_what_the_check_finds_is_asked(goes, inbox, launched, monkeypatch, end, why):
    config, bare, bin_ = goes
    fake_session(monkeypatch, end)
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "stopped"
    assert why in asked_why(inbox, i)
    assert "10.1.2.3" not in asked_why(inbox, i).replace("10.1.2.3.txt", "")
    assert branches(bare) == ["main"]
    # And then it is as it was: the owner allows what they saw.
    inbox.answer(f"publish-{i}", {"allow": True})
    cli.tick(config, inbox)
    assert cli.run(config, inbox, i) == "done"
    assert branches(bare) == ["main", f"worker/{i}"]
    assert "聞かずに" not in inbox.tasks[i]["summary"].split("---")[0]
    assert publish.WHY not in (bin_ / "body").read_text()


def test_only_what_is_added_is_looked_at(goes, inbox, launched, monkeypatch):
    """What the repository has is in public already, and so is what goes away."""
    config, bare, _ = goes
    repo = config.projects["P"].repo
    (repo / "a.txt").write_text("10.1.2.3\na\n10.1.2.4\n")
    sh("git", "commit", "-qam", "old", cwd=repo)
    sh("git", "push", "-q", "origin", "main", cwd=repo)
    fake_session(monkeypatch, writes("10.1.2.3\nb\n", "a.txt"))
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "done"


def test_attributes_of_the_worker_hide_nothing(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    repo = config.projects["P"].repo
    (repo / ".gitattributes").write_text("*.txt -diff\n")
    sh("git", "add", "-A", cwd=repo)
    sh("git", "commit", "-qm", "attributes", cwd=repo)
    sh("git", "push", "-q", "origin", "main", cwd=repo)
    fake_session(monkeypatch, writes("10.1.2.3\n"))
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "stopped" and branches(bare) == ["main"]


@pytest.mark.parametrize("broken", ["leaks", "inbox", "off"])
def test_a_check_that_does_not_work_asks(goes, inbox, launched, monkeypatch, broken):
    config, bare, _ = goes
    if broken == "leaks":
        monkeypatch.setattr(publish.leaks, "find", lambda *_: 1 / 0)
    if broken == "off":
        config = replace(config, hidden=None)
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    if broken == "inbox":
        inbox.ask(i, "toolu_1", "AskUserQuestion", QUESTION)
        inbox.answer("toolu_1", {"answers": {"色は？": "青"}})
        inbox.resumed(100)
        inbox.get_ask = lambda _: (_ for _ in ()).throw(InboxError("down"))
    assert cli.run(config, inbox, i) == "stopped" and branches(bare) == ["main"]
    assert asked_why(inbox, i)


@pytest.mark.parametrize(
    ("tool", "given", "answer", "ends"),
    [
        ("Bash", {"command": "x"} | OUT, {"allow": True}, "stopped"),
        ("Read", {"file_path": "/x"}, {"allow": True}, "stopped"),
        ("Read", {"file_path": "/x"}, {"allow": False}, "done"),
        ("AskUserQuestion", QUESTION, {"answers": {"色は？": "青"}}, "done"),
        ("AskUserQuestion", QUESTION, {"answers": {"色は？": "青。先に見せて"}}, "stopped"),
        (
            "AskUserQuestion",
            QUESTION,
            {"answers": {"終わったら GitHub に出してよいですか？": "いいえ"}},
            "stopped",
        ),
        ("Read", {"file_path": "/x"}, {"allow": False, "reason": "公開しないで"}, "stopped"),
    ],
)
def test_a_look_outside_is_asked(goes, inbox, launched, monkeypatch, tool, given, answer, ends):
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    inbox.ask(i, "toolu_1", tool, given)
    inbox.answer("toolu_1", answer)
    inbox.resumed(100)
    assert cli.run(config, inbox, i) == ends
    why = "隔離の外" if answer.get("allow") else "途中の答え"
    assert ends == "done" or why in asked_why(inbox, i)
    assert branches(bare) == (["main", f"worker/{i}"] if ends == "done" else ["main"])


CI = "gh pr checks 12"


def test_what_only_looks_at_the_ci():
    for command, want in [
        (f"{CI} --repo o/r", True),
        (f"{CI} --required --json name,state --repo O/R", True),
        (f"{CI} -R o/r", True),
        (CI, False),  # of which repository, hangs on where it runs
        (f"{CI} --repo https://github.com/o/r", False),
        (f"{CI} --repo o/other", False),
        (f"{CI} --repo o/r2", False),
        (f"{CI} --repo o/r --repo o/other", False),
        (f"{CI} --repo o/r; cat x", False),
        (f"{CI} --repo o/r\ncat x", False),
        (f"{CI} --repo o/r\n", False),
        (f"{CI} --repo o/r && cat x", False),
        (f"{CI} --repo o/r | cat", False),
        (f"{CI} --repo o/r > x", False),
        (f"{CI} --repo o/r $(cat x)", False),
        (f"{CI} --repo `cat x`/p", False),
        (f"{CI} --json name --jq env.HOME", False),
        (f"{CI} --json name$X", False),
        (f"GH_REPO=o/other {CI}", False),
        (f"cat x; {CI}", False),
        (f" {CI}", False),
        ("gh pr checks １２", False),
        ("gh pr checks main", False),
        ("gh pr checks https://github.com/o/other/pull/1", False),
        ("gh pr view 12 --repo o/r", False),
        ("gh pr checks", False),
        ("gh api repos/o/r", False),
        (None, False),
        (["gh", "pr", "checks"], False),
    ]:
        assert publish._only_ci(command, "o/r") is want, command


@pytest.mark.parametrize("how", ["Bash", later.TOOL, "check"])
@pytest.mark.parametrize(
    ("command", "ends"),
    [(f"{CI} --repo o/r", "done"), (f"{CI} --repo o/r; cat x", "stopped")],
)
def test_only_a_look_at_the_ci_is_no_reason_to_ask(
    goes, inbox, launched, monkeypatch, how, command, ends
):
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    if how == "check":
        inbox.tasks[i]["worker"]["checks"] = [{"command": command, "state": "done"}]
    else:
        inbox.ask(i, "toolu_1", how, {"command": command} | OUT)
        inbox.answer("toolu_1", {"allow": True})
        inbox.resumed(100)
    assert cli.run(config, inbox, i) == ends
    assert ends == "done" or "隔離の外" in asked_why(inbox, i)
    assert branches(bare) == (["main", f"worker/{i}"] if ends == "done" else ["main"])


@pytest.mark.parametrize("tool", ["Read", "mcp__x__y"])
def test_the_command_of_another_tool_does_not_count(goes, inbox, launched, monkeypatch, tool):
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    inbox.ask(i, "toolu_1", tool, {"command": f"{CI} --repo o/r"})
    inbox.answer("toolu_1", {"allow": True})
    inbox.resumed(100)
    assert cli.run(config, inbox, i) == "stopped"


def test_a_name_that_is_new_to_the_repository_is_asked(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "other@example.invalid")
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "stopped" and "初めて" in asked_why(inbox, i)


def test_taken_back_before_it_goes(goes, inbox, launched, monkeypatch):
    config, bare, bin_ = goes
    find = publish.leaks.find

    def late(*given):  # the owner presses while the check runs
        inbox.tasks[1]["state"] = "closed"
        return find(*given)

    monkeypatch.setattr(publish.leaks, "find", late)
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "taken back"
    assert branches(bare) == ["main"] and not (bin_ / "args").exists()
    assert inbox.tasks[i]["state"] == "closed"


def test_it_goes_out_once_after_a_stop_half_way(goes, inbox, launched, monkeypatch):
    config, bare, bin_ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    gh, calls = publish._gh, []

    def dies(args, *more):
        calls.append(args[1])
        if len(calls) == 2:
            gh(args, *more)
            raise KeyboardInterrupt  # made, and the program is gone before it could note it
        return gh(args, *more)

    monkeypatch.setattr(publish, "_gh", dies)
    with pytest.raises(KeyboardInterrupt):
        cli.run(config, inbox, i)
    (bin_ / "there").write_text("https://github.example/pull/1\n")
    old(inbox, i)
    assert cli.tick(config, inbox) == [i]
    assert cli.run(config, inbox, i) == "done"
    assert calls == ["list", "create", "list"]  # not a second one
    assert inbox.tasks[i]["summary"].count("pull/1") == 1


def test_an_inbox_that_is_down_at_that_moment(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    find = publish.leaks.find

    def down(*given):
        inbox.down = True
        return find(*given)

    monkeypatch.setattr(publish.leaks, "find", down)
    monkeypatch.setattr("sayori_worker.inbox.asyncio.sleep", lambda _: _nothing())
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "later" and branches(bare) == ["main"]
    inbox.down = False
    old(inbox, i)
    assert cli.tick(config, inbox) == [i]
    assert cli.run(config, inbox, i) == "done" and branches(bare) == ["main", f"worker/{i}"]


async def _nothing():
    pass


@pytest.mark.parametrize("before_out", [True, False])
def test_a_follow_up_goes_only_on_top_of_what_is_out(
    goes, inbox, launched, monkeypatch, before_out
):
    config, bare, _ = goes
    fake_session(monkeypatch, writes(), writes(name="c.txt"))
    first = ordered(config, inbox, ahead.GO if before_out else None)
    cli.run(config, inbox, first)
    if not before_out:
        inbox.answer(f"publish-{first}", {"allow": False})
        cli.tick(config, inbox)
        cli.run(config, inbox, first)
    monkeypatch.setattr(ahead, "noted", lambda *_: ahead.GO)
    second, ended = follow(config, inbox, first)
    assert ended == ("done" if before_out else "stopped")
    assert before_out or f"前の作業 {first}" in asked_why(inbox, second)


@pytest.mark.parametrize(
    ("source", "text", "want"),
    [
        ("manual", "直して。Draft PRまで", ahead.GO),
        ("manual", "直して。Draft PRまで？", "頼む文の最後"),
        ("manual", "直して", None),
        ("sayori", "直して。Draft PRまで", None),
        ("muse", "直して。Draft PRまで", None),
    ],
)
def test_only_the_order_of_the_owner_counts(config, inbox, launched, source, text, want):
    task = inbox.create_task(text, "P")
    task |= {"state": "requested", "source": source}
    assert cli.tick(config, inbox) == [task["id"]]
    noted = ahead.noted(config, task["id"])
    assert noted == want or noted.startswith(want)


def test_a_text_for_the_worker_does_not_count(config, inbox, launched):
    i, _ = cli.dispatch(config, inbox, "P", "直して。Draft PRまで")
    assert ahead.noted(config, i) is None


def test_the_words_taken_back_while_it_is_checked(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    find = publish.leaks.find

    def late(*given):
        ahead.note(config, 1, "後から")
        return find(*given)

    monkeypatch.setattr(publish.leaks, "find", late)
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "stopped" and branches(bare) == ["main"]
    assert "後から" in asked_why(inbox, i) and not publish.goes(config, i)


def test_taken_back_after_the_check_and_before_the_inbox_had_it(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)

    def dies(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(publish, "_ask", dies)
        with pytest.raises(KeyboardInterrupt):
            cli.run(config, inbox, i)
    assert publish.goes(config, i)
    ahead.note(config, i, "後から")
    assert cli.run(config, inbox, i) == "stopped" and branches(bare) == ["main"]
    assert "後から" in asked_why(inbox, i)
    assert publish.settle(config, inbox, i) is None  # and it stays so


def test_an_inbox_put_back_after_the_check_asks(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    find, ask = publish.leaks.find, inbox.ask

    def down(*given):
        inbox.down = True
        return find(*given)

    def old_ask(*given, **more):
        if more:
            raise Refused("422")
        return ask(*given)

    monkeypatch.setattr(publish.leaks, "find", down)
    monkeypatch.setattr("sayori_worker.inbox.asyncio.sleep", lambda _: _nothing())
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "later"
    inbox.down, inbox.ask = False, old_ask
    assert cli.run(config, inbox, i) == "stopped" and branches(bare) == ["main"]
    assert "前の版" in asked_why(inbox, i)


def test_a_tag_that_is_only_here_does_not_go_out(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    repo = config.projects["P"].repo
    sh("git", "config", "push.followTags", "true", cwd=repo)
    sh("git", "tag", "-a", "here", "-m", "10.1.2.3", cwd=repo)
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "done"
    assert sh("git", "tag", cwd=bare).split() == []


def test_a_follow_up_of_one_that_changed_nothing_is_asked(goes, inbox, launched, monkeypatch):
    """What the one before saw outside is in its report, which the worker was told."""
    config, bare, _ = goes
    fake_session(monkeypatch, lambda *_: session.Outcome("done", "見た"), writes())
    first = ordered(config, inbox)
    assert cli.run(config, inbox, first) == "done"
    monkeypatch.setattr(ahead, "noted", lambda *_: ahead.GO)
    second, ended = follow(config, inbox, first)
    assert ended == "stopped" and f"前の作業 {first}" in asked_why(inbox, second)


def test_an_inbox_of_the_version_before_asks(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    ask = inbox.ask

    def old_ask(*given, **more):
        if more:
            raise Refused("422")
        return ask(*given)

    inbox.ask = old_ask
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "stopped" and branches(bare) == ["main"]
    inbox.answer(f"publish-{i}", {"allow": True})
    cli.tick(config, inbox)
    assert cli.run(config, inbox, i) == "done"
