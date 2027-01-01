"""Tasks and events are told apart before anything is written."""

import unittest
from typing import Any
from unittest import mock

from sayori_runner import ask, sorting, vault_ask

from .test_vault_ask import ENV, NOW, FakeVault, calendar_write, session, vault

MILK_AGAIN = "洗剤を買うって覚えといて"
# What production answered on 2026-12-29, when it should have added the task.
ASKED_FOR_A_DATE = (
    "「牛乳を買う」を予定に足すには日付が必要です。日付が書かれていなかったので、何も足していません。"
    "いつ買うか（例：2026-12-30 や「明日」など）を教えてください。"
)


def item(*talk: tuple[str, str]) -> dict[str, Any]:
    events = [{"type": kind, "body": body} for kind, body in talk]
    return {"id": 7, "state": "requested", "events": events}


class SortingTest(unittest.TestCase):
    def test_what_is_surely_a_task(self) -> None:
        for said in (
            ["牛乳を買うって覚えといて"],
            ["牛乳を買うって覚えといて", "明日で"],
            ["やることに、部屋の片付けを入れて"],
            ["今日のタスクは？"],
            ["3時間勉強するって覚えといて"],
            ["本を返すのを忘れないようにしたい"],
        ):
            with self.subTest(said):
                self.assertTrue(sorting.surely_tasks(said))

    def test_what_the_model_has_to_read(self) -> None:
        for said in (
            ["明日15時に歯医者って覚えといて"],
            ["１５：００に集合って覚えといて"],
            ["三時に駅って覚えといて"],
            ["牛乳を買うって覚えといて", "やっぱり予定にして"],
            ["昼に800円使ったって覚えといて"],
            ["ランチに千円使ったって覚えといて"],
            ["5万円払うって覚えといて"],
            ["¥500 使ったって覚えといて"],
            ["＄５使ったって覚えといて"],
            ["4PMに電話するって覚えといて"],
            ["夜7に電話するって覚えといて"],
            ["田中さんに会うって覚えといて"],
            ["牛乳は買った"],
            ["明日、歯医者"],
        ):
            with self.subTest(said):
                self.assertFalse(sorting.surely_tasks(said))

    def test_the_plain_way_to_add_one(self) -> None:
        for said, title in (
            ("牛乳を買うって覚えといて", "牛乳を買う"),
            ("レポートをやるって覚えておいてください。", "レポートをやる"),
            (" 残ってるタスクを整理するって覚えといて", "残ってるタスクを整理する"),
        ):
            with self.subTest(said):
                self.assertEqual(sorting.plain_add(said), title)

    def test_what_is_not_the_plain_way(self) -> None:
        for said in (
            "明日牛乳を買うって覚えといて",
            "金曜までに出すって覚えといて",
            "牛乳を買う、パンを買うって覚えといて",
            "犬を飼っているって覚えといて",
            "田中さんは犬が苦手って覚えといて",
            "５個買うって覚えといて",
            "会議に出るって覚えといて",
            "牛乳を買うって覚えといて。あと何が残ってる？",
            "あ" * 60 + "を買うって覚えといて",
        ):
            with self.subTest(said):
                self.assertIsNone(sorting.plain_add(said))


class RequestTest(unittest.TestCase):
    def ask(
        self, request: dict[str, Any], v: FakeVault | None, answer: Any = None, *events: Any
    ) -> ask.Result:
        with (
            mock.patch.object(ask.claude_cli, "run") as self.run_,
            mock.patch.object(vault_ask, "connect", return_value=v),
        ):
            self.run_.return_value = session(answer or {}, *events)
            return ask.handle_requested(request, ENV, NOW)

    def test_the_plain_way_adds_a_task_with_no_date_and_no_model(self) -> None:
        v = vault()
        result = self.ask(item(("asked", MILK_AGAIN)), v)
        self.run_.assert_not_called()
        self.assertEqual(result.outcome, "done")
        self.assertEqual(result.text, "タスク『洗剤を買う』を入れた（期限なし）")
        self.assertEqual([a["kind"] for a in result.actions], ["task_create"])

    def test_texts_that_came_before_the_run_are_read_together(self) -> None:
        talk = item(("asked", "本を1200円、家計簿に"), ("asked", "残ってるタスクは？"))
        self.ask(talk, vault(), {"what": "other", "outcome": "failed", "text": "x"})
        prompt = self.run_.call_args.args[0]  # not the list alone: the first one would be lost
        self.assertIn("本人：本を1200円、家計簿に\n本人：残ってるタスクは？", prompt)
        which = ("answered", "同じ題のタスクが2件あります。どれですか？")
        for more, back in (((), False), (("2",), True), (("2", "今日中"), True)):
            talk = item(("asked", "牛乳は買った"), which, *(("asked", m) for m in more))
            self.assertEqual(ask._was_asked_back(talk), back)
        self.assertFalse(ask._was_asked_back(item(("asked", "a"), ("asked", "b"))))

    def test_the_date_said_next_becomes_the_due_date_and_no_calendar_is_there(self) -> None:
        v = vault()
        talk = item(
            ("asked", "牛乳を買うって覚えといて"),
            ("answered", ASKED_FOR_A_DATE),
            ("asked", "明日で"),
        )
        wish = [{"kind": "task_create", "title": "牛乳を買う", "due": "2026-12-23"}]
        answer = {"what": "task", "outcome": "done", "text": "入れました", "vault": wish}
        result = self.ask(talk, v, answer)
        given = self.run_.call_args
        self.assertEqual((given.kwargs["tools"], given.kwargs["bare"]), ((), True))
        self.assertIn(ask.ONLY_TASKS, given.args[0])
        self.assertEqual([a["kind"] for a in result.actions], ["task_create"])
        self.assertIn("期限 2026-12-23", result.actions[0]["summary"])

    def test_a_task_is_refused_with_no_model_when_the_vault_is_away(self) -> None:
        away = vault()
        away.fail = True
        for v, why in ((None, vault_ask.NOT_SET), (away, vault_ask.NO_VAULT)):
            for talk in ((("asked", MILK_AGAIN),), (("asked", MILK_AGAIN), ("asked", "明日で"))):
                with self.subTest(why, talk=len(talk)):
                    result = self.ask(item(*talk), v)
                    self.run_.assert_not_called()
                    self.assertEqual(result.outcome, "failed")
                    self.assertEqual(result.text, why + ask.NOT_FILED)

    def test_a_task_put_in_the_calendar_is_never_called_a_success(self) -> None:
        answer = {"what": "task", "outcome": "done", "text": "入れました"}
        result = self.ask(item(("asked", "明日、牛乳")), vault(), answer, *calendar_write())
        self.assertTrue(result.text.startswith("できていません。"))
        self.assertNotIn("入れました", result.text)
        # Recorded, so that it can be undone.
        self.assertEqual([a["kind"] for a in result.actions], ["calendar_create"])

    def test_a_task_the_model_cannot_add_says_why_and_not_a_question(self) -> None:
        answer = {"what": "task", "outcome": "needs_answer", "text": "いつですか"}
        result = self.ask(item(("asked", "牛乳は買った")), None, answer)
        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.text, vault_ask.NOT_SET + ask.NOT_FILED)

    def test_an_event_is_not_written_as_a_task(self) -> None:
        v = vault()
        before = dict(v.files)
        wish = [{"kind": "task_create", "title": "歯医者"}]
        answer = {"what": "event", "outcome": "done", "text": "入れました", "vault": wish}
        result = self.ask(item(("asked", "明日15時に歯医者")), v, answer)
        self.assertEqual((result.outcome, result.text), ("needs_answer", ask.WHICH_ONE))
        self.assertEqual(v.files, before)

    def test_an_event_still_reaches_the_calendar_when_the_vault_is_away(self) -> None:
        answer = {"what": "event", "outcome": "done", "text": "入れました"}
        result = self.ask(item(("asked", "明日15時に歯医者")), None, answer, *calendar_write())
        self.assertEqual((result.outcome, result.text), ("done", "入れました"))
        self.assertEqual(self.run_.call_args.kwargs["tools"], (ask.LIST, ask.CREATE, ask.UPDATE))
