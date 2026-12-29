"""How much of the Claude plan is used, as the last answer of Claude said it (docs/talk/DESIGN.md).

Nothing asks Claude for it: the numbers come with the answers it gives anyway. So they are as old
as the last answer, and a window that Claude did not name is not known.
"""

from contextlib import closing
from typing import Any

from .db import transaction
from .queries import _connect

# After this long, other programs may have used so much that the number says nothing.
FRESH_SECONDS = {"five_hour": 60 * 60, "seven_day": 24 * 60 * 60}


def put(path: str, now: float, windows: dict[str, dict[str, Any]]) -> None:
    """One reading, whole: a window that is not in it is not known from now on."""
    with transaction(path) as conn:
        for name in FRESH_SECONDS:
            given = windows.get(name, {})
            conn.execute(
                "INSERT INTO claude_limits (name, used, resets_at, seen_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE SET used = excluded.used,"
                " resets_at = excluded.resets_at, seen_at = excluded.seen_at",
                (name, given.get("used"), given.get("resets_at"), now),
            )


def view(path: str, now: float) -> dict[str, dict[str, Any] | None]:
    """For each window what is used, when it starts again, and when that was said; or None."""
    with closing(_connect(path)) as conn:
        rows = {r["name"]: r for r in conn.execute("SELECT * FROM claude_limits")}
    out: dict[str, dict[str, Any] | None] = {}
    for name, fresh in FRESH_SECONDS.items():
        r = rows.get(name)
        known = (
            r is not None
            and r["used"] is not None
            and r["resets_at"] is not None
            and now < r["resets_at"]
            and now - r["seen_at"] <= fresh
        )
        out[name] = {k: r[k] for k in ("used", "resets_at", "seen_at")} if known else None
    return out
