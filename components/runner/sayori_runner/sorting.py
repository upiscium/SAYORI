"""Is a request a task (Obsidian) or an event (the calendar)? What can be told without a model.

The owner's 「牛乳を買うって覚えといて」 was once asked for a date and then put in the calendar.
So a request that is surely about tasks gets no calendar tools at all, and the plainest form
of adding one needs no model. Whatever is not sure is left to the model (ask.PROMPT).
"""

import re
import unicodedata
from collections.abc import Sequence

_TASK = re.compile(
    r"覚え(?:と|てお)|おぼえ(?:と|てお)|忘れないように|わすれないように|やること|タスク|todo",
    re.IGNORECASE,
)
# A time of day, a meeting or a booking: may be an event.
_EVENT = re.compile(
    r"予定|カレンダー|会議|打ち?合わ?せ|ミーティング|面談|面接|予約|約束|待ち合わせ|集合|飲み会"
    r"|授業|講義|ゼミ|診察|病院|歯医者|[とに]会う|正午|午前|午後"
    r"|[朝昼夜夕][0-9]|夕方[0-9]|[0-9]\s*(?:am|pm)(?![a-z])"
    r"|[0-9一二三四五六七八九十]+時(?!間)|[0-9]{1,2}:[0-9]{2}",
    re.IGNORECASE,
)
_LEDGER = re.compile(r"[0-9十百千万]\s*円|[¥￥\\$]\s*[0-9]|家計簿|支出|収入")

# 「〇〇を買うって覚えといて」 and nothing else: a verb in its plain form, then the asking.
_ADD = re.compile(
    r"\s*(?P<title>\S[^\n、。,.!！?？]*[うくぐすつぬぶむる])(?:って|と)(?:覚え|おぼえ)"
    r"(?:といて|ておいて|とって)(?:ね|ください|くれ|ほしい|欲しい)?[\s。．.!！]*"
)
# Anything that may be a date is read by the model. So is what is not about doing something.
_WHEN = re.compile(
    r"\d|[一二三四五六七八九十]+[日月週]|今日|きょう|明日|あした|あす|あさって|明後日|今週|今月|今年"
    r"|来|週末|月末|年末|年始|年内|年明け|曜|まで|以内|前|後|朝|昼|夜|夕方|毎|から"
)
_NOT_AN_ACT = re.compile(r"(?:てい|で(?:い)?|て)る$|である$")
MAX_TITLE = 60


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def surely_tasks(said: Sequence[str]) -> bool:
    """Is all the owner wrote on this request about tasks, with nothing of an event or of
    money in it? A later 「明日で」 keeps what the first text was."""
    texts = [_plain(text) for text in said]
    return any(_TASK.search(t) for t in texts) and not any(
        _EVENT.search(t) or _LEDGER.search(t) for t in texts
    )


def plain_add(text: str) -> str | None:
    """The title, when this only asks to remember one thing to do, with no date in it."""
    match = _ADD.fullmatch(text)
    if match is None or not surely_tasks([text]):
        return None
    title = match["title"].strip()
    if len(title) > MAX_TITLE or _WHEN.search(title) or _NOT_AN_ACT.search(title):
        return None
    return title
