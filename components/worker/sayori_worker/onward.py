"""How far a task may go by itself, and whether its worker goes on once it has answered
(docs/worker/DESIGN.md, 3.9).

The purpose is the first line of the task. How far it may go is one of three: a report, the change
on this host, or the Draft PR. The third is `ahead`'s; this is about the other two. A worker that
ends with something left for the purpose is told to go on, in the same session, within limits. It
is the program that decides, never the worker, and nothing leaves this host by it.
"""

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import ahead, workspace
from .config import Config
from .inbox import Inbox, InboxError
from .workspace import WorkspaceError

REPORT, CHANGE, PR = "report", "change", "pr"

MUST_ASK = """  - 目的や終わりの条件が変わる。頼まれていない物を足す。試験の合格の線を変える
  - 見た目や操作が変わるのに、見本をまだ見せていない
  - 公開、送信、merge、本番やほかのホストへの操作、消すこと
  - 鍵、データの形、確認や許可の仕組み、方針と設計の文書だけの変更
  - 本物のモデルでの試験など、利用枠や GPU を多く使う
  - 本人の答えで、作る物が変わる"""
WORDS = {
    REPORT: "任された範囲は、調べて報告するまでです。直さないでください"
    "（確かめるために変えた所は、元に戻す）。直し方の案は、next に書いてください。",
    CHANGE: "任された範囲は、頼まれた目的が済むまでです。調べる・直す・試験するを、"
    "この作業場所の中で行ってください。\n"
    "- 調べる頼みなら、原因が分かった所で、直す前にいったん欄に答え、目的のために残ることを"
    " next に書いてください。プログラムが見て、続けてよければ、続けるよう伝えます。\n"
    "- 直す頼みなら、済むまで進めてください。\n"
    "- next には、目的を済ませるのに要ることだけを書いてください。ほかに見つけたことは found に。"
    "次に当たることは、始めずに、next の ask に理由を書いてください。\n" + MUST_ASK,
}
NARROWED = (
    "任された範囲が、調べて報告するまでに変わりました。ここから先は直さず、報告をまとめて終わってください。"
    "これまでの変更は、戻さずに、そのまま残してください。残っていることは、next に書いてください。"
)
DECIDE = (
    "どちらでもよい点は、決めて進め、summary に書いてください。"
    "本人の答えで作るものが変わる点だけを、まとめて 1 回、AskUserQuestion で聞いてください。"
)
FIELDS = {
    "next": {
        "type": "array",
        "description": "目的を済ませるのに、まだ要ること。無ければ空の一覧",
        "items": {
            "type": "object",
            "properties": {
                "what": {"type": "string", "description": "すること（1 つに 1 文）"},
                "ask": {
                    "type": "string",
                    "description": "先に本人に聞く理由。聞かずに進めてよければ空",
                },
            },
            "required": ["what", "ask"],
            "additionalProperties": False,
        },
    },
    "found": {
        "type": "array",
        "description": "目的とは別に見つけたこと。無ければ空の一覧",
        "items": {"type": "string"},
    },
}
GO_ON = """続けてください。目的のために残っていることのうち、次を進めてください。

{what}

{last}終わったら、決まった欄の全部に、もう一度答えてください。
summary には、この作業で最初からしたことの全部を書いてください。前の答えは、本人に届きません。"""
LAST = "続けられるのは、これが最後です。"
WENT, LEFT = "聞かずに続けたこと", "残り"
LINE_MAX, LINES_MAX = 300, 20  # characters, and how many of a kind are kept


def first(texts: list[str], read: str | None, goes: str | None) -> str | None:
    """How far a new task may go. `read`: as a model read it. `goes`: what `ahead` made of it.

    The owner's plain words hold over the model's reading.
    """
    if goes == ahead.GO:
        return CHANGE
    if any(map(ahead.only, texts)):
        return REPORT
    return read if read in (REPORT, CHANGE) else None


# --- what holds now


def _file(config: Config, task_id: int) -> Any:
    return config.task_dir(task_id) / "until"


def note(config: Config, task_id: int, until: str, at: str) -> None:
    """Keep it beside the task, where the worker cannot write. `at`: when the owner said it."""
    file = _file(config, task_id)
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_suffix(f".{uuid.uuid4().hex}")
    new.write_text(until, encoding="utf-8")
    said_at = datetime.fromisoformat(at).timestamp()
    os.utime(new, (said_at, said_at))
    new.replace(file)


def narrows(ask: dict[str, Any]) -> bool:
    """Whether the owner said so in an answer to the worker, or with a refusal."""
    answer = ask["worker"].get("answer") or {}
    texts = [answer.get("reason") or "", *(answer.get("answers") or {}).values()]
    return any(ahead.only(str(t)) for t in texts)


def narrow(config: Config, task_id: int) -> None:
    """The owner said so just now, elsewhere than in a text to the task: only an answer, no change.

    It holds for a task that may go further. One without such a thing has nothing to narrow."""
    if noted(config, task_id) not in (None, REPORT):
        note(config, task_id, REPORT, datetime.now(UTC).isoformat())


def noted(config: Config, task_id: int) -> str | None:
    """None: the task has no such thing. It ends with its first answer, as ever."""
    file = _file(config, task_id)
    if config.onward is None or not file.exists():
        return None
    return file.read_text(encoding="utf-8")


def _said_last(config: Config, task: dict[str, Any]) -> tuple[str | None, str | None]:
    """What holds by all the owner said of the task until now, and when that was said."""
    until, at = noted(config, task["id"]), None
    if until is None:
        return None, None
    since = _file(config, task["id"]).stat().st_mtime
    for said in task["worker"].get("texts") or []:
        if said["withdrawn_at"] or datetime.fromisoformat(said["created_at"]).timestamp() <= since:
            continue
        before, text = until, said["text"]
        if text is None:
            until = REPORT if said.get("until") == REPORT else CHANGE
        elif ahead.only(text):
            until = REPORT
        elif said["via"] == "browser" and ahead.said([text]) == ahead.GO:
            until = CHANGE
        if until != before:
            at = said["created_at"]
    return until, at


def of(config: Config, inbox: Inbox, task_id: int) -> str | None:
    """The same, read afresh. When the inbox does not answer: what was known last."""
    try:
        task = next((t for t in inbox.active_tasks() if t["id"] == task_id), None)
    except InboxError:
        task = None
    return noted(config, task_id) if task is None else _keep(config, task)


def _keep(config: Config, task: dict[str, Any]) -> str | None:
    """What holds now, kept for the breaks of the worker, which do not ask the inbox."""
    until, at = _said_last(config, task)
    if until is not None and at is not None:
        try:
            note(config, task["id"], until, at)
        except OSError:
            pass  # the next look does it
    return until


def show(config: Config, inbox: Inbox, task: dict[str, Any]) -> None:
    """Keep what the owner said since, and tell the screen how the task ends."""
    until = None
    try:
        until = _keep(config, task)
    except OSError:
        pass  # the next look does it
    ahead.show(config, inbox, task, until)


# --- going on


@dataclass
class State:
    """What is kept of a task over all its runs."""

    steps: list[dict[str, Any]] = field(default_factory=list)  # {report, next}: it went on after it
    seconds: float = 0.0  # its workers ran
    tree: str = ""  # of the files, when it was last told to go on
    told: str = ""  # how far it may go, as the worker knows it
    left: list[str] = field(default_factory=list)  # at the end
    why: str = ""  # it did not go on with what is left
    found: list[str] = field(default_factory=list)

    @property
    def went(self) -> list[str]:
        return [what for step in self.steps for what in step["next"]]


def load(config: Config, task_id: int) -> State:
    file = config.task_dir(task_id) / "onward.json"
    try:
        return State(**json.loads(file.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return State()


def _line(text: Any) -> str:
    plain = " ".join(str(text).split())
    return plain if len(plain) <= LINE_MAX else plain[: LINE_MAX - 1] + "…"


def _lines(values: Any) -> list[str]:
    given = values if isinstance(values, list) else []
    return [line for v in given[:LINES_MAX] if (line := _line(v))]


def _bullets(title: str, lines: list[str]) -> str:
    return f"{title}：\n" + "\n".join(f"- {line}" for line in lines) if lines else ""


class Onward:
    """Whether one task goes on. Made for each run of its worker."""

    def __init__(self, config: Config, inbox: Inbox, task_id: int) -> None:
        self.config, self.inbox, self.task_id = config, inbox, task_id
        self.state = load(config, task_id)
        self.used: float | None = None  # of the plan of five hours, as Claude said it last
        self._since = time.monotonic()

    def save(self) -> None:
        now = time.monotonic()
        self.state.seconds += now - self._since
        self._since = now
        file = self.config.task_dir(self.task_id) / "onward.json"
        new = file.with_suffix(".new")
        new.write_text(json.dumps(asdict(self.state), ensure_ascii=False), encoding="utf-8")
        new.replace(file)

    def words(self, until: str) -> str:
        self.state.told = until
        self.save()
        return WORDS[until]

    def changed(self) -> str:
        """For a break: what the worker must hear when the owner changed how far it may go."""
        until = noted(self.config, self.task_id)
        if until is None or until == self.state.told:
            return ""
        words = self.words(until)
        return NARROWED if until == REPORT else words

    def _why_not(self, until: str | None, what: list[str]) -> str:
        """Why it ends here with this left. Empty: it goes on."""
        limits, state = self.config.onward, self.state
        if limits is None or until != CHANGE:
            return "調べるだけの作業"
        if len(state.steps) >= limits.times:
            return f"続けるのは {limits.times} 回まで"
        if state.seconds + time.monotonic() - self._since > limits.minutes * 60:
            return f"動いた時間が {limits.minutes} 分を超えた"
        if self.used is not None and self.used >= limits.used:
            return f"5 時間の利用枠を {int(limits.used * 100)}% 以上使っている"
        if {*what} <= {*state.went}:
            return "同じ残りが 2 度出た"
        return ""

    def after(self, answer: dict[str, Any], report: str, why: str = "") -> str | None:
        """The worker answered, and nothing else keeps it. What it is told, or None: it ends.

        `why`: it ends anyway, for this.
        """
        until = of(self.config, self.inbox, self.task_id)
        state, next_ = self.state, answer.get("next")
        items = [n for n in next_ if isinstance(n, dict)] if isinstance(next_, list) else []
        free = _lines([n.get("what", "") for n in items if not str(n.get("ask") or "").strip()])
        asks = [
            _line(f"{n.get('what', '')}（先に聞くこと：{n['ask']}）")
            for n in items[:LINES_MAX]
            if str(n.get("ask") or "").strip()
        ]
        why = (why or self._why_not(until, free)) if free else ""
        tree = ""
        if free and not why:
            try:
                tree = workspace.snapshot(self.config, self.task_id)
            except WorkspaceError:
                why = "作業場所の様子を確かめられなかった"  # the commit says what is wrong
            if state.steps and tree == state.tree:
                why = why or "前の回で何も変わらなかった"
        if free and not why:
            state.steps.append({"report": report, "next": free})
            state.tree, state.left, state.why, state.found = tree, [], "", []
            self.save()
            try:
                self.inbox.step(self.task_id, report, free)
            except InboxError:
                pass  # only for the screen: the end names it as well
            limits = self.config.onward
            last = LAST if limits is not None and len(state.steps) >= limits.times else ""
            told = GO_ON.format(what="\n".join(f"- {w}" for w in free), last=last)
            # The owner let it go further just now, and the worker has not heard of it.
            return told if state.told == CHANGE else f"{self.words(CHANGE)}\n\n{told}"
        state.left, state.why, state.found = free + asks, why, _lines(answer.get("found"))
        self.save()
        return None


TEXT_MAX = 20_000  # characters, of a result


def fit(head: str, report: str, tail: str) -> str:
    """One text. A report that is too long is cut itself, and not what comes after it."""
    left = TEXT_MAX - len(head) - len(tail) - 40
    if len(report) > left:
        report = f"{report[:left]}\n（長いため、ここまで）"
    return "\n\n".join(part for part in (head, report, tail) if part)


def lost(config: Config, task_id: int) -> str:
    """For a task whose worker broke off: what it had reported before it went on by itself."""
    steps = load(config, task_id).steps
    if not steps:
        return ""
    return (
        "\n聞かずに続けている所でした。そこまでの変更は、作業用のフォルダに残っています"
        f"（「続きを頼む」で、その上から始められます）。\n\nその前の報告：\n\n{steps[-1]['report']}"
    )


def around(state: State) -> tuple[str, str]:
    """What the owner reads before and after the report. It is not in what goes to GitHub."""
    title = f"{LEFT}（続けていません：{state.why}）" if state.why else LEFT
    tail = [_bullets(title, state.left), _bullets("別に見つけたこと", state.found)]
    return _bullets(WENT, state.went), "\n\n".join(t for t in tail if t)
