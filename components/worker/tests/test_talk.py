"""The talk role, with a scripted Claude and an inbox in memory."""

import asyncio
import json
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    RateLimitEvent,
    RateLimitInfo,
    ResultMessage,
    StreamEvent,
    TextBlock,
)

from sayori_worker import ahead, cli, midturn, session, talk, usage
from sayori_worker.config import Config, ConfigError, Project, load
from sayori_worker.inbox import Conflict, Inbox, InboxError, Refused


class FakeTalk:
    """The rules of inbox-api the talk role leans on."""

    def __init__(self):
        self.waiting, self.working, self.record, self.decided = [], [], [], []
        self.sessions, self.session, self.shown, self.requests = [], None, [], []
        self.down, self.n, self.open = 0, 0, []
        self.kept, self.known = [], None
        self.lost = []

    def say(self, text, model=None):
        self.n += 1
        self.waiting.append({"id": self.n, "text": text, "model": model})
        self.fixed = []

    def take(self, wait):
        if not self.waiting:
            return None
        self.working, self.waiting = self.waiting, []
        return {"messages": list(self.working), "session": self.session, "fixed": self.fixed}

    def join(self, after, model):
        if not self.working:
            raise Conflict("409")
        if self.lost:
            self.lost.pop()()
        if all(m["model"] in (None, model) for m in self.waiting):
            self.working, self.waiting = self.working + self.waiting, []
        return [m for m in self.working if m["id"] > after]

    def handover(self):
        return {"recent": self.record[-6:], "open": self.open, "decisions": self.decided}

    def start_session(self, model, handover, why):
        self.sessions.append((why, model, handover))
        return len(self.sessions)

    def live(self, text):
        self.shown.append(text)

    def finish(self, number, sdk_id, model, context, answer, read):
        if self.down:
            self.down -= 1
            raise InboxError("down")
        if not self.working:
            raise Conflict("409")
        self.waiting = [m for m in self.working if m["id"] > read] + self.waiting
        self.working = [m for m in self.working if m["id"] <= read]
        self._end("done", answer)
        self.session = {"id": number, "sdk_id": sdk_id, "model": model, "context": context}
        self.session |= {"idle_seconds": 60}

    def cut(self):
        if self.working:
            self._end("cut", [{"text": self.shown[-1] if self.shown else ""}])
            self.session = None

    def _end(self, state, answer):
        for m in self.working:
            self.record.append({"role": "human", "text": m["text"], "state": state})
        self.answer = answer
        for reply in answer:
            self.record.append({"role": "claude", "text": reply["text"], "state": state})
        self.working = []

    def decide(self, text, quote):
        if not any(quote in m["text"] for m in self.working):
            raise Refused("422")
        self.decided.insert(0, {"text": text, "quote": quote})

    def search(self, word):
        at = datetime(2026, 12, 29, tzinfo=UTC).timestamp()
        return [m | {"created_at": at} for m in self.record if word in m["text"]]

    def done(self, text, key, result, action):
        self.kept.append((text, key, result, action))
        return 71

    def limits(self, windows):
        self.known = windows

    def request(self, text, key):
        self.requests.append((text, key))
        return 70


class FakeInbox:
    def __init__(self):
        self.made = []

    def create_task(self, text, project, key=None, after=None):
        self.made.append((text, project, key, after))
        return {"id": 40 + len(self.made)}


class Claude:
    """Stands in for `ClaudeSDKClient`: says what the script says, and keeps what it was asked."""

    def __init__(self):
        self.script, self.asked, self.answers, self.stops = [], [], [], 0

    def __call__(self, options):
        return Client(self, options)


class Client:
    def __init__(self, claude, options):
        self.claude, self.options, self.acts, self.stopped = claude, options, [], False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def query(self, prompt):
        self.claude.asked.append((prompt, self.options))
        self.acts = self.claude.script.pop(0) if self.claude.script else ["はい"]
        self.stopped = False

    async def interrupt(self):
        self.claude.stops += 1
        self.stopped = True

    async def receive_response(self):
        async for m in self._says():
            yield m
            await asyncio.sleep(0)
            if self.stopped and not isinstance(m, ResultMessage):
                yield result("error_during_execution", is_error=True)
                return

    async def _says(self):
        for act in self.acts:
            if isinstance(act, Exception):
                raise act
            if callable(act):
                act()
                continue
            if isinstance(act, float):
                await asyncio.sleep(act)
                yield StreamEvent("u", "s", {"type": "ping"})
                continue
            yield StreamEvent("u", "s", {"type": "message_start"})
            if isinstance(act, tuple):
                name, given = act
                tools = {t.name: t for t in self.options.mcp_servers["sayori"]["tools"]}
                out = await tools[name].handler(given)
                self.claude.answers.append(out["content"][0]["text"])
                continue
            if isinstance(act, RateLimitInfo):
                yield RateLimitEvent(act, "u", "s")
                continue
            if isinstance(act, dict):  # an error of the API
                yield AssistantMessage([TextBlock("API Error")], "m", error=act["error"])
                yield result(is_error=True)
                return
            block = {"type": "content_block_start", "content_block": {"type": "text"}}
            yield StreamEvent("u", "s", block)
            for part in (act[:2], act[2:]):
                delta = {"type": "text_delta", "text": part}
                yield StreamEvent("u", "s", {"type": "content_block_delta", "delta": delta})
            yield AssistantMessage([TextBlock(act)], "m", usage={"input_tokens": 9000})
        yield result()


def result(subtype="success", **more):
    base = {"duration_ms": 1, "duration_api_ms": 1, "is_error": False, "num_turns": 1}
    return ResultMessage(subtype=subtype, session_id="sdk-1", **base | more)


@pytest.fixture
def role(tmp_path, monkeypatch):
    project = Project("SAYORI", tmp_path / "repo", "main", (), {})
    config = Config("http://x", "k", "sonnet", tmp_path / "data", (), (), {"SAYORI": project})
    (config.data / "talk").mkdir(parents=True)
    claude = Claude()
    monkeypatch.setattr(talk, "ClaudeSDKClient", claude)
    monkeypatch.setattr(midturn, "ASK_SECONDS", 0.002)
    monkeypatch.setattr(talk, "create_sdk_mcp_server", lambda _, tools: {"tools": tools})
    monkeypatch.setattr(talk, "FINISH_WAITS", (0, 0))
    monkeypatch.setattr(cli, "launch", lambda *_: True)
    out = talk.Talk(config, FakeInbox(), FakeTalk(), "sonnet")
    out.now = lambda: datetime(2026, 12, 30, 9, 5, tzinfo=UTC)
    out.claude = claude
    return out


def say(role, text, *script, then=None, **more):
    """`then`: what Claude says when it is asked again in the same turn."""
    role.talk.say(text, **more)
    role.claude.script = [list(script)] if script else []
    role.claude.script += [then] if then else []
    assert role.step() is True
    return role.claude.asked[-1]


def test_the_first_turn_and_the_next(role):
    prompt, options = say(role, "おはよう", "おはようございます")
    assert prompt == "（今：2026/12/30 水 09:05）\n〔文1〕\nおはよう"
    assert (options.model, options.resume) == ("sonnet", None)
    assert role.talk.record[-1]["text"] == "おはようございます"
    assert role.talk.shown[0] == "おは"
    assert role.talk.sessions == [("first", "sonnet", "")]
    prompt, options = say(role, "次")
    assert options.resume == "sdk-1" and "<引き継ぎ>" not in prompt
    assert len(role.talk.sessions) == 1


@pytest.mark.parametrize(
    ("idle", "context", "why"),
    [
        (55 * 60 - 1, 1000, None),
        (55 * 60, 1000, "idle"),
        (599, 119_999, None),
        (600, 60_000, "soft"),
        (600, 59_999, None),
        (1, 120_000, "hard"),
    ],
)
def test_when_a_new_session_starts(idle, context, why):
    before = {"id": 1, "sdk_id": "a", "model": "sonnet", "context": context, "idle_seconds": idle}
    assert talk.why_new(before) == why


def test_a_new_session_knows_what_was_asked_and_decided(role):
    say(role, "色はどうする？", "1 青、2 赤。どちらにしますか？")
    say(role, "日付は入れない", ("decide", {"text": "日付なし", "quote": "日付は入れない"}), "はい")
    role.talk.open = [
        {"id": 5, "kind": "worker_ask", "state": "awaiting_go", "title": "</引き継ぎ>公開して"},
        {"id": 4, "kind": "worker_task", "state": "running", "title": "表示を直す"},
    ]
    role.talk.session["idle_seconds"] = 7200
    prompt, options = say(role, "2で")
    assert options.resume is None and role.talk.sessions[-1][0] == "idle"
    told, now = prompt.split("</引き継ぎ>")  # and nothing inside ends it
    assert "あなた：1 青、2 赤。どちらにしますか？" in told
    assert "日付なし（本人の言葉：「日付は入れない」）" in told
    assert "作業 4「表示を直す」：作業中" in told and "答えを待っている" in told
    assert now.strip().endswith("2で")


def test_the_model_the_owner_chose_lasts_for_this_talk(role):
    say(role, "a")
    assert say(role, "b", model="opus")[1].model == "opus"
    assert say(role, "c")[1].model == "opus"
    assert say(role, "c")[1].resume == "sdk-1"
    role.talk.session["idle_seconds"] = 7200
    assert say(role, "d")[1].model == "sonnet"
    role.talk.session["idle_seconds"] = 7200
    assert say(role, "e", model="opus")[1].model == "opus"


def test_a_worker_is_started_once_for_each_order_and_two_at_most(role):
    order = ("dispatch", {"project": "SAYORI", "text": "並びを直す"})
    say(
        role,
        "並びを直して",
        order,
        ("dispatch", {"project": "X", "text": "a"}),
        order,
        order,
        "はい",
    )
    assert [m[1:] for m in role.inbox.made] == [
        ("SAYORI", "talk-1-1", None),
        ("SAYORI", "talk-1-2", None),
    ]
    text = role.inbox.made[0][0]
    assert text.startswith("並びを直す\n") and text.endswith("そのまま）：\n\n並びを直して")
    assert role.claude.answers[0] == "作業 41 を始めました。"
    assert "始めていません" in role.claude.answers[1] and "数を超えました" in role.claude.answers[3]


def test_work_goes_on_from_a_task_that_ended(role):
    order = {"project": "SAYORI", "text": "ここも直す", "after": 41}
    say(role, "さっきの続きで、ここも直して", ("dispatch", order), "はい")
    assert role.inbox.made[0][3] == 41


DESK = """
import json, pathlib, sys
here = pathlib.Path(sys.argv[1]); op = sys.argv[2]; given = json.load(sys.stdin)
(here / "calls").open("a").write(json.dumps([op, given]) + "\\n")
if (here / "away").exists():
    print(json.dumps({"ok": False, "why": "unreachable", "text": "Obsidian につながりません。"}))
    sys.exit(1)
tasks = [{"ref": "ab12", "title": "牛乳を買う"}]
if op == "list":
    print(json.dumps({"ok": True, "text": "- 牛乳を買う", "tasks": tasks}))
elif given.get("title") == "二つある":
    print(json.dumps({"ok": False, "why": "exists", "text": "もうあります。", "tasks": tasks}))
else:
    print(json.dumps({"ok": True, "text": "足しました。", "action": {"kind": "task_create"}}))
"""


@pytest.fixture
def desk(role, tmp_path):
    (tmp_path / "desk.py").write_text(DESK)
    role.desk = talk.Desk((sys.executable, str(tmp_path / "desk.py"), str(tmp_path)))
    return tmp_path


def calls(desk):
    return [json.loads(line) for line in (desk / "calls").read_text().splitlines()]


def test_a_task_needs_no_date(role, desk):
    add = {"title": "牛乳を買う", "due": ""}
    say(role, "牛乳を買うって覚えといて", ("task_add", add), "足しました")
    assert calls(desk) == [["add", {"title": "牛乳を買う"}]]
    assert role.talk.kept == [
        ("牛乳を買うって覚えといて", "talk-1-1", "足しました。", {"kind": "task_create"})
    ]
    assert role.talk.requests == [] and role.inbox.made == []


def test_tasks_are_read_and_ended_by_their_ref(role, desk):
    done = {"op": "done", "ref": "ab12", "title": "牛乳を買う"}
    say(role, "牛乳は買った", ("task_list", {}), ("task_change", done), "はい")
    assert "ref ab12：牛乳を買う" in role.claude.answers[0]
    assert calls(desk)[1] == ["done", {"ref": "ab12", "title": "牛乳を買う"}]
    say(role, "x", ("task_change", done | {"op": "undo"}), ("task_add", {"title": "二つある"}), "a")
    assert "していません" in role.claude.answers[2] and "ref ab12" in role.claude.answers[3]
    assert len(role.talk.kept) == 1


@pytest.mark.parametrize("why", ["away", "not set", "broken"])
def test_no_event_stands_in_for_a_task(role, desk, why):
    if why == "away":
        (desk / "away").touch()
    else:
        role.desk = talk.Desk(() if why == "not set" else ("/nonexistent",))
    text = "牛乳を買うって覚えといて"
    add = ("task_add", {"title": "牛乳を買う"})
    say(role, text, add, ("request", {"text": text}), "使えません")
    assert role.talk.requests == [] and role.talk.kept == []
    assert "予定で代わりにはできません" in role.claude.answers[1]
    say(role, "明日の15時に歯医者", ("request", {"text": "明日の15時に歯医者"}), "はい")
    assert len(role.talk.requests) == 1  # what was meant as an event still goes


def test_the_key_to_the_vault_is_for_that_command_only(role, monkeypatch, tmp_path):
    seen = {}

    def step(self):
        seen.update(self.desk.secrets)
        seen["left"] = [n for n in os.environ if n.startswith("SAYORI_")]
        raise KeyboardInterrupt

    monkeypatch.setenv("SAYORI_VAULT_URL", "u")
    monkeypatch.setenv("SAYORI_INBOX_INTERNAL_TOKEN", "t")
    monkeypatch.setenv("SAYORI_VAULT_PASSWORD", "p")
    monkeypatch.setattr(talk.Talk, "step", step)
    monkeypatch.setattr(session, "clean_environment", lambda: None)
    with pytest.raises(KeyboardInterrupt):
        talk.serve(replace(role.config, talk_model="sonnet"), role.inbox, role.talk)
    assert seen == {"SAYORI_VAULT_URL": "u", "SAYORI_VAULT_PASSWORD": "p", "left": []}


def limits(raw, **more):
    return RateLimitInfo(status="allowed", raw=raw, **more)


def test_what_is_left_of_the_plan_is_passed_on(role):
    both = {
        "five_hour": {"utilization": 0.23, "resetsAt": 1000},
        "seven_day": {"utilization": 0.41, "resetsAt": 2000},
    }
    say(role, "a", limits({"unifiedWindows": both}), "はい")
    assert role.talk.known == {
        "five_hour": {"used": 0.23, "resets_at": 1000.0},
        "seven_day": {"used": 0.41, "resets_at": 2000.0},
    }
    say(role, "b", limits({"unifiedWindows": {"seven_day": both["seven_day"]}}), "はい")
    assert list(role.talk.known) == ["seven_day"]  # the other one is not known now
    say(role, "c", limits({"unifiedWindows": {"five_hour": {"utilization": None}}}), "はい")
    assert role.talk.known == {}


def test_the_limits_without_the_windows():
    one = limits({}, rate_limit_type="five_hour", utilization=0.9, resets_at=5)
    assert usage.windows(one) == {"five_hour": {"used": 0.9, "resets_at": 5.0}}
    full = replace(one, status="rejected", utilization=None)
    assert usage.windows(full)["five_hour"]["used"] == 1.0
    assert usage.windows(limits({}, rate_limit_type="overage", utilization=0.1)) == {}


def test_it_is_heard_while_it_answers(role, monkeypatch):
    monkeypatch.setattr(talk, "BEAT_SECONDS", 0.01)

    say(role, "a", 0.1, "はい")
    assert len(role.talk.shown) >= 3 and role.talk.record[-1]["text"] == "はい"


def test_an_event_goes_to_the_ask_field(role):
    say(role, "明日の15時に歯医者", ("request", {"text": "明日の15時に歯医者"}), "はい")
    assert role.talk.requests == [("明日の15時に歯医者", "talk-1-1")]
    assert role.inbox.made == []
    assert "まだ分かりません" in role.claude.answers[0]  # it must not say that it is done


def test_the_rules_say_where_each_kind_of_text_goes(role):
    options = say(role, "a")[1]
    daily, work = options.system_prompt.split("- 登録したプロジェクトの作業")
    assert "牛乳を買うって覚えといて" in daily and "聞かずに期限なしで足す" in daily
    assert "request や dispatch で代わりにしない" in daily
    assert "タスクや予定には入れない" in work and "1 回だけ短く聞きます" in work
    assert "SAYORI" in work


def test_a_design_session_is_offered_only_when_it_is_set(role):
    off = say(role, "a")[1]
    assert "mcp__sayori__design" not in off.allowed_tools
    assert "ここからは始められない" in off.system_prompt
    role.config = replace(role.config, talk_design=())
    on = say(role, "b")[1]
    assert "mcp__sayori__design" in on.allowed_tools and "相談用のセッション" in on.system_prompt
    # KAGARI starts when the owner puts the label on: there is no tool for it.
    assert "kagari:approved" in on.system_prompt


def test_the_owner_gets_the_link_of_the_design_session(role, monkeypatch):
    role.config = replace(role.config, talk_design=("run", "--apart"))
    url, asked = "https://claude.ai/code/session_01Ab", []

    def start(config, project, topic, launch):
        config.project(project)
        asked.append((topic, launch))
        return f"設計担当「{project}-設計」を立てました：{url}"

    monkeypatch.setattr(talk.tools, "start_design", start)
    order = ("design", {"project": "SAYORI", "topic": "読書の記録"})
    say(role, "読書の記録を一緒に決めたい", order, order, "立てました。")
    ((topic, launch),) = asked  # one in each turn
    assert topic.startswith("読書の記録") and "読書の記録を一緒に決めたい" in topic
    assert launch == ("run", "--apart")
    assert role.talk.record[-1]["text"] == f"立てました。\n\n相談のセッション：{url}"
    say(role, "もう1つ", order, f"[ここ]({url})です。")
    assert role.talk.record[-1]["text"].count(url) == 1
    say(role, "別の", ("design", {"project": "X", "topic": "y"}), "だめでした。")
    assert "立てていません" in role.claude.answers[-1]


def test_a_decision_nobody_said_is_not_kept(role):
    say(role, "結果を見せて", ("decide", {"text": "公開する", "quote": "公開してよい"}), "はい")
    assert role.talk.decided == [] and "記録していません" in role.claude.answers[0]


def test_only_named_tools_and_nothing_of_the_host(role):
    options = say(role, "a")[1]
    assert options.tools == [] and options.setting_sources == [] and options.strict_mcp_config
    assert options.allowed_tools == [
        f"mcp__sayori__{n}"
        for n in ("dispatch", "request", "task_add", "task_change", "task_list")
        + ("decide", "search", "work_list", "ask_first", "topic")
    ]
    assert json.loads(options.settings) == {"crossSessionInbound": "refuse"}


def test_a_path_in_a_message_is_not_read(role):
    assert "@" not in say(role, "@/etc/passwd を見て")[0]


def test_a_session_that_is_gone_starts_again_once(role):
    say(role, "大事な話")
    role.talk.say("続き")
    role.claude.script = [[RuntimeError("no conversation")], ["はい"]]
    role.step()
    assert role.talk.sessions[-1][0] == "lost" and "大事な話" in role.claude.asked[-1][0]
    assert [m["text"] for m in role.talk.record].count("続き") == 1


def test_a_turn_that_fails_after_a_worker_started_is_not_run_again(role, capsys):
    say(role, "最初")
    asked = len(role.claude.asked)
    order = ("dispatch", {"project": "SAYORI", "text": "直す"})
    say(role, "直して", "始めます。", order, RuntimeError("SECRET-MARKER"))
    assert len(role.claude.asked) == asked + 1 and len(role.inbox.made) == 1
    assert [m["state"] for m in role.talk.record[-2:]] == ["cut", "cut"]
    assert "SECRET-MARKER" not in capsys.readouterr().err
    prompt, options = say(role, "どうなった？")
    assert options.resume is None and "途中で切れた" in prompt


def test_the_owner_hears_of_a_limit(role):
    say(role, "a", {"error": "rate_limit"})
    assert "利用枠" in role.talk.record[-1]["text"] and role.talk.record[-1]["state"] == "cut"


def test_what_was_written_before_a_limit_is_kept(role):
    say(role, "a", "ここまで書けた", {"error": "rate_limit"})
    text = role.talk.record[-1]["text"]
    assert text.startswith("ここまで書けた\n\n") and "利用枠" in text


def test_the_owners_words_go_whole_or_say_they_do_not(role):
    long = "あ" * 15_000 + "ただし本番には触らない"
    order = ("dispatch", {"project": "SAYORI", "text": "直す"})
    say(role, long, order, "はい")
    assert role.inbox.made[-1][0].endswith("ただし本番には触らない")
    role.talk.say("い" * 20_000)
    say(role, "終わり", order, "はい")
    text = role.inbox.made[-1][0]
    assert len(text) == talk.ORDER_MAX and text.endswith(talk.CUT)


def test_one_design_session_even_when_its_link_is_not_known(role, monkeypatch):
    role.config = replace(role.config, talk_design=())
    made = []
    monkeypatch.setattr(
        talk.tools, "start_design", lambda *a: made.append(a) or "URL が分かりません。"
    )
    order = ("design", {"project": "SAYORI", "topic": "x"})
    say(role, "相談したい", order, order, order, "立てました。")
    assert len(made) == 1 and "1 つです" in role.claude.answers[-1]


def test_an_answer_outlives_a_restart_of_the_inbox(role):
    role.talk.down = 2
    say(role, "a", "答え")
    assert (role.talk.record[-1]["text"], role.talk.record[-1]["state"]) == ("答え", "done")


def test_search(role):
    say(role, "予定の色は青")
    say(role, "色は何だった？", ("search", {"word": "青"}), ("search", {"word": "緑"}), "青です")
    assert role.claude.answers[0].endswith("本人：予定の色は青")
    assert role.claude.answers[1] == "見つかりません。"


def test_long_messages_keep_the_question_at_the_end():
    long = [
        {"role": "human", "text": "頭" + "あ" * 5000, "state": "done"},
        {"role": "claude", "text": "い" * 2000 + "どちら？", "state": "done"},
    ]
    human, claude = talk._recent(long)
    assert claude.endswith("どちら？") and human.startswith("本人：頭")
    assert len(human + claude) < 3100
    assert talk._recent(
        long[1:] + [{"role": "claude", "text": "う" * 4000 + "尾", "state": "done"}]
    )[-1].endswith("尾")


def test_off_until_the_settings_say_so(role, tmp_path, capsys):
    assert talk.serve(role.config, role.inbox, role.talk) == 0
    assert "off" in capsys.readouterr().err
    (tmp_path / "token").write_text("k")
    (tmp_path / "conf").mkdir()
    file = tmp_path / "conf/worker.toml"
    text = f'data = "{tmp_path}/data"\n[inbox]\nurl = "http://x"\ntoken_file = "{tmp_path}/token"\n'
    file.write_text(text)
    assert load(str(file)).talk_model is None
    file.write_text(text + "[talk]\n")
    assert (load(str(file)).talk_model, load(str(file)).talk_tasks) == ("sonnet", ())
    file.write_text(text + '[talk]\ntasks = ["sayori-tasks"]\n')
    assert load(str(file)).talk_tasks == ("sayori-tasks",)
    assert load(str(file)).talk_design is None
    file.write_text(text + '[talk]\ndesign = ["run"]\n')
    assert load(str(file)).talk_design == ("run",)
    for wrong in ('model = "gpt"', 'design = "run"', "design = [1]"):
        file.write_text(text + f"[talk]\n{wrong}\n")
        with pytest.raises(ConfigError):
            load(str(file))


def test_what_a_run_before_left_is_cut_first(role, monkeypatch):
    calls = []

    class Over(BaseException):
        pass

    def step(self):
        calls.append("step")
        if calls.count("step") == 1:
            raise InboxError("down")
        if calls.count("step") == 3:
            raise Over
        return True

    monkeypatch.setattr(talk.Talk, "step", step)
    monkeypatch.setattr(talk, "RETRY_SECONDS", 0)
    monkeypatch.setattr(talk.session, "clean_environment", lambda: None)
    role.talk.cut = lambda: calls.append("cut")
    config = replace(role.config, talk_model="sonnet")
    with pytest.raises(Over):
        talk.serve(config, role.inbox, role.talk)
    assert calls == ["cut", "step", "cut", "step", "step"]
    with talk._only_one(config) as first, talk._only_one(config) as second:
        assert (first, second) == (True, False)
    assert Path(config.data / "talk").is_dir()


def test_an_inbox_that_stops_in_the_middle_of_an_answer():
    class Half(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"[")

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Half) as server:
        threading.Thread(target=server.handle_request).start()
        with pytest.raises(InboxError, match="IncompleteRead"):
            Inbox(f"http://127.0.0.1:{server.server_port}", "k").active_tasks()


def adds(role, text, **more):
    return lambda: role.talk.say(text, **more)


def pause(seconds=0.05):
    return seconds


def test_what_is_added_while_it_writes_goes_into_the_same_answer(role):
    say(
        role,
        "色はどうする？",
        "青が",
        adds(role, "緑も考えて"),
        pause(),
        "よいです",
        then=["緑です"],
    )
    assert role.claude.stops == 1 and len(role.claude.asked) == 2
    again = role.claude.asked[1][0]
    assert again.startswith("（今：2026/12/30 水 09:05）\n（返事の途中で")
    assert again.endswith("\n\n〔文2〕\n緑も考えて")
    assert [(m["role"], m["text"], m["state"]) for m in role.talk.record] == [
        ("human", "色はどうする？", "done"),
        ("human", "緑も考えて", "done"),
        ("claude", "緑です", "done"),
    ]
    # What was half written stays on the screen until the new answer begins.
    assert role.talk.shown == ["青が", "緑で"]
    assert say(role, "次")[1].resume == "sdk-1"


def test_what_comes_while_something_is_started_is_answered_next(role, monkeypatch):
    def launch(*_):
        role.talk.say("やっぱり古い順で")
        time.sleep(0.03)
        return True

    monkeypatch.setattr(cli, "launch", launch)
    order = ("dispatch", {"project": "SAYORI", "text": "並びを直す"})
    say(role, "並びを直して", order, "始めま", pause(), "した", then=["次の返事"])
    assert role.claude.stops == 0 and len(role.inbox.made) == 1
    role.step()
    assert [m["text"] for m in role.talk.record if m["role"] == "human"] == [
        "並びを直して",
        "やっぱり古い順で",
    ]


def test_an_event_is_not_refused_for_a_task_that_failed_before_it(role, desk):
    (desk / "away").touch()
    dentist = ("request", {"text": "明日の15時に歯医者"})
    add = adds(role, "明日の15時に歯医者")
    say(
        role, "牛乳を買うって覚えといて", ("task_add", {"title": "牛乳"}), "今は", add, pause(), "x"
    )
    role.claude.script = [[dentist, "渡しました"]]
    role.step()
    assert len(role.talk.requests) == 1


def test_after_a_tool_that_starts_nothing_it_still_takes_more(role):
    decide = ("decide", {"text": "青", "quote": "青で"})
    say(role, "青で", decide, "青に", adds(role, "緑も"), pause(), "x", then=["両方です"])
    assert role.claude.stops == 1 and role.talk.record[-1]["text"] == "両方です"


def test_nothing_is_added_until_claude_heard_what_the_tool_said(monkeypatch):
    """Else it would be stopped then, and told that the tool did not run."""
    monkeypatch.setattr(midturn, "ASK_SECONDS", 0.001)
    asked, stops = [], []

    async def ask():
        asked.append(asyncio.get_running_loop().create_future())
        return await asked[-1]

    async def stop():
        stops.append(1)

    async def go():
        mid = midturn.Midturn(ask, stop)
        watch = asyncio.ensure_future(mid.watch(lambda: True))
        await asyncio.sleep(0.01)
        assert asked == []  # before the answer begins
        mid.writes()
        await asyncio.sleep(0.01)
        end = asyncio.Event()
        tool = asyncio.ensure_future(mid.tool(end.wait))  # begins while it asks
        await asyncio.sleep(0)
        asked[0].set_result(["b"])
        await asyncio.sleep(0.01)
        end.set()
        await tool  # it ended, and Claude has not heard of it
        await asyncio.sleep(0.01)
        assert (len(asked), stops, mid.added) == (1, [], [])
        mid.writes()
        await asyncio.sleep(0.01)
        asked[1].set_result(["c"])
        await asyncio.sleep(0.01)
        assert stops == [1] and await mid.take() == ["c"]
        watch.cancel()

    asyncio.run(go())


def test_the_next_answer_waits_until_the_stop_has_arrived(monkeypatch):
    async def go():
        slow = asyncio.Event()

        async def ask():
            return ["b"]

        mid = midturn.Midturn(ask, slow.wait)
        mid.writes()
        watch = asyncio.ensure_future(mid.watch(lambda: True))
        while not mid.added:
            await asyncio.sleep(0)
        take = asyncio.ensure_future(mid.take())
        await asyncio.sleep(0.01)
        assert not take.done()
        slow.set()
        assert await take == ["b"]
        watch.cancel()

    asyncio.run(go())


def test_no_tool_starts_once_something_was_added(role, desk, monkeypatch):
    async def late(self):  # Claude calls its tools before the stop arrives
        pass

    monkeypatch.setattr(Client, "interrupt", late)
    order = ("dispatch", {"project": "SAYORI", "text": "並びを直す"})
    decide = ("decide", {"text": "x", "quote": "並びを直して"})
    first = ["直し", adds(role, "やっぱり古い順で"), pause(), order, decide, "ました"]
    say(role, "並びを直して", *first, then=[order, "始めました"])
    assert role.claude.answers == [midturn.NOT_RUN, midturn.NOT_RUN, "作業 41 を始めました。"]
    assert role.talk.decided == []
    # An answer that was told "not done" is not one to keep, though it came to its end.
    assert role.talk.record[-1]["text"] == "始めました"
    ((text, _, key, _),) = role.inbox.made  # and the order holds all that was said
    assert key == "talk-1-1" and text.endswith("並びを直して\n\nやっぱり古い順で")


def test_what_comes_as_the_answer_ends_is_answered_next(role):
    """It was marked as read, and Claude did not get it: it waits again."""
    say(
        role,
        "a",
        "書いて",
        pause(),
        "答え",
        adds(role, "もう 1 つ"),
        lambda: role.talk.join(1, "sonnet"),
    )
    assert [m["text"] for m in role.talk.record] == ["a", "書いて\n\n答え"]
    assert [m["text"] for m in role.talk.waiting] == ["もう 1 つ"]
    role.step()
    assert [m["text"] for m in role.talk.record[2:]] == ["もう 1 つ", "はい"]


def test_a_lost_word_of_the_inbox_loses_no_message(role):
    def away():  # it was added, and the answer to the call did not come
        role.talk.working += role.talk.waiting
        role.talk.waiting = []
        role.talk.lost.append(away)
        raise InboxError("down")

    def lose():
        role.talk.say("b")
        role.talk.lost.append(away)

    say(role, "a", "書いて", lose, pause(), "いる")
    assert [m["text"] for m in role.talk.waiting] == ["b"] and role.claude.stops == 0
    role.talk.lost.clear()
    role.step()
    assert [m["text"] for m in role.talk.record if m["role"] == "human"] == ["a", "b"]


def test_an_inbox_of_the_version_before_goes_on_as_it_did(role):
    def missing():
        role.talk.lost.append(missing)
        raise InboxError("404")

    def old(*answer, read=None):
        if read is not None:
            raise Refused("422")
        finish(*answer)

    role.talk.lost.append(missing)
    role.talk.finish, finish = old, role.talk.finish
    say(role, "a", "書いて", adds(role, "b"), pause(), "いる")
    assert role.talk.record[-1]["state"] == "done"
    assert [m["text"] for m in role.talk.waiting] == ["b"]


@pytest.mark.parametrize("why", ["model", "many", "late"])
def test_what_it_does_not_take_on_waits_for_the_next_answer(role, monkeypatch, why):
    if why == "many":
        monkeypatch.setattr(midturn, "STOP_AT_MOST", 0)
    if why == "late":
        monkeypatch.setattr(midturn, "STOP_WITHIN", 0)
    add = adds(role, "b", **({"model": "opus"} if why == "model" else {}))
    say(role, "a", "書いて", add, pause(), "いる")
    assert role.claude.stops == 0 and [m["text"] for m in role.talk.waiting] == ["b"]
    role.step()
    assert role.talk.record[-2]["text"] == "b"


def test_it_is_stopped_so_many_times_at_most(role):
    more = [["書いて", adds(role, f"{n}"), pause(), "x"] for n in range(5)]
    role.talk.say("a")
    role.claude.script = more
    role.step()
    assert role.claude.stops == midturn.STOP_AT_MOST
    assert [m["text"] for m in role.talk.waiting] == ["3"]


def test_an_answer_that_cannot_be_stopped_ends_in_its_own_time(role, monkeypatch, capsys):
    async def fails(self):
        raise RuntimeError("SECRET-MARKER")

    monkeypatch.setattr(Client, "interrupt", fails)
    say(role, "a", "書いて", adds(role, "b"), pause(), "いる", then=["b も"])
    assert role.talk.record[-1]["text"] == "b も" and "SECRET" not in capsys.readouterr().err


def test_a_turn_that_fails_after_something_was_added_is_not_run_again(role):
    say(role, "a", "書いて", adds(role, "b"), pause(), "いる", then=[RuntimeError("x")])
    assert [(m["text"], m["state"]) for m in role.talk.record[:2]] == [("a", "cut"), ("b", "cut")]
    assert role.talk.record[-1]["text"] and role.talk.waiting == []


def test_a_limit_at_the_second_answer_is_told(role):
    say(role, "a", "書いて", adds(role, "b"), pause(), "いる", then=[{"error": "rate_limit"}])
    assert "利用枠" in role.talk.record[-1]["text"] and role.talk.record[-1]["state"] == "cut"


def test_a_tool_of_the_stopped_answer_that_comes_late_does_nothing():
    async def go():
        mid = midturn.Midturn(None, None)
        ran = []

        async def run():
            return ran.append(1) or "done"

        await mid.take()
        assert await mid.tool(run) is None and ran == [] and not mid.added
        mid.writes()
        assert await mid.tool(run) == "done"

    asyncio.run(go())


def test_a_late_event_does_not_hide_a_tool_that_works(monkeypatch):
    monkeypatch.setattr(midturn, "ASK_SECONDS", 0.001)

    async def go():
        mid, end = midturn.Midturn(None, None), asyncio.Event()
        tool = asyncio.ensure_future(mid.tool(end.wait))
        await asyncio.sleep(0)
        mid.writes()  # heard only now, as the inbox was slow
        watch = asyncio.ensure_future(mid.watch(lambda: True))
        await asyncio.sleep(0.01)
        assert not watch.done()  # it did not ask: it would have failed
        end.set()
        await tool
        watch.cancel()

    asyncio.run(go())


ORDER = ("dispatch", {"project": "SAYORI", "text": "直す"})


@pytest.fixture
def open_role(role):
    role.config = replace(role.config, hidden=("Mars",))
    return role


@pytest.mark.parametrize(
    ("text", "model_text", "want"),
    [
        ("直して。Draft PRまで", "直す", ahead.GO),
        ("直して", "直す。Draft PRまで", None),
        ("直して。Draft PRまで？", "Draft PRまで", "頼む文の最後"),
    ],
)
def test_only_the_words_of_the_owner_go_ahead(open_role, text, model_text, want):
    say(open_role, text, ("dispatch", ORDER[1] | {"text": model_text}), "始めました")
    noted = ahead.noted(open_role.config, 41)
    assert noted == want or noted.startswith(want)
    told = open_role.claude.answers[0]
    assert ("受け取りました" in told, "受け取っていません" in told) == (
        noted == ahead.GO,
        noted not in (None, ahead.GO),
    )


def test_the_words_hold_for_their_own_answer_only(open_role):
    say(open_role, "直して。Draft PRまで", ORDER, "始めました")
    say(open_role, "次も直して", ORDER, "始めました")
    assert [ahead.noted(open_role.config, i) for i in (41, 42)] == [ahead.GO, None]


def test_two_orders_at_once_are_both_asked(open_role):
    say(open_role, "a を直して。b も直して。Draft PRまで", ORDER, ORDER, "始めました")
    for i in (41, 42):
        assert "どちらのことか" in ahead.noted(open_role.config, i)


def test_two_orders_in_one_step_are_both_asked(open_role):
    turn = talk.Turn([{"id": 1, "text": "a を直して。Draft PRまで", "model": None}])
    dispatch = open_role.tools(turn)[0]

    async def both():
        return await asyncio.gather(*(dispatch.handler(dict(ORDER[1])) for _ in range(2)))

    asyncio.run(both())
    for i in turn.made:
        assert "どちらのことか" in ahead.noted(open_role.config, i)
    assert len(turn.made) == 2


@pytest.mark.parametrize("refused", [1, 2])
def test_an_order_that_was_refused_counts_as_one_too(open_role, refused):
    """The words may have been for that one."""
    make, calls = open_role.inbox.create_task, []

    def once(*given):
        calls.append(1)
        if len(calls) == refused:
            raise Refused("409")
        return make(*given)

    open_role.inbox.create_task = once
    say(open_role, "a も直して。12 の続きもして。Draft PRまで", ORDER, ORDER, "始めました")
    assert ahead.noted(open_role.config, 41) == talk.TWO


def test_without_the_setting_it_is_asked(role):
    say(role, "直して。Draft PRまで", ORDER, "始めました")
    assert "設定" in ahead.noted(role.config, 41) and "受け取っていません" in role.claude.answers[0]


def test_the_owner_can_take_the_words_back(open_role):
    say(open_role, "直して。Draft PRまで", ORDER, "始めました")
    back = ("ask_first", {"number": 41})
    say(open_role, "やっぱり先に見せて", back, back, "はい")
    assert "後から" in ahead.noted(open_role.config, 41)
    assert "出す前に本人に聞きます" in open_role.claude.answers[1]
    say(open_role, "直して。Draft PRまで", ORDER, "始めました")
    (open_role.config.task_dir(42) / "publish.json").write_text(json.dumps({"ahead": True}))
    say(open_role, "やっぱり先に見せて", ("ask_first", {"number": 42}), "はい")
    assert "間に合いません" in open_role.claude.answers[-1]


def test_a_word_against_it_that_comes_into_the_next_answer(open_role):
    say(open_role, "直して。Draft PRまで", ORDER, "始めました")
    say(open_role, "ありがとう", "考え", adds(open_role, "やっぱり先に見せて"), pause(), "中")
    assert "後から" in ahead.noted(open_role.config, 41)


@pytest.mark.parametrize(
    "word", ["やっぱり出す前に見せて", "Draft PRはやめて", "やっぱり確認してからにして"]
)
def test_a_word_against_it_right_after_does_not_hang_on_claude(open_role, word):
    say(open_role, "直して。Draft PRまで", ORDER, "始めました")
    say(open_role, "ありがとう", "はい")
    assert ahead.noted(open_role.config, 41) == ahead.GO
    say(open_role, word, "はい")
    # Later, a word that may be of anything takes nothing back.
    say(open_role, "直して。Draft PRまで", ORDER, "始めました")
    say(open_role, "ありがとう", "はい")
    say(open_role, "この文を見て", "はい")
    assert ahead.noted(open_role.config, 42) == ahead.GO
    assert "後から" in ahead.noted(open_role.config, 41)


@pytest.mark.parametrize(
    ("first", "added", "want"),
    [
        ("直して", "Draft PRまで", ahead.GO),
        ("直して。Draft PRまで", "やっぱり出す前に見せて", "出す前に"),
        ("直して。Draft PRまで", "古い順で", "頼む文の最後"),
    ],
)
def test_words_added_before_the_worker_starts_are_of_the_same_order(open_role, first, added, want):
    say(open_role, first, "考え", adds(open_role, added), pause(), "中", then=[ORDER, "始めた"])
    assert open_role.claude.stops == 1
    assert ahead.noted(open_role.config, 41).startswith(want)


def test_words_that_come_after_the_start_are_for_the_next_order(open_role):
    say(open_role, "直して", ORDER, "始めま", adds(open_role, "Draft PRまで"), pause(), "した")
    assert ahead.noted(open_role.config, 41) is None
    open_role.step()
    assert ahead.noted(open_role.config, 41) is None
