"""The mark at the start of each reply: which message it answers, and its topic."""

import pytest
from test_talk import ORDER, adds, pause, role, say  # noqa: F401

from sayori_worker import replies, talk
from sayori_worker.inbox import Refused


def cut(*said):
    """(topic, numbers, text) of each reply. `said`: pieces, each with nothing started before."""
    return [(r.topic, r.numbers, r.text) for r in replies.split([(t, 0) for t in said])]


@pytest.mark.parametrize(
    ("said", "want"),
    [
        (["〔1｜SAYORI の画面〕直しました。"], [("SAYORI の画面", [1], "直しました。")]),
        (["〔1｜買い物〕\n足しました。"], [("買い物", [1], "足しました。")]),
        (
            ["〔1｜ブログ〕始めます。\n\n〔2｜机の配線〕裏までです。\n- a"],
            [("ブログ", [1], "始めます。"), ("机の配線", [2], "裏までです。\n- a")],
        ),
        (["〔1、2｜A〕両方です。"], [("A", [1, 2], "両方です。")]),
        (["〔 1 | A 〕 はい"], [("A", [1], "はい")]),
        (["**〔1｜A〕**はい"], [("A", [1], "はい")]),
        (["〔１｜A〕はい"], [("A", [1], "はい")]),
        (["はい"], [(None, [], "はい")]),
        (["前置き\n〔1｜A〕はい"], [("A", [1], "前置き\n\nはい")]),
        (
            ["調べます。", "〔1｜A〕い\n〔2｜B〕ろ"],
            [("A", [1], "調べます。\n\nい"), ("B", [2], "ろ")],
        ),
        (["〔文1｜A〕はい"], [("A", [1], "はい")]),
        (["〔文1、文 2｜A〕はい"], [("A", [1, 2], "はい")]),
        (["- 〔1｜A〕い\n- 〔2｜B〕ろ"], [("A", [1], "い"), ("B", [2], "ろ")]),
        (["### 〔1｜A〕\nはい"], [("A", [1], "はい")]),
        (["\u3000〔1｜A〕\u3000はい"], [("A", [1], "はい")]),
        (["〔1｜〕はい"], [(None, [1], "はい")]),
        (["〔1｜" + "あ" * 50 + "〕はい"], [("あ" * 40, [1], "はい")]),
        # What only looks a little like one is the owner's to read.
        (["〔注〕はい"], [(None, [], "〔注〕はい")]),
        (["〔1〕はい"], [(None, [], "〔1〕はい")]),
        (["印は 〔1｜A〕 と書く"], [(None, [], "印は 〔1｜A〕 と書く")]),
        # The same reply goes on after a tool, marked again or not.
        (["〔1｜A〕始めます。", "始めました。"], [("A", [1], "始めます。\n\n始めました。")]),
        (["〔1｜A〕始めます。", "〔1｜A〕できた。"], [("A", [1], "始めます。\n\nできた。")]),
        (["〔1｜A〕a", "〔2｜A〕b"], [("A", [1], "a"), ("A", [2], "b")]),
        (["〔1｜A〕", "〔2｜B〕b"], [("B", [2], "b")]),
        (["", " \n"], []),
    ],
)
def test_the_replies_in_an_answer(said, want):
    assert cut(*said) == want


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("〔", ""),
        ("〔1｜SAYO", ""),
        ("〔1｜A〕", ""),
        ("〔1｜A〕はい", "はい"),
        ("〔1｜A〕はい\n\n〔2｜", "はい"),
        ("〔1｜A〕はい\n\n**〔2｜B〕**次", "はい\n\n次"),
        ("〔注〕はい", "〔注〕はい"),
        ("あ〔1", "あ〔1"),
        ("〔1\nはい", "〔1\nはい"),
        ("- a\n**", "- a"),
    ],
)
def test_no_mark_flashes_up_while_it_is_written(text, want):
    assert replies.shown(text) == want


def test_the_screen_gets_no_mark(role):  # noqa: F811
    say(role, "色は？", "〔1｜図の色〕青がよいです")
    assert role.talk.record[-1]["text"] == "青がよいです"
    assert role.talk.shown[0] == "" and not any("〔" in t for t in role.talk.shown)
    assert role.talk.answer == [
        {"text": "青がよいです", "topic": "図の色", "answers": [1], "did": []}
    ]


def test_two_messages_get_two_replies(role):  # noqa: F811
    say(role, "前の話")
    role.talk.say("目次を付けて")
    prompt = say(role, "机の配線は？", "〔2｜机の配線〕裏まで\n\n〔1｜ブログ〕はい\n\n〔7｜謎〕あ")[
        0
    ]
    assert prompt.endswith("\n〔文1〕\n目次を付けて\n\n〔文2〕\n机の配線は？")
    assert [(r["topic"], r["answers"]) for r in role.talk.answer] == [
        ("机の配線", [3]),
        ("ブログ", [2]),
        ("謎", []),  # a number nobody gave
    ]


def test_the_number_goes_on_with_what_is_added(role):  # noqa: F811
    say(role, "a", "〔1｜A〕", adds(role, "b"), pause(), "x", then=["〔1｜A〕い\n〔2｜B〕ろ"])
    assert [(r["topic"], r["answers"]) for r in role.talk.answer] == [("A", [1]), ("B", [2])]
    assert "〔文2〕\nb" in role.claude.asked[-1][0]


@pytest.mark.parametrize(
    ("mark", "want"),
    [
        ("1｜買い物", ([1], "買い物")),
        ("〔文2｜買い物〕", ([2], "買い物")),
        ("1、2 | A", ([1, 2], "A")),
        ("3", ([3], None)),
        (3, ([3], None)),
        ("買い物", ([], None)),
        (None, ([], None)),
        (True, ([], None)),
    ],
)
def test_the_mark_given_to_a_tool(mark, want):
    assert replies.told(mark) == want


def order(name, mark=None, **more):
    given = {"project": "SAYORI", "text": "直す"} if name == "dispatch" else {"text": "歯医者"}
    return (name, given | ({} if mark is None else {"mark": mark}) | more)


@pytest.mark.parametrize(
    ("script", "did"),
    [
        # Each tells of what was started before it.
        ([order("dispatch"), "〔1｜A〕a", order("request"), "〔2｜B〕b"], [[1], [2]]),
        # Both were started first: the number of the message tells them apart.
        ([order("dispatch", "2｜B"), order("request", "1"), "〔1｜A〕a\n〔2｜B〕b"], [[2], [1]]),
        # One message with two topics: then the topic does.
        ([order("dispatch", "1｜B"), order("request", "1｜A"), "〔1｜A〕a\n〔1｜B〕b"], [[2], [1]]),
        # The name was given another way with the tool: the number still holds.
        ([order("dispatch", "2｜X"), "〔1｜A〕a\n〔2｜B〕b"], [[], [1]]),
        ([order("dispatch"), order("request"), "〔1｜A〕a\n〔2｜B〕b"], [[1, 2], []]),
        # Told of before it was started: it still stands with the reply it belongs to.
        (["〔1｜A〕始めます", order("dispatch", "1｜A"), "〔2｜B〕b"], [[1], []]),
        (["〔1｜A〕a", order("dispatch", 1), "済みました", order("request", "9")], [[1, 2]]),
        # After a tool the same reply goes on, and is told of what was started since.
        (["〔1｜A〕a", order("dispatch"), "済みました", "〔1｜B〕b"], [[1], []]),
    ],
)
def test_where_what_was_started_is_shown(role, script, did):  # noqa: F811
    role.talk.say("直して")
    say(role, "明日の15時に歯医者", *script)
    assert [r["did"] for r in role.talk.answer] == did


def test_the_mark_goes_to_no_task(role, tmp_path):  # noqa: F811
    asked = []

    class Desk:
        def call(self, op, **given):
            asked.append((op, given))
            return {"ok": True, "text": "足しました。", "action": {"kind": "task_create"}}

    role.desk = Desk()
    change = {"op": "done", "ref": "ab", "title": "牛乳", "mark": "1"}
    say(role, "牛乳", ("task_add", {"title": "牛乳", "mark": "1"}), ("task_change", change))
    assert asked == [("add", {"title": "牛乳"}), ("done", {"ref": "ab", "title": "牛乳"})]


def test_the_link_of_a_design_session_goes_below_the_last(role, monkeypatch):  # noqa: F811
    role.config.__dict__["talk_design"] = ()
    url = "https://claude.ai/code/session_01Abc"
    monkeypatch.setattr(talk.tools, "start_design", lambda *_: f"立てました：{url}")
    given = ("design", {"project": "SAYORI", "topic": "x"})
    say(role, "相談したい", given, "〔1｜A〕a\n〔1｜B〕b")
    assert [url in r["text"] for r in role.talk.answer] == [False, True]


NOTE = {"now": "色を\n## 広げる", "next": ""}


def test_what_the_owner_put_right_is_told(role):  # noqa: F811
    role.talk.say("次の話")
    role.talk.fixed = [
        {"reply": "広げます\n" * 30, "was": "画面", "now": "面談", "note": NOTE},
        {"reply": "はい", "was": None, "now": "旅行", "note": None},
    ]
    role.step()
    told, _, said = role.claude.asked[-1][0].partition("〔文1〕")
    assert "「画面」ではなく「面談」" in told and "、「旅行」" in told
    assert "取り消した" in told and "（今：色を ## 広げる ／ 次：なし）" in told
    assert len(told) < 250 and said == "\n次の話"


def test_a_new_session_hears_the_topic_of_each_reply(role):  # noqa: F811
    given = [
        {"role": "human", "text": "色は？", "state": "done", "topic": None},
        {"role": "claude", "text": "青", "state": "done", "topic": "図の色"},
    ]
    assert talk._recent(given) == ["本人：色は？", "あなた（話題：図の色）：青"]


def test_an_inbox_of_the_version_before_gets_one_text(role):  # noqa: F811
    asked, finish, take = [], role.talk.finish, role.talk.take

    def old(number, sdk_id, model, context, answer, read):
        asked.append(answer)
        if not isinstance(answer, str):
            raise Refused("422")
        finish(number, sdk_id, model, context, [{"text": answer}], read)

    role.talk.finish = old
    role.talk.take = lambda wait: {k: v for k, v in take(wait).items() if k != "fixed"}
    say(role, "a", "〔1｜A〕い\n〔1｜B〕ろ")
    assert role.talk.record[-1]["text"] == "い\n\nろ" and len(asked) == 2


def test_the_rules_are_given(role):  # noqa: F811
    prompt = say(role, "a", ORDER)[1].system_prompt
    assert "〔文の番号｜話題〕" in prompt and "{" not in replies.RULES
