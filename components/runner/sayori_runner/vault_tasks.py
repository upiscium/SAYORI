"""The task files of the Obsidian vault, as text in and text out (no network, no files).

The files take the exact shape the Obsidian plugin writes, so Doctor finds nothing to warn
about. Changing dates, finishing and restoring touch only the value of the named frontmatter
lines: the other lines, their order, the body, the line endings and the final newline stay.
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

TOKYO = ZoneInfo("Asia/Tokyo")
NAME_MAX = 100
FORBIDDEN = re.compile(r'[\\/:*?"<>|#^\[\]]+')
SPACES = re.compile(r"\s+")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
READ_KEYS = ("type", "title", "status", "start", "due", "completed", "backlog")
RESTORE_KEYS = ("start", "due", "status", "completed", "backlog")
# How the plugin writes a line without a value: `completed:` ends at the colon.
EMPTY_LINE = {"completed": "completed:"}


@dataclass(frozen=True)
class Task:
    title: str
    status: str
    start: str | None
    due: str | None
    completed: str | None
    backlog: bool


def task_name(title: str) -> str:
    """The file name part of a task, from its title."""
    name = unicodedata.normalize("NFC", title)
    name = FORBIDDEN.sub("-", name)
    name = SPACES.sub(" ", name)
    name = name.lstrip(".").strip()[:NAME_MAX]
    return name or "Task"


def task_path(title: str, now: datetime) -> str:
    """`02-Task/YYYY/MM/YYYYMMDD-HHmmss-SSS-<name>.md`, at `now` in Japan time."""
    if now.tzinfo is None:
        raise ValueError("now has no time zone")
    local = now.astimezone(TOKYO)
    stamp = f"{local:%Y%m%d-%H%M%S}-{local.microsecond // 1000:03d}"
    return f"02-Task/{local:%Y}/{local:%m}/{stamp}-{task_name(title)}.md"


def _check_date(value: str) -> date:
    if not isinstance(value, str) or not DATE.fullmatch(value):
        raise ValueError(f"not a YYYY-MM-DD date: {value!r}")
    return date.fromisoformat(value)  # ValueError for a day that does not exist


def _check_dates(start: str | None, due: str | None) -> None:
    if due is None:
        if start is not None:
            raise ValueError("start without due")
        return
    due_day = _check_date(due)
    if start is not None and _check_date(start) > due_day:
        raise ValueError("start is after due")


def _value(value: str | None) -> str:
    return "" if value is None else value


def _body(template: str, title: str) -> str:
    lines = template.replace("\r\n", "\n").split("\n")
    if lines[0] == "---" and "---" in lines[1:]:
        lines = lines[lines.index("---", 1) + 1 :]
    return "\n".join(lines).replace("__TITLE__", title).lstrip()


def build_task(
    title: str, created: str, template: str, start: str | None = None, due: str | None = None
) -> str:
    """A new task file in the shape the plugin writes."""
    if not title.strip() or "\n" in title or "\r" in title:
        raise ValueError("title is empty or has a line break")
    created_day = _check_date(created)
    _check_dates(start, due)
    source = f"[[00-DailyNote/{created_day:%Y}/{created_day:%m}/{created}|{created}]]"
    lines = [
        "---",
        "type: task",
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"source: {json.dumps(source, ensure_ascii=False)}",
        f"created: {created}",
        "completed:",
        f"start: {_value(start)}",
        f"due: {_value(due)}",
        "workspace: ",
        "project: ",
        "status: todo",
        "priority: ",
        "triaged: true",
        f"backlog: {'true' if due is None else 'false'}",
        "depends_on: []",
        "---",
        _body(template, title),
    ]
    return "\n".join(lines)


def _split(text: str) -> tuple[str, list[str], int] | None:
    """(newline, lines, index of the closing `---`), or None without a closed frontmatter."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    if lines[0] != "---" or "---" not in lines[1:]:
        return None
    return newline, lines, lines.index("---", 1)


def _key(line: str) -> str | None:
    key, colon, _ = line.partition(":")
    return key if colon else None


def _parse(raw: str) -> str | None:
    value = raw.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        try:
            loaded = json.loads(value)
        except ValueError:
            loaded = None
        value = loaded if isinstance(loaded, str) else value[1:-1]
    return value or None


def _fields(lines: list[str], end: int) -> dict[str, str | None]:
    fields: dict[str, str | None] = {}
    for line in lines[1:end]:
        key = _key(line)
        if key in READ_KEYS and key not in fields:
            fields[key] = _parse(line.partition(":")[2])
    return fields


def read_task(text: str) -> Task | None:
    """The task in the frontmatter of `text`, or None when it is not a task file."""
    split = _split(text.replace("\r\n", "\n"))
    if split is None:
        return None
    _, lines, end = split
    fields = _fields(lines, end)
    if fields.get("type") != "task":
        return None
    return Task(
        title=fields.get("title") or "",
        status=fields.get("status") or "",
        start=fields.get("start"),
        due=fields.get("due"),
        completed=fields.get("completed"),
        backlog=fields.get("backlog") == "true",
    )


def _format(value: str | bool | None) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if "\n" in value or "\r" in value:
        raise ValueError("a value has a line break")
    return value


def _replace(text: str, values: dict[str, str | bool | None]) -> str:
    """Put each value into its frontmatter line; nothing else in `text` changes."""
    if read_task(text) is None:
        raise ValueError("not a task file")
    split = _split(text)
    assert split is not None  # read_task found a closed frontmatter
    newline, lines, end = split
    found: dict[str, int] = {}
    for i in range(1, end):
        key = _key(lines[i])
        if key in RESTORE_KEYS and key not in found:
            found[key] = i
    # Every line this module may change must be there, so a later restore can put it back.
    missing = [key for key in RESTORE_KEYS if key not in found]
    if missing:
        raise ValueError(f"the frontmatter has no {', '.join(missing)} line")
    for key, value in values.items():
        index = found[key]
        formatted = _format(value)
        if formatted:
            lines[index] = f"{key}: {formatted}"
        elif _parse(lines[index].partition(":")[2]) is not None:
            lines[index] = EMPTY_LINE.get(key, f"{key}: ")
    return newline.join(lines)


def set_dates(text: str, start: str | None, due: str | None) -> str:
    """New `start` and `due`; `backlog` is true only without a due date."""
    _check_dates(start, due)
    return _replace(text, {"start": start, "due": due, "backlog": due is None})


def set_done(text: str, today: str) -> str:
    """`status: done`, and `completed: <today>` unless a date is already there."""
    _check_date(today)
    task = read_task(text)
    if task is None:
        raise ValueError("not a task file")
    values: dict[str, str | bool | None] = {"status": "done"}
    if task.completed is None:
        values["completed"] = today
    return _replace(text, values)


def set_dropped(text: str) -> str:
    """`status: cancelled`: closed without being done. The dates stay as they are."""
    return _replace(text, {"status": "cancelled"})


def restore(text: str, fields: dict[str, str | bool | None]) -> str:
    """Put back the values of some of `start`, `due`, `status`, `completed`, `backlog`."""
    unknown = set(fields) - set(RESTORE_KEYS)
    if unknown:
        raise ValueError(f"cannot restore {sorted(unknown)}")
    return _replace(text, dict(fields))
