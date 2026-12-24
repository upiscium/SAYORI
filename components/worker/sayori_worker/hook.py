"""Hook of the main session, for AskUserQuestion (before and after).

Before: a question with a number must be the one the program worded. After: the answer the owner
picked goes to the inbox as it is. The model neither words the question nor reports the answer.
"""

import json
import sys
from typing import Any

from . import present
from .config import ConfigError, load
from .inbox import Inbox, InboxError

ON_SCREEN = "受信箱の画面で答えてください。"


def _by_ask(tool_input: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    found: dict[int, list[dict[str, Any]]] = {}
    for q in tool_input.get("questions") or []:
        number = present.ask_id(q.get("question")) if isinstance(q, dict) else None
        if number is not None:
            found.setdefault(number, []).append(q)
    return found


def _tagged(tool_input: dict[str, Any]) -> bool:
    return any("[q:" in str(q) for q in tool_input.get("questions") or [])


def _matches(ask: dict[str, Any], shown: list[dict[str, Any]]) -> bool:
    expected = present.questions(ask)
    return expected is not None and present.same(shown, expected)


def before(inbox: Inbox, tool_input: dict[str, Any]) -> str | None:
    """Why the question must not be shown, or None."""
    asks = _by_ask(tool_input)
    if sum(map(len, asks.values())) != len(tool_input["questions"]):
        # Next to a question with a number, any other could explain it away or lose its answer.
        return "pending の返した questions だけを、そのまま渡してください。ほかの質問は別に。"
    if any(value for key, value in tool_input.items() if key not in ("questions", "metadata")):
        return "questions だけを渡してください。答えや補足を入れて出すことはできません。"
    for number, shown in asks.items():
        ask = inbox.get_ask(number)
        if ask["state"] not in ("needs_answer", "awaiting_go"):
            return f"質問 {number} は、もう答えが入っているか、閉じています。外してください。"
        if not _matches(ask, shown):
            return f"質問 {number} が pending の返した形と違います。そのまま渡してください。"
    return None


def after(inbox: Inbox, tool_input: dict[str, Any], given: dict[str, Any]) -> list[str]:
    """Store the answers. Returns one line for each ask."""
    lines = []
    for number, shown in _by_ask(tool_input).items():
        try:
            ask = inbox.get_ask(number)
            stored = present.answer(ask, given) if _matches(ask, shown) else None
            if stored is None:
                lines.append(f"質問 {number}：答えを記録していません。{ON_SCREEN}")
            elif not inbox.answer(number, stored):
                closed = inbox.get_ask(number)["state"] == "closed"
                why = "作業が終わっていたため" if closed else "先に別の場所で答えていたため"
                lines.append(f"質問 {number}：{why}、今の答えは使いません。")
            elif "allow" in stored:
                word = "許可" if stored["allow"] else "却下"
                lines.append(f"質問 {number}：{word}として記録しました。")
            else:
                lines.append(f"質問 {number}：答えを記録しました。")
        except InboxError:
            lines.append(f"質問 {number}：記録できていません。{ON_SCREEN}")
    return lines


def concerns(event: dict[str, Any]) -> bool:
    """The main session's own questions carry no number and are left alone."""
    return event.get("tool_name") == "AskUserQuestion" and _tagged(event.get("tool_input") or {})


def handle(inbox: Inbox, event: dict[str, Any]) -> dict[str, Any] | None:
    name, tool_input = event.get("hook_event_name"), event.get("tool_input") or {}
    out: dict[str, Any] = {"hookEventName": name}
    if name == "PreToolUse":
        try:
            reason = before(inbox, tool_input)
        except InboxError:
            reason = f"受信箱に届きません。{ON_SCREEN}"
        if reason is None:
            return None
        return {
            "hookSpecificOutput": out
            | {"permissionDecision": "deny", "permissionDecisionReason": reason}
        }
    if name != "PostToolUse":
        return None
    response = event.get("tool_response")
    given = response.get("answers") if isinstance(response, dict) else None
    text = "\n".join(after(inbox, tool_input, given if isinstance(given, dict) else {}))
    # The owner sees it too: a lost answer must not depend on the model saying so.
    return {"systemMessage": text, "hookSpecificOutput": out | {"additionalContext": text}}


def main() -> int:
    event: Any = None
    try:
        event = json.load(sys.stdin)
        if not concerns(event):
            return 0
        config = load()
        out = handle(Inbox(config.inbox_url, config.inbox_token), event)
    except Exception as exc:  # noqa: BLE001 — 2 stops the question, or shows this to the model
        kind = str(exc) if isinstance(exc, ConfigError) else type(exc).__name__
        text = f"答えを記録する hook が動きません（{kind}）。{ON_SCREEN}"
        if isinstance(event, dict) and event.get("hook_event_name") == "PostToolUse":
            # Too late to stop anything. 0, because the CLI reads this from no other code.
            more = {"hookEventName": "PostToolUse", "additionalContext": text}
            out = {"systemMessage": text, "hookSpecificOutput": more}
            print(json.dumps(out, ensure_ascii=False))
            return 0
        print(text, file=sys.stderr)
        return 2
    if out is not None:
        print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
