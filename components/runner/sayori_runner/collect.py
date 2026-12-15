"""The shape every collector shares: it takes the previous time (UTC) and returns a Result."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

# Where the digest collects from. This is also the order of the lines inside a section.
SOURCES = ("gmail", "github")
SOURCE_LABELS = {"gmail": "Gmail", "github": "GitHub"}

KINDS = ("mail", "pr", "kagari", "notification")


@dataclass(frozen=True)
class Entry:
    kind: str  # one of KINDS
    headline: str  # the sender, or `owner/repo #number`
    title: str
    url: str  # the original matter
    dedupe_key: str
    summary: str | None = None


@dataclass(frozen=True)
class Result:
    ok: bool
    action: tuple[Entry, ...] = ()  # 要対応
    info: tuple[Entry, ...] = ()  # 知っておくこと
    usage: str | None = None  # one line of text, e.g. the model's token counts
    note: str | None = None  # e.g. 「ほかに未読があります」
    # Why it failed: a short fixed label for stderr. Never content from the source.
    error: str | None = None


def failed(error: str) -> Result:
    return Result(ok=False, error=error)


# Takes the time (UTC) up to which the last digest collected, returns what is new.
Collector = Callable[[datetime], Result]
Collectors = Mapping[str, Collector]


def gmail_placeholder(since: datetime) -> Result:
    """Gmail until the Claude start is built (#4 C): succeeds with nothing and no usage."""
    return Result(ok=True)
