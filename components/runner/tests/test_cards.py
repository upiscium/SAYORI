"""The morning digest as cards: where each thing stands, what is counted, how it is kept."""

import json
import unittest
from datetime import date, datetime, timedelta
from typing import Any
from unittest import mock

from sayori_runner import cards, decisions, github, vault_ask, vault_tasks
from sayori_runner.collect import Entry, Result, failed
from sayori_runner.decisions import Block, Dropped, Matter, Question, Text
from sayori_runner.slot import JST
from sayori_runner.vault_ask import Context, OpenTask

from .fakes import FakeGh
from .test_decisions import DecisionsTestCase, pr
from .test_digest import MAIL, MAIL_INFO, NOW
from .test_vault_ask import FakeVault, task

TODAY = date(2026, 12, 15)  # the day of NOW in Japan
SINCE = date(2026, 12, 14)


def day(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


def todo(title: str, due: int | None = None, start: int | None = None, doing: bool = False):
    return OpenTask(
        f"02-Task/{title}.md",
        title,
        None if start is None else day(start),
        None if due is None else day(due),
        doing,
    )


def matter(title: str, rank: int = decisions.APPROVAL, **more: Any) -> Matter:
    return Matter(f"state:{title}", rank, "octo/app", title, **more)


def work(n: int, state: str = "running", at: datetime = NOW, **worker: Any) -> dict[str, Any]:
    return {
        "id": n,
        "state": state,
        "title": f"作業{n}",
        "updated_at": at.isoformat(),
        "worker": {"project": "app", "progress": None, "check_late": False} | worker,
    }


def titles(section: dict[str, Any]) -> list[str]:
    return [row["title"] for row in section["rows"]]


class DealTest(unittest.TestCase):
    def deal(
        self,
        *tasks: OpenTask,
        block: Block | None = None,
        results: dict[str, Result] | None = None,
        drafts: dict[str, int] | None = None,
        cap: int = 40,
        **seen: Any,
    ) -> dict[str, Any]:
        known = {"tasks": Context(tasks, None), "merged": (), "working": (), "worked": ()}
        return cards.deal(
            results or {}, block or Block(""), cards.Seen(**known | seen), SINCE, TODAY,
            drafts or {}, cap,
        )  # fmt: skip

    def test_two_of_today_by_a_fixed_rule(self) -> None:
        waiting = Block("", rest=(matter("待っている", decisions.STOPPED),))
        near, here, late, old = (
            todo("近い", 2), todo("今日", 0), todo("遅れ", -2), todo("古い", -8)
        )  # fmt: skip
        found = self.deal(near, late, old, here, block=waiting)
        self.assertEqual(
            [(c["why"], c["title"]) for c in found["today"]],
            [("today", "今日"), ("late", "遅れ")],
        )
        # What did not fit goes on below, and the one that is too late is only counted.
        self.assertEqual(titles(found["hope"]), ["待っている"])
        self.assertEqual(titles(found["new"]), ["近い"])
        self.assertEqual(found["left"], {"late_tasks": 1})
        found = self.deal(near, here, block=waiting)
        self.assertEqual([c["why"] for c in found["today"]], ["today", "waiting"])
        found = self.deal(near, block=waiting)
        self.assertEqual([c["why"] for c in found["today"]], ["waiting", "soon"])
        self.assertEqual(self.deal()["today"], [])

    def test_every_task_stands_in_one_place(self) -> None:
        tasks = [
            todo("a", 0), todo("b", -7), todo("c", 0), todo("d", 0, doing=True), todo("e", 1),
            todo("f", 3), todo("g", 4), todo("h", 9, start=0), todo("i", start=-3), todo("j"),
            todo("k", doing=True), todo("l", -8), todo("m", start=5), todo("n", -20, doing=True),
            todo("o", -9, start=-20),
        ]  # fmt: skip
        found = self.deal(*tasks)
        self.assertEqual([c["title"] for c in found["today"]], ["a", "c"])
        self.assertEqual(titles(found["hope"]), ["d", "b"])
        self.assertEqual(titles(found["calm"]), ["k", "n"])
        self.assertEqual(titles(found["new"]), ["e", "f", "h", "i"])
        self.assertEqual(
            found["left"], {"late_tasks": 2, "ahead_tasks": 2, "undated_tasks": 1}
        )  # l o / g m / j
        placed = 2 + sum(found[name]["n"] for name in ("hope", "calm", "new"))
        self.assertEqual(placed + sum(found["left"].values()), len(tasks))

    def test_the_number_to_decide_is_counted_from_the_matters(self) -> None:
        text = Text("題", "進み", "Aにするか。", decisions.NO_RECOMMENDATION, "弱い点")
        question = Question("Bにするか。推奨：**B**（理由：速い）", advice=True)
        block = Block(
            "",
            picked=((matter("一"), text), (matter("二"), None)),
            rest=(
                matter("三", questions=(question, Question("C"))),
                Matter("session:h:1", decisions.APPROVAL, "h", "名前" + decisions.WAITS),
                matter("外へ", decisions.OUTGOING),
                matter("止まった", decisions.STOPPED),
            ),
        )
        found = self.deal(todo("進行中", doing=True), block=block)
        calm = found["calm"]
        self.assertEqual((calm["n"], calm["decide"]), (5, 4))
        self.assertEqual([r.get("tag") for r in calm["rows"]], ["decide"] * 3 + ["answer", "doing"])
        first, second, third, session, _ = calm["rows"]
        self.assertEqual((first["decide"], first["weak"]), ("Aにするか。", "弱い点"))
        self.assertNotIn("advice", first)
        self.assertNotIn("decide", second)
        self.assertEqual((third["advice"], third["others"]), ("B（理由：速い）", 1))
        self.assertEqual(session["title"], "名前")
        self.assertEqual(titles(found["hope"]), ["外へ"])
        # The count is of all, whatever is shown.
        found = self.deal(block=block, cap=2)
        self.assertEqual((found["calm"]["n"], found["calm"]["decide"]), (4, 4))
        self.assertEqual(len(found["calm"]["rows"]), 2)

    def test_what_the_workers_are_at(self) -> None:
        found = self.deal(
            working=[
                work(1), work(2, progress="preparing"), work(3, "waiting", progress="check"),
                work(4, "waiting", progress="answer"), work(5, "waiting"),
                work(6, "waiting", progress="check", check_late=True),
            ],
        )  # fmt: skip
        self.assertEqual(
            [(r["title"], r["tag"]) for r in found["wait"]["rows"]],
            [("作業1", "running"), ("作業2", "preparing"), ("作業3", "check"), ("作業5", "next")],
        )
        # The one whose question is open stands with the questions, not twice.
        self.assertEqual([r["tag"] for r in found["hope"]["rows"]], ["unchecked"])
        self.assertEqual(found["wait"]["rows"][0]["url"], "/?item=1")

    def test_yesterday_ends_where_today_begins_in_japan(self) -> None:
        midnight = datetime(2026, 12, 15, tzinfo=JST)
        second = timedelta(seconds=1)
        found = self.deal(
            merged=[pr("octo/b", 2), pr("octo/a", 1)],
            tasks=Context(
                (), None, done=(("昨日", day(-1)), ("今日", day(0)), ("一昨日", day(-2)))
            ),
            worked=[
                work(1, "done", midnight - second),
                work(2, "done", midnight),
                work(3, "done", midnight - timedelta(days=1)),
                work(4, "done", midnight - timedelta(days=1) - second),
            ],
        )
        done = found["done"]
        self.assertEqual((done["n"], done["merge"], done["task"], done["work"]), (5, 2, 1, 2))
        self.assertEqual([r["who"] for r in done["rows"]], ["a #1", "b #2", "タスク", "app", "app"])
        self.assertEqual(titles(done)[2:], ["昨日", "作業1", "作業3"])

    def test_mail_and_what_else_came(self) -> None:
        slack = Entry("slack", "#x 誰か", "返事がほしい", "", "slack:1")
        entry = pr("octo/app", 1)
        block = Block("", rest=(matter("一", related=(entry,)),), old=(matter("古"),))
        results = {
            "github": Result(ok=True, action=(entry,), note="GitHub：ほかにもあります。"),
            "gmail": Result(ok=True, action=(MAIL,), info=(MAIL_INFO,), usage="Haiku 1"),
        }
        found = self.deal(results=results, block=block, drafts={MAIL.dedupe_key: 9})
        (row,) = found["act"]["rows"]
        self.assertEqual((row["tag"], row["url"]), ("go", "/?item=9"))
        self.assertTrue(found["act"]["mail"])
        self.assertEqual(titles(found["info"]), [MAIL_INFO.title])
        self.assertEqual(found["notes"], ["GitHub：ほかにもあります。"])
        self.assertEqual((found["usage"], found["left"]), (["Haiku 1"], {"old": 1}))
        found = self.deal(results=results | {"slack": Result(ok=True, action=(slack,))})
        self.assertFalse(found["act"]["mail"])
        self.assertNotIn("url", found["act"]["rows"][-1])

    def test_what_could_not_be_read_is_named(self) -> None:
        found = self.deal(
            block=Block("", missing=("GitHub",), dropped=Dropped(2, 1)),
            results={"github": failed("x"), "github-oracle": failed("x"), "gmail": failed("x")},
            tasks=None, merged=None, working=None,
        )  # fmt: skip
        self.assertEqual(
            found["missing"],
            ["GitHub", "自動の判断の記録", "Gmail", "タスク", "昨日の merge", "作業役の作業"],
        )
        self.assertEqual(found["left"], {"merged": 2, "no_question": 1})
        # Without a Vault in the settings there is nothing to miss.
        self.assertEqual(self.deal(tasks=None, vault=False)["missing"], [])

    def test_only_checked_links_and_no_address_in_the_words(self) -> None:
        bad = Entry("mail", "誰か", "見て https://x.test/a", "javascript:alert(1)", "gmail:1")
        found = self.deal(results={"gmail": Result(ok=True, action=(bad,))})
        (row,) = found["act"]["rows"]
        self.assertEqual(row, {"title": "見て （リンクは省略）", "who": "誰か"})


class AdviceTest(unittest.TestCase):
    def test_the_recommendation_as_it_is_written(self) -> None:
        for text, wanted in (
            ("Aにするか（推奨：Aにする）", "Aにする"),
            ("Aにするか。推奨：B（理由：速い）", "B（理由：速い）"),
            ("Aにするか（今はB）。**推奨**：`A`", "A"),
        ):
            with self.subTest(text=text):
                self.assertEqual(decisions.advice(Question(text, advice=True)), wanted)
        self.assertIsNone(decisions.advice(Question("Aにするか。推奨：なし")))


class LinesTest(unittest.TestCase):
    def joined(self, records: list[str]) -> Any:
        text = ""
        for n, record in enumerate(records, 1):
            self.assertLessEqual(len(record), 4000)
            head, _, part = record.removeprefix(cards.PREFIX).partition(" ")
            self.assertEqual(head, f"{n}/{len(records)}")
            text += part
        return json.loads(text)

    def test_cut_into_records_and_put_together_again(self) -> None:
        for size in (0, 3000, 12000):
            data = {"x": "あ b" * (size // 3)}
            with self.subTest(size=size):
                self.assertEqual(self.joined(cards.lines(lambda _, data=data: data)), data)

    def test_fewer_rows_when_it_gets_too_long_and_none_at_the_end(self) -> None:
        asked = []

        def make(cap: int) -> dict[str, str]:
            asked.append(cap)
            return {"x": "a" * cap * 1000}

        self.assertEqual(len(self.joined(cards.lines(make))["x"]), 20000)
        self.assertEqual(asked, [40, 20])
        self.assertEqual(cards.lines(lambda cap: {"x": "a" * 50_000}), [])


class MergedTest(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeGh()
        self.addCleanup(self.gh.close)

    def row(self, n: int) -> dict[str, Any]:
        return {
            "number": n,
            "title": f"題{n}",
            "html_url": f"https://github.com/octo/app/pull/{n}",
            "repository_url": "https://api.github.com/repos/octo/app",
        }

    def test_the_days_of_japan_are_asked_for(self) -> None:
        self.gh.oracle_issues = [self.row(7)]
        self.gh.write()
        found, more = github.merged("octo", SINCE, SINCE, self.gh.path)
        self.assertEqual([(e.headline, e.title) for e in found], [("octo/app #7", "題7")])
        self.assertFalse(more)
        ((_, path),) = self.gh.calls
        self.assertIn(
            "merged%3A2026-12-14T00%3A00%3A00%2B09%3A00..2026-12-14T23%3A59%3A59%2B09%3A00", path
        )
        self.assertIn("user%3Aocto%20is%3Apr%20is%3Amerged", path)

    def test_what_gh_gives_otherwise_is_a_failure(self) -> None:
        self.gh.oracle_issues = [self.row(1) | {"title": None}]
        self.gh.write()
        with self.assertRaises(github.GhError):
            github.merged("octo", SINCE, SINCE, self.gh.path)


class DigestTest(DecisionsTestCase):
    """Through `digest`, with the fake inbox."""

    def setUp(self) -> None:
        super().setUp()
        done = vault_tasks.set_done(task("済んだ"), day(-1))
        self.vault = FakeVault(
            {"02-Task/2026/12/a.md": task("図を直す", day(0)), "02-Task/2026/12/b.md": done}
        )
        patch = mock.patch.object(vault_ask, "connect", side_effect=lambda env: self.vault)
        patch.start()
        self.addCleanup(patch.stop)
        self.env["SAYORI_CACHE_DIR"] = str(self.folder / "cache")
        self.results = {"github": Result(ok=True, action=(pr("octo/app", 1), MAIL))}

    def cards(self) -> Any:
        (item,) = self.digests()
        state, *records = self.inbox.comments(item)
        self.assertTrue(state.startswith("sayori-digest-state: "))
        text = ""
        for record in records:
            self.assertTrue(record.startswith(cards.PREFIX))
            text += record.removeprefix(cards.PREFIX).split(" ", 1)[1]
        return json.loads(text) if records else None

    def test_beside_the_text_which_stays_as_it_was(self) -> None:
        self.merged = [pr("octo/app", 5)]
        body = self.body()
        self.assertTrue(body.startswith("おはようございます。決めることは 1 件です。"))
        self.assertNotIn("図を直す", body)
        found = self.cards()
        self.assertEqual((found["v"], found["day"], found["since"]), (1, day(0), day(-1)))
        self.assertEqual([c["title"] for c in found["today"]], ["図を直す"])
        self.assertEqual(titles(found["calm"]), ["PR の題"])
        self.assertEqual(found["calm"]["rows"][0]["who"], "app #1")
        self.assertEqual((found["done"]["merge"], found["done"]["task"]), (1, 1))
        self.assertEqual(titles(found["act"]), [MAIL.title])
        # The notification says no more than before.
        self.assertNotIn("図を直す", json.dumps(self.ntfy.messages, ensure_ascii=False))

    def test_from_the_morning_before(self) -> None:
        self.inbox.add_item(dedupe_key=f"digest:{day(-3)}:morning")
        self.digest()
        self.assertEqual(self.since_asked, [date(2026, 12, 12)])

    def test_not_in_the_evening_nor_without_the_setting(self) -> None:
        self.digest("evening")
        self.assertIsNone(self.cards())
        self.inbox.items.clear()
        self.env["SAYORI_DECISIONS"] = "false"
        self.digest()
        self.assertIsNone(self.cards())

    def test_the_digest_comes_whatever_goes_wrong_here(self) -> None:
        self.vault.fail = True
        self.merged = github.GhError("gh timed out")
        code, _, err = self.digest()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.cards()["missing"], ["タスク", "昨日の merge"])
        self.inbox.items.clear()
        with mock.patch.object(cards, "deal", side_effect=KeyError("SECRET")):
            code, _, err = self.digest()
        self.assertEqual((code, err), (0, "digest: cards failed (KeyError)\n"))
        self.assertIsNone(self.cards())
        self.inbox.items.clear()
        self.inbox.fail_comments = 500
        code, _, err = self.digest()
        self.assertEqual(code, 1)  # as before, for the record of the times
        self.assertIn("digest: could not add the cards (status 500)\n", err)
        self.assertEqual(len(self.ntfy.messages), 3)
