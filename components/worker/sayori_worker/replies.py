"""One answer of Claude as the replies in it (docs/talk/DESIGN.md, section 5.2).

Claude begins each reply with a mark that says which message it answers and which topic it is of.
The program takes the mark away and hands both to the inbox. A mark that is missing stops nothing:
the inbox goes on with the topic before, and counts it.
"""

import re
from dataclasses import dataclass, field
from typing import Any

TOPIC_MAX = 40  # inbox-api takes no longer one
EMPTY = "（返事の文がありませんでした）"

RULES = f"""返事は、必ず印 〔文の番号｜話題〕 から書き始めます。例：〔1｜SAYORI の画面〕直しました。
- 印は行の始めに書く。画面では話題の札になり、文としては出ない。道具を使う前に書く短い文にも付ける。
- 番号は、本人の文に付いた 〔文1〕 の番号。同じ話の文が 2 つなら 〔1、2｜話題〕 と書いて、1 つの返事にする。
- 話題の違うことを 1 度に聞かれたら、印を分けて、話題ごとに別の返事を書く。1 つの文の中に 2 つの話があるときも同じ。
- 話題の名前は、前からある話なら、これまでの印か、<引き継ぎ> にある名前を、1 字も変えずに使う。無ければ、本人の言葉から短く作る（{TOPIC_MAX} 字まで）。1 回で済む用事や雑談にも、「買い物」「雑談」のような広い名前を付ける。
- 本人が話題を直したと書かれていたら、その後は直した名前を使う。"""

# As Claude is told to write it, and the ways it may well be written instead: with the 「文」 that
# stands in the marks of the owner's messages, and as an item, a heading or in bold.
NUMBER = r"文?\s*\d{1,3}"
INSIDE = rf"({NUMBER}(?:\s*[、，,・]\s*{NUMBER})*)\s*[｜|]([^〔〕\n]*)"
BEFORE = r"^[ \t\u3000]*(?:[-#>]+[ \t]+)?\**"
MARK = re.compile(rf"{BEFORE}〔\s*{INSIDE}〕\**[ \t\u3000]*", re.MULTILINE)
# The last line, when it may still become a mark.
BEGUN = re.compile(rf"{BEFORE}(?:〔[^〕\n]*)?\Z", re.MULTILINE)


@dataclass
class Reply:
    text: str
    topic: str | None = None
    numbers: list[int] = field(default_factory=list)  # of the messages it answers
    until: int = 0  # how many things the turn had started when it was written
    did: list[int] = field(default_factory=list)  # those it tells of


def _mark(numbers: str, topic: str) -> tuple[list[int], str | None]:
    name = " ".join(topic.split())[:TOPIC_MAX].strip()
    return [int(n) for n in re.findall(r"\d+", numbers)], name or None


def told(mark: Any) -> tuple[list[int], str | None]:
    """The mark Claude gave to a tool: of the reply that will tell of what it starts."""
    text = str(mark).strip().strip("〔〕")
    found = re.fullmatch(INSIDE, text) or re.fullmatch(rf"({NUMBER})()", text)
    return _mark(found[1], found[2]) if found else ([], None)


def shown(text: str) -> str:
    """What the owner may see of an answer that is still being written."""
    return MARK.sub("", BEGUN.sub("", text)).strip()


def split(said: list[tuple[str, int]]) -> list[Reply]:
    """`said`: each piece Claude wrote, and how many things the turn had started before it.

    What comes without a mark after a reply (after a tool, mostly) goes on with that reply, and
    what comes before the first mark belongs to the first reply.
    """
    out: list[Reply] = []
    for piece, started in said:
        at = 0
        for mark in [*MARK.finditer(piece), None]:
            if text := piece[at : mark.start() if mark else None].strip():
                if not out:
                    out.append(Reply(""))
                out[-1].text = f"{out[-1].text}\n\n{text}".strip()
                out[-1].until = started
            if mark is None:
                break
            at = mark.end()
            numbers, topic = _mark(mark[1], mark[2])
            if out and (out[-1].numbers, out[-1].topic) in ((numbers, topic), ([], None)):
                out[-1].numbers, out[-1].topic = numbers, topic
            else:
                out.append(Reply("", topic, numbers, started))
    return [r for r in out if r.text]


def place(replies: list[Reply], began: list[tuple[list[int], str | None]]) -> None:
    """Which reply tells of each thing the turn started. `began`: the mark Claude gave with each.
    Of the replies that fit it best, the first that was written after it, or the last."""
    for n, (numbers, topic) in enumerate(began, 1):
        fits = [
            2 * bool({*numbers} & {*r.numbers}) + (topic is not None and topic == r.topic)
            for r in replies
        ]
        mine = [r for r, fit in zip(replies, fits, strict=True) if fit == max(fits)]
        next((r for r in mine if r.until >= n), mine[-1]).did.append(n)


def numbered(texts: list[str], first: int = 1) -> str:
    return "\n\n".join(f"〔文{n}〕\n{text}" for n, text in enumerate(texts, first))


def fixed(given: list[dict[str, Any]]) -> str:
    """What the owner put right on the screen since the last turn."""

    def line(text: str) -> str:
        return " ".join(text.split())

    lines = []
    for f in given:
        was = f"「{f['was']}」ではなく" if f["was"] else ""
        note = ""
        if old := f["note"]:
            what = f"今：{line(old['now'])} ／ 次：{line(old['next']) or 'なし'}"
            note = (
                f"前の話題に書いた覚え書きは取り消した。要れば「{f['now']}」に書き直す（{what}）。"
            )
        lines.append(f"- 返事「{line(f['reply'])[:30]}…」は、{was}「{f['now']}」。{note}")
    return "（本人が、画面で話題を直しました）\n" + "\n".join(lines) + "\n\n" if lines else ""
