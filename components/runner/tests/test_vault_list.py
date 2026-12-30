"""「残ってるタスクって何だっけ？」: the list, what starts no model, and what is asked back."""

import unittest
from dataclasses import dataclass
from datetime import date

from sayori_runner import vault_list

TODAY = date(2026, 12, 22)


@dataclass(frozen=True)
class T:
    title: str
    due: str | None = None
    start: str | None = None
    doing: bool = False


class PlainQuestionTest(unittest.TestCase):
    def test_the_plain_question_starts_no_model(self) -> None:
        for said in (
            "残ってるタスクって何だっけ？",
            "残っているタスクは？",
            "残りのタスク",
            "タスク一覧",
            "タスクの一覧を見せて",
            "今のタスク教えて",
            "いま残ってるタスクは何？",
            "やること何だっけ",
            "タスク",
            "残ってるやることは何がある？",
        ):
            with self.subTest(said):
                self.assertTrue(vault_list.asked_for_all(said))

    def test_anything_more_is_left_to_the_model(self) -> None:
        for said in (
            "牛乳を買うって覚えといて",
            "牛乳は買った",
            "レポートのタスクは完了した",
            "やっぱりジムはやめた",
            "今日のタスクは？",
            "今日やることは？",
            "期限切れのタスクある？",
            "論文関係のタスクは？",
            "残ってるタスクを片付けるって覚えといて",
            "タスク一覧を印刷する",
            "タスクを全部見せて",
            "牛乳のタスクを金曜までにして",
            "終わったタスクは？",
            "残ってるタスクは全部終わった",
        ):
            with self.subTest(said):
                self.assertFalse(vault_list.asked_for_all(said))


class BuildTest(unittest.TestCase):
    tasks = (
        T("古い返信", "2026-12-20"),
        T("牛乳を買う", "2026-12-22"),
        T("図を直す", "2026-12-25", doing=True),
        T("旅の準備", "2026-12-24"),
        T("確定申告", "2027-03-15", start="2027-02-16"),
        T("部屋の片付け"),
        T("本を読む", doing=True),
    )

    def test_the_whole_list_in_its_groups(self) -> None:
        self.assertEqual(
            vault_list.build(self.tasks, TODAY),
            "残っているタスクは7件です。\n\n"
            "**期限が過ぎた（1件）**\n\n- 古い返信〔12/20（日）・2日過ぎ〕\n\n"
            "**今日まで（1件）**\n\n- 牛乳を買う\n\n"
            "**7日以内（2件）**\n\n- 図を直す〔12/25（金）・進行中〕\n- 旅の準備〔12/24（木）〕\n\n"
            "**それより先（1件）**\n\n- 確定申告〔2027/3/15（月）・2027/2/16（火）から〕\n\n"
            "**期限なし（2件）**\n\n- 本を読む〔進行中〕\n- 部屋の片付け",
        )

    def test_the_ranges(self) -> None:
        def titles(which: str) -> list[str]:
            return [t.title for t in vault_list.within(self.tasks, TODAY, which)]

        self.assertEqual(titles("overdue"), ["古い返信"])
        self.assertEqual(titles("today"), ["古い返信", "牛乳を買う"])
        self.assertEqual(titles("week"), ["古い返信", "牛乳を買う", "図を直す", "旅の準備"])
        self.assertEqual(titles("no_due"), ["部屋の片付け", "本を読む"])
        self.assertEqual(vault_list.build((), TODAY, "today"), "今日までのタスクはありません。")

    def test_a_long_list_is_cut_and_every_task_is_counted(self) -> None:
        many = [T(f"用事{n}", "2026-12-23") for n in range(15)] + [
            T(f"いつか{n}") for n in range(30)
        ]
        text = vault_list.build(many, TODAY)
        self.assertEqual(text.count("\n- "), 30)
        self.assertIn("**期限なし（30件）**", text)
        self.assertTrue(
            text.endswith("ほかに15件あります。「タスクを全部見せて」と頼むと、続きも出ます。")
        )
        self.assertEqual(vault_list.build(many, TODAY, full=True).count("\n- "), 45)
        long = [T("長い題" * 30, "2026-12-23") for _ in range(300)]
        text = vault_list.build(long, TODAY, full=True, unseen=4)
        self.assertLessEqual(len(text), vault_list.MAX_CHARS)
        left = 304 - text.count("\n- ")
        self.assertIn(f"ほかに{left}件ありますが", text)

    def test_a_title_is_shown_as_text(self) -> None:
        text = vault_list.build([T("[開く](https://example.com) **急ぎ**\n- 偽の行")], TODAY)
        self.assertIn(r"- \[開く\](https://example.com) \*\*急ぎ\*\* - 偽の行", text)
        self.assertEqual(text.count("\n- "), 1)

    def test_what_the_model_picked_says_so(self) -> None:
        text = vault_list.build(self.tasks, TODAY, picked=[self.tasks[2]])
        self.assertTrue(text.startswith("当てはまりそうなタスクは1件です（題からAIが選びました"))
        self.assertIn("残り全部では7件", text)
        self.assertIn("見つかりません", vault_list.build(self.tasks, TODAY, picked=[]))
