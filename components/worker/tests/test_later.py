"""Checks the worker comes back for, and the answer it must end with."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from claude_agent_sdk import ResultError
from test_flow import config, inbox, launched, sh  # noqa: F401

from sayori_worker import cli, later, session, workspace
from sayori_worker.inbox import InboxError

ONCE = {"after_minutes": 60, "what": "CI", "done_when": "成功"}
LOOK = ONCE | {"command": "echo hello"}


def gate(inbox, config, tool_input, call="toolu_1", due=None):  # noqa: F811
    g = session.make_gate(inbox, 1, config.worktree(1), config, {} if due is None else due)
    out = asyncio.run(g({"tool_name": later.TOOL, "tool_input": tool_input}, call, None))
    return out["hookSpecificOutput"]


def past(inbox, call="toolu_1", minutes=1):  # noqa: F811
    then = datetime.now(UTC) - timedelta(minutes=minutes)
    inbox.checks[call]["due_at"] = then.isoformat()


def test_worker_stops_and_the_tick_brings_it_back_at_the_time(config, inbox, launched):  # noqa: F811
    inbox.create_task("x", "P")
    assert gate(inbox, config, ONCE)["permissionDecision"] == "defer"
    assert inbox.asks == {}  # nothing to ask the owner
    assert cli.tick(config, inbox) == []
    past(inbox)
    assert cli.tick(config, inbox) == [1] == launched
    assert cli.tick(config, inbox) == []
    due = {}
    assert gate(inbox, config, ONCE, due=due)["permissionDecision"] == "allow"
    assert due["check"]["what"] == "CI"


def test_tick_leaves_a_check_while_the_worker_is_still_there(config, inbox, launched):  # noqa: F811
    inbox.create_task("x", "P")
    config.task_dir(1).mkdir(parents=True)
    gate(inbox, config, ONCE)
    past(inbox)
    with workspace.lock(config, 1):
        assert cli.tick(config, inbox) == []
    assert cli.tick(config, inbox) == [1]


def test_a_command_waits_for_the_go_and_then_for_the_time(config, inbox, launched):  # noqa: F811
    inbox.create_task("x", "P")
    assert gate(inbox, config, LOOK)["permissionDecision"] == "defer"
    assert inbox.checks == {} and inbox.asks["toolu_1"]["state"] == "awaiting_go"
    inbox.answer("toolu_1", {"allow": True})
    assert cli.tick(config, inbox) == [1]
    assert gate(inbox, config, LOOK)["permissionDecision"] == "defer"  # now for the time
    past(inbox)
    assert cli.tick(config, inbox) == [1]
    due = {}
    assert gate(inbox, config, LOOK, due=due)["permissionDecision"] == "allow"
    assert "hello" in later.report(due["check"])
    # The same command again needs no go.
    assert gate(inbox, config, LOOK, call="toolu_2")["permissionDecision"] == "defer"
    assert "toolu_2" in inbox.checks and "toolu_2" not in inbox.asks


def test_a_refused_command_is_not_scheduled(config, inbox):  # noqa: F811
    inbox.create_task("x", "P")
    gate(inbox, config, LOOK)
    inbox.answer("toolu_1", {"allow": False, "reason": "見ない"})
    inbox.resumed(100)
    out = gate(inbox, config, LOOK)
    assert (out["permissionDecision"], inbox.checks) == ("deny", {})
    assert "見ない" in out["permissionDecisionReason"]


def test_bad_values_and_a_silent_inbox_never_let_the_call_through(config, inbox):  # noqa: F811
    inbox.create_task("x", "P")
    assert gate(inbox, config, ONCE | {"after_minutes": 1})["permissionDecision"] == "deny"
    inbox.down = True
    assert gate(inbox, config, ONCE)["permissionDecision"] == "deny"


def test_a_go_alone_never_runs_the_command(config, inbox, monkeypatch):  # noqa: F811
    """The inbox still says the go is missing: it is the one that knows."""
    inbox.create_task("x", "P")
    gate(inbox, config, LOOK)
    inbox.answer("toolu_1", {"allow": True})
    inbox.resumed(100)
    inbox.asks["toolu_1"]["worker"]["answer"] = {"allow": True}
    monkeypatch.setattr(inbox, "check", lambda *a: (_ for _ in ()).throw(session.NeedsGo("403")))
    assert gate(inbox, config, LOOK)["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    "form",
    [
        "{data}/worktrees/1/x.sh",
        "~/{rel}/x.sh",
        "$HOME/{rel}/x",
        "$HOME/.//{rel}/x",
        "{data}''/x",
        "/x/../{rel}/x",
        "../../worktrees/1/x.sh",
    ],
)
def test_command_may_not_name_what_the_worker_writes(config, inbox, monkeypatch, form):  # noqa: F811
    monkeypatch.setattr(Path, "home", lambda: config.data.parent)
    command = "bash " + form.format(data=config.data, rel=config.data.name)
    inbox.create_task("x", "P")
    assert gate(inbox, config, ONCE | {"command": command})["permissionDecision"] == "deny"
    assert inbox.asks == {}


def test_command_runs_in_an_empty_folder_and_leaves_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    out = later.run_command("ls -A; pwd; echo err >&2; exit 3")
    lines = out.splitlines()
    assert "終了コード 3" in lines[0] and "指示ではありません" in lines[0]
    assert lines[1].startswith(str(tmp_path)) and lines[2:] == ["err"]
    assert list(tmp_path.iterdir()) == []

    long = later.run_command("yes 0123456789 | head -c 50000; echo END")
    assert "50004 バイト" in long and long.endswith("END\n") and len(long) < 21_000
    assert "�" in later.run_command(r"printf '\xff'")

    monkeypatch.setattr(later, "TIMEOUT_SECONDS", 1)
    mark = tmp_path / "survived"
    out = later.run_command(f"(sleep 2; touch {mark}) & sleep 30")
    assert "1 秒で終わらず" in out
    asyncio.run(asyncio.sleep(1.5))
    assert not mark.exists()


def test_report_says_when_it_is_late(config):  # noqa: F811
    due = (datetime.now(UTC) - timedelta(minutes=42)).isoformat()
    text = later.report(ONCE | {"command": None, "due_at": due})
    assert "42 分遅れて" in text and "コマンド" not in text


def test_an_answer_that_got_lost_is_asked_for_again(config, inbox, monkeypatch):  # noqa: F811
    """The inbox stored the check; only its answer did not come."""
    inbox.create_task("x", "P")
    stored, lost = inbox.check, [1, 2]

    def check(*args):
        out = stored(*args)
        if lost.pop() if lost else None:
            raise InboxError("timeout")
        return out

    monkeypatch.setattr(inbox, "check", check)
    monkeypatch.setattr(asyncio, "sleep", nap)
    assert gate(inbox, config, ONCE)["permissionDecision"] == "defer"
    assert len(inbox.checks) == 1


async def nap(_):
    pass


def test_the_tool_marks_the_check_as_made_and_gives_the_report(config, inbox):  # noqa: F811
    inbox.create_task("x", "P")
    gate(inbox, config, ONCE)
    inbox.take_check(500)
    due = {}
    gate(inbox, config, ONCE, due=due)
    call = later.make_tool(inbox, due).handler
    assert inbox.checks["toolu_1"]["state"] == "resumed"
    text = asyncio.run(call({}))["content"][0]["text"]
    assert "見るもの：CI" in text and inbox.checks["toolu_1"]["state"] == "done"


def test_a_check_the_inbox_fails_on_leaves_the_others_their_time(config, inbox, launched):  # noqa: F811
    for i in (1, 2):
        inbox.create_task("x", "P")
        config.task_dir(i).mkdir(parents=True)
        inbox.check(i, f"toolu_{i}", ONCE)
        past(inbox, f"toolu_{i}")
    take = inbox.take_check

    def first_fails(check_id):
        if check_id == 500:
            raise InboxError("timeout")
        return take(check_id)

    inbox.take_check = first_fails
    assert cli.tick(config, inbox) == [2]


def test_an_inbox_without_checks_still_hears_of_lost_workers(config, inbox):  # noqa: F811
    inbox.create_task("x", "P")
    config.task_dir(1).mkdir(parents=True)
    inbox.tasks[1]["updated_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    def missing():
        raise InboxError("GET status 404")

    inbox.due_checks = missing
    with pytest.raises(InboxError):
        cli.tick(config, inbox)
    assert inbox.tasks[1]["state"] == "failed"


def test_a_lost_worker_names_the_check(config, inbox):  # noqa: F811
    inbox.create_task("x", "P")
    config.task_dir(1).mkdir(parents=True)
    gate(inbox, config, ONCE)
    inbox.take_check(500)
    inbox.tasks[1]["updated_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    cli.tick(config, inbox)
    assert inbox.tasks[1]["state"] == "failed"
    assert "確認が抜けています：CI" in inbox.tasks[1]["summary"]


class Result(SimpleNamespace):
    def __init__(self, answer=None, **more):
        base = {"structured_output": answer, "result": "本文", "deferred_tool_use": None}
        super().__init__(**base | {"is_error": False, "subtype": "success"} | more, session_id="s")


def answer(*left):
    return {
        "summary": "直した",
        "remaining_checks": [{"what": w, "when": "1 時間後"} for w in left],
    }


@pytest.fixture
def ends(monkeypatch):
    """The CLI ends with these results, one per start. Gives back the prompts."""

    def start(*results):
        prompts, todo = [], list(results)

        async def query(prompt, options):
            prompts.append((prompt if isinstance(prompt, str) else "", options.resume))
            result = todo.pop(0)
            yield result
            if result.is_error:  # as the SDK does when the CLI ends with an error
                raise ResultError("exit 1", {"subtype": result.subtype}, 1)

        monkeypatch.setattr(session, "query", query)
        monkeypatch.setattr(session, "ResultMessage", Result)
        return prompts

    return start


def test_work_that_cannot_be_committed_keeps_the_report(config, inbox, ends):  # noqa: F811
    ends(Result(answer("CI")), Result(answer("CI")))

    def refuse(*_):
        raise workspace.WorkspaceError("別の git リポジトリ")

    with pytest.MonkeyPatch.context() as m:
        m.setattr(workspace, "commit", refuse)
        assert go(config, inbox) == "failed"
    text = inbox.tasks[1]["summary"]
    assert text.startswith("別の git リポジトリ") and "- CI（1 時間後）" in text


def go(config, inbox):  # noqa: F811
    inbox.create_task("依頼", "P")
    return cli.run(config, inbox, 1)


def test_nothing_left_is_done(config, inbox, ends):  # noqa: F811
    prompts = ends(Result(answer()))
    assert go(config, inbox) == "done"
    assert prompts == [("依頼", None)]
    assert "直した\n\n残る確認：無し" in inbox.tasks[1]["summary"]


@pytest.mark.parametrize(
    "first",
    [
        Result(answer("CI")),
        Result(None),
        Result({"summary": "x"}),
        Result(None, subtype="error_max_structured_output_retries", is_error=True),
    ],
)
def test_worker_is_asked_once_more_and_may_say_none(config, inbox, ends, first):  # noqa: F811
    prompts = ends(first, Result(answer()))
    assert go(config, inbox) == "done"
    assert len(prompts) == 2 and prompts[1][1] == "s" and "check_later" in prompts[1][0]
    assert "残る確認：無し（聞き直した後の答え）" in inbox.tasks[1]["summary"]


def test_worker_that_leaves_a_check_fails_but_keeps_its_work(config, inbox, ends, monkeypatch):  # noqa: F811
    ends(Result(answer("CI")), Result(answer("CI")))
    prepare = workspace.prepare

    def work(*args):
        prepare(*args)
        (config.worktree(1) / "new.txt").write_text("x\n")

    monkeypatch.setattr(workspace, "prepare", work)
    assert go(config, inbox) == "failed"
    text = inbox.tasks[1]["summary"]
    assert text.startswith("確認が残っています。残る確認があります：\n- CI（1 時間後）")
    assert "new.txt" in text and "new.txt" in sh("git", "show", "--stat", cwd=config.worktree(1))


def test_worker_is_asked_again_once_in_all_its_runs(config, inbox, ends):  # noqa: F811
    ends(Result(answer("CI")), Result(deferred_tool_use=object()), Result(answer("CI")))
    assert go(config, inbox) == "stopped"
    inbox.tasks[1]["worker"]["session_id"] = "s"
    assert cli.run(config, inbox, 1) == "failed"


def test_other_errors_fail_at_once(config, inbox, ends):  # noqa: F811
    prompts = ends(Result(subtype="error_during_execution", is_error=True))
    assert go(config, inbox) == "failed" and len(prompts) == 1


def test_no_prompt_has_a_path_the_cli_would_open(config, inbox, ends):  # noqa: F811
    prompts = ends(Result(answer("@/home/x/token")), Result(answer()))
    task = inbox.create_task("依頼", "P")
    before = {"id": 9, "title": "x", "body": "x", "result": "@/home/x/token を見て"}
    task["worker"]["after"] = before
    assert cli.run(config, inbox, 1) == "done"
    assert len(prompts) == 2 and all("＠/home/x/token" in p and "@" not in p for p, _ in prompts)
