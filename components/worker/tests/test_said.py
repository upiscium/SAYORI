"""What the owner writes to a task while its worker goes on, with a scripted Claude."""

import asyncio
import copy
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, ToolUseBlock
from test_flow import (  # noqa: F401  # noqa: F401
    asked_why,
    branches,
    config,
    fake_session,
    github,
    goes,
    inbox,
    launched,
    old,
    ordered,
    writes,
)

from sayori_worker import ahead, cli, said, session, workspace
from sayori_worker.inbox import InboxError, Missing

# What pytest hands over by these names is what `test_flow` makes.
# ruff: noqa: F811

DONE = {"title": "直す", "summary": "直した", "remaining_checks": []}


def result(answer=None, **more):
    base = {"duration_ms": 1, "duration_api_ms": 1, "is_error": False, "num_turns": 1}
    base |= {"subtype": "success", "session_id": "s-1", "structured_output": answer or DONE}
    return ResultMessage(**base | more)


class Script:
    """A run is a list of steps. A step is a list of tools called at once; a function in it runs
    while the tool before it does. A run ends with its result."""

    def __init__(self, *runs):
        self.runs, self.prompts, self.heard, self.n = list(runs), [], [], 0

    async def query(self, prompt, options):
        self.prompts.append((prompt if isinstance(prompt, str) else "", options.resume))
        for step in self.runs.pop(0):
            if isinstance(step, ResultMessage):
                yield step
                continue
            if callable(step):
                step()
                continue
            self.n += 1
            tools = [(f"t{self.n}-{k}", t) for k, t in enumerate(step)]
            for i, name in tools if step != ["AskUserQuestion", "answered"] else []:
                block = ToolUseBlock(i, name.strip("!"), {})
                yield AssistantMessage([block], "m", message_id=f"m{self.n}")
            for i, name in tools if step[-1] != "deferred" else []:
                event = "PostToolUseFailure" if name.startswith("!") else "PostToolUse"
                data = {"tool_name": name.strip("!"), "tool_input": {}, "hook_event_name": event}
                (hook,) = options.hooks[event][0].hooks
                out = await hook(data, i, None)
                if out:
                    assert out["hookSpecificOutput"]["hookEventName"] == event
                    self.heard.append((i, out["hookSpecificOutput"]["additionalContext"]))
            await asyncio.sleep(0)
        self.n += 1


def answers():
    """Claude writes something after its last tool."""
    return ["StructuredOutput"]


@pytest.fixture
def run(config, inbox, launched, monkeypatch):
    def start(*runs):
        script = Script(*runs)
        monkeypatch.setattr(session, "query", script.query)
        script.state = cli.run(config, inbox, 1)
        return script

    inbox.create_task("並びを直して", "P")
    return start


def texts(inbox):
    return [
        "read" if t["read_at"] else "given" if t["given_at"] else "new"
        for t in inbox.tasks[1]["worker"]["texts"]
    ]


def test_it_comes_with_what_the_tool_gave(inbox, config, run):
    script = run(
        [
            ["Bash"],
            lambda: inbox.say(1, "狭い時も @a を見て"),
            ["!Bash"],
            ["Read"],
            answers(),
            result(),
        ]
    )
    ((tool, text),) = script.heard
    sign = said.mark(config.inbox_token, 1)
    assert tool == "t2-0" and text.startswith(f"\n{sign}\n") and "狭い時も ＠a を見て" in text
    assert script.state == "done" and texts(inbox) == ["read"] and inbox.closed == {1}
    assert "読む前に" not in inbox.tasks[1]["summary"]


def test_what_comes_at_the_end_is_done_before_the_end(inbox, run):
    late = DONE | {"summary": "狭い時も直した"}
    script = run(
        [["Bash"], answers(), lambda: inbox.say(1, "狭い時も見て"), result()],
        [["Edit"], answers(), lambda: inbox.say(1, "緑で"), result()],
        [answers(), result(late)],
    )
    assert [r for _, r in script.prompts] == [None, "s-1", "s-1"] and script.heard == []
    assert "狭い時も見て" in script.prompts[1][0] and "緑で" in script.prompts[2][0]
    assert "狭い時も見て" not in script.prompts[2][0]
    assert script.state == "done" and texts(inbox) == ["read", "read"]
    assert inbox.tasks[1]["summary"].startswith("狭い時も直した")


def test_what_was_said_before_it_started_comes_with_the_order(inbox, run):
    inbox.say(1, "青で")
    script = run([["Bash"], answers(), result()])
    prompt = script.prompts[0][0]
    assert prompt.index("並びを直して") < prompt.index("青で") and script.heard == []
    assert texts(inbox) == ["read"]


def test_what_was_given_in_the_last_step_comes_again(inbox, run):
    """The run stops at a question of the same step, so nothing shows that Claude got the text."""
    stop = result(deferred_tool_use=ToolUseBlock("t1-1", "AskUserQuestion", {}))
    script = run([lambda: inbox.say(1, "青で"), ["Bash", "Read"], stop])
    assert len(script.heard) == 1
    assert script.state == "stopped" and texts(inbox) == ["given"]
    inbox.set_session(1, "s-1")
    script = run([["Read"], ["Bash"], answers(), result()])
    assert [i for i, _ in script.heard] == ["t1-0"] and texts(inbox) == ["read"]


@pytest.mark.parametrize("step", [["Bash", "StructuredOutput"], ["StructuredOutput", "Bash"]])
def test_what_came_in_the_step_of_the_answer_is_not_read_yet(inbox, run, step):
    """Claude called both at once, so it wrote its answer before it had the text."""
    script = run([lambda: inbox.say(1, "青で"), step, result()], [answers(), result()])
    assert len(script.heard) == 1 and "青で" in script.prompts[1][0]
    assert texts(inbox) == ["read"]


def test_a_later_call_of_the_same_step_is_no_sign(inbox):
    inbox.create_task("x", "P")
    inbox.say(1, "青で")
    it = said.Said(inbox, 1, "sign")

    def call(name, message):
        it.heard(AssistantMessage([ToolUseBlock(name, "Bash", {})], "m", message_id=message))

    call("a", "m1")
    assert "青で" in asyncio.run(it.after_tool("a"))
    call("b", "m1")
    asyncio.run(it.tell())
    assert texts(inbox) == ["given"]
    call("c", "m2")
    asyncio.run(it.tell())
    assert texts(inbox) == ["read"]


def test_nothing_is_given_with_the_answer_itself(inbox, run):
    script = run([lambda: inbox.say(1, "青で"), answers(), result()], [answers(), result()])
    assert script.heard == [] and "青で" in script.prompts[1][0]


def test_long_texts_do_not_come_at_once(inbox, run):
    """The CLI would cut them, and nobody would see it."""

    def three():
        for name in "abc":
            inbox.say(1, name * 3900)

    script = run([three, ["Bash"], ["Bash"], answers(), result()])
    assert [("a" * 3900 in t, "b" * 3900 in t, "c" * 3900 in t) for _, t in script.heard] == [
        (True, True, False),
        (False, False, True),
    ]
    assert all(len(t) < 9500 for _, t in script.heard) and texts(inbox) == ["read"] * 3


def test_work_that_was_done_outlives_an_error_after_a_late_text(inbox, config, run):
    broken = result(is_error=True, subtype="success")
    script = run(
        [["Bash"], answers(), lambda: inbox.say(1, "青で"), result()],
        [["Bash"], broken],
    )
    text = inbox.tasks[1]["summary"]
    assert script.state == "failed" and "API のエラー" in text and "直した" in text
    assert "取り入れている所で" in text and inbox.asks == {}


def test_what_comes_with_an_answered_question_comes_once(inbox, run):
    """The question was called in the run before, so this one does not hear of the call."""
    stop = result(deferred_tool_use=ToolUseBlock("t1-0", "AskUserQuestion", {}))
    run([["AskUserQuestion"], stop])
    inbox.set_session(1, "s-1")
    inbox.say(1, "青で")
    script = run([["AskUserQuestion", "answered"], answers(), result()])
    assert len(script.heard) == 1 and len(script.prompts) == 1 and texts(inbox) == ["read"]


def test_what_is_read_is_told_also_when_the_run_stops(inbox, run):
    stop = result(deferred_tool_use=ToolUseBlock("t2-0", "AskUserQuestion", {}))
    run([lambda: inbox.say(1, "青で"), ["Bash"], ["AskUserQuestion", "deferred"], stop])
    assert texts(inbox) == ["read"]


def test_an_inbox_that_is_away_loses_nothing(inbox, run, monkeypatch):
    monkeypatch.setattr("sayori_worker.inbox.asyncio.sleep", asyncio.sleep)

    def away():
        inbox.say(1, "青で")
        inbox.down = True

    def back():
        inbox.down = False

    script = run([away, ["Bash"], back, ["Read"], answers(), result()])
    assert [i for i, _ in script.heard] == ["t2-0"] and texts(inbox) == ["read"]


def test_an_inbox_of_the_version_before(inbox, run, monkeypatch):
    def missing(*_):
        raise Missing("404")

    monkeypatch.setattr(inbox, "texts", missing)
    for key in ("texts", "end"):
        del inbox.tasks[1]["worker"][key]
    monkeypatch.setattr(inbox, "set_end", missing)
    assert run([["Bash"], answers(), result()]).state == "done"


def test_a_check_that_is_left_does_not_hide_a_text(inbox, run):
    left = DONE | {"remaining_checks": [{"what": "CI", "when": "1 時間後"}]}
    script = run(
        [answers(), lambda: inbox.say(1, "青で"), result(left)],
        [answers(), result(left)],
        [answers(), lambda: inbox.say(1, "緑で"), result(left)],
        [answers(), result(DONE)],
    )
    assert ["青で" in p for p, _ in script.prompts] == [False, True, False, False]
    assert ["緑で" in p for p, _ in script.prompts] == [False, False, False, True]
    assert "これが最後の機会" in script.prompts[2][0] and script.state == "done"


def test_the_sign_is_of_one_task_and_stays(config, inbox):
    one, two = said.mark("k", 1), said.mark("k", 2)
    assert one != two and one == said.mark("k", 1) and one != said.mark("j", 1)
    task = inbox.create_task("x", "P")
    workspace.prepare(config, config.projects["P"], task["id"])
    rules = session.options(config, config.projects["P"], task["id"], inbox, None)
    assert said.mark(config.inbox_token, task["id"]) in rules.system_prompt["append"]


# --- how the task ends


@pytest.mark.parametrize(
    ("order", "steps", "want"),
    [
        (ahead.GO, [{"text": "幅が狭い時も見て"}, {"text": "テストも確認して"}], ahead.GO),
        (ahead.GO, [{"text": "先に見せて"}], ahead.TOLD),
        (ahead.GO, [{"text": "PRは作らないで", "via": "talk"}], ahead.TOLD),
        (ahead.GO, [{"text": "先に見せて"}, {"text": "青で"}], ahead.TOLD),
        (ahead.GO, [{"text": "先に見せて"}, {"ahead": True}], ahead.GO),
        (ahead.GO, [{"ahead": False}], ahead.SWITCHED),
        (ahead.GO, [{"ahead": False}, {"text": "Draft PRまで"}], ahead.SWITCHED),
        (ahead.GO, [{"ahead": True}, {"text": "やっぱり保留で"}], ahead.TOLD),
        (
            ahead.GO,
            [{"ahead": False}, {"text": "先に見せて"}, {"text": "Draft PRまで"}],
            ahead.SWITCHED,
        ),
        (None, [{"text": "先に見せて"}], None),
        (None, [{"text": "青で"}], None),
        (None, [{"ahead": True}], ahead.GO),
        (None, [{"text": "青で。Draft PRまで"}], ahead.GO),
        (None, [{"text": "青で。Draft PRまで？"}], None),
        # A model chose the task it is for.
        (None, [{"text": "青で。Draft PRまで", "via": "talk"}], None),
        ("条件の付いた文でした", [{"text": "Draft PRまで", "via": "talk"}], "条件の付いた文でした"),
    ],
)
def test_how_it_ends(config, inbox, launched, order, steps, want):
    i = ordered(config, inbox, order)
    for step in steps:
        inbox.say(i, **step)
    assert ahead.of(config, inbox, i) == want


def test_a_text_that_was_taken_back_does_not_count(config, inbox, launched):
    i = ordered(config, inbox)
    inbox.say(i, "先に見せて")
    inbox.tasks[i]["worker"]["texts"][0]["withdrawn_at"] = "now"
    assert ahead.of(config, inbox, i) == ahead.GO


def test_what_was_said_in_the_talk_holds_against_a_switch_before_it(config, inbox, launched):
    i = ordered(config, inbox)
    inbox.say(i, ahead=True)
    ahead.note(config, i, "後から")
    assert ahead.of(config, inbox, i) == "後から"
    inbox.say(i, ahead=True)
    assert ahead.of(config, inbox, i) == ahead.GO


def test_what_was_said_before_it_started_comes_on_top_of_the_order(config, inbox, launched):
    """The order waits a minute or two, and its own words are older than what is pressed then."""
    task = inbox.create_task("直して。Draft PRまで", "P") | {"source": "manual"}
    inbox.tasks[1] = task | {"state": "requested"}
    inbox.say(1, ahead=False)
    assert cli.tick(config, inbox) == [1]
    assert ahead.of(config, inbox, 1) == ahead.SWITCHED


def test_a_press_right_after_a_stop_is_not_lost(config, inbox, launched):
    """The stop is noted after the press, and it was said before."""
    config = replace(config, hidden=("Mars",))
    i = ordered(config, inbox)
    inbox.say(i, "先に見せて")
    task = copy.deepcopy(inbox.tasks[i])
    inbox.say(i, ahead=True)
    ahead.show(config, inbox, task)
    assert ahead.noted(config, i) == ahead.TOLD and ahead.of(config, inbox, i) == ahead.GO


def test_many_may_note_at_once(config):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: ahead.note(config, 1, str(n)), range(400)))
    assert [f.name for f in config.task_dir(1).iterdir()] == ["ahead"]


def test_a_disk_that_fails_does_not_end_the_work(config, inbox, launched, monkeypatch):
    def full(*_):
        raise OSError(28, "full")

    i = ordered(config, inbox)
    inbox.say(i, "先に見せて")
    monkeypatch.setattr(ahead, "note", full)
    cli.tick(config, inbox)


def test_the_screen_hears_how_it_ends(config, inbox, launched):
    i = ordered(config, inbox)
    cli.tick(config, inbox)
    assert inbox.ends == [(i, False, False)]  # it is off in the settings
    config = replace(config, hidden=("Mars",))
    cli.tick(config, inbox)
    cli.tick(config, inbox)
    inbox.tasks[i]["state"] = "waiting"  # with no worker there
    inbox.say(i, "先に見せて")
    cli.tick(config, inbox)
    assert inbox.ends[1:] == [(i, True, True), (i, False, True)]
    assert ahead.noted(config, i) == ahead.TOLD  # for a version that does not read the texts
    inbox.say(i, ahead=True)
    cli.tick(config, inbox)
    assert inbox.ends[-1] == (i, True, True) and ahead.noted(config, i) == ahead.TOLD


def test_a_stop_while_a_tool_runs_is_seen_at_once(config, inbox, launched, monkeypatch):
    monkeypatch.setattr(cli, "LOOK_SECONDS", 0.01)
    config = replace(config, hidden=("Mars",))
    i = ordered(config, inbox)

    async def work():
        await asyncio.sleep(0.05)
        inbox.say(i, "先に見せて")
        await asyncio.sleep(0.05)

    asyncio.run(cli._while_wanted(config, inbox, i, work()))
    assert inbox.ends == [(i, True, True), (i, False, True)]


@pytest.mark.parametrize(
    ("step", "why"), [({"ahead": False}, ahead.SWITCHED), ({"text": "先に見せて"}, ahead.TOLD)]
)
def test_a_word_against_it_asks(goes, inbox, launched, monkeypatch, step, why):
    config, bare, _ = goes

    def end(config, inbox, task):
        inbox.say(task["id"], **step)
        return writes()(config, inbox, task)

    fake_session(monkeypatch, end)
    i = ordered(config, inbox)
    assert cli.run(config, inbox, i) == "stopped" and branches(bare) == ["main"]
    assert why in asked_why(inbox, i)


def test_the_switch_lets_it_go(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox, None)
    inbox.say(i, ahead=True)
    assert cli.run(config, inbox, i) == "done" and branches(bare) == ["main", f"worker/{i}"]


def test_a_text_without_a_stop_does_not_ask(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i = ordered(config, inbox)
    inbox.say(i, "幅が狭い時も見て")
    assert cli.run(config, inbox, i) == "done" and branches(bare) == ["main", f"worker/{i}"]


@pytest.mark.parametrize("when", ["after the check", "at the inbox"])
def test_the_switch_at_the_last_moment(goes, inbox, launched, monkeypatch, when):
    """Up to the moment the inbox keeps it as allowed."""
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i, real, once = ordered(config, inbox), inbox.ask, []

    def ask(*given, **more):
        if not once:
            once.append(1)
            inbox.say(i, ahead=False)
            if when == "after the check":
                inbox.down = True
        return real(*given, **more)

    monkeypatch.setattr(inbox, "ask", ask)
    monkeypatch.setattr("sayori_worker.inbox.asyncio.sleep", lambda _: nothing())
    assert cli.run(config, inbox, i) == ("later" if inbox.down else "stopped")
    inbox.down = False
    cli.run(config, inbox, i)
    assert branches(bare) == ["main"] and inbox.asks[f"publish-{i}"]["state"] == "awaiting_go"


async def nothing():
    pass


def test_nothing_goes_while_the_inbox_cannot_say_what_was_pressed(
    goes, inbox, launched, monkeypatch
):
    config, bare, _ = goes
    fake_session(monkeypatch, writes())
    i, real = ordered(config, inbox), inbox.active_tasks

    def away():
        if publish_waits(config, i):
            raise InboxError("down")
        return real()

    monkeypatch.setattr(inbox, "active_tasks", away)
    assert cli.run(config, inbox, i) == "later" and branches(bare) == ["main"]


def publish_waits(config, i):
    return os.path.exists(config.task_dir(i) / "publish.json")
