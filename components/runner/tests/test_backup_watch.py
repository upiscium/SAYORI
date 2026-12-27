"""The watchdog tells when the inbox's data has no recent backup."""

import json
import tempfile
from datetime import timedelta
from pathlib import Path

from .test_commands import NOW, RunnerTestCase


class BackupWatchTest(RunnerTestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "last-success.json"
        self.env["SAYORI_BACKUP_STATE"] = str(self.state)
        self.run_main("digest", "--slot", "morning")  # so that only the backup is missing

    def watch(self, **age: float) -> list[str]:
        if age:
            self.state.write_text(json.dumps({"at": (NOW - timedelta(**age)).isoformat()}))
        self.code, self.out, _ = self.run_main("watchdog", "--slot", "morning")
        return [i["title"] for i in self.inbox.items if i["dedupe_key"].startswith("backup-")]

    def test_recent_is_quiet(self) -> None:
        self.assertEqual(self.watch(hours=9.5), [])
        self.assertEqual(self.watch(hours=26), [])
        self.assertEqual(self.code, 0)

    def test_old_makes_one_notice_a_day(self) -> None:
        self.assertEqual(self.watch(hours=33.5), ["受信箱の控えが取れていません"])
        self.assertEqual(self.code, 0)
        item = self.inbox.items[-1]
        self.assertEqual(item["dedupe_key"], "backup-missing:2026-12-15")
        self.assertIn("最後に取れたのは 12/13 23:00 です。", item["body"])
        self.assertTrue(self.inbox.notified(item))
        sent = len(self.ntfy.requests)
        self.assertEqual(len(self.watch(hours=33.5)), 1)
        self.assertEqual(len(self.ntfy.requests), sent)
        self.run_main("watchdog", "--slot", "morning", now=NOW + timedelta(days=1))
        keys = [i["dedupe_key"] for i in self.inbox.items]
        self.assertIn("backup-missing:2026-12-16", keys)

    def test_never_taken_broken_or_ahead_of_the_clock(self) -> None:
        self.assertEqual(len(self.watch()), 1)
        self.assertIn("取れた記録がありません。", self.inbox.items[-1]["body"])
        for text in ("", "{}", "[]", '{"at": 3}', '{"at": "2026-12-14T23:00:00"}'):
            with self.subTest(text):
                self.state.write_text(text)
                self.watch()
                self.assertIn("backup: no recent success", self.out)
        self.watch(hours=-1)
        self.assertIn("backup: no recent success", self.out)

    def test_an_unreachable_inbox_exits_1_and_not_set_is_quiet(self) -> None:
        self.inbox.fail_status = 500
        self.watch()
        self.assertEqual(self.code, 1)
        self.inbox.fail_status = None
        del self.env["SAYORI_BACKUP_STATE"]
        self.assertEqual(self.watch(), [])
        self.assertNotIn("backup", self.out)
