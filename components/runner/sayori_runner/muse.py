"""Asking 澪 (Muse) to do something, and waiting for the answer.

Two ways (docs/muse/DESIGN.md):

- `ask_job` (the Muse Connector): the request is kept by inbox-api as a job; 澪 is woken by one
  short ntfy message that carries no content, takes the job over HTTPS with her own token and
  answers it there. No length limit of ntfy, and only she can answer.
- `ask` (ntfy only): the request is one message on the request topic, the answer is one message
  on the reply topic that carries the request's `ref`. The reply topic can be written by anyone
  who reaches that server, and the `ref` is random so an answer cannot be prepared beforehand.

Either way the answer is untrusted: the caller checks it field by field.
"""

import json
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import transport
from .inbox import InboxClient, InboxError

DEFAULT_REQUEST_TOPIC = "to-mio"
DEFAULT_REPLY_TOPIC = "from-mio-sayori"
# Under the 15 minutes a job lives. She usually answers in 2 minutes, at times in 6 to 9.
TIMEOUT_SECONDS = 780.0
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
    # True: 澪 has the connector `custom.sayori`, so requests go as jobs (`ask_job`).
    connector: bool = False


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
        get("SAYORI_MUSE_CONNECTOR").lower() == "true",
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


WAKE_TITLE = "SAYORI に依頼があります"
WAKE_TEXT = (
    "custom.sayori の take で依頼を受け取り、各依頼の request に従って、"
    "answer で返事を届けてください。"
)


def wake(
    muse: Muse,
    ref: str,
    *,
    request: Request = transport.request,
    wall: Callable[[], float] = time.time,
) -> None:
    """Tell 澪 that a job waits. The message says only that: what is asked stays inside SAYORI.
    Raises MuseError(`send_failed`)."""
    sent_at = datetime.fromtimestamp(wall(), UTC).isoformat(timespec="seconds")
    body = {
        "from": "sayori",
        "via": "connector",
        "ref": ref,
        "title": WAKE_TITLE,
        "text": WAKE_TEXT,
        "sent_at": sent_at.replace("+00:00", "Z"),
    }
    try:
        res = request("POST", f"{muse.url}/{muse.request_topic}", muse.token, body)
    except transport.TransportError:
        raise MuseError("send_failed") from None
    if res.status != 200:
        raise MuseError("send_failed")


def ask_job(
    inbox: InboxClient,
    muse: Muse,
    kind: str,
    job_request: dict[str, Any],
    *,
    request: Request = transport.request,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    timeout: float = TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Put one job, wake 澪, and return her answer (a JSON object).

    Raises MuseError: `inbox_failed` (the job could not be put), `send_failed` (she could not
    be woken), `no_reply` (no answer within `timeout`, or the job expired).
    """
    try:
        ref = inbox.create_job(kind, job_request)["ref"]
    except InboxError:
        raise MuseError("inbox_failed") from None
    wake(muse, ref, request=request, wall=wall)
    deadline = clock() + timeout
    while True:
        sleep(INTERVAL_SECONDS)
        try:
            job = inbox.get_job(ref)
        except InboxError:
            job = {}  # inbox-api may be back before the deadline
        answer = job.get("answer")
        if job.get("state") == "answered" and isinstance(answer, dict):
            return answer
        if job.get("state") == "expired" or clock() >= deadline:
            raise MuseError("no_reply")


class JobGroup:
    """Jobs that are all put first and then waited for against one deadline.

    The digest puts the Slack and the Gmail job before it waits for either, so both answers
    are waited for within the same `timeout` (docs/gmail-muse/DESIGN.md, section 3.3). The
    deadline starts with the first job that is put.
    """

    def __init__(
        self,
        inbox: InboxClient,
        muse: Muse,
        *,
        request: Request = transport.request,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self.inbox, self.muse = inbox, muse
        self.request, self.sleep, self.clock, self.wall = request, sleep, clock, wall
        self.timeout = timeout
        self.deadline: float | None = None

    def put(self, kind: str, job_request: dict[str, Any]) -> str:
        """Put one job and wake 澪; return its ref. Raises MuseError (`inbox_failed`,
        `send_failed`)."""
        try:
            ref = self.inbox.create_job(kind, job_request)["ref"]
        except InboxError:
            raise MuseError("inbox_failed") from None
        wake(self.muse, ref, request=self.request, wall=self.wall)
        if self.deadline is None:
            self.deadline = self.clock() + self.timeout
        return ref

    def wait(self, ref: str) -> dict[str, Any]:
        """Her answer to the job `ref` (a JSON object). Never sleeps past the shared deadline.
        Raises MuseError(`no_reply`)."""
        deadline = self.deadline if self.deadline is not None else self.clock() + self.timeout
        while True:
            try:
                job = self.inbox.get_job(ref)
            except InboxError:
                job = {}  # inbox-api may be back before the deadline
            answer = job.get("answer")
            if job.get("state") == "answered" and isinstance(answer, dict):
                return answer
            left = deadline - self.clock()
            if job.get("state") == "expired" or left <= 0:
                raise MuseError("no_reply")
            self.sleep(min(INTERVAL_SECONDS, left))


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
