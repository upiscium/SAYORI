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
    since: str | None = None  # when it was opened (ISO 8601), when the source says so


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


class TwoStep:
    """A collector whose request can be put before any collector waits.

    `digest` calls `start(since)` of every such collector first, then each collector as
    usual; called without `start`, it starts itself. `start` never raises: a failure to put
    the request is kept and becomes the failed Result.
    """

    def __init__(
        self, start: Callable[[datetime], object], finish: Callable[[object], Result]
    ) -> None:
        self._start, self._finish = start, finish
        self._started = False
        self._handle: object = None
        self._error: str | None = None

    def start(self, since: datetime) -> None:
        if self._started:
            return
        self._started = True
        try:
            self._handle = self._start(since)
        except Exception as exc:  # noqa: BLE001 - only a fixed word is kept
            kind = getattr(exc, "kind", None)
            self._error = kind if isinstance(kind, str) else type(exc).__name__

    def __call__(self, since: datetime) -> Result:
        self.start(since)
        if self._error is not None:
            return failed(self._error)
        return self._finish(self._handle)


def gmail_placeholder(since: datetime) -> Result:
    """A Gmail collector that finds nothing (tests, and runs without the Claude CLI)."""
    return Result(ok=True)
