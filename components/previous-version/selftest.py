"""Does `run.py` fail when it should? The same version is old and new; only the data changes.

python3 selftest.py
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OK, NG = 0, 1

CASES = [
    ("a column is added", "ALTER TABLE items ADD COLUMN extra TEXT", OK),
    ("a table is added", "CREATE TABLE extra (id INTEGER PRIMARY KEY)", OK),
    ("a column is dropped", "ALTER TABLE worker_asks DROP COLUMN answered_via", NG),
    # The old version makes these again by itself, but what was in them is gone.
    ("a column that comes back empty", "ALTER TABLE worker_tasks DROP COLUMN after_task_id", NG),
    ("a table that comes back empty", "DROP TABLE worker_checks", NG),
    ("a column is renamed", "ALTER TABLE waiting_sessions RENAME COLUMN since TO at", NG),
    (
        "a new rule the old version does not know",
        "CREATE TRIGGER rule BEFORE INSERT ON events WHEN new.type = 'comment'"
        " BEGIN SELECT RAISE(ABORT, 'new rule'); END",
        NG,
    ),
]


def main() -> int:
    wrong = 0
    for name, sql, expected in CASES:
        command = [sys.executable, str(HERE / "run.py"), "--old", str(HERE.parents[1])]
        done = subprocess.run([*command, "--then", sql], text=True, capture_output=True)
        said = [x for x in done.stdout.splitlines() if x.startswith(("OK:", "NG:"))]
        # A crash of `run.py` itself also ends with 1, and says neither.
        right = done.returncode == expected and len(said) == 1
        print(f"{'ok' if right else 'WRONG'}: {name}: {said or done.stderr[-2000:]}", flush=True)
        wrong += not right
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
