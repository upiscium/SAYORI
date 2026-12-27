"""受信箱のデータの控えを 1 つ取り、古いものを消す（docs/backup/DESIGN.md）。標準ライブラリだけ。

使い方：python3 backup.py <控えのディレクトリ> -- <受信箱のデータを標準出力に出す命令...>

控えは <ディレクトリ>/db/ に置く（中にメールの文があるので、動かした利用者だけが読める）。
使えると確かめた後に、最後に成功した時刻を <ディレクトリ>/last-success.json に書く。
見張り（sayori_runner watchdog）は、この時刻だけを読む。
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Iterable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DAYS = 14  # 控えがある日を新しい順に数えて、その日の最後の 1 つを残す
WEEKS = 8  # 同じく、週の最後の 1 つを残す
NAME = re.compile(r"inbox-(\d{8}T\d{6}Z)\.sqlite3")


class Failed(Exception):
    """控えが取れなかった。文に、データの中身は入れない。"""


def check(path: Path) -> int:
    """壊れていない受信箱のデータなら、項目の数を返す。"""
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise Failed("the copy is damaged")
            return db.execute("SELECT count(*) FROM items").fetchone()[0]
    except sqlite3.Error as exc:
        raise Failed(f"the copy is not usable ({type(exc).__name__})") from None


def keep(names: Iterable[str]) -> set[str]:
    """残す控え。日と週は UTC で分ける。止まっていた間があっても、数で残すので減らない。"""
    days: dict[str, str] = {}
    weeks: dict[tuple[int, int], str] = {}
    for name in sorted(names, reverse=True):
        if match := NAME.fullmatch(name):
            at = datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
            days.setdefault(match[1][:8], name)
            weeks.setdefault(at.isocalendar()[:2], name)
    return {*list(days.values())[:DAYS], *list(weeks.values())[:WEEKS]}


def take(base: Path, command: Sequence[str], now: datetime) -> tuple[Path, int]:
    box = base / "db"
    box.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = now.astimezone(UTC)
    path = box / f"inbox-{stamp:%Y%m%dT%H%M%SZ}.sqlite3"
    part = box / "part"
    part.unlink(missing_ok=True)
    try:
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            try:
                code = subprocess.run(command, stdout=f, stdin=subprocess.DEVNULL).returncode
            except OSError as exc:
                raise Failed(f"the command did not start ({type(exc).__name__})") from None
            f.flush()
            os.fsync(f.fileno())
        if code:
            raise Failed(f"the command exited with {code}")
        items = check(part)
        part.rename(path)
    finally:
        part.unlink(missing_ok=True)
    # 消すのは、新しい控えが使えると分かった後だけ。名前の形が違うファイルには触らない。
    names = {p.name for p in box.iterdir() if NAME.fullmatch(p.name)}
    for name in names - keep(names) - {path.name}:
        (box / name).unlink()
    done = base / "last-success.part"
    done.write_text(json.dumps({"at": stamp.isoformat(timespec="seconds")}) + "\n")
    done.chmod(0o644)
    done.rename(base / "last-success.json")
    return path, items


def main(argv: Sequence[str]) -> int:
    if len(argv) < 3 or argv[1] != "--":
        print("usage: backup.py DIR -- COMMAND...", file=sys.stderr)
        return 2
    try:
        path, items = take(Path(argv[0]), argv[2:], datetime.now(UTC))
    except (Failed, OSError) as exc:
        print(f"backup: failed ({exc})", file=sys.stderr)
        return 1
    print(f"backup: {path.name} ({items} items, {path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
