"""How an ask is put to the owner in the main session, and how the answer is read back.

The program words the question, not the model: the hook compares what was shown with this.
"""

import re
from typing import Any

ALLOW, REFUSE = "許可する", "却下する"
MAX_TEXT = 2000  # a longer one is answered on the inbox screen
MAX_LINES = 30  # so that no line is far below the buttons
MAX_QUESTIONS = 4  # what AskUserQuestion takes in one call
TAG = re.compile(r"^\[q:(\d{1,18})-(\d)\]")


def questions(ask: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The questions for AskUserQuestion, or None when only the inbox screen can show the ask."""
    worker = ask["worker"]
    where = f"（{worker['project']}：{worker['task_title']}）"
    if worker["tool"] == "AskUserQuestion":
        shown = []
        for n, q in enumerate(worker["input"]["questions"], 1):
            options = [
                {"label": o["label"], "description": o.get("description") or o["label"]}
                for o in q.get("options") or []
            ]
            shown.append(
                {
                    "question": f"[q:{ask['id']}-{n}]{where}{q['question']}",
                    "header": (q.get("header") or "質問")[:12],
                    "multiSelect": q.get("multiSelect") is True,
                    "options": options,
                }
            )
    else:
        head = f"[q:{ask['id']}-1]{where}次の操作を許可しますか（{worker['tool']}）"
        text = f"{head}\n\n{worker['shown']}"
        once = "この内容で 1 回だけ実行する"
        if worker["tool"].endswith("__check_later") and "command" in worker["input"]:
            once = "この作業の確認のたびに、同じ内容で動かす"
        options = [
            {"label": ALLOW, "description": once},
            {"label": REFUSE, "description": "実行させない（自由に書くと、却下の理由になる）"},
        ]
        shown = [{"question": text, "header": "許可", "multiSelect": False, "options": options}]
    previews = any(
        o.get("preview") for q in worker["input"].get("questions", []) for o in q.get("options", [])
    )
    fits = (
        len(shown) <= MAX_QUESTIONS
        and not previews
        and all(
            len(q["question"]) <= MAX_TEXT
            and q["question"].count("\n") <= MAX_LINES
            and 2 <= len(q["options"]) <= 4
            for q in shown
        )
    )
    return shown if fits else None


def batches(asks: list[list[dict[str, Any]]]) -> list[list[dict[str, Any]]]:
    """Group the questions into calls of AskUserQuestion. One ask is never split."""
    calls: list[list[dict[str, Any]]] = []
    for ask in asks:
        if calls and len(calls[-1]) + len(ask) <= MAX_QUESTIONS:
            calls[-1].extend(ask)
        else:
            calls.append(list(ask))
    return calls


def ask_id(question: Any) -> int | None:
    match = TAG.match(question) if isinstance(question, str) else None
    return int(match[1]) if match else None


def same(shown: list[dict[str, Any]], expected: list[dict[str, Any]]) -> bool:
    """Whether the owner saw exactly this, with nothing put next to it."""

    def plain(value: Any) -> Any:
        """Without the keys that were left empty."""
        if isinstance(value, dict):
            return {k: plain(v) for k, v in value.items() if v not in (None, "", False)}
        return [plain(v) for v in value] if isinstance(value, list) else value

    return plain(shown) == plain(expected)


def answer(ask: dict[str, Any], given: dict[str, Any]) -> dict[str, Any] | None:
    """What inbox-api stores, or None when a question was left without an answer."""
    shown = questions(ask) or []
    texts = [given.get(q["question"]) for q in shown]
    if not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
        return None
    if ask["worker"]["tool"] == "AskUserQuestion":
        asked = [q["question"] for q in ask["worker"]["input"]["questions"]]
        return {"answers": dict(zip(asked, texts, strict=True))}
    if texts[0] == ALLOW:
        return {"allow": True}
    # Only the option itself allows. Free text is a refusal with that reason.
    return {"allow": False} if texts[0] == REFUSE else {"allow": False, "reason": texts[0]}
