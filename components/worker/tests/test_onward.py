"""A worker that goes on for the same purpose without a question, with a scripted Claude."""

import json
import time
from dataclasses import replace

import pytest
from claude_agent_sdk import RateLimitEvent, RateLimitInfo, ToolUseBlock
from test_flow import (  # noqa: F401
    asked_why,
    branches,
    config,
    fake_session,
    github,
    goes,
    inbox,
    launched,
    writes,
)
from test_said import Script, answers, result

from sayori_worker import ahead, cli, onward, publish, session, workspace
from sayori_worker.config import Onward
from sayori_worker.inbox import InboxError

NONE = "\n\n残る確認：無し"

# What pytest hands over by these names is what `test_flow` makes.
# ruff: noqa: F811


def says(summary, next_=(), found=(), checks=(), **more):
    """An answer. What is left is a text, or a text with what to ask first."""
    left = [
        {"what": n, "ask": ""} if isinstance(n, str) else dict(zip(("what", "ask"), n, strict=True))
        for n in next_
    ]
    answer = {"title": "直す", "summary": summary, "remaining_checks": list(checks)}
    return result(answer | {"next": left, "found": list(found)}, **more)


@pytest.fixture
def on(config):
    return replace(config, onward=Onward())


@pytest.fixture
def edit(on):
    """Claude changes a file while a tool runs."""
    texts = iter(range(100))

    def one(config=on):
        (config.worktree(1) / "b.txt").write_text(f"{next(texts)}\n")

    return one


def start(config, inbox, monkeypatch, *runs, until="change"):
    """One task, and its worker until it ends or stops."""
    if not inbox.tasks:
        cli.dispatch(config, inbox, "P", "一覧が止まらないようにする", until=until)
    script = Script(*runs)
    monkeypatch.setattr(session, "query", script.query)
    script.state = cli.run(config, inbox, 1)
    return script


def test_it_goes_on_in_the_same_session(on, inbox, launched, monkeypatch, edit):
    script = start(
        on,
        inbox,
        monkeypatch,
        [["Bash"], answers(), says("原因は a", ["a を直す", "試験を足す"])],
        [["Edit"], edit, answers(), says("a を直した", found=["b も古い"])],
    )
    assert script.state == "done" and [r for _, r in script.prompts] == [None, "s-1"]
    first, second = (p for p, _ in script.prompts)
    assert first.startswith("任された範囲は、頼まれた目的が済むまで") and "聞く理由" not in first
    assert first.index("頼まれたこと：") < first.index("一覧が止まらない")
    assert "- a を直す\n- 試験を足す" in second and onward.LAST not in second
    assert inbox.steps == [(1, "原因は a", ["a を直す", "試験を足す"])]
    told = inbox.tasks[1]["summary"]
    assert told.startswith("聞かずに続けたこと：\n- a を直す\n- 試験を足す\n\na を直した")
    assert told.endswith("別に見つけたこと：\n- b も古い") and "原因は a" not in told


def test_nothing_changes_while_it_is_off(config, inbox, launched, monkeypatch):
    script = start(config, inbox, monkeypatch, [answers(), says("済んだ", ["a"])])
    assert script.prompts[0][0].startswith("一覧が") and inbox.steps == []
    assert (
        inbox.tasks[1]["summary"] == f"済んだ{NONE}" and inbox.tasks[1]["worker"]["until"] is None
    )
    assert session.answer_schema(False) is session.ANSWER


def test_a_task_from_before_it_was_turned_on_ends_as_ever(on, config, inbox, launched, monkeypatch):
    cli.dispatch(config, inbox, "P", "x", until="change")
    script = start(on, inbox, monkeypatch, [answers(), says("済んだ", ["a"])])
    assert len(script.prompts) == 1 and inbox.tasks[1]["summary"] == f"済んだ{NONE}"


@pytest.mark.parametrize(
    ("until", "left", "want"),
    [
        ("report", ["a を直す"], "残り（続けていません：調べるだけの作業）：\n- a を直す"),
        (
            "change",
            [("a を消す", "消すことなので")],
            "残り：\n- a を消す（先に聞くこと：消すことなので）",
        ),
        ("change", [], None),
    ],
)
def test_where_it_ends(on, inbox, launched, monkeypatch, until, left, want):
    script = start(on, inbox, monkeypatch, [answers(), says("調べた", left)], until=until)
    assert len(script.prompts) == 1 and inbox.steps == []
    assert inbox.tasks[1]["summary"] == f"調べた{NONE}" + ("" if want is None else f"\n\n{want}")


def test_what_needs_the_owner_does_not_hold_the_rest(on, inbox, launched, monkeypatch, edit):
    script = start(
        on,
        inbox,
        monkeypatch,
        [answers(), says("1", ["a", ("b", "見た目")])],
        [edit, answers(), says("2", [("b", "見た目")])],
    )
    assert "- a" in script.prompts[1][0] and "- b" not in script.prompts[1][0]
    assert inbox.tasks[1]["summary"].endswith("\n\n残り：\n- b（先に聞くこと：見た目）")


def test_it_goes_on_twice_at_most(on, inbox, launched, monkeypatch, edit):
    runs = [[edit, answers(), says(str(n), [f"残り{n}"])] for n in range(3)]
    script = start(on, inbox, monkeypatch, *runs)
    assert len(script.prompts) == 3 and script.runs == []
    assert onward.LAST in script.prompts[2][0] and onward.LAST not in script.prompts[1][0]
    assert "残り（続けていません：続けるのは 2 回まで）：\n- 残り2" in inbox.tasks[1]["summary"]


@pytest.mark.parametrize(
    ("second", "changes", "why"),
    [(["a"], True, "同じ残りが 2 度出た"), (["b"], False, "前の回で何も変わらなかった")],
)
def test_it_ends_when_it_gets_nowhere(on, inbox, launched, monkeypatch, edit, second, changes, why):
    last = [edit] if changes else []
    script = start(
        on, inbox, monkeypatch, [answers(), says("1", ["a"])], [*last, answers(), says("2", second)]
    )
    assert len(script.prompts) == 2 and why in inbox.tasks[1]["summary"]


def test_the_time_of_all_its_runs_counts(on, inbox, launched, monkeypatch, edit):
    """Also that before a question, with a worker that is gone by now."""
    stop = result(deferred_tool_use=ToolUseBlock("t1-1", "AskUserQuestion", {}))
    assert start(on, inbox, monkeypatch, [["Bash"], stop]).state == "stopped"
    file = on.task_dir(1) / "onward.json"
    kept = json.loads(file.read_text())
    assert 0 < kept["seconds"] < 60 and kept["told"] == "change"
    file.write_text(json.dumps(kept | {"seconds": 3601}))
    inbox.set_session(1, "s-1")
    script = start(on, inbox, monkeypatch, [answers(), says("1", ["a"])])
    assert script.prompts == [("", "s-1")]
    assert "動いた時間が 60 分を超えた" in inbox.tasks[1]["summary"]


@pytest.mark.parametrize(("used", "runs"), [(0.79, 2), (0.8, 1)])
def test_the_plan_is_not_used_up(on, inbox, launched, monkeypatch, used, runs):
    def limits(_):
        return {"five_hour": {"used": used, "resets_at": "x", "status": None}}

    class Limited(Script):
        async def query(self, prompt, options):
            info = RateLimitInfo(status="allowed", rate_limit_type="five_hour")
            yield RateLimitEvent(rate_limit_info=info, uuid="u", session_id="s-1")
            async for message in super().query(prompt, options):
                yield message

    monkeypatch.setattr(session.usage, "windows", limits)
    monkeypatch.setattr(session, "TalkInbox", lambda *_: type("T", (), {"limits": print})())
    cli.dispatch(on, inbox, "P", "x", until="change")
    script = Limited([answers(), says("1", ["a"])], [answers(), says("2")])
    monkeypatch.setattr(session, "query", script.query)
    assert cli.run(on, inbox, 1) == "done" and len(script.prompts) == runs
    assert ("利用枠を 80% 以上" in inbox.tasks[1]["summary"]) == (runs == 1)


# --- the owner says something else meanwhile


@pytest.mark.parametrize("step", [{"until": "report"}, {"text": "やっぱり調べるだけにして"}])
def test_the_owner_narrows_it(on, inbox, launched, monkeypatch, step):
    def press():
        inbox.say(1, **step)
        onward.show(on, inbox, inbox.tasks[1])  # the look of every few seconds

    script = start(on, inbox, monkeypatch, [["Bash"], press, ["Bash"], answers(), says("1", ["a"])])
    assert len(script.prompts) == 1
    told = "".join(t for _, t in script.heard)
    assert "報告するまでに変わりました" in told and "戻さずに" in told and "元に戻す" not in told
    assert inbox.tasks[1]["worker"]["until"] == "report"
    assert inbox.tasks[1]["summary"].endswith("残り（続けていません：調べるだけの作業）：\n- a")


def test_the_owner_widens_it(on, inbox, launched, monkeypatch, edit):
    script = start(
        on,
        inbox,
        monkeypatch,
        [["Bash"], lambda: inbox.say(1, until="change"), answers(), says("1", ["a"])],
        [["Edit"], answers(), says("2")],
        until="report",
    )
    assert "調べて報告するまで" in script.prompts[0][0] and len(script.prompts) == 2
    assert script.prompts[1][0].startswith("任された範囲は、頼まれた目的が済むまで")
    assert script.heard == []  # once is enough
    assert inbox.tasks[1]["worker"]["until"] == "change"


def test_a_text_at_the_end_comes_with_or_after_the_going_on(on, inbox, launched, monkeypatch, edit):
    script = start(
        on,
        inbox,
        monkeypatch,
        [lambda: inbox.say(1, "青で"), answers(), says("1", ["a"])],
        [edit, answers(), says("2", ["b"])],
        [edit, answers(), says("3")],
    )
    assert "青で" in script.prompts[1][0] and "- a" not in script.prompts[1][0]
    assert "- b" in script.prompts[2][0] and inbox.closed == {1}
    assert inbox.steps == [(1, "2", ["b"])]


def test_a_check_that_is_left_ends_it(on, inbox, launched, monkeypatch):
    script = start(
        on,
        inbox,
        monkeypatch,
        [answers(), says("1", ["a"], checks=["CI を見る"])],
        [answers(), says("1", ["a"], checks=["CI を見る"])],
    )
    assert len(script.prompts) == 2 and inbox.steps == []
    assert "残り（続けていません：確認が残っている）：\n- a" in inbox.tasks[1]["summary"]


def test_an_error_keeps_what_was_done(on, inbox, launched, monkeypatch):
    script = start(
        on, inbox, monkeypatch, [answers(), says("原因は a", ["直す"])], [says("", is_error=True)]
    )
    told = inbox.tasks[1]["summary"]
    assert script.state == "failed" and "聞かずに続けている所で、止まりました" in told
    assert "原因は a" in told and "- 直す" in told


def test_an_inbox_that_is_away_does_not_stop_it(on, inbox, launched, monkeypatch):
    def away(*_):
        raise InboxError("down")

    monkeypatch.setattr(inbox, "step", away)
    script = start(on, inbox, monkeypatch, [answers(), says("1", ["a"])], [answers(), says("2")])
    assert len(script.prompts) == 2
    assert inbox.tasks[1]["summary"] == "聞かずに続けたこと：\n- a\n\n2" + NONE


@pytest.mark.parametrize(
    "answer",
    [{"next": None}, {"next": "a"}, {"next": [1, {"ask": ""}, {"what": "  "}]}, {"found": 3}],
)
def test_an_odd_answer_ends_it(on, inbox, launched, monkeypatch, answer):
    answer = {"title": "t", "summary": "済んだ", "remaining_checks": []} | answer
    script = start(on, inbox, monkeypatch, [answers(), result(answer)])
    assert len(script.prompts) == 1 and inbox.tasks[1]["summary"] == f"済んだ{NONE}"


# --- how far a new task may go


@pytest.mark.parametrize(
    ("texts", "read", "goes", "want"),
    [
        (["並びを直して"], "change", None, "change"),
        (["一覧が止まる。調べて"], "change", None, "change"),
        (["どうなってる？"], "report", None, "report"),
        (["一覧が止まる。調べるだけでいい"], "change", None, "report"),
        (["原因だけ教えて"], "change", None, "report"),
        (["調べて。直すのは後で"], "change", None, "report"),
        (["直して。\nDraft PRまで"], "report", ahead.GO, "change"),
        (["x"], "pr", None, None),
        (["x"], None, None, None),
    ],
)
def test_the_plain_words_hold_over_the_reading(texts, read, goes, want):
    assert onward.first(texts, read, goes) == want


ONLY = """
調べるだけ
調べるだけです
調べるだけだよ
修正はしなくていい
修正しないで、調べて報告して
コードは変えないで、原因を調べて
確認だけで終わって
報告だけほしい
まだ直さないで。直す前に相談したい
一覧が止まる。調べるだけでいい
原因だけ教えて
調べて。直すのは後で
やっぱり調べるだけにして
調べるだけにして
作業41は調べるだけにして
41は直さないで
作業は調べるだけでいい
やはり、調べるだけでいい
調べるだけでいい。直さないで
受信箱が時々止まる。原因を調べるだけで
原因を調べて。修正はしなくていい
直さなくていいので調べて
調査だけお願いします
調査までで
報告までお願いします
直さずに報告して
まず調査だけして
今回は調べるだけにしてください
直さないでください
何も変えないで、様子だけ見て
原因だけ知りたい
今は直さないで
原因だけでいいよ
調べるところまででいい
一覧が止まる原因だけ調べてほしい
調べるだけにしておいて
"""
NOT_ONLY = """
一覧が止まる。原因だけを直して、ほかは触らないで
テストの修正はしないで、実装だけ直して
前の修正はまだ効いていない。もう一度直して
並びを直して。文書の修正は不要
CSSの修正は不要だけど、HTMLは直して
余白は直さないで、色だけ変えて
型エラーは直さなくていいので、機能を足して
README は見るだけでいい、本体を直して
ゲストは見るだけにして、編集できないようにして
一覧は読むだけに変えて
作業役が報告だけして終わるのを直して
毎週の報告までに間に合うよう、グラフを直して
見るだけよりも、編集もできるようにして
調査までして、そのまま直して
『調べるだけでいい』と書いたのに直される。直して
テストの修正は不要です
見るだけの画面を足して
調べて、直して
直さずに残した所を直して
確認するだけのボタンを足して
原因を調べて
前の修正は不要だったので戻して
設定は変えずに、表示だけ直して
並びを直して。既存の試験は変えないで
データの形は変えないで、画面だけ直して
調べるだけ？
調べるだけでいい？
直すのは後でいいので、まず原因を調べて、それから直して
一覧を直して
README を書いて
ほかの所は触らないで
余白は直さないで
この画面は見るだけです
直さないと動かない
確認までの時間を短くして
報告の文を短くして
原因を突き止めて直して
"""


@pytest.mark.parametrize("text", ONLY.split("\n")[1:-1])
def test_an_answer_and_no_change(text):
    assert ahead.only(text) and ahead.takes_back(text)


@pytest.mark.parametrize("text", NOT_ONLY.split("\n")[1:-1])
def test_words_about_the_work_are_no_limit(text):
    assert not ahead.only(text)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("やはり、調べるだけでいい", True),
        ("調べるだけでいい。直さないで", True),
        ("ブログが遅い。原因を調べるだけでいい", False),
        ("一覧が止まる原因だけ調べて", False),
        ("やっぱり", False),
        ("", False),
    ],
)
def test_whether_it_is_of_the_work_that_goes_on(text, want):
    assert ahead.bare(text) is want


@pytest.mark.parametrize(
    "text", ["1" * 4000, "調べるだけ" * 800, "今 " * 2000, "調べるだけで" * 13]
)
def test_a_long_text_is_read_at_once(text):
    began = time.monotonic()
    for read in (ahead.only, ahead.bare, ahead.takes_back):
        read(text)
    assert time.monotonic() - began < 1


def test_an_order_from_the_screen_is_to_change(on, inbox, launched):
    for i, body in enumerate(("並びを直して", "並びを調べるだけ"), 1):
        inbox.create_task(body, "P")
        inbox.tasks[i] |= {"source": "manual", "state": "requested"}
    assert cli.tick(on, inbox) == [1, 2]
    assert [inbox.tasks[i]["worker"]["until"] for i in (1, 2)] == ["change", "report"]


def test_an_inbox_of_the_version_before_is_not_told(on, inbox, launched):
    def old(task_id, ahead, choice):
        inbox.ends.append((task_id, ahead, choice))

    inbox.set_end = old
    create = inbox.create_task

    def without(*args):
        task = create(*args)
        del task["worker"]["until"]
        return task

    inbox.create_task = without
    cli.dispatch(on, inbox, "P", "x", until="change")
    assert inbox.ends == [(1, False, False)] and onward.noted(on, 1) == "change"


# --- and GitHub


def test_what_nobody_asked_for_is_told_to_the_owner_alone(github, inbox, launched, monkeypatch):
    config, bare, bin_ = github
    config = replace(config, onward=Onward(times=1))

    def edit():
        (config.worktree(1) / "b.txt").write_text("b\n")

    script = start(
        config,
        inbox,
        monkeypatch,
        [answers(), says("原因は a", ["a を直す"])],
        [edit, answers(), says("直した", ["文書"])],
    )
    assert script.state == "stopped" and branches(bare) == ["main"]
    asked = inbox.asks["publish-1"]["worker"]["input"]
    assert (asked[onward.WENT], asked[onward.LEFT]) == (["a を直す"], ["文書"])
    assert "a を直す" not in asked["body"] and "文書" not in asked["body"]
    inbox.answer("publish-1", {"allow": True})
    assert cli.tick(config, inbox) == [1] and cli.run(config, inbox, 1) == "done"
    told = inbox.tasks[1]["summary"]
    assert told.startswith("Draft PR を出しました") and told.index("- a を直す") < told.index(
        "b.txt"
    )
    assert told.endswith("残り（続けていません：続けるのは 1 回まで）：\n- 文書")
    assert "a を直す" not in (bin_ / "body").read_text()


def test_it_goes_out_by_itself_only_after_the_last_step(goes, inbox, launched, monkeypatch):
    config, bare, _ = goes
    config = replace(config, onward=Onward())

    def edit():
        assert branches(bare) == ["main"]
        (config.worktree(1) / "b.txt").write_text("b\n")

    script = Script([answers(), says("1", ["a"])], [edit, answers(), says("2")])
    monkeypatch.setattr(session, "query", script.query)
    cli.dispatch(config, inbox, "P", "x", said=ahead.GO, until="change")
    assert inbox.tasks[1]["worker"]["until"] == "pr"
    assert cli.run(config, inbox, 1) == "done" and len(script.prompts) == 2
    assert branches(bare) == ["main", "worker/1"]


@pytest.mark.parametrize("step", [{"until": "report"}, {"text": "調べるだけにして"}])
def test_only_to_look_takes_the_draft_pr_back(goes, inbox, launched, monkeypatch, step):
    config, bare, _ = goes
    config = replace(config, onward=Onward())

    def end(config, inbox, task):
        inbox.say(1, **step)
        return writes()(config, inbox, task)

    fake_session(monkeypatch, end)
    cli.dispatch(config, inbox, "P", "x", said=ahead.GO, until="change")
    assert cli.run(config, inbox, 1) == "stopped" and branches(bare) == ["main"]
    assert asked_why(inbox, 1)
    assert publish.WHY in inbox.asks["publish-1"]["worker"]["input"]


@pytest.mark.parametrize(
    "answer",
    [
        {"answers": {"どこまで？": "調べるだけでいい。直さないで"}},
        {"allow": False, "reason": "直さないで"},
    ],
)
def test_only_to_look_in_an_answer_ends_it_and_goes_nowhere(
    goes, inbox, launched, monkeypatch, answer
):
    config, bare, _ = goes
    config = replace(config, onward=Onward())
    cli.dispatch(config, inbox, "P", "x", said=ahead.GO, until="change")
    workspace.prepare(config, config.project("P"), 1)
    inbox.set_session(1, "s-1")
    inbox.ask(1, "q-1", "AskUserQuestion", {"questions": [{"question": "どこまで？"}]})
    inbox.answer("q-1", answer)
    assert cli.tick(config, inbox) == [1] and onward.noted(config, 1) == "report"

    def edit():
        (config.worktree(1) / "b.txt").write_text("b\n")

    script = start(config, inbox, monkeypatch, [edit, answers(), says("1", ["a を直す"])])
    assert len(script.prompts) == 1 and script.state == "stopped" and branches(bare) == ["main"]
    assert asked_why(inbox, 1) and inbox.asks["publish-1"]["worker"]["input"][onward.LEFT]


def test_a_press_on_what_was_never_allowed_is_no_reason(goes, inbox, launched, monkeypatch):
    """「Draft PRまで」 was never said: the question comes as ever, with nothing made up."""
    config = replace(goes[0], onward=Onward())

    def end(config, inbox, task):
        inbox.say(1, until="report")
        inbox.say(1, until="change")
        return writes()(config, inbox, task)

    fake_session(monkeypatch, end)
    cli.dispatch(config, inbox, "P", "x", until="change")
    assert cli.run(config, inbox, 1) == "stopped"
    assert publish.WHY not in inbox.asks["publish-1"]["worker"]["input"]


@pytest.mark.parametrize("gone", [True, False])
def test_a_crash_while_it_goes_on_keeps_what_was_reported(
    on, inbox, launched, monkeypatch, edit, gone
):
    def crash():
        raise KeyboardInterrupt if gone else RuntimeError

    runs = [answers(), says("原因は a", ["直す"])], [edit, crash]
    if gone:  # the host went down
        with pytest.raises(KeyboardInterrupt):
            start(on, inbox, monkeypatch, *runs)
        inbox.tasks[1]["updated_at"] = "2026-01-01T00:00:00+00:00"
        cli.tick(on, inbox)
    else:
        assert start(on, inbox, monkeypatch, *runs).state == "failed"
    told = inbox.tasks[1]["summary"]
    assert "聞かずに続けている所でした" in told
    assert told.endswith("その前の報告：\n\n原因は a")


def test_what_is_left_outlives_a_long_report():
    text = onward.fit("先頭", "x" * 30_000, "残り：\n- a")
    assert len(text) <= onward.TEXT_MAX and text.startswith("先頭")
    assert text.endswith("残り：\n- a") and "ここまで" in text
    assert onward.fit("", "短い", "") == "短い"
