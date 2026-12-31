"""How much of the Claude plan is used, as the last answer of Claude said it (docs/talk/DESIGN.md).

Nothing asks Claude for it: the numbers come with the answers it gives anyway. So they are as old
as the last answer. An old number is kept and called old: it is never shown as the one of now.
"""

from contextlib import closing
from typing import Any

from .db import transaction
from .queries import _connect

# After this long, other programs may have used so much that the number is called old.
FRESH_SECONDS = {"five_hour": 60 * 60, "seven_day": 24 * 60 * 60}
LAST = "last"  # the row that says when the last reading came, whatever it named


def put(path: str, now: float, windows: dict[str, dict[str, Any]]) -> None:
    """One reading. A window that is not in it keeps its last number, which is old from now on."""
    with transaction(path) as conn:
        for name in (*(n for n in FRESH_SECONDS if n in windows), LAST):
            given = windows.get(name, {})
            conn.execute(
                "INSERT INTO claude_limits (name, used, resets_at, seen_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE SET used = excluded.used,"
                " resets_at = excluded.resets_at, seen_at = excluded.seen_at",
                (name, given.get("used"), given.get("resets_at"), now),
            )


def view(path: str, now: float) -> dict[str, dict[str, Any] | None]:
    """For each window what was used, when it starts again, when that was said, and if it holds.

    `state` is `now`, `old` (some time ago, or the last reading did not name it) or `reset` (it
    started again since, and nobody has said how much is used). None if it was never said.
    """
    with closing(_connect(path)) as conn:
        rows = {r["name"]: r for r in conn.execute("SELECT * FROM claude_limits")}
    out: dict[str, dict[str, Any] | None] = {}
    for name, fresh in FRESH_SECONDS.items():
        r = rows.get(name)
        if r is None or r["used"] is None or r["resets_at"] is None:
            out[name] = None
            continue
        last = rows[LAST]["seen_at"] if LAST in rows else r["seen_at"]
        old = now - r["seen_at"] > fresh or r["seen_at"] < last
        state = "reset" if now >= r["resets_at"] else "old" if old else "now"
        out[name] = {k: r[k] for k in ("used", "resets_at", "seen_at")} | {"state": state}
    return out
