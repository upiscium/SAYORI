import io
import tempfile
import unittest
from datetime import UTC, datetime
from typing import Any

from sayori_runner import gmail_triage, reply, urgent
from sayori_runner.claude_cli import ClaudeError
from sayori_runner.commands import Context
from sayori_runner.config import load
from sayori_runner.inbox import InboxError
from sayori_runner.ntfy import NtfyError

NOW = datetime(2026, 12, 17, 5, 0, tzinfo=UTC)
ENV = {
    "HOME": "/nonexistent",
    "SAYORI_INBOX_INTERNAL_TOKEN": "t",
    "SAYORI_PUBLIC_URL": "http://inbox.example",
    "SAYORI_NTFY_TOKEN": "tk",
}
USAGE = {
    "models": {"h": {"input": 1, "cache_read": 2, "cache_write": 0, "output": 3}},
    "cost_usd": 0.004,
}


def thread(i: int, **changes: Any) -> gmail_triage.Thread:
    fields: dict[str, Any] = {
        "thread_id": f"{i:016x}",
        "sender": f"差出人{i}",
        "subject": f"件名{i}",
        "category": "action",
        "summary": "要点",
        "needs_reply": False,
        "urgent": True,
    }
    return gmail_triage.Thread(**(fields | changes))


class Inbox:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.notified: list[int] = []

    def get_by_key(self, key: str):
        return self.items.get(key)

    def _create(self, kind: str, title: str, body: str, key: str, draft: str | None):
        if key in self.items:
            return self.items[key], False
        item = {"id": len(self.items) + 1, "kind": kind, "title": title, "body": body, "events": []}
        item["draft"] = draft
        self.items[key] = item
        return item, True

    def create_notice(self, title, body, key, **_: Any):
        return self._create("notice", title, body, key, None)

    def create_approval(self, title, body, draft, key, **_: Any):
        return self._create("approval", title, body, key, draft)

    def mark_notified(self, item_id: int) -> bool:
        self.notified.append(item_id)
        return True


class Ntfy:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str | None]] = []
        self.fail = False

    def send(self, title: str, message: str, click: str | None = None) -> None:
        if self.fail:
            raise NtfyError("status 500")
        self.sent.append((title, message, click))


class UrgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.inbox, self.ntfy = Inbox(), Ntfy()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.ctx = Context(load(ENV), self.inbox, self.ntfy, self.out, self.err)  # type: ignore[arg-type]
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.env = ENV | {"SAYORI_CACHE_DIR": cache.name}
        self.threads: tuple[gmail_triage.Thread, ...] = ()
        self.since: list[int] = []
        self.fail: Exception | None = None
        self.drafted: list[str] = []
        self.addCleanup(setattr, gmail_triage, "run", gmail_triage.run)
        self.addCleanup(setattr, reply, "write", reply.write)

        def fake_run(since: int, **_: Any) -> gmail_triage.Triage:
            self.since.append(since)
            if self.fail:
                raise self.fail
            return gmail_triage.Triage(threads=self.threads, truncated=False, usage=USAGE)

        def fake_write(thread_id: str, **_: Any) -> reply.Draft:
            self.drafted.append(thread_id)
            return reply.Draft(body="返信の下書き", caution=None, usage=USAGE)

        gmail_triage.run = fake_run  # type: ignore[assignment]
        reply.write = fake_write  # type: ignore[assignment]

    def run_urgent(self) -> int:
        return urgent.urgent(self.ctx, self.env, NOW, sleep=lambda _: None)

    def test_looks_back_more_than_twice_the_interval(self) -> None:
        self.run_urgent()
        self.assertEqual(self.since, [int(NOW.timestamp()) - 70 * 60])

    def test_nothing_urgent_makes_nothing_and_notifies_nobody(self) -> None:
        self.threads = (thread(1, urgent=False), thread(2, urgent=True, category="drop"))
        self.assertEqual(self.run_urgent(), 0)
        self.assertEqual(self.inbox.items, {})
        self.assertEqual(self.ntfy.sent, [])
        self.assertIn("urgent: 2 unread, 0 urgent, 0 new", self.out.getvalue())
        self.assertIn("ドル相当", self.out.getvalue())  # what the check cost is on record

    def test_urgent_mail_becomes_an_item_at_once_and_is_notified(self) -> None:
        self.threads = (thread(1), thread(2, urgent=False), thread(3, needs_reply=True))
        self.assertEqual(self.run_urgent(), 0)
        notice = self.inbox.items["gmail:0000000000000001"]
        approval = self.inbox.items["gmail:0000000000000003"]
        self.assertEqual(notice["kind"], "notice")
        self.assertEqual(notice["title"], "【急ぎ】差出人1：件名1")
        self.assertEqual(approval["kind"], "approval")
        self.assertEqual(approval["draft"], "返信の下書き")
        self.assertEqual(self.drafted, ["0000000000000003"])  # a draft only where a reply is needed
        self.assertNotIn("gmail:0000000000000002", self.inbox.items)
        self.assertEqual(len(self.ntfy.sent), 2)
        title, message, click = self.ntfy.sent[1]
        self.assertEqual((title, message), ("【急ぎ】差出人3：件名3", "GO 待ち"))
        self.assertEqual(click, "http://inbox.example/?item=2")
        self.assertIn("urgent: 3 unread, 2 urgent, 2 new", self.out.getvalue())
        self.assertNotIn("件名", self.out.getvalue())

    def test_what_is_already_in_the_inbox_is_left_alone(self) -> None:
        self.threads = (thread(1, needs_reply=True),)
        self.run_urgent()
        self.run_urgent()  # the next round sees the same mail again (the windows overlap)
        self.assertEqual(len(self.inbox.items), 1)
        self.assertEqual(len(self.ntfy.sent), 1)
        self.assertEqual(self.drafted, ["0000000000000001"])  # no second draft either
        self.assertIn("urgent: 1 unread, 1 urgent, 0 new", self.out.getvalue())

    def test_urgent_info_mail_is_told_too(self) -> None:
        self.threads = (thread(1, category="info"),)
        self.run_urgent()
        self.assertEqual(self.inbox.items["gmail:0000000000000001"]["kind"], "notice")
        self.assertEqual(len(self.ntfy.sent), 1)

    def test_failures(self) -> None:
        self.fail = ClaudeError("gmail search was not done")
        self.assertEqual(self.run_urgent(), 1)
        self.assertIn("urgent: gmail failed (gmail search was not done)", self.err.getvalue())
        self.fail = None
        self.threads = (thread(1),)
        self.ntfy.fail = True
        self.assertEqual(self.run_urgent(), 1)
        self.assertIn("urgent: ntfy failed", self.err.getvalue())
        # The item is there; the next round finds it and does not notify again. The owner sees
        # it with the next digest at the latest.
        self.assertEqual(len(self.inbox.items), 1)


class RecordingInbox(Inbox):
    """Like the real inbox: `notified` is kept on the item, and creating can fail."""

    def __init__(self) -> None:
        super().__init__()
        self.fail = False

    def create_notice(self, title, body, key, **_: Any):
        if self.fail:
            raise InboxError("status 500")
        return super().create_notice(title, body, key)

    def mark_notified(self, item_id: int) -> bool:
        super().mark_notified(item_id)
        for item in self.items.values():
            if item["id"] == item_id:
                item["events"].append({"type": "notified"})
        return True


FAILED_KEY = "urgent-failed:2026-12-17"


class UrgentFailedInARowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.inbox, self.ntfy = RecordingInbox(), Ntfy()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.ctx = Context(load(ENV), self.inbox, self.ntfy, self.out, self.err)  # type: ignore[arg-type]
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.cache = cache.name
        self.env = ENV | {"SAYORI_CACHE_DIR": cache.name}
        self.fail: Exception | None = ClaudeError("gmail search was not done")
        self.addCleanup(setattr, gmail_triage, "run", gmail_triage.run)

        def fake_run(since: int, **_: Any) -> gmail_triage.Triage:
            if self.fail:
                raise self.fail
            return gmail_triage.Triage(threads=(), truncated=False, usage=USAGE)

        gmail_triage.run = fake_run  # type: ignore[assignment]

    def run_urgent(self, now: datetime = NOW) -> int:
        return urgent.urgent(self.ctx, self.env, now, sleep=lambda _: None)

    def test_one_failure_tells_nobody(self) -> None:
        self.assertEqual(self.run_urgent(), 1)
        self.assertIn("urgent: gmail failed (", self.err.getvalue())
        self.assertEqual(self.inbox.items, {})
        self.assertEqual(self.ntfy.sent, [])

    def test_two_failures_in_a_row_are_told_once(self) -> None:
        self.assertEqual(self.run_urgent(), 1)
        self.assertEqual(self.run_urgent(), 1)
        self.assertEqual(list(self.inbox.items), [FAILED_KEY])
        item = self.inbox.items[FAILED_KEY]
        self.assertEqual(item["kind"], "notice")
        self.assertEqual(item["title"], "急ぎのメールを確かめられていません")
        self.assertEqual(
            item["body"],
            "急ぎのメールの確認が、2 回以上続けて失敗しています。直るまで、急ぎのメールの通知は"
            "届きません。急ぎの連絡が無いか、Gmail を直接確かめてください。原因は、ホストの "
            "sayori-urgent の記録にあります。",
        )
        self.assertEqual(len(self.ntfy.sent), 1)
        self.assertEqual(self.ntfy.sent[0][0], "急ぎのメールを確かめられていません")
        self.assertNotIn("gmail search", item["body"] + self.ntfy.sent[0][1])
        self.assertEqual(self.err.getvalue().count("urgent: gmail failed ("), 2)

    def test_at_most_once_a_day_and_again_the_next_day(self) -> None:
        for _ in range(4):
            self.assertEqual(self.run_urgent(), 1)
        self.assertEqual(len(self.inbox.items), 1)
        self.assertEqual(len(self.ntfy.sent), 1)
        # 2026-12-17 15:00 UTC is 2026-12-18 00:00 in Japan: a new day.
        self.assertEqual(self.run_urgent(datetime(2026, 12, 17, 15, 0, tzinfo=UTC)), 1)
        self.assertEqual(list(self.inbox.items), [FAILED_KEY, "urgent-failed:2026-12-18"])
        self.assertEqual(len(self.ntfy.sent), 2)

    def test_a_success_between_failures_starts_the_count_again(self) -> None:
        self.assertEqual(self.run_urgent(), 1)
        self.fail = None
        self.assertEqual(self.run_urgent(), 0)
        self.fail = ClaudeError("gmail search was not done")
        self.assertEqual(self.run_urgent(), 1)
        self.assertEqual(self.inbox.items, {})
        self.assertEqual(self.ntfy.sent, [])

    def test_a_broken_count_is_taken_as_failures_going_on(self) -> None:
        for broken in ("not json", '{"failures": "x"}', "[1]"):
            with self.subTest(broken=broken):
                self.inbox.items.clear()
                self.ntfy.sent.clear()
                with open(f"{self.cache}/urgent-failures.json", "w", encoding="utf-8") as f:
                    f.write(broken)
                self.assertEqual(self.run_urgent(), 1)
                self.assertIn(FAILED_KEY, self.inbox.items)
                self.assertEqual(len(self.ntfy.sent), 1)

    def test_no_place_for_the_count_is_taken_as_failures_going_on(self) -> None:
        self.env = dict(ENV)  # HOME is /nonexistent and no SAYORI_CACHE_DIR
        self.assertEqual(self.run_urgent(), 1)
        self.assertIn(FAILED_KEY, self.inbox.items)
        self.assertEqual(len(self.ntfy.sent), 1)

    def test_inbox_error_is_reported_and_tried_again(self) -> None:
        self.run_urgent()
        self.inbox.fail = True
        self.assertEqual(self.run_urgent(), 1)
        self.assertIn("urgent: inbox failed (", self.err.getvalue())
        self.assertEqual(self.ntfy.sent, [])
        self.inbox.fail = False
        self.assertEqual(self.run_urgent(), 1)
        self.assertIn(FAILED_KEY, self.inbox.items)
        self.assertEqual(len(self.ntfy.sent), 1)

    def test_ntfy_error_is_reported_and_tried_again(self) -> None:
        self.run_urgent()
        self.ntfy.fail = True
        self.assertEqual(self.run_urgent(), 1)
        self.assertIn("urgent: ntfy failed (", self.err.getvalue())
        self.assertEqual(self.inbox.notified, [])
        self.ntfy.fail = False
        self.assertEqual(self.run_urgent(), 1)
        self.assertEqual(len(self.inbox.items), 1)  # the same item, notified this time
        self.assertEqual(len(self.ntfy.sent), 1)
        self.assertEqual(len(self.inbox.notified), 1)


class UrgentFieldTest(unittest.TestCase):
    def test_urgent_is_read_and_defaults_to_false(self) -> None:
        base = {
            "thread_id": "1a27996ee215f0ec",
            "from": "A",
            "subject": "S",
            "category": "action",
            "summary": "",
            "needs_reply": False,
        }
        self.assertFalse(gmail_triage._thread(base).urgent)
        self.assertTrue(gmail_triage._thread(base | {"urgent": True}).urgent)
        with self.assertRaises(ClaudeError):
            gmail_triage._thread(base | {"urgent": "yes"})
        self.assertIn("urgent", gmail_triage.SCHEMA["properties"]["threads"]["items"]["required"])
        self.assertIn("すぐ知らせるもの", gmail_triage.load_criteria(None))
        self.assertIn("urgent は", gmail_triage.build_prompt(1, "x"))


if __name__ == "__main__":
    unittest.main()
