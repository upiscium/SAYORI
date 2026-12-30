"""「Draft PRまで」: the owner says with the order itself that the change may go to GitHub.

The program reads it, from what the owner wrote and nothing else. It has to be the very last thing
they wrote, said plainly. Anything else only means that the owner is asked at the end, as for any
other task.
"""

import re
import unicodedata
from pathlib import Path

from .config import Config

GO = "go"
PHRASE = r"(?:draft|ドラフト)\s*(?:pr|プルリク(?:エスト)?)\s*まで"
# The clause that says it, whole. With anything else in it (「まで？」「までは」) it does not count.
CLAUSE = re.compile(
    r"(?:.*(?:て|んで|いで|を)|今回は?|これは?|この(?:作業|変更|件)は?|そのまま)?"
    rf"\s*{PHRASE}\s*"
    r"(?:で|を)?(?:お願い(?:します|したい)?|頼む|頼みます|よろしく|進め(?:て|る)|やって|作って|出して"
    r"|作成して|行って)?(?:ください|下さい|ほしい|欲しい|おいて|もらって|いい|良い|よい|ok|大丈夫)*"
    r"(?:です|ね|よ)*"
)
# In the same sentence: it holds only if, or only when, something else does.
CONDITION = re.compile(
    r"[ただ]ら|[えけげせてねべめれ]ば|なら|場合|とき|次第|限り|まだ|てから|前に|[後時](?:に|で|は|,)"
    r"|明日|来週|以降|後日"
)
# Anywhere: the owner wants to see it first, or does not want it out.
STOP = re.compile(
    r"見せて|待って|(?:前|先)に.{0,6}(?:見|聞|確認|相談|連絡|知らせ|教え)"
    r"|(?:出さ|(?:公開|push|プッシュ)\s*(?:は|を)?\s*(?:し)?)(?:ない|なく|ず)"
)
# What the owner may have taken from somewhere else. The innermost brackets first.
FENCED = re.compile(
    r"```.*?(?:```|\Z)|<(\w+)[^>]*>.*?(?:</\1>|\Z)|^[^\S\n]*[>|][^\n]*", re.DOTALL | re.MULTILINE
)
QUOTED = re.compile(r"「[^「」]*」|『[^『』]*』|“[^“”]*”|\"[^\"]*\"|`[^`]*`")
LEFT = re.compile(r"[「」『』“”\"`]")  # a quote that does not close, or did not open here
LONG = 600  # characters: a longer text may well hold a pasted one


def _own(text: str) -> str:
    text, more = FENCED.sub("\n", text), 1
    while more:
        text, more = QUOTED.subn("…", text)
    return text


def _plain(text: str) -> str:
    # Before NFKC: a wide full stop must not become the dot of a file name.
    text = re.sub("[。．！]", "\n", text).replace("、", ",")
    text = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"[!.](?=\s|$)", "\n", text).strip()


def said(messages: list[str]) -> str | None:
    """`GO`, or why it does not count. None: the owner wrote nothing of the kind."""
    messages = ["".join(c for c in m if unicodedata.category(c) != "Cf") for m in messages]
    if not any(re.search(PHRASE, _plain(m)) for m in messages):
        return None
    if any(STOP.search(_plain(m)) for m in messages):
        return "出す前に見たい、または出さない、と読める所がありました"
    own = _own(messages[-1])
    last = _plain(own).split("\n")[-1].strip(" ,")
    if LEFT.search(own) or len(own) > LONG or not CLAUSE.fullmatch(last.split(",")[-1].strip()):
        return "頼む文の最後に、それだけの文で書いた時に効きます"
    if CONDITION.search(last):
        return "条件の付いた文でした"
    return GO


def _file(config: Config, task_id: int) -> Path:
    return config.task_dir(task_id) / "ahead"


def note(config: Config, task_id: int, verdict: str) -> None:
    """Keep it beside the task, where the worker cannot write."""
    file = _file(config, task_id)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(verdict, encoding="utf-8")


def noted(config: Config, task_id: int) -> str | None:
    file = _file(config, task_id)
    return file.read_text(encoding="utf-8") if file.exists() else None
