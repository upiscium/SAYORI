"""The shape every collector shares: it takes the previous time (UTC) and returns a Result."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

# Where the digest collects from. This is also the order of the lines inside a section.
SOURCES = ("gmail", "github", "github-oracle", "slack", "muse")
SOURCE_LABELS = {
    "gmail": "Gmail",
    "github": "GitHub",
    "github-oracle": "GitHub",
    "slack": "Slack",
    "muse": "澪",
}

KINDS = ("mail", "pr", "kagari", "notification", "oracle", "slack", "muse")


@dataclass(frozen=True)
class Entry:
    kind: str  # one of KINDS
    headline: str  # the sender, or `owner/repo #number`
    title: str
    url: str  # the original matter
    dedupe_key: str
    summary: str | None = None
    # A reply draft (plain text). With one, the single item waits for GO instead of being a notice.
    draft: str | None = None
    caution: str | None = None  # what the owner should check before GO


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
    """A Gmail collector that finds nothing (tests, and runs without the Claude CLI)."""
    return Result(ok=True)
