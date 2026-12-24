"""Slack for the digest: 澪 (Muse) reads and sorts the posts, this module checks her answer.

SAYORI has no Slack connection of its own. The request says what to read and how to sort it;
the answer is untrusted (docs/slack/DESIGN.md): it is checked field by field, cut to fixed
lengths, and later written out as plain text. A link is kept only when it points to Slack.
"""

import hashlib
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import muse as muse_client
from .collect import Collector, Entry, Result, TwoStep, failed
from .inbox import InboxClient
from .muse import JobGroup, Muse, MuseError

TOKYO = ZoneInfo("Asia/Tokyo")
MAX_ENTRIES = 30
MAX_CHANNEL, MAX_FROM, MAX_TS, MAX_SUMMARY = 80, 80, 40, 200
MAX_EXTRA_CRITERIA = 600  # characters of the owner's own file that go into the request

TITLE = "Slack の読み取りと仕分け"
CRITERIA = """\
基準：
- action：本人あての質問・依頼・メンションと、本人が返事や判断をする必要のあるもの。
- info：本人に関係のある連絡（予定、締切、手続き、欠席や変更の知らせ）。
- drop：雑談、独り言（times- で始まるチャンネル）、自動のリマインダー、本人に関係の無いやりとり。
- 迷ったら、drop ではなく info にする。
"""
ENTRY_FORM = (
    '{{"channel": チャンネル名, "from": 発言者, "ts": 時刻, "summary": 日本語 1 文 60 字以内, '
    '"url": 投稿のパーマリンク（分からなければ空）}}'
)
# Through ntfy only: the answer is one ntfy message, so it carries the ref and must stay short.
TEXT = (
    """\
Slack の {since} 以降の投稿を読み、下の基準で仕分けて、結果を JSON だけで ntfy の \
{reply_topic} に書いてください。Slack への投稿・既読化・その他の変更はしないでください。

"""
    + CRITERIA
    + """\
{extra}
形：{{"ref": "{{ref}}", "ok": true, "action": ["""
    + ENTRY_FORM
    + """], \
"info": [同じ形], "dropped": drop の件数, "omitted": 省いた件数}}
全体を 3500 バイト以内に収める。収まらないときは info を古い順に省き、omitted に件数を入れる。
読めなかったときは {{"ref": "{{ref}}", "ok": false}} を書く。
"""
)
# Through the connector: the answer goes to SAYORI itself, with no length limit of ntfy.
JOB_TEXT = (
    """\
Slack の {since} 以降の投稿を読み、下の基準で仕分けて、結果を answer で届けてください。\
Slack への投稿・既読化・その他の変更はしないでください。

"""
    + CRITERIA
    + """\
{extra}
形：{{"ok": true, "action": ["""
    + ENTRY_FORM
    + """], "info": [同じ形], "dropped": drop の件数}}
action と info は、それぞれ新しい順に {limit} 件まで。超える分は omitted に件数を入れる。
読めなかったときは {{"ok": false}} を届ける。
"""
)


def default_extra_criteria(env: Mapping[str, str]) -> Path | None:
    """`SAYORI_SLACK_TRIAGE_FILE`, else `~/.config/sayori/slack.md` (the runner's own user)."""
    given = env.get("SAYORI_SLACK_TRIAGE_FILE", "").strip()
    if given:
        return Path(given)
    home = env.get("HOME", "").strip()
    return Path(home) / ".config" / "sayori" / "slack.md" if home else None


def _extra(extra_file: Path | None) -> str:
    extra = ""
    if extra_file is not None and extra_file.is_file():
        own = extra_file.read_text(encoding="utf-8").strip()[:MAX_EXTRA_CRITERIA]
        if own:
            extra = f"本人が足した基準（上と食い違うときは、こちらを優先する）：\n{own}\n"
    return extra


def _when(since: datetime) -> str:
    return since.astimezone(TOKYO).strftime("%Y-%m-%d %H:%M（日本時間）")


def build_text(since: datetime, reply_topic: str, extra_file: Path | None) -> str:
    return TEXT.format(since=_when(since), reply_topic=reply_topic, extra=_extra(extra_file))


def build_job_text(since: datetime, extra_file: Path | None) -> str:
    return JOB_TEXT.format(since=_when(since), extra=_extra(extra_file), limit=MAX_ENTRIES)


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        raise ValueError
    return " ".join(value.split())[:limit]


def _count(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError
    return value


def _url(value: Any) -> str:
    """The link when it is an `https://` address on slack.com, else none."""
    if not isinstance(value, str) or len(value) > 300:
        return ""
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.username or parts.port:
        return ""
    return value if host == "slack.com" or host.endswith(".slack.com") else ""


def _entry(item: Any) -> Entry:
    if not isinstance(item, dict):
        raise ValueError
    channel = _text(item.get("channel"), MAX_CHANNEL)
    sender = _text(item.get("from"), MAX_FROM)
    ts = _text(item.get("ts"), MAX_TS)
    summary = _text(item.get("summary"), MAX_SUMMARY)
    if not (channel and sender and ts and summary):
        raise ValueError
    key = hashlib.sha256(f"{channel}\n{ts}\n{sender}".encode()).hexdigest()[:24]
    return Entry("slack", f"{channel} {sender}", summary, _url(item.get("url")), f"slack:{key}")


def to_result(answer: Mapping[str, Any]) -> Result:
    """Check 澪's answer. Anything that is not in the asked form fails the whole source."""
    if answer.get("ok") is not True:
        return failed("muse_could_not_read")
    try:
        lists = {}
        cut = 0
        for name in ("action", "info"):
            items = answer.get(name, [])
            if not isinstance(items, list):
                raise ValueError
            cut += max(0, len(items) - MAX_ENTRIES)
            lists[name] = tuple(_entry(item) for item in items[:MAX_ENTRIES])
        dropped = _count(answer.get("dropped"))
        omitted = _count(answer.get("omitted")) + cut
    except ValueError:
        return failed("reply_invalid")
    notes = []
    if dropped:
        notes.append(f"Slack：載せなかった投稿 {dropped} 件。")
    if omitted:
        notes.append(f"Slack：ほかに {omitted} 件を、長さの都合で省いています。")
    return Result(ok=True, action=lists["action"], info=lists["info"], note="".join(notes) or None)


JOB_KIND = "slack_digest"


def collector(
    muse: Muse,
    env: Mapping[str, str],
    sleep: Callable[[float], None] = time.sleep,
    inbox: InboxClient | None = None,
    **ask: Any,
) -> Collector:
    """The Slack collector for the digest: the posts since the last digest, sorted by 澪.

    With `muse.connector` (and the inbox to keep the job in), the request goes as a job;
    otherwise as one ntfy message.
    """

    def collect(since: datetime) -> Result:
        own = default_extra_criteria(env)
        try:
            if muse.connector and inbox is not None:
                job = {"text": build_job_text(since, own)}
                answer = muse_client.ask_job(inbox, muse, JOB_KIND, job, sleep=sleep, **ask)
            else:
                text = build_text(since, muse.reply_topic, own)
                answer = muse_client.ask(muse, "digest", TITLE, text, sleep=sleep, **ask)
        except MuseError as error:
            return failed(error.kind)
        return to_result(answer)

    return collect


def grouped_collector(group: JobGroup, env: Mapping[str, str]) -> TwoStep:
    """The Slack collector whose job is put with the other jobs of the digest and waited for
    against the same deadline (with Gmail through 澪, docs/gmail-muse/DESIGN.md 3.3)."""

    def start(since: datetime) -> str:
        return group.put(JOB_KIND, {"text": build_job_text(since, default_extra_criteria(env))})

    def finish(ref: object) -> Result:
        assert isinstance(ref, str)
        try:
            answer = group.wait(ref)
        except MuseError as error:
            return failed(error.kind)
        return to_result(answer)

    return TwoStep(start, finish)
