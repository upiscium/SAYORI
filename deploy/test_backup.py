"""控えを取るプログラムの試験（作り物のデータだけ）。cd deploy && python3 -m unittest"""

import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

import backup

NOW = datetime(2026, 12, 27, 14, 30, tzinfo=UTC)
CAT = "import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read())"


class BackupTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "backup"
        self.source = Path(tmp.name) / "source.sqlite3"
        db = sqlite3.connect(self.source)
        db.execute("CREATE TABLE items (id INTEGER)")
        db.execute("INSERT INTO items VALUES (1)")
        db.commit()
        db.close()
        self.command = [sys.executable, "-c", CAT, str(self.source)]

    def names(self) -> list[str]:
        return sorted(p.name for p in (self.base / "db").iterdir())

    def test_takes_one_that_only_the_owner_can_read(self) -> None:
        path, items = backup.take(self.base, self.command, NOW)
        self.assertEqual((path.name, items), ("inbox-20261227T143000Z.sqlite3", 1))
        self.assertEqual(path.read_bytes(), self.source.read_bytes())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.base / "db").stat().st_mode & 0o777, 0o700)
        state = self.base / "last-success.json"
        self.assertEqual(json.loads(state.read_text()), {"at": "2026-12-27T14:30:00+00:00"})
        self.assertEqual(state.stat().st_mode & 0o777, 0o644)

    def test_a_failure_leaves_the_old_ones_and_the_time_of_the_last_success(self) -> None:
        backup.take(self.base, self.command, NOW)
        before = (self.names(), (self.base / "last-success.json").read_text())
        broken = {
            "the command fails": [sys.executable, "-c", "raise SystemExit(3)"],
            "it fails after writing": [*self.command[:2], CAT + "; sys.exit(1)", self.command[3]],
            "nothing is written": [sys.executable, "-c", ""],
            "not a database": [sys.executable, "-c", "print('x' * 9000)"],
            "no such command": ["/nowhere/docker"],
        }
        for name, command in broken.items():
            with self.subTest(name), self.assertRaises(backup.Failed):
                backup.take(self.base, command, NOW + timedelta(days=30))
            self.assertEqual((self.names(), (self.base / "last-success.json").read_text()), before)

    def test_keeps_14_days_and_8_weeks(self) -> None:
        box = self.base / "db"
        box.mkdir(parents=True)
        for back in range(1, 120):
            for hour in (3, 14):
                at = (NOW - timedelta(days=back)).replace(hour=hour)
                (box / f"inbox-{at:%Y%m%dT%H%M%SZ}.sqlite3").touch()
        (box / "by-hand.sqlite3").touch()
        backup.take(self.base, self.command, NOW)
        left = [n for n in self.names() if n != "by-hand.sqlite3"]
        self.assertIn("by-hand.sqlite3", self.names())
        days = [f"{NOW - timedelta(days=back):%Y%m%d}" for back in range(14)]
        # 12/27 は日曜。14 日の中に 2 週分が入り、その前の日曜が 6 つ残る。
        days += [f"{NOW - timedelta(weeks=back):%Y%m%d}" for back in range(2, 8)]
        self.assertEqual([n[6:14] for n in left], sorted(days))
        self.assertTrue(all(n[15:17] == "14" for n in left), "その日の最後の 1 つを残す")

    def test_old_ones_stay_after_a_long_stop(self) -> None:
        for back in range(100, 105):
            backup.take(self.base, self.command, NOW - timedelta(days=back))
        backup.take(self.base, self.command, NOW)
        self.assertEqual(len(self.names()), 6)

    def test_command_line(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(backup.main([str(self.base), "--", *self.command]), 0)
            self.assertEqual(backup.main([str(self.base), "--", "/nowhere/docker"]), 1)
            self.assertEqual(backup.main([str(self.base)]), 2)
        self.assertIn("(1 items, ", out.getvalue())
        self.assertIn("backup: failed (the command did not start", err.getvalue())


if __name__ == "__main__":
    unittest.main()
