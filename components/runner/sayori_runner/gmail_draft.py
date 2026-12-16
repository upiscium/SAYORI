"""After GO: put the approved text into Gmail as a reply draft (docs/reply/DESIGN.md, 7).

Nothing is sent. The model (Haiku) gets two tools: reading the thread and creating a draft.
It is not trusted to have done it right: the stream shows the real `create_draft` call, and
that call must carry exactly the approved text, to the sender of a message that Gmail itself
returned for this thread, and nothing more.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import claude_cli
from .claude_cli import ClaudeError

MODEL = "haiku"
GET_THREAD = "mcp__claude_ai_Gmail__get_thread"
CREATE_DRAFT = "mcp__claude_ai_Gmail__create_draft"
TOOLS = (GET_THREAD, CREATE_DRAFT)
THREAD_ID = re.compile(r"[0-9a-f]{8,32}")
FORBIDDEN = ("cc", "bcc", "attachments", "htmlBody")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["created"],
    "properties": {"created": {"type": "boolean"}},
}

PROMPT = """\
次の手順だけを行ってください。ほかのことはしないでください。

1. Gmail の get_thread を、threadId「{thread_id}」、messageFormat「MINIMAL」で呼ぶ。
2. スレッドのメッセージのうち、自分が送っただけのもの（labelIds に "SENT" があり、"INBOX" が無いもの）\
を除いた、最後のメッセージ（最後の受信メール）を選ぶ。
3. Gmail の create_draft を、1 回だけ、次の引数で呼ぶ：
   - replyToMessageId：選んだメッセージの id
   - to：選んだメッセージの sender のメールアドレス 1 つだけ
   - subject：選んだメッセージの subject。「Re:」で始まっていなければ、先頭に「Re: 」を付ける
   - body：下の「本文」を、1 文字も変えずにそのまま
   - includeSignature：true
   - cc・bcc・attachments・htmlBody は指定しない
4. 作れたら created を true、作れなかったら false にして返す。

本文は、すでに本人が承認したものです。直したり、足したり、削ったりしないでください。

本文：
{body}
"""


class PlaceError(Exception):
    """`created` tells whether a draft may now exist in Gmail (so the owner must look)."""

    def __init__(self, kind: str, *, created: bool) -> None:
        super().__init__(kind)
        self.kind = kind
        self.created = created


@dataclass(frozen=True)
class Placed:
    view_url: str | None
    usage: dict[str, Any]


def place(thread_id: str, body: str, *, env: Mapping[str, str]) -> Placed:
    if THREAD_ID.fullmatch(thread_id) is None:
        raise PlaceError("bad thread id", created=False)
    prompt = PROMPT.format(thread_id=thread_id, body=body)
    try:
        session = claude_cli.run(prompt, model=MODEL, tools=TOOLS, schema=SCHEMA, env=env)
    except ClaudeError as error:
        # The run did not come back in a readable way: a draft may or may not exist.
        unknown = error.kind in ("timeout", "claude failed", "output is not json")
        raise PlaceError(error.kind, created=unknown) from error
    return check(session, thread_id, body)


def check(session: claude_cli.Session, thread_id: str, body: str) -> Placed:
    """Compare the real `create_draft` call with what was approved and with Gmail's own data."""
    drafts = session.calls(CREATE_DRAFT)
    created = any(not call.is_error for call in drafts)
    if not drafts:
        raise PlaceError("draft was not created", created=False)
    if len(drafts) != 1:
        raise PlaceError("more than one draft call", created=created)
    call = drafts[0]
    if call.is_error:
        raise PlaceError("draft was not created", created=False)

    target = _last_received(session, thread_id)
    if target is None:
        raise PlaceError("thread was not read", created=True)
    given = call.input
    if given.get("body") != body:
        raise PlaceError("draft text differs from the approved text", created=True)
    if given.get("replyToMessageId") != target["id"] or given.get("to") != [target["sender"]]:
        raise PlaceError("draft is not a reply to the sender", created=True)
    if any(given.get(name) for name in FORBIDDEN):
        raise PlaceError("draft has extra recipients or content", created=True)
    if given.get("subject") != reply_subject(target["subject"]):
        raise PlaceError("draft subject differs", created=True)
    if given.get("includeSignature") is not True:
        raise PlaceError("draft has no signature setting", created=True)
    return Placed(view_url=_view_url(call.result), usage=session.usage)


def reply_subject(subject: str) -> str:
    return subject if re.match(r"(?i)re\s*:", subject) else f"Re: {subject}"


def _last_received(session: claude_cli.Session, thread_id: str) -> dict[str, str] | None:
    """The last message of the thread that is not the owner's own, from Gmail's own answer."""
    for call in reversed(session.succeeded(GET_THREAD)):
        if call.input.get("threadId") != thread_id:
            continue
        try:
            data = json.loads(call.result or "")
        except ValueError:
            continue
        messages = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(messages, list) or data.get("id") != thread_id:
            continue
        for message in reversed(messages):
            if not isinstance(message, dict):
                continue
            labels = message.get("labelIds")
            # The owner's own reply is SENT only. Mail the owner sent to themself is SENT
            # and INBOX: that one was received too, and can be replied to.
            if isinstance(labels, list) and "SENT" in labels and "INBOX" not in labels:
                continue
            found = {key: message.get(key) for key in ("id", "sender", "subject")}
            if all(isinstance(value, str) and value for value in found.values()):
                return found  # type: ignore[return-value]
            return None
    return None


def _view_url(result: str | None) -> str | None:
    try:
        data = json.loads(result or "")
    except ValueError:
        return None
    url = data.get("viewUrl") if isinstance(data, dict) else None
    return url if isinstance(url, str) and url.startswith("https://mail.google.com/") else None
