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
# The last sentence, whole. With anything else in it (「まで？」「までは」) it does not count, nor
# when it names what is meant (「作業 12 を…」): that may be another task than the one that starts.
THIS = r"今回は?|これ[はを]?|この(?:作業|変更|件)[はを]?|そのまま"
TAIL = (
    rf"[\s,]*{PHRASE}\s*"
    r"(?:で|を)?(?:お願い(?:します|したい)?|頼む|頼みます|よろしく|進め(?:て|る)|やって|作って|出して"
    r"|作成して|行って)?(?:ください|下さい|ほしい|欲しい|おいて|もらって|いい|良い|よい|ok|大丈夫)*"
    r"(?:です|ね|よ)*"
)
CLAUSE = re.compile(rf"(?:.*(?:て|んで|いで)|{THIS})?{TAIL}")
ALONE = re.compile(rf"(?:{THIS})?{TAIL}")
# Words of the owner that do not hold for every form of speech. They need not: what is found here by
# mistake only means that the owner is asked, so a word more costs little, and one less a lot.
# In the same sentence: it holds only if, or only when, something else does.
CONDITION = re.compile(
    r"[ただ]ら|[えけげせてねべめれ]ば|なら|場合|とき|次第|限り|まだ|てから|前に|[後時](?:に|で|は|,)"
    r"|[たの](?:後|あと|のち)|明日|あした|あさって|今夜|今晩|来週|今週|来月|[月火水木金土日]曜|\d時"
    r"|以降|後日"
)
# At the end of the sentence before it: 「テストが通ったら。Draft PRまで」.
HANGS = re.compile(
    r"(?:[ただ]ら|ば|なら|場合|とき|次第|限り|てから|[たの](?:後|あと|のち)|時)(?:に|で|は|だけ|のみ)*,?$"
)
# In the last sentence: the words are for another task, or somebody is asked first.
OTHER = re.compile(
    r"(?<!この)作業(?!役)|(?:さっき|先ほど|前|昨日|別|他|ほか|もう一つ|もう片方|次)の|どれ|どの"
    r"|相談|連絡|報告|共有|知らせ|教え|聞[いき]|書いてある|とある"
)
# Anywhere: the owner wants to see it first, or does not want it out.
STOP = re.compile(
    r"見せ|待って|目を通|(?:前|先)に.{0,6}(?:見|聞|確認|相談|連絡|知らせ|教え)"
    r"|(?:出さ|上げ|あげ|(?:公開|push|プッシュ)\s{0,3}(?:は|を)?\s{0,3}(?:し)?)(?:ない|なく|ず)"
    r"|(?:私|わたし|僕|ぼく|俺|自分)[にがも]|(?:見|読んで?|確認し|チェックし)て(?:もら|いただ)"
    r"|(?:確認|チェック|ok|オーケー|許可|承認|了承|了解|合図|返事)\s{0,3}[をがの]?\s{0,3}"
    r"(?:もら|いただ|出(?:た|し|る|す)|取|とっ|得|経|来|くれ)"
    r"|(?:確認|チェック).{0,3}(?:挟|入れ|済|終|する(?:$|[ねよか]))|見て(?:から|決)|[一1]旦|止めて"
    r"|やっぱ.{0,12}(?:確認|見|聞|やめ|待)|保留(?:$|[,にでしだ])"
    r"|(?:キャンセル|取り?消し|中止)(?:$|,|だ|です|で(?:$|[,おすよ])|に?し?て(?:$|[,ねよおくほ])|に?(?:したい|しよう))"
    r"|てから(?:にし|で(?:$|[,おすよ])|出|公開|$)|(?:^|\n)[^\S\n]{0,3}(?:やっぱり?|それは?|もう)?[,\s]{0,3}"
    r"(?:やめ(?:て|る|よう|とこ)|ストップ|まだ早い|待った)[^\n]{0,6}(?:$|\n)"
    r"|まだ.{0,12}(?:ないで|なくて(?:いい|よい|良い|大丈夫|ok))"
    r"|レビュー|声を?(?:かけ|掛け)|[一ひ](?:言|こと|声)|手元(?:だけ|まで|に(?:置|残|留))"
)
# A sentence about going out. With a condition in it, that condition may be for this order.
OUT = re.compile(
    r"出[すしせさ]|公開|push|プッシュ|github|(?<![a-z])pr(?![a-z])|プルリク|上げ|あげ"
    r"|draft|ドラフト"
)
NEVER = re.compile(
    r"だめ|ダメ|駄目|禁止|やめ|止め|不要|[い要]らない|無し|なし|[すくう]な(?:$|[,よ])|まだ|早い|控え"
    r"|保留|ない(?:で|方|ほう)|なくて"
)
# In an answer to the worker, or right after an order: each is enough.
DOUBT = re.compile(
    r"見て|見る|確認|やめ|止め|待[っつ]|保留|てから|だめ|ダメ|駄目|やっぱ|draft|ドラフト"
)
# What the owner may have taken from somewhere else. The innermost brackets first.
FENCED = re.compile(
    r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|<(\w+)[^>]*>.*?(?:</\1>|\Z)|^[^\S\n]*[>＞|｜][^\n]*",
    re.DOTALL | re.MULTILINE,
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


def stops(text: str) -> bool:
    """Whether the owner wants to see it first, or does not want it out, by what they write here."""
    plain = _plain("".join(c for c in text if unicodedata.category(c) != "Cf"))
    return bool(STOP.search(plain)) or any(
        OUT.search(line) and (CONDITION.search(line) or NEVER.search(line))
        for line in plain.split("\n")
    )


def takes_back(text: str) -> bool:
    """The same for what is said while the work goes on, where a word on it is enough."""
    plain = _plain(text)
    return stops(text) or bool(OUT.search(plain) or DOUBT.search(plain))


def alone(text: str) -> bool:
    """Whether it is these words and nothing else: then they are for the message before."""
    return bool(ALONE.fullmatch(_plain(text).strip(" ,")))


def said(messages: list[str]) -> str | None:
    """`GO`, or why it does not count. None: the owner wrote nothing of the kind."""
    messages = ["".join(c for c in m if unicodedata.category(c) != "Cf") for m in messages]
    if not any(re.search(PHRASE, _plain(m)) for m in messages):
        return None
    own = _own(messages[-1])
    lines = [line.strip() for line in _plain(own).split("\n") if line.strip()] or [""]
    last = lines[-1].strip(" ,")
    # The last sentence is looked at below, by itself.
    others = [*messages[:-1], "\n".join(_plain(messages[-1]).split("\n")[:-1])]
    if any(STOP.search(_plain(m)) for m in messages) or any(map(stops, others)):
        return "出す前に見たい、または出さない、と読める所がありました"
    if LEFT.search(own) or len(own) > LONG or not CLAUSE.fullmatch(last):
        return "頼む文の最後に、それだけの文で書いた時に効きます"
    if CONDITION.search(last) or any(HANGS.search(line) for line in lines[-2:-1]):
        return "条件の付いた文でした"
    if OTHER.search(last):
        return "どの作業のことか、または誰かに聞くのか、読み切れませんでした"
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
