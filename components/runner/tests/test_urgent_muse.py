"""`urgent` through 澪 (`SAYORI_GMAIL_VIA_MUSE_URGENT=true`, docs/gmail-muse/DESIGN.md 3.2),
with made-up answers only."""

import io
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sayori_runner import gmail_muse, gmail_triage, reply, state, urgent
from sayori_runner.claude_cli import ClaudeError
from sayori_runner.commands import Context
from sayori_runner.config import load
from sayori_runner.muse import MuseError

from .test_urgent import ENV, USAGE, Ntfy, RecordingInbox

# 2026-12-17 (Thursday) in Japan.
MORNING_DIGEST = datetime(2026, 12, 16, 22, 0, tzinfo=UTC)  # 07:00 JST
EVENING_DIGEST = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)  # 18:00 JST the day before
NINE = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)  # 09:00 JST
STEP = timedelta(minutes=30)
MUSE_ENV = ENV | {urgent.URGENT_SWITCH: "true", gmail_muse.ACCOUNT: "account@example.test"}


def answer(*ids: int, **more: Any) -> dict[str, Any]:
    threads = [
        {
            "thread_id": f"{i:016x}",
            "from": f"差出人{i}",
            "subject": f"件名{i}",
            "category": "action",
            "summary": "要点",
            "needs_reply": False,
            "urgent": True,
        }
        for i in ids
    ]
    return {"ok": True, "searched": True, "truncated": False, "threads": threads} | more


class Inbox(RecordingInbox):
    def __init__(self) -> None:
        super().__init__()
        self.digest: datetime | None = MORNING_DIGEST
        self.approval_fail = False

    def latest(self, prefix: str) -> dict[str, Any] | None:
        assert prefix == "digest:"
        if self.digest is None:
            return None
        body = state.line({"gmail": self.digest, "github": self.digest}, {})
        return {"id": 999, "events": [{"type": "comment", "body": body}]}


class Group:
    """Plays a JobGroup: `answer` is what the next job becomes (None: never answered)."""

    def __init__(self) -> None:
        self.now = NINE
        self.answer: Any = answer()
        self.requests: list[dict[str, Any]] = []

    def wall(self) -> float:
        return self.now.timestamp()

    def put(self, kind: str, request: dict[str, Any]) -> str:
        assert kind == "gmail_triage"
        self.requests.append(request)
        return f"ref-{len(self.requests)}"

    def wait(self, ref: str) -> dict[str, Any]:
        if self.answer is None:
            raise MuseError("no_reply")
        return self.answer


class UrgentMuseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.inbox, self.ntfy, self.group = Inbox(), Ntfy(), Group()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.ctx = Context(load(ENV), self.inbox, self.ntfy, self.out, self.err)  # type: ignore[arg-type]
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.cache = Path(cache.name)
        self.env = MUSE_ENV | {"SAYORI_CACHE_DIR": cache.name}
        self.cli_since: list[int] = []
        self.drafted: list[str] = []
        self.draft_fail = False
        self.addCleanup(setattr, gmail_triage, "run", gmail_triage.run)
        self.addCleanup(setattr, reply, "write", reply.write)

        def fake_run(since: int, **_: Any) -> gmail_triage.Triage:
            self.cli_since.append(since)
            return gmail_triage.Triage(threads=(), truncated=False, usage=USAGE)

        def fake_write(thread_id: str, **_: Any) -> reply.Draft:
            if self.draft_fail:
                raise ClaudeError("no gmail")
            self.drafted.append(thread_id)
            return reply.Draft(body="返信の下書き", caution=None, usage=USAGE)

        gmail_triage.run = fake_run  # type: ignore[assignment]
        reply.write = fake_write  # type: ignore[assignment]

    def run_at(self, now: datetime) -> int:
        self.group.now = now
        return urgent.urgent(
            self.ctx, self.env, now, sleep=lambda _: None, group_for=lambda c, e: self.group
        )

    def since(self) -> datetime:
        return datetime.fromtimestamp(self.group.requests[-1]["since"], UTC)

    def recorded(self) -> datetime | None:
        return urgent.last_success(self.env, datetime(2030, 1, 1, tzinfo=UTC))

    def write_success(self, text: str) -> None:
        (self.cache / "urgent-success.json").write_text(text, encoding="utf-8")

    # AC1: without the setting, the CLI and its 70 minutes, and 澪 is not asked.
    def test_without_the_setting_the_cli_looks_back_70_minutes(self) -> None:
        for value in (None, "", "false", "yes"):
            with self.subTest(value=value):
                self.env = {k: v for k, v in self.env.items() if k != urgent.URGENT_SWITCH}
                if value is not None:
                    self.env[urgent.URGENT_SWITCH] = value
                self.cli_since.clear()
                self.assertEqual(self.run_at(NINE), 0)
                self.assertEqual(self.cli_since, [int(NINE.timestamp()) - 70 * 60])
                self.assertEqual(self.group.requests, [])
                self.assertFalse((self.cache / "urgent-success.json").exists())
        self.env[urgent.URGENT_SWITCH] = "true"
        self.cli_since.clear()
        self.assertEqual(self.run_at(NINE), 0)
        self.assertEqual(self.cli_since, [])
        self.assertEqual(len(self.group.requests), 1)

    # AC2 and AC9: three rounds without an answer; the next success looks from before them.
    def test_after_three_missed_rounds_the_next_success_covers_them(self) -> None:
        self.assertEqual(self.run_at(NINE), 0)
        self.assertEqual(self.recorded(), NINE)
        self.group.answer = None
        for i in (1, 2, 3):
            self.assertEqual(self.run_at(NINE + i * STEP), 1)
        self.assertIn("urgent: gmail failed (no_reply)", self.err.getvalue())
        self.assertEqual(self.recorded(), NINE)  # failures do not move it
        self.assertEqual(len(self.ntfy.sent), 1)  # told once, after the second in a row
        self.group.answer = answer(1)
        self.assertEqual(self.run_at(NINE + 4 * STEP), 0)
        first_missed = NINE + STEP
        self.assertLess(self.since(), first_missed)
        self.assertEqual(self.since(), NINE - timedelta(minutes=10))
        self.assertEqual(self.recorded(), NINE + 4 * STEP)
        self.assertIn("gmail:0000000000000001", self.inbox.items)

    # AC3: the morning digest failed on Gmail, so its record is the evening's time.
    def test_when_the_morning_digest_failed_it_looks_from_the_previous_digest(self) -> None:
        self.inbox.digest = EVENING_DIGEST
        self.write_success(json.dumps({"success": "2026-12-16T08:30:00Z"}))  # 17:30 JST
        self.assertEqual(self.run_at(NINE), 0)
        self.assertEqual(self.since(), EVENING_DIGEST)

    # AC4: the morning digest read Gmail, so the window does not go back before it.
    def test_when_the_morning_digest_read_gmail_it_does_not_go_back_further(self) -> None:
        self.write_success(json.dumps({"success": "2026-12-16T09:30:00Z"}))  # 18:30 JST
        self.assertEqual(self.run_at(NINE), 0)
        self.assertEqual(self.since(), MORNING_DIGEST)

    # AC5
    def test_truncated_makes_the_items_but_keeps_the_success_time(self) -> None:
        self.run_at(NINE)
        self.group.answer = answer(1, truncated=True)
        self.assertEqual(self.run_at(NINE + STEP), 0)
        self.assertIn("gmail:0000000000000001", self.inbox.items)
        self.assertEqual(len(self.ntfy.sent), 1)
        self.assertEqual(self.recorded(), NINE)
        self.group.answer = answer()
        self.run_at(NINE + 2 * STEP)
        self.assertEqual(self.since(), NINE - timedelta(minutes=10))

    # AC6
    def test_inbox_or_ntfy_failure_keeps_the_success_time(self) -> None:
        self.run_at(NINE)
        self.group.answer = answer(1)
        self.inbox.fail = True
        self.assertEqual(self.run_at(NINE + STEP), 1)
        self.assertIn("urgent: inbox failed", self.err.getvalue())
        self.assertEqual(self.recorded(), NINE)
        self.inbox.fail = False
        self.ntfy.fail = True
        self.assertEqual(self.run_at(NINE + 2 * STEP), 1)
        self.assertIn("urgent: ntfy failed", self.err.getvalue())
        self.assertEqual(self.recorded(), NINE)
        self.ntfy.fail = False
        self.assertEqual(self.run_at(NINE + 3 * STEP), 0)
        self.assertEqual(self.since(), NINE - timedelta(minutes=10))
        self.assertEqual(self.recorded(), NINE + 3 * STEP)

    # AC7
    def test_overlapping_windows_make_no_second_item_or_notification(self) -> None:
        self.group.answer = answer(1, 2)
        self.run_at(NINE)
        self.run_at(NINE + STEP)
        self.group.answer = answer(2, 3)
        self.run_at(NINE + 2 * STEP)
        self.assertEqual(len(self.inbox.items), 3)
        self.assertEqual(len(self.ntfy.sent), 3)
        self.assertIn("urgent: 2 unread, 2 urgent, 1 new", self.out.getvalue())

    # AC8
    def test_a_draft_that_cannot_be_written_still_makes_the_item_and_notifies(self) -> None:
        self.draft_fail = True
        reply_answer = answer(1)
        reply_answer["threads"][0]["needs_reply"] = True
        self.group.answer = reply_answer
        self.assertEqual(self.run_at(NINE), 0)
        item = self.inbox.items["gmail:0000000000000001"]
        self.assertEqual(item["kind"], "notice")
        self.assertTrue(item["title"].startswith("【急ぎ】"))
        self.assertIn(gmail_triage.NO_DRAFT, item["body"])
        self.assertEqual(len(self.ntfy.sent), 1)
        self.assertEqual(self.recorded(), NINE)

    # AC9
    def test_bad_answers_count_as_failures_in_a_row(self) -> None:
        cases = {
            "no answer": None,
            "not an object of the shape": {"ok": True, "searched": True},
            "not ok": answer(ok=False),
            "not searched": answer(searched=False),
            "searched as text": answer(searched="true"),
        }
        failures = self.cache / "urgent-failures.json"
        for name, bad in cases.items():
            with self.subTest(name):
                self.inbox.items.clear()
                self.ntfy.sent.clear()
                self.group.answer = bad
                self.assertEqual(self.run_at(NINE), 1)
                self.assertEqual(json.loads(failures.read_text()), {"failures": 1})
                self.assertEqual(self.ntfy.sent, [])
                self.assertEqual(self.run_at(NINE + STEP), 1)
                self.assertEqual(list(self.inbox.items), ["urgent-failed:2026-12-17"])
                self.assertEqual(len(self.ntfy.sent), 1)
                self.group.answer = answer()
                self.assertEqual(self.run_at(NINE + 2 * STEP), 0)
                self.assertFalse(failures.exists())  # back to 0

    def test_without_the_account_or_the_connector_it_is_a_failure(self) -> None:
        self.env = {k: v for k, v in self.env.items() if k != gmail_muse.ACCOUNT}
        self.assertEqual(self.run_at(NINE), 1)
        self.assertIn("urgent: gmail failed (gmail_account_missing)", self.err.getvalue())
        self.env = MUSE_ENV | {"SAYORI_CACHE_DIR": str(self.cache)}
        out = urgent.urgent(self.ctx, self.env, NINE, sleep=lambda _: None)  # from the env
        self.assertEqual(out, 1)
        self.assertIn("urgent: gmail failed (muse_not_connected)", self.err.getvalue())
        self.assertEqual(len(self.ntfy.sent), 1)  # two in a row

    # AC10
    def test_a_missing_unreadable_or_broken_record_looks_from_the_digest(self) -> None:
        for broken in (
            None,
            "not json",
            "[1]",
            '{"success": 1}',
            '{"success": "x"}',
            '{"success": "2026-12-16T23:00:00"}',
            '{"success": "2027-01-01T00:00:00Z"}',
        ):
            with self.subTest(broken=broken):
                path = self.cache / "urgent-success.json"
                path.unlink(missing_ok=True)
                if broken is not None:
                    self.write_success(broken)
                self.group.answer = answer(truncated=True)  # keeps the record as it is
                self.assertEqual(self.run_at(NINE), 0)
                self.assertEqual(self.since(), MORNING_DIGEST)
        (self.cache / "urgent-success.json").unlink()
        (self.cache / "urgent-success.json").mkdir()  # cannot be read as a file
        self.assertEqual(self.run_at(NINE), 0)
        self.assertEqual(self.since(), MORNING_DIGEST)

    def test_the_success_time_is_when_the_job_was_made(self) -> None:
        self.assertEqual(self.run_at(NINE), 0)
        data = json.loads((self.cache / "urgent-success.json").read_text())
        self.assertEqual(data, {"success": "2026-12-17T00:00:00Z"})
        self.assertNotIn("account@", self.out.getvalue() + self.err.getvalue())


if __name__ == "__main__":
    unittest.main()
