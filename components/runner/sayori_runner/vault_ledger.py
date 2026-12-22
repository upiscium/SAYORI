"""家計簿: the line format and the monthly note's sections, as text-in, text-out functions.

The lines follow the Obsidian ledger plugin, so that what SAYORI adds is counted by it.
Nothing here talks to the network or touches files: the caller reads and writes the note.
"""

import json
import re
import unicodedata
from datetime import date as Date
from typing import NamedTuple

EXPENSE_HEADING = "# 今月の支出"
INCOME_HEADING = "# 今月の収入"

MAX_NAME = 40
MAX_ITEMS = 100

_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_HEADING = re.compile(r"#{1,6}\s")
_NEWLINE = re.compile(r"(\r\n|\n|\r)")
_TITLE = re.compile(r"<%\s*tp\.file\.title\s*%>")


class Lists(NamedTuple):
    expense: tuple[str, ...]
    payments: tuple[str, ...]
    income: tuple[str, ...]


DEFAULT_LISTS = Lists(
    expense=(
        "食費",
        "日用品",
        "交通",
        "学業",
        "書籍",
        "研究",
        "開発",
        "サーバ",
        "ガジェット",
        "サブスク",
        "医療",
        "衣服",
        "交際",
        "娯楽",
        "固定費",
        "その他",
    ),
    payments=("現金", "クレカ", "PayPay", "Suica", "銀行", "その他"),
    income=("アルバイト", "奨学金", "仕送り", "臨時収入", "返金", "売却", "ポイント", "その他"),
)


def _check_date(value: str) -> str:
    match = _DATE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError(f"date must be YYYY-MM-DD: {value!r}")
    year, month, day = (int(part) for part in match.groups())
    try:
        Date(year, month, day)
    except ValueError as error:
        raise ValueError(f"no such date: {value!r}") from error
    return value


def _is_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.strip() != ""
        and len(value) <= MAX_NAME
        and "[" not in value
        and "]" not in value
        and not any(unicodedata.category(char) == "Cc" for char in value)
    )


def _check_name(value: str, what: str) -> str:
    stripped = value.strip() if isinstance(value, str) else value
    if not _is_name(stripped):
        raise ValueError(f"bad {what}: {value!r}")
    return stripped


def _check_amount(amount: int) -> str:
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise ValueError(f"amount must be a positive int: {amount!r}")
    return str(amount)


def _clean_memo(memo: str) -> str:
    if not isinstance(memo, str):
        raise ValueError(f"memo must be text: {memo!r}")
    one_line = _NEWLINE.sub(" ", memo)
    return one_line.replace("[", "［").replace("]", "］").strip()


def monthly_path(date: str) -> str:
    """The monthly note that holds the given day."""
    _check_date(date)
    return f"01-MonthlyNote/{date[:4]}/{date[:7]}.md"


def expense_line(date: str, cat: str, pay: str, amount: int, memo: str = "") -> str:
    return (
        f"- [date:: {_check_date(date)}] [cat:: {_check_name(cat, 'category')}]"
        f" [pay:: {_check_name(pay, 'payment')}] [expense:: {_check_amount(amount)}]"
        f" [memo:: {_clean_memo(memo)}]"
    )


def income_line(date: str, cat: str, amount: int, memo: str = "") -> str:
    return (
        f"- [date:: {_check_date(date)}] [cat:: {_check_name(cat, 'category')}]"
        f" [income:: {_check_amount(amount)}] [memo:: {_clean_memo(memo)}]"
    )


def _split(text: str) -> list[list[str]]:
    """[content, line ending] pairs; the empty tail after a final line ending is not a line."""
    parts = _NEWLINE.split(text)
    lines = [[parts[i], parts[i + 1]] for i in range(0, len(parts) - 1, 2)]
    if parts[-1] != "":
        lines.append([parts[-1], ""])
    return lines


def _join(lines: list[list[str]]) -> str:
    return "".join(content + ending for content, ending in lines)


def _section(lines: list[list[str]], heading: str) -> tuple[int, int] | None:
    """(heading index, end index exclusive) of the first section under the heading."""
    for start, (content, _) in enumerate(lines):
        if content.strip() == heading:
            end = start + 1
            while end < len(lines) and not _HEADING.match(lines[end][0].lstrip()):
                end += 1
            return start, end
    return None


def add_line(text: str, heading: str, line: str) -> str:
    """Put the line at the end of the heading's section (or add the section at the end)."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = _split(text)
    section = _section(lines, heading)
    if section is None:
        rest = text.rstrip("\r\n")
        prefix = rest + newline + newline if rest else ""
        return prefix + heading + newline + line + newline
    start, end = section
    at = end
    while at > start + 1 and lines[at - 1][0].strip() == "":
        at -= 1
    new = [line, newline]
    if lines[at - 1][1] == "":
        # The line before is the last one and has no line ending: keep the text unterminated.
        lines[at - 1][1] = newline
        new[1] = ""
    lines.insert(at, new)
    return _join(lines)


def remove_line(text: str, heading: str, line: str) -> str | None:
    """Drop the last copy of the line in the heading's section; None if it is not there."""
    lines = _split(text)
    section = _section(lines, heading)
    if section is None:
        return None
    start, end = section
    for at in range(end - 1, start, -1):
        if lines[at][0] == line:
            if lines[at][1] == "" and at > 0:
                # It was the unterminated last line: the line before becomes the last one.
                lines[at - 1][1] = ""
            del lines[at]
            return _join(lines)
    return None


def _read_list(settings: dict, key: str) -> tuple[str, ...]:
    items = settings.get(key)
    if (
        not isinstance(items, list)
        or not 1 <= len(items) <= MAX_ITEMS
        or not all(_is_name(item) for item in items)
        or len(set(items)) != len(items)
    ):
        raise ValueError(f"settings {key} must be 1-{MAX_ITEMS} distinct names")
    return tuple(items)


def load_lists(settings_text: str | None) -> Lists:
    """The categories and payment methods from settings.json, or the defaults when it is absent."""
    if settings_text is None:
        return DEFAULT_LISTS
    try:
        settings = json.loads(settings_text)
    except ValueError as error:
        raise ValueError("settings is not JSON") from error
    if not isinstance(settings, dict):
        raise ValueError("settings is not a JSON object")
    return Lists(
        expense=_read_list(settings, "expense_categories"),
        payments=_read_list(settings, "payment_methods"),
        income=_read_list(settings, "income_categories"),
    )


def new_monthly_note(template: str, month: str) -> str:
    """The template with its title tags filled in with the month (YYYY-MM)."""
    if not isinstance(month, str) or _MONTH.fullmatch(month) is None:
        raise ValueError(f"month must be YYYY-MM: {month!r}")
    note = _TITLE.sub(month, template)
    if "<%" in note:
        raise ValueError("template has a tag other than tp.file.title")
    return note
