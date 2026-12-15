"""Which run ("回") a start belongs to: the date in Japan time plus the slot."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone

# Fixed UTC+9. Japan has no daylight saving time, so no time zone database is needed.
JST = timezone(timedelta(hours=9), "JST")

SLOT_LABELS = {"morning": "朝", "evening": "夕"}
SLOTS = tuple(SLOT_LABELS)


@dataclass(frozen=True)
class Run:
    day: date
    slot: str

    @property
    def digest_key(self) -> str:
        return f"digest:{self.day.isoformat()}:{self.slot}"

    @property
    def missed_key(self) -> str:
        return f"digest-missed:{self.day.isoformat()}:{self.slot}"

    @property
    def label(self) -> str:
        """`12/15 朝のまとめ` (month and day without zero padding)."""
        return f"{self.day.month}/{self.day.day} {SLOT_LABELS[self.slot]}のまとめ"

    @property
    def digest_title(self) -> str:
        return self.label

    @property
    def missed_title(self) -> str:
        return f"{self.label}を作れませんでした"


def utc_now() -> datetime:
    return datetime.now(UTC)


def run_for(slot: str, now: datetime) -> Run:
    """The run for `slot` at `now` (an aware datetime in any zone)."""
    if slot not in SLOT_LABELS:
        raise ValueError(f"unknown slot: {slot}")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return Run(now.astimezone(JST).date(), slot)
