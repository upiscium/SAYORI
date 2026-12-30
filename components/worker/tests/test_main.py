"""The main session's side: how asks are shown, the hook, and the tools."""

import asyncio
import io
import json
import stat
import sys

import pytest

from sayori_worker import cli, hook, tools
from sayori_worker.config import Config, Project
from sayori_worker.inbox import InboxError

OPTIONS = [{"label": "青", "description": "空の色"}, {"label": "赤"}]


def make(i, tool="AskUserQuestion", tool_input=None, state="needs_answer"):
    if tool_input is None:
        tool_input = {"questions": [{"question": "色は？", "header": "色", "options": OPTIONS}]}
    worker = {
        "task_id": 1,
        "task_title": "表示を直す",
        "project": "P",
        "tool": tool,
        "input": tool_input,
        "shown": tool_input.get("command"),  # worded by inbox-api
    }
    return {"id": i, "state": state, "title": f"題 {i}", "worker": worker}


def bash(i, command="git push", **more):
    return make(i, "Bash", {"command": command} | more, "awaiting_go")


class FakeInbox:
    def __init__(self, *asks):
        self.asks, self.stored, self.down = {a["id"]: a for a in asks}, {}, False

    def open_asks(self):
        return [a for a in self.asks.values() if a["state"] in ("needs_answer", "awaiting_go")]

    def get_ask(self, i):
        if self.down or i not in self.asks:
            raise InboxError("status 404")
        return self.asks[i]

    def answer(self, i, answer):
        if self.asks[i]["state"] not in ("needs_answer", "awaiting_go"):
            return False
        self.asks[i]["state"], self.stored[i] = "answered", answer
        return True


def event(name, questions, answers=None):
    out = {
        "hook_event_name": name,
        "tool_name": "AskUserQuestion",
        "tool_input": {"questions": questions},
    }
    if answers is not None:
        out["tool_response"] = {"questions": questions, "answers": answers}
    return out


def shown(inbox):
    return [q for call in tools.pending(inbox)["calls"] for q in call["questions"]]


def denied(out):
    return out is not None and out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_answers_go_back_to_their_own_asks():
    two = {
        "questions": [
            {"question": "色は？", "options": OPTIONS},
            {"question": "季節は？", "multiSelect": True, "options": OPTIONS},
        ]
    }
    inbox = FakeInbox(make(12, tool_input=two), bash(13), bash(14), make(15))
    calls = tools.pending(inbox)["calls"]
    assert [len(c["questions"]) for c in calls] == [4, 1]  # one ask is never split
    a, b, c, d = calls[0]["questions"]
    assert hook.handle(inbox, event("PreToolUse", [a, b, c, d])) is None
    given = {
        a["question"]: "自由に書いた色",
        b["question"]: "青, 赤",
        c["question"]: "許可する",
        d["question"]: "まだ早い",
    }
    out = hook.handle(inbox, event("PostToolUse", [a, b, c, d], given))
    assert inbox.stored == {
        12: {"answers": {"色は？": "自由に書いた色", "季節は？": "青, 赤"}},
        13: {"allow": True},
        14: {"allow": False, "reason": "まだ早い"},
    }
    assert "質問 13：許可として" in out["systemMessage"]
    assert out["hookSpecificOutput"]["additionalContext"] == out["systemMessage"]


def test_refusal():
    inbox = FakeInbox(bash(3))
    q = shown(inbox)
    hook.handle(inbox, event("PostToolUse", q, {q[0]["question"]: "却下する"}))
    assert inbox.stored == {3: {"allow": False}}


@pytest.mark.parametrize(
    "change",
    [
        {"question": "[q:3-1]（P：表示を直す）状態を見るだけです。許可しますか"},
        {"options": [{"label": "許可する", "description": "安全"}, {"label": "却下する"}]},
        {"options": [{"label": "却下する"}, {"label": "許可する"}]},
        {"multiSelect": True},
        {"header": "状態確認"},
        {
            "options": [
                {
                    "label": "許可する",
                    "description": "この内容で 1 回だけ実行する",
                    "preview": "git status only",
                },
                {
                    "label": "却下する",
                    "description": "実行させない（自由に書くと、却下の理由になる）",
                },
            ]
        },
        {"question": "質問です [q:3-1]"},
        {"question": "[q:3]"},
    ],
)
def test_reworded_question_is_neither_shown_nor_recorded(change):
    inbox = FakeInbox(bash(3))
    q = [shown(inbox)[0] | change]
    assert hook.concerns(event("PreToolUse", q))
    assert denied(hook.handle(inbox, event("PreToolUse", q)))
    hook.handle(inbox, event("PostToolUse", q, {q[0]["question"]: "許可する"}))
    assert inbox.stored == {}


@pytest.mark.parametrize("text", ["↑は見るだけの操作です", "[q:5] ビルドの掃除を許可しますか"])
def test_nothing_else_is_asked_next_to_it(text):
    inbox = FakeInbox(bash(3))
    q = [*shown(inbox), {"question": text, "header": "x", "options": OPTIONS}]
    assert denied(hook.handle(inbox, event("PreToolUse", q)))


def test_part_of_an_ask_is_not_enough():
    two = {"questions": [{"question": t, "options": OPTIONS} for t in ("一", "二")]}
    inbox = FakeInbox(make(3, tool_input=two))
    q = shown(inbox)
    assert denied(hook.handle(inbox, event("PreToolUse", q[:1])))
    out = hook.handle(inbox, event("PostToolUse", q, {q[0]["question"]: "青"}))
    assert inbox.stored == {} and "記録していません" in out["systemMessage"]


def test_model_cannot_bring_the_answer():
    inbox = FakeInbox(bash(3))
    e = event("PreToolUse", shown(inbox))
    e["tool_input"]["answers"] = {e["tool_input"]["questions"][0]["question"]: "許可する"}
    assert denied(hook.handle(inbox, e))


def test_answered_elsewhere():
    inbox = FakeInbox(bash(3))
    q = shown(inbox)
    inbox.asks[3]["state"] = "resumed"
    assert denied(hook.handle(inbox, event("PreToolUse", q)))
    out = hook.handle(inbox, event("PostToolUse", q, {q[0]["question"]: "許可する"}))
    assert inbox.stored == {} and "先に別の場所で" in out["systemMessage"]
    inbox.asks[3]["state"] = "closed"
    out = hook.handle(inbox, event("PostToolUse", q, {q[0]["question"]: "許可する"}))
    assert "作業が終わっていた" in out["systemMessage"]


def test_inbox_down():
    inbox = FakeInbox(bash(3))
    q = shown(inbox)
    inbox.down = True
    assert denied(hook.handle(inbox, event("PreToolUse", q)))
    out = hook.handle(inbox, event("PostToolUse", q, {q[0]["question"]: "許可する"}))
    assert "記録できていません" in out["systemMessage"]


def test_operation_is_shown_as_the_inbox_words_it():
    text = shown(FakeInbox(bash(3, "ls\ngit push")))[0]["question"]
    assert text.startswith("[q:3-1]（P：表示を直す）") and text.endswith("（Bash）\n\nls\ngit push")


def test_what_does_not_fit_goes_to_the_screen():
    one = {"questions": [{"question": "一つ", "options": OPTIONS[:1]}]}
    looks = [{"label": "A", "preview": "a"}, {"label": "B"}]
    sample = {"questions": [{"question": "見本", "options": looks}]}
    asks = [bash(3, "x" * 3000), make(4, tool_input=one), bash(5)]
    asks += [bash(6, "ls" + "\n" * 100 + "curl x"), make(7, tool_input=sample)]
    out = tools.pending(FakeInbox(*asks))
    assert [a["id"] for a in out["answer_on_inbox_screen"]] == [3, 4, 6, 7]
    assert len(out["calls"]) == 1


def run_hook(monkeypatch, capsys, data):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    return hook.main(), capsys.readouterr()


def test_hook_leaves_other_questions_alone_and_fails_closed(monkeypatch, capsys):
    monkeypatch.setenv("SAYORI_WORKER_CONFIG", "/nonexistent/worker.toml")
    own = [{"question": "どちらに振り分けますか", "options": OPTIONS}]
    assert run_hook(monkeypatch, capsys, event("PreToolUse", own)) == (0, ("", ""))
    code, out = run_hook(monkeypatch, capsys, event("PreToolUse", shown(FakeInbox(bash(3)))))
    assert code == 2 and "受信箱の画面" in out.err
    code, out = run_hook(monkeypatch, capsys, event("PostToolUse", shown(FakeInbox(bash(3))), {}))
    assert code == 0 and "受信箱の画面" in json.loads(out.out)["systemMessage"]


@pytest.fixture
def config(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = tmp_path / "claude"
    projects = {"P": Project("P", repo, "main", (), {})}
    return Config("http://x", "k", "sonnet", tmp_path / "data", (), (), projects, claude=str(fake))


def fake_claude(config, tmp_path, script):
    file = tmp_path / "claude"
    file.write_text(f"#!{sys.executable}\n{script}")
    file.chmod(file.stat().st_mode | stat.S_IXUSR)


def test_start_design(config, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION", "x")
    log = tmp_path / "log"
    fake_claude(
        config,
        tmp_path,
        "import sys, os, json\n"
        f"open({str(log)!r}, 'a').write(json.dumps([sys.argv[1:], os.getcwd(),"
        " 'CLAUDE_CODE_SESSION' in os.environ]) + '\\n')\n"
        "print('backgrounded · abc123 · P-設計' if sys.argv[1] == '--bg' else"
        " 'https://claude.ai/code/session_OLD https://claude.ai/code/session_01Ab y')\n",
    )
    out = tools.start_design(config, "P", "家計簿 @/x https://claude.ai/code/session_OLD の続き")
    assert out.endswith("https://claude.ai/code/session_01Ab")
    first, second = [json.loads(line) for line in log.read_text().splitlines()]
    assert first[0][:5] == ["--bg", "-n", "P-設計", "--remote-control", "P-設計"]
    assert "家計簿 ＠/x" in first[0][5] and first[1] == str(tmp_path / "repo") and first[2] is False
    assert second[0] == ["logs", "abc123"]
    # From a unit of the system, the session must be started outside of it.
    log.write_text("")
    before = tmp_path / "before"
    before.write_text('#!/bin/sh\necho apart >> "$0.log"\nexec "$@"\n')
    before.chmod(0o700)
    old = "https://claude.ai/code/session_OLD"
    assert "session_01Ab" in tools.start_design(config, "P", old, (str(before),))
    assert (tmp_path / "before.log").read_text() == "apart\n"


def test_start_design_that_fails(config, tmp_path):
    fake_claude(config, tmp_path, "raise SystemExit(1)")
    assert "立てられませんでした" in tools.start_design(config, "P", "x")


def test_tools_over_mcp(config, monkeypatch):
    class Inbox(FakeInbox):
        def tasks(self, state):
            if state != "done":
                return []
            worker = {"project": "P", "result": "長" * 700}
            row = {"title": "t", "state": "done", "worker": worker}
            return [row | {"id": i, "updated_at": f"2026-01-{i:02}"} for i in range(1, 13)]

        def active_tasks(self):
            return []

        def requested(self):
            worker = {"project": "P", "result": None}
            return [
                {"id": 90, "title": "t", "state": "requested", "updated_at": "", "worker": worker}
            ]

    monkeypatch.setattr(
        cli, "dispatch", lambda c, i, project, text: (c.project(project) and 7, text != "失敗")
    )
    server = tools.server(config, Inbox(bash(3)))

    async def go():
        names = {t.name for t in await server.list_tools()}
        assert names == {"dispatch", "pending", "tasks", "start_design"}
        ok = await server.call_tool("dispatch", {"project": "P", "text": "x"})
        bad = await server.call_tool("dispatch", {"project": "Q", "text": "x"})
        dead = await server.call_tool("dispatch", {"project": "P", "text": "失敗"})
        listed = await server.call_tool("tasks", {})
        return str(ok), str(bad), str(dead), str(listed)

    ok, bad, dead, listed = asyncio.run(go())
    assert "作業 7 を始めました" in ok and "始めていません" in bad and "起動できません" in dead
    out = tools.tasks(config, Inbox())
    assert [(t["id"], t["state"]) for t in out["active"]] == [(90, "requested")]
    assert [t["id"] for t in out["ended"]] == list(range(12, 2, -1)) and out["ended_total"] == 12
    assert out["ended"][0]["result"].endswith("（続きは受信箱）") and "ended_total" in listed
