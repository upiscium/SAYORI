import io
import unittest
from datetime import UTC, datetime
from typing import Any

from sayori_runner import gmail_triage, reply, urgent
from sayori_runner.claude_cli import ClaudeError
from sayori_runner.commands import Context
from sayori_runner.config import load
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
        return urgent.urgent(self.ctx, ENV, NOW, sleep=lambda _: None)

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
