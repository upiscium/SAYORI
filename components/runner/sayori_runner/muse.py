"""Asking 澪 (Muse) to do something, and waiting for the answer.

The way there is an ntfy server that 澪 watches: a request is one message on the request
topic, the answer is one message on the reply topic that carries the request's `ref`.
The reply topic can be written by anyone who reaches that server, so an answer is untrusted:
the caller checks it field by field. The `ref` is random, so an answer cannot be prepared
before the request was sent.
"""

import json
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import transport

DEFAULT_REQUEST_TOPIC = "to-mio"
DEFAULT_REPLY_TOPIC = "from-mio-sayori"
TIMEOUT_SECONDS = 420.0
INTERVAL_SECONDS = 10.0
# ntfy keeps a message of up to 4096 bytes as text; a longer one is turned into a file.
MAX_REQUEST_BYTES = 3800

Request = Callable[..., transport.Response]


class MuseError(Exception):
    """`kind` is a short fixed word (never text from 澪 or from the server)."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class Muse:
    url: str
    token: str = field(repr=False)
    request_topic: str = DEFAULT_REQUEST_TOPIC
    reply_topic: str = DEFAULT_REPLY_TOPIC


def from_env(env: Mapping[str, str]) -> Muse | None:
    """None unless both `SAYORI_MUSE_NTFY_URL` and `SAYORI_MUSE_NTFY_TOKEN` are set."""

    def get(name: str, default: str = "") -> str:
        return env.get(name, "").strip() or default

    url, token = get("SAYORI_MUSE_NTFY_URL").rstrip("/"), get("SAYORI_MUSE_NTFY_TOKEN")
    if not url or not token:
        return None
    return Muse(
        url,
        token,
        get("SAYORI_MUSE_REQUEST_TOPIC", DEFAULT_REQUEST_TOPIC),
        get("SAYORI_MUSE_REPLY_TOPIC", DEFAULT_REPLY_TOPIC),
    )


def ask(
    muse: Muse,
    via: str,
    title: str,
    text: str,
    *,
    request: Request = transport.request,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    ref: str | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Send one request and return the answer (a JSON object whose `ref` is this request's).

    `text` may hold `{ref}`, which becomes the request's ref. Raises MuseError: `request_too_long`,
    `send_failed`, `reply_malformed` (an answer with the ref that is not a JSON object, e.g. cut
    off), `no_reply` (nothing within `timeout`).
    """
    ref = ref or secrets.token_hex(16)
    sent_at = datetime.fromtimestamp(wall(), UTC).isoformat(timespec="seconds")
    body = {
        "from": "sayori",
        "via": via,
        "ref": ref,
        "title": title,
        "text": text.replace("{ref}", ref),
        "sent_at": sent_at.replace("+00:00", "Z"),
    }
    if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise MuseError("request_too_long")
    since = int(wall()) - 5
    try:
        res = request("POST", f"{muse.url}/{muse.request_topic}", muse.token, body)
    except transport.TransportError:
        raise MuseError("send_failed") from None
    if res.status != 200:
        raise MuseError("send_failed")
    deadline = clock() + timeout
    poll = f"{muse.url}/{muse.reply_topic}/json?poll=1&since={since}"
    while True:
        sleep(INTERVAL_SECONDS)
        try:
            res = request("GET", poll, muse.token)
        except transport.TransportError:
            res = None  # the server may be back before the deadline
        if res is not None and res.status == 200:
            answer = _find(res.body, ref)
            if answer is not None:
                return answer
        if clock() >= deadline:
            raise MuseError("no_reply")


def _find(body: bytes, ref: str) -> dict[str, Any] | None:
    """The answer to `ref` among the messages (one JSON document per line), if it is there."""
    for line in body.decode("utf-8", "replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("event") != "message":
            continue
        message = event.get("message")
        if not isinstance(message, str) or ref not in message:
            continue
        try:
            answer = json.loads(_unfenced(message))
        except ValueError:
            raise MuseError("reply_malformed") from None
        if isinstance(answer, dict) and answer.get("ref") == ref:
            return answer
        raise MuseError("reply_malformed")
    return None


def _unfenced(message: str) -> str:
    """The JSON without a Markdown code fence around it."""
    text = message.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    return text
