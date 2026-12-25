"""`worker-watch`, run through `main`: each thing is told once, and only the title leaves."""

from datetime import timedelta
from typing import Any

from .test_commands import NOW, PUBLIC_URL, RunnerTestCase

SECRET = "QUESTION-OR-RESULT-SECRET"
TITLE = "版を上げる"


def ago(**kwargs: int) -> str:
    return (NOW - timedelta(**kwargs)).isoformat()


class WorkerWatchTest(RunnerTestCase):
    def task(self, state: str, updated_at: str, **worker: Any) -> dict[str, Any]:
        return self.inbox.add_item(
            kind="worker_task",
            state=state,
            title=TITLE,
            body=SECRET,
            created_at=ago(days=3),
            updated_at=updated_at,
            archived_at=None,
            worker={"checks": [], "check_late": False, "result": SECRET} | worker,
        )

    def ask(self, state: str, **fields: Any) -> dict[str, Any]:
        return self.inbox.add_item(
            kind="worker_ask",
            state=state,
            title=SECRET,
            body=SECRET,
            archived_at=None,
            worker={"task_id": 1, "task_title": TITLE, "input": {"q": SECRET}},
            **({"created_at": ago(minutes=2), "updated_at": ago(minutes=2)} | fields),
        )

    def watch(self, code: int = 0) -> list[tuple[str, str, str]]:
        """What this run sent: (title, text, link)."""
        before = len(self.ntfy.messages)
        self.assertEqual(self.run_main("worker-watch")[0], code)
        return [(m["title"], m["message"], m["click"]) for m in self.ntfy.messages[before:]]

    def link(self, item: dict[str, Any]) -> str:
        return f"{PUBLIC_URL}/?item={item['id']}"

    def test_an_open_ask_is_told_once_and_only_by_the_title_of_its_task(self) -> None:
        question = self.ask("needs_answer")
        permission = self.ask("awaiting_go")
        self.assertEqual(
            self.watch(),
            [
                (TITLE, "聞いています", self.link(question)),
                (TITLE, "許可を待っています", self.link(permission)),
            ],
        )
        self.assertEqual(self.watch(), [])
        self.assertNotIn(SECRET, str(self.ntfy.requests) + self.printed)

    def test_an_ask_is_not_told_in_its_first_minute(self) -> None:
        ask = self.ask("needs_answer", created_at=ago(seconds=59))
        self.assertEqual(self.watch(), [])
        ask["created_at"] = ago(seconds=60)
        self.assertEqual(len(self.watch()), 1)

    def test_an_answer_that_nobody_took_up_is_told_once_more(self) -> None:
        ask = self.ask("needs_answer")
        self.watch()
        ask |= {"state": "answered", "updated_at": ago(minutes=4)}
        self.assertEqual(self.watch(), [])
        ask["updated_at"] = ago(minutes=5)
        text = "答えた後、作業役が続きを始めていません"
        self.assertEqual(self.watch(), [(TITLE, text, self.link(ask))])
        self.assertEqual(self.watch(), [])

    def test_the_end_of_a_task_is_told_once(self) -> None:
        done = self.task("done", ago(minutes=1))
        failed = self.task("failed", ago(hours=23))
        self.assertEqual(
            self.watch(),
            [
                (TITLE, "できませんでした", self.link(failed)),
                (TITLE, "済みました", self.link(done)),
            ],
        )
        self.assertEqual(self.watch(), [])
        self.assertNotIn(SECRET, str(self.ntfy.requests) + self.printed)

    def test_old_and_archived_ends_are_not_told(self) -> None:
        self.task("done", ago(hours=24))
        self.task("failed", ago(minutes=1))["archived_at"] = ago(minutes=1)
        self.task("running", ago(minutes=1))
        self.assertEqual(self.watch(), [])

    def test_an_ordered_task_that_does_not_start_is_told_once(self) -> None:
        task = self.task("requested", ago(minutes=4))
        task["created_at"] = ago(minutes=4)
        self.assertEqual(self.watch(), [])
        task["created_at"] = ago(minutes=5)
        text = "頼んだ作業が始まっていません"
        self.assertEqual(self.watch(), [(TITLE, text, self.link(task))])
        self.assertEqual(self.watch(), [])

    def test_a_missed_check_is_told_once_for_each_check(self) -> None:
        task = self.task("waiting", ago(hours=1), checks=[{"id": 7}], check_late=True)
        text = "予約した確認が抜けています"
        self.assertEqual(self.watch(), [(TITLE, text, self.link(task))])
        self.assertEqual(self.watch(), [])
        task["worker"]["checks"].append({"id": 8})
        self.assertEqual(len(self.watch()), 1)
        # The end is told too: the mark of a check is not the mark of the end.
        task |= {"state": "failed", "updated_at": ago(minutes=1)}
        self.assertEqual(len(self.watch()), 1)

    def test_what_could_not_be_sent_is_sent_by_the_next_run(self) -> None:
        self.ask("needs_answer")
        self.task("done", ago(minutes=1))
        self.ntfy.status = 500
        self.assertEqual(self.watch(1), [])
        self.assertNotIn("LEAK", self.printed)
        self.ntfy.status = 200
        self.assertEqual(len(self.watch()), 2)

    def test_an_inbox_without_workers_is_no_failure_and_a_broken_one_is(self) -> None:
        self.inbox.has_workers = False
        self.assertEqual(self.watch(), [])
        self.inbox.fail_status = 500
        self.assertEqual(self.watch(1), [])
        self.assertNotIn("LEAK", self.printed)
