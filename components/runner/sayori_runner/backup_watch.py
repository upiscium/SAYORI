"""Telling that the inbox's data has no recent backup (docs/backup/DESIGN.md). No model.

Only the time of the last success is read. The backups themselves are not readable from here.
"""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .commands import Context
from .inbox import InboxError
from .notify import notify_item
from .ntfy import NtfyError
from .slot import JST

STATE_ENV = "SAYORI_BACKUP_STATE"
LIMIT = timedelta(hours=26)  # it is taken once a day
SINCE = "since"  # beside the record, made when backups were set up: its age is how long ago
TITLE = "受信箱の控えが取れていません"


def last_success(path: Path) -> datetime | None:
    """None when there is no usable record: never taken, or the file is broken."""
    try:
        at = datetime.fromisoformat(json.loads(path.read_text())["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return at if at.tzinfo else None


def just_set_up(path: Path, now: datetime) -> bool:
    """No record at all, and backups were set up less than a day ago: the first is still to come."""
    try:
        made = datetime.fromtimestamp((path.parent / SINCE).stat().st_mtime, UTC)
    except OSError:
        return False
    return not path.exists() and timedelta(0) <= now - made <= LIMIT


def watch(ctx: Context, env: Mapping[str, str], now: datetime) -> int:
    """One notice a day while the last success is too old. Nothing is set: nothing to watch."""
    given = env.get(STATE_ENV, "").strip()
    if not given:
        return 0
    if just_set_up(Path(given), now):
        print("backup: not yet", file=ctx.out)
        return 0
    at = last_success(Path(given))
    # A time ahead of now says nothing about when it was taken (the clock was set back).
    if at is not None and timedelta(0) <= now - at <= LIMIT:
        print("backup: recent", file=ctx.out)
        return 0
    print("backup: no recent success", file=ctx.out)
    when = (
        f"最後に取れたのは {at.astimezone(JST):%m/%d %H:%M} です。"
        if at
        else "取れた記録がありません。"
    )
    body = (
        f"{when}今の受信箱は動いていますが、壊れたときに戻せるのは、そこまでの分です。\n\n"
        "理由は、ホストで `journalctl -u sayori-backup` を見ると分かります。"
    )
    key = f"backup-missing:{now.astimezone(JST):%Y-%m-%d}"
    try:
        item, created = ctx.inbox.create_notice(TITLE, body, key)
        print(f"backup: {'created' if created else 'already has'} item {item['id']}", file=ctx.out)
        notify_item(item, ctx.config, ctx.inbox, ctx.ntfy, ctx.out)
    except (InboxError, NtfyError) as exc:
        print(f"backup: could not tell ({exc})", file=ctx.err)
        return 1
    return 0
