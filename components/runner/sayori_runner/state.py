"""How far each source was collected: kept as a `comment` on the digest item, one line of
`sayori-digest-state: <JSON>`, and read back from the newest digest item."""

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from .collect import SOURCES

PREFIX = "sayori-digest-state: "
DEFAULT_BACK = timedelta(hours=24)
MAX_BACK = timedelta(days=7)
MAX_COMMENT = 4000  # what inbox-api takes


def _recorded(item: Mapping[str, Any] | None) -> Any:
    """The JSON of the last state line in the item's comments (None when there is none)."""
    line = None
    events = item.get("events") if item else None
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict) or event.get("type") != "comment":
            continue
        body = event.get("body")
        for candidate in body.splitlines() if isinstance(body, str) else []:
            if candidate.startswith(PREFIX):
                line = candidate
    if line is None:
        return None
    try:
        return json.loads(line.removeprefix(PREFIX))
    except ValueError:
        return None


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def cursors(
    item: Mapping[str, Any] | None, now: datetime, sources: Iterable[str] = SOURCES
) -> dict[str, datetime]:
    """The previous time of each of `sources`, from the newest digest item (None: there is none).

    24 hours before `now` when the item, the line or the value is missing or unreadable, or
    when the value is more than 7 days old (or later than `now`).
    """
    data = _recorded(item)
    recorded = data.get("cursors") if isinstance(data, dict) else None
    result = {}
    for source in sources:
        value = _time(recorded.get(source)) if isinstance(recorded, dict) else None
        if value is None or value < now - MAX_BACK or value > now:
            value = now - DEFAULT_BACK
        result[source] = value
    return result


def shown(item: Mapping[str, Any] | None) -> dict[str, list[Any]]:
    """What stood under 今日決めること and how often (docs/briefing/DESIGN.md, section 3.2)."""
    data = _recorded(item)
    found = data.get("shown") if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def line(
    times: Mapping[str, datetime],
    usage: Mapping[str, str],
    shown: Mapping[str, list[Any]] | None = None,
) -> str:
    """The comment to add to a new digest item."""
    data: dict[str, Any] = {
        "cursors": {
            source: times[source].astimezone(UTC).isoformat().replace("+00:00", "Z")
            for source in sorted(times)
        }
    }
    if usage:
        data["usage"] = dict(usage)
    plain = PREFIX + json.dumps(data, ensure_ascii=False, sort_keys=True)
    if not shown:
        return plain
    full = PREFIX + json.dumps(data | {"shown": dict(shown)}, ensure_ascii=False, sort_keys=True)
    # The times matter more than the counts: a comment that is refused would lose both.
    return full if len(full) <= MAX_COMMENT else plain
