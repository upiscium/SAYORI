import unittest
from datetime import UTC, date, datetime, timedelta, timezone

from sayori_runner.slot import Run, run_for


class RunForTest(unittest.TestCase):
    def test_date_changes_at_the_japan_time_boundary(self) -> None:
        before = run_for("morning", datetime(2026, 12, 14, 14, 59, 59, tzinfo=UTC))
        after = run_for("morning", datetime(2026, 12, 14, 15, 0, 0, tzinfo=UTC))
        self.assertEqual(before.day, date(2026, 12, 14))
        self.assertEqual(after.day, date(2026, 12, 15))
        self.assertEqual(before.digest_key, "digest:2026-12-14:morning")
        self.assertEqual(after.digest_key, "digest:2026-12-15:morning")
        self.assertEqual(after.missed_key, "digest-missed:2026-12-15:morning")

    def test_boundary_crosses_the_year(self) -> None:
        self.assertEqual(
            run_for("evening", datetime(2026, 12, 31, 14, 59, tzinfo=UTC)).digest_key,
            "digest:2026-12-31:evening",
        )
        self.assertEqual(
            run_for("evening", datetime(2026, 12, 31, 15, 0, tzinfo=UTC)).digest_key,
            "digest:2027-01-01:evening",
        )

    def test_the_zone_of_now_does_not_matter(self) -> None:
        pacific = timezone(timedelta(hours=-8))
        now = datetime(2026, 12, 14, 7, 0, tzinfo=pacific)  # 15:00 UTC, 00:00 in Japan
        self.assertEqual(run_for("morning", now).day, date(2026, 12, 15))

    def test_naive_now_and_unknown_slot_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            run_for("morning", datetime(2026, 12, 15, 0, 0))
        with self.assertRaises(ValueError):
            run_for("noon", datetime(2026, 12, 15, 0, 0, tzinfo=UTC))

    def test_titles(self) -> None:
        self.assertEqual(Run(date(2026, 12, 15), "morning").digest_title, "12/15 朝のまとめ")
        self.assertEqual(Run(date(2026, 12, 15), "evening").digest_title, "12/15 夕のまとめ")
        self.assertEqual(
            Run(date(2026, 12, 15), "morning").missed_title, "12/15 朝のまとめを作れませんでした"
        )
        self.assertEqual(Run(date(2027, 1, 5), "evening").digest_title, "1/5 夕のまとめ")


if __name__ == "__main__":
    unittest.main()
