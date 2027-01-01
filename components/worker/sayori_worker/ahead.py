"""「Draft PRまで」: the owner says with the order itself that the change may go to GitHub.

The program reads it, from what the owner wrote and nothing else. It has to be the very last thing
they wrote, said plainly. Anything else only means that the owner is asked at the end, as for any
other task.
"""

import os
import re
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Config
from .inbox import Inbox, InboxError

GO = "go"
SWITCHED = "画面で「出す前に聞く」が選ばれました"
NOT_ASKED = "画面で、出す前に聞く方のままになっています"  # and never had the owner said otherwise
PRESSED = (SWITCHED, NOT_ASKED)
TOLD = "作業の途中に送った文に、出す前に見たい、または出さない、と読める所がありました"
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
    r"|やっぱ.{0,12}(?:確認|見|聞|やめ|待)"
    r"|レビュー|声を?(?:かけ|掛け)|[一ひ](?:言|こと|声)|手元(?:だけ|まで|に(?:置|残|留))"
    r"|みせて|とめて|いったん|(?:確認|チェック)\s?し?(?:たい|させて)|見たい|見ておきたい"
    r"|(?:まず|最初に|差分を?).{0,6}見る|承認制|終わったら.{0,4}(?:聞|見せ|確認さ)|[出だ]すか(?:は|を|どうか)"
    r"|ローカル(?:だけ|まで|に(?:置|残|留))|(?:こっち|こちら)で(?:出|や|見)|勝手に"
    r"|(?:^|[^いくま])ださない|出さんと"
    r"|(?<![a-z])(?:don.?t|do not|hold (?:on|off)|wait|stop)(?![a-z])"
)
# The same, when it is said of this very work: elsewhere it may be of anything.
HALT = re.compile(
    r"保留(?:$|[,にでしだ])|てから(?:にし|で(?:$|[,おすよ])|出|公開|$)"
    r"|(?:キャンセル|取り?消し|中止|中断|停止)"
    r"(?:$|,|だ|です|で(?:$|[,おすよ])|に?し?て(?:$|[,ねよおくほ])|に?(?:したい|しよう))"
    r"|(?:^|\n)[^\S\n]{0,3}(?:やっぱり?|それは?|もう)?[,\s]{0,3}"
    r"(?:やめ(?:て|る|よう|とこ)|ストップ|まだ早い|待った)[^\n]{0,6}(?:$|\n)"
    r"|まだ.{0,12}(?:ないで|なくて(?:いい|よい|良い|大丈夫|ok))"
    r"|(?<!を)ストップ(?:$|[,\sでしだ])|(?:ちょっと|少し)待っ|(?:^|[\s,])まって|止めと|待機(?:$|で)|ペンディング"
    r"|やっぱり?(?:なし|無し|ナシ)|作業[はを]?(?:やめ|止め|待)"
)
# A sentence about going out. With a condition in it, that condition may be for this order.
OUT = re.compile(
    r"出[すしせさ]|公開|push|プッシュ|github|(?<![a-z])pr(?![a-z])|プルリク|上げ|あげ"
    r"|draft|ドラフト|アップ(?!デート|グレード)|コミット|マージ|リモート"
)
NEVER = re.compile(
    r"だめ|ダメ|駄目|禁止|やめ|止め|不要|[い要]らない|無し|なし|ナシ|[すくう]な(?:$|[,よ])|まだ|早い|控え"
    r"|保留|ない(?:$|で|方|ほう|[,ねよ])|なくて|ずに|ストップ|(?<![a-z])ng(?![a-z])|見合わせ|延期|待と|置いと"
)
# Of what the work is about, not of the work: things a screen shows, and the like.
ABOUT = re.compile(
    r"(?:メッセージ|エラー|数字|文字|件数|余白|影|枠|線|色|札|通知|警告|画面|ログ|ボタン|アイコン|音)"
    r"[もをにがはへ]?(?:出[すしせさ]|上げ|あげ)"
    r"|見せ(?:方|かた)|順[にで]見せ|レビューの(?:指摘|コメント|対応)|[一ひ](?:言|こと)(?:足|添|書|入れ)"
    r"|(?:アニメーション|ポーリング|タイマー|更新|再生|点滅|音|動き|読み込み)を(?:止め|停止|中断)"
    r"|待って(?:い)?[るた]|プッシュ通知|pr(?:番号|一覧|の(?:説明|番号|一覧|題))"
)
# The owner wants an answer and no change. Said of this very work, in a clause that says nothing
# else: 「ゲストは見るだけにして」 is of what is built. What is missed is left to the model that
# reads the order.
SOFT = (
    r"(?:やっぱり?|やはり|今回|今日|今|まず|とりあえず|ひとまず|一応|勝手に|もう|まだ|ここ|これ|この件"
    r"|この(?:作業|件)|(?:作業\s?)?(?<!\d)\d{1,9}(?!\d)番?|作業|[はもで]|\s)*+"
)
LOOKS = r"(?:調べる|調査(?:する)?|確認(?:する)?|見る|報告(?:する)?|原因)"
# After it: nothing but how one asks. Anything else, and the clause is about another thing.
PLEASE = (
    r"(?:いい|良い|よい|十分|ok|大丈夫|構わない|かまわない|お願い|頼(?:む|みます)|よろしく"
    r"|しておいて|しと[いく]て|して|したい|しよう|留めて|とどめて|止めて|終わ(?:って|り|る)|教えて|知りたい|調べて|見て"
    r"|確認して|報告して|まとめて|します|ください|下さい|ほしい|欲しい|くれ|もら(?:って|えますか|えるかな)"
    r"|です|だ|ます|ので|から|[でにをねよ]|\s)*+"
)
HOLD = (
    r"(?:不要|い[らり](?:ない|ません)|要らない|まだ|後で|あとで|後回し|無し"
    r"|なし|やめ|待って|しない)"
)
LEAVE = (
    r"(?:(?:直さ|変え|触ら|さわら|いじら)(?:ない|なく|ず)"
    r"|(?:修正|変更)(?:は|を|も)?\s?(?:しない|しなく|せず|しません)"
    rf"|(?:修正|変更|直すの)は\s?{HOLD})"
)
ONLY = re.compile(
    rf"(?P<of>.*?){LOOKS}(?:(?:だけ|のみ)|(?:所|ところ)?まで){PLEASE}"
    rf"|(?:.*(?:調べて|調査して|確認して|見て))?{SOFT}(?:(?:コード|中身|何)(?:は|も|を)?)?{LEAVE}"
    rf"(?:て(?:も|は)?|に)?{PLEASE}"
)
BARE = re.compile(
    rf"{SOFT}(?:(?:原因を)?{LOOKS}(?:(?:だけ|のみ)|(?:所|ところ)?まで){PLEASE}"
    rf"|(?:(?:コード|中身|何)(?:は|も|を)?)?{LEAVE}(?:て(?:も|は)?|に)?{PLEASE})"
)
TOPIC = re.compile(r"は")  # 「一覧は見るだけにして」: what should be so, and not how far to go
# In another clause the owner asks for a change after all: then a model reads what is meant.
CHANGES = re.compile(
    r"(?:直し|足し|作っ|つくっ|変え|替え|消し|揃え|そろえ|移し|増やし|減らし|入れ|付け|つけ|外し|戻し|書い|追加し"
    r"|修正し|変更し|実装し|更新し|対応し|削除し|でき(?:る|ない)ように\s?し)て(?!(?:から)?(?:いい|良い|よい)か)"
)
# The same, for going out: a word on it anywhere is enough to ask.
NARROWS = re.compile(rf"{LOOKS}(?:(?:だけ|のみ)|(?:所|ところ)?まで)|{LEAVE}|修正しない|変更しない")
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


def _seen(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def stops(text: str) -> bool:
    """Whether the owner wants to see it first, or does not want it out, by what they write here
    of this work."""
    return bool(HALT.search(ABOUT.sub("…", _plain(_seen(text))))) or stops_all(text)


def stops_all(text: str) -> bool:
    """The same, so plainly that it may be of any work that goes on."""
    plain = ABOUT.sub("…", _plain(_seen(text)))
    return bool(STOP.search(plain)) or any(
        OUT.search(line) and (CONDITION.search(line) or NEVER.search(line))
        for line in plain.split("\n")
    )


CLAUSE_MAX = 80  # characters: a longer one says more than that


def _clauses(text: str) -> list[str]:
    own = _plain(_own(_seen(text)))
    return [c.strip() for c in re.split(r"[\n,]|(?<=[?])", own) if c.strip()]


def only(text: str) -> bool:
    """Whether the owner wants an answer and no change."""
    clauses = _clauses(text)
    found = [
        bool(m := len(c) <= CLAUSE_MAX and ONLY.fullmatch(c))
        and not (m["of"] and TOPIC.search(re.sub(rf"^{SOFT}", "", m["of"])))
        for c in clauses
    ]
    return any(found) and not any(
        CHANGES.search(c) for c, this in zip(clauses, found, strict=True) if not this
    )


def bare(text: str) -> bool:
    """Whether it says that and nothing else: then it is of the work that goes on."""
    clauses = _clauses(text)
    found = [bool(len(c) <= CLAUSE_MAX and BARE.fullmatch(c)) for c in clauses]
    return any(found) and all(
        this or re.fullmatch(SOFT, c) for c, this in zip(clauses, found, strict=True)
    )


def against(text: str) -> bool:
    return stops(text) or only(text)


def takes_back(text: str) -> bool:
    """The same for what is said while the work goes on, where a word on it is enough."""
    plain = _plain(text)
    return stops(text) or any(w.search(plain) for w in (OUT, DOUBT, NARROWS))


# Words that name the work itself.
WORK = re.compile(r"作業|github|(?<![a-z])pr(?![a-z])|プルリク|draft|ドラフト|出す前|公開")
OTHER_THINGS = re.compile(r"予定|タスク|メール|家計簿|カレンダー|買[いうっ]")


def stopped_by(text: str, going: dict[int, bool], ours: set[int]) -> set[int]:
    """Which of the tasks that go on a text said in the talk stops.

    `going`: those that may go ahead, and whether the owner pressed so on the screen. `ours`: those
    that were started from the talk.
    """
    if named := numbers(text) & {*going}:
        return named if against(text) else set()
    plain = _plain(_seen(text))
    if WORK.search(plain):
        return {*going} if against(text) else set()
    # It names no work. The owner pressed the switch of a task for a reason: that stays.
    clear = STOP.search(ABOUT.sub("…", plain)) or bare(text)
    if clear and not OTHER_THINGS.search(plain):
        return {n for n, pressed in going.items() if n in ours and not pressed}
    return set()


def numbers(text: str) -> set[int]:
    """The tasks a text names: 「作業 41」「41 は」."""
    found = re.findall(r"作業\s{0,2}(\d{1,9})|(?<![\d.])(\d{1,9})\s?番?[はのをも,]", _plain(text))
    return {int(a or b) for a, b in found}


def alone(text: str) -> bool:
    """Whether it is these words and nothing else: then they are for the message before."""
    return bool(ALONE.fullmatch(_plain(text).strip(" ,")))


def said(messages: list[str]) -> str | None:
    """`GO`, or why it does not count. None: the owner wrote nothing of the kind."""
    messages = [_seen(m) for m in messages]
    if not any(re.search(PHRASE, _plain(m)) for m in messages):
        return None
    own = _own(messages[-1])
    lines = [line.strip() for line in _plain(own).split("\n") if line.strip()] or [""]
    last = lines[-1].strip(" ,")
    # The last sentence is looked at below, by itself.
    others = [*messages[:-1], "\n".join(_plain(messages[-1]).split("\n")[:-1])]
    if any(STOP.search(_plain(m)) for m in messages) or any(map(stops, others)):
        return "出す前に見たい、または出さない、と読める所がありました"
    if any(map(only, messages)):
        return "調べるだけ、と読める所がありました"
    if LEFT.search(own) or len(own) > LONG or not CLAUSE.fullmatch(last):
        return "頼む文の最後に、それだけの文で書いた時に効きます"
    if CONDITION.search(last) or any(HANGS.search(line) for line in lines[-2:-1]):
        return "条件の付いた文でした"
    if OTHER.search(last):
        return "どの作業のことか、または誰かに聞くのか、読み切れませんでした"
    return GO


def _file(config: Config, task_id: int) -> Path:
    return config.task_dir(task_id) / "ahead"


def note(config: Config, task_id: int, verdict: str, at: str | None = None) -> None:
    """Keep it beside the task, where the worker cannot write.

    `at`: when the owner said it. What they say to the task later comes on top (`now`), and what
    they said before does not.
    """
    file = _file(config, task_id)
    file.parent.mkdir(parents=True, exist_ok=True)
    # A name of its own: the worker, the tick and the talk may write at the same moment.
    new = file.with_suffix(f".{uuid.uuid4().hex}")
    new.write_text(verdict, encoding="utf-8")
    if at is not None:
        said_at = datetime.fromisoformat(at).timestamp()
        os.utime(new, (said_at, said_at))
    new.replace(file)


def noted(config: Config, task_id: int) -> str | None:
    file = _file(config, task_id)
    return file.read_text(encoding="utf-8") if file.exists() else None


def now(config: Config, task: dict[str, Any]) -> str | None:
    """`GO`, or why it is asked, by all the owner said of the task until now. None: nothing."""
    return _said_last(config, task)[0]


def _said_last(config: Config, task: dict[str, Any]) -> tuple[str | None, str | None]:
    """What holds now, and when that was said to the task. None: it is as noted."""
    file, verdict, at = _file(config, task["id"]), noted(config, task["id"]), None
    since = file.stat().st_mtime if file.exists() else 0.0
    for said_here in task["worker"].get("texts") or []:
        if (
            said_here["withdrawn_at"]
            or datetime.fromisoformat(said_here["created_at"]).timestamp() <= since
        ):
            continue
        text, before = said_here["text"], verdict
        if text is None:
            verdict = (
                GO
                if said_here["ahead"]
                else NOT_ASKED
                if verdict in (None, NOT_ASKED)
                else SWITCHED
            )
        elif against(text):
            # Else it is asked anyway, or the switch says so more strongly.
            verdict = verdict if verdict in (None, *PRESSED) else TOLD
        elif said_here["via"] == "browser" and verdict not in PRESSED and said([text]) == GO:
            verdict = GO  # not from the talk: there a model chose the task it is for
        if verdict != before:
            at = said_here["created_at"]
    return verdict, at


def of(config: Config, inbox: Inbox, task_id: int) -> str | None:
    """`now`, read afresh."""
    task = next((t for t in inbox.active_tasks() if t["id"] == task_id), None)
    return noted(config, task_id) if task is None else now(config, task)


def show(config: Config, inbox: Inbox, task: dict[str, Any], until: str | None = None) -> None:
    """Tell the screen how the task ends, when it does not say so already.

    `until`: how far it may go, when that is known (`onward`). A report goes nowhere.
    """
    if "end" not in task["worker"]:
        return  # an inbox of the version before
    try:
        verdict, at = _said_last(config, task)
        if verdict not in (None, GO) and at is not None:
            # Here too, so that it holds when this host is put back to the version before.
            note(config, task["id"], verdict, at)
    except OSError:
        return  # the next look does it
    end, choice = task["worker"]["end"], config.hidden is not None
    ahead = choice and verdict == GO and until != "report"
    more = {}
    if until is not None and "until" in task["worker"]:  # else an inbox of the version before
        more = {"until": "pr" if ahead else until}
    now = {"ahead": ahead, "choice": choice} | more
    if end is None or any(end.get(k) != v for k, v in now.items()):
        try:
            inbox.set_end(task["id"], **now)
        except InboxError:
            pass  # only for the screen
