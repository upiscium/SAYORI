"""The owner's open tasks as a list to read, for 「残ってるタスクって何だっけ？」.

No model writes any of it: the model only says which part is wanted (vault_ask.py), and the
plain questions of `asked_for_all` do not even start one. Titles are shown as plain text.
"""

import re
import unicodedata
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Protocol

from .render import plain

RANGES = ("all", "overdue", "today", "week", "no_due")
SHOW = 30  # lines before the rest becomes a number
MAX_CHARS = 3500  # the inbox takes 4,000
MAX_TITLE = 60
WEEKDAYS = "月火水木金土日"

NONE = {
    "all": "残っているタスクはありません。",
    "overdue": "期限が過ぎたタスクはありません。",
    "today": "今日までのタスクはありません。",
    "week": "7日以内に期限が来るタスクはありません。",
    "no_due": "期限の無いタスクはありません。",
}
LEAD = {
    "all": "残っているタスクは{n}件です。",
    "overdue": "期限が過ぎたタスクは{n}件です。",
    "today": "今日までのタスクは{n}件です（期限が過ぎたものも入れています）。",
    "week": "7日以内のタスクは{n}件です（期限が過ぎたものも入れています）。",
    "no_due": "期限の無いタスクは{n}件です。",
}
PICKED = "当てはまりそうなタスクは{n}件です（題からAIが選びました。残り全部では{all}件あります）。"
REST = "ほかに{n}件あります。「タスクを全部見せて」と頼むと、続きも出ます。"
CUT = "ほかに{n}件ありますが、長すぎるので、ここには出せません。"

# Said on its own, this is always the whole list. Anything more ("今日の", "〇〇関係の",
# "…は終わった") does not match, and the model reads it.
_ALL = re.compile(
    r"(?:今|いま)?(?:の)?"
    r"(?:(?:残|のこ)(?:って(?:い)?る|り)(?:の)?)?"
    r"(?:タスク|やること)(?:の)?(?:一覧|リスト)?(?:は|って|を)?"
    r"(?:何|なに|なん)?(?:だっけ|がある|があったっけ|あったっけ|ある|見せて|みせて|教えて|おしえて|出して)?"
    r"(?:ください)?"
)
_END = re.compile(r"[\s?？。．.!！、,]+")


class Listed(Protocol):
    @property
    def title(self) -> str: ...
    @property
    def start(self) -> str | None: ...
    @property
    def due(self) -> str | None: ...
    @property
    def doing(self) -> bool: ...


def asked_for_all(text: str) -> bool:
    """Is this nothing but the plain question for the whole list?"""
    said = _END.sub("", unicodedata.normalize("NFKC", text))
    return _ALL.fullmatch(said) is not None


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _short(day: date, today: date) -> str:
    year = "" if day.year == today.year else f"{day.year}/"
    return f"{year}{day.month}/{day.day}（{WEEKDAYS[day.weekday()]}）"


def _group(task: Listed, today: date) -> int:
    due = _day(task.due)
    if due is None:
        return 4
    if due < today:
        return 0
    if due == today:
        return 1
    return 2 if due <= today + timedelta(days=7) else 3


HEADINGS = ("期限が過ぎた", "今日まで", "7日以内", "それより先", "期限なし")
WANTED = {
    "all": (0, 1, 2, 3, 4),
    "overdue": (0,),
    "today": (0, 1),
    "week": (0, 1, 2),
    "no_due": (4,),
}


def within[T: Listed](tasks: Sequence[T], today: date, which: str) -> list[T]:
    """The tasks of one of RANGES, in the order they were given."""
    return [t for t in tasks if _group(t, today) in WANTED[which]]


def _line(task: Listed, today: date) -> str:
    title = plain(task.title) or "（題なし）"
    if len(title) > MAX_TITLE:
        title = plain(task.title[:MAX_TITLE]) + "…"
    notes = []
    due, start = _day(task.due), _day(task.start)
    if due is not None and due != today:
        late = (today - due).days
        notes.append(_short(due, today) + (f"・{late}日過ぎ" if late > 0 else ""))
    if start is not None and start > today:
        notes.append(f"{_short(start, today)}から")
    if task.doing:
        notes.append("進行中")
    return f"- {title}" + (f"〔{'・'.join(notes)}〕" if notes else "")


def build(
    tasks: Sequence[Listed],
    today: date,
    which: str = "all",
    *,
    picked: Sequence[Listed] | None = None,
    full: bool = False,
    unseen: int = 0,
) -> str:
    """The answer. `picked`: only these (the model chose them by their titles). `unseen`: how
    many open tasks there are beyond `tasks`."""
    chosen = within(tasks, today, which) if picked is None else list(picked)
    if not chosen:
        return NONE[which] if picked is None else "当てはまるタスクは見つかりませんでした。"
    count = len(chosen) + (unseen if picked is None and which == "all" else 0)
    lead = LEAD[which].format(n=count)
    if picked is not None:
        lead = PICKED.format(n=count, all=len(tasks) + unseen)
    # Within a group: what is under way first, then by date, then as given (oldest first).
    rows = sorted(
        enumerate(chosen),
        key=lambda p: (_group(p[1], today), not p[1].doing, p[1].due or "", p[0]),
    )
    sizes = [sum(_group(t, today) == g for t in chosen) for g in range(5)]
    limit = len(rows) if full or len(rows) <= SHOW else SHOW
    parts, group, shown, length = [lead], -1, 0, len(lead)
    for _, task in rows[:limit]:
        now, head = _group(task, today), ""
        if now != group:
            head = f"\n**{HEADINGS[now]}（{sizes[now]}件）**\n\n"
        line = head + _line(task, today)
        if length + len(line) + 1 > MAX_CHARS - 80:  # room for the last line
            break
        parts.append(line)
        length += len(line) + 1
        group, shown = now, shown + 1
    if count > shown:
        parts.append("\n" + (REST if shown == limit and not full else CUT).format(n=count - shown))
    return "\n".join(parts)
