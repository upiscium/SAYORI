"""Notifying about one item: at most once, and never with the item's content."""

from typing import Any, TextIO

from .config import Config
from .inbox import InboxClient
from .ntfy import NtfyClient

KIND_LABELS = {"notice": "知らせ", "approval": "GO 待ち"}


def item_url(config: Config, item_id: int) -> str:
    return f"{config.public_url}/?item={item_id}"


def already_notified(item: dict[str, Any]) -> bool:
    events = item.get("events") or []
    return any(isinstance(e, dict) and e.get("type") == "notified" for e in events)


def notify_item(
    item: dict[str, Any], config: Config, inbox: InboxClient, ntfy: NtfyClient, out: TextIO
) -> None:
    """Send the notification for `item` unless its `events` already have `notified`.

    Only the title, the kind and the link go to ntfy; the body and the draft never do.
    Raises NtfyError when ntfy did not take it (then `notified` is not recorded), and
    InboxError when recording `notified` failed.
    """
    item_id = item["id"]
    if already_notified(item):
        print(f"notify: already sent item {item_id}", file=out)
        return
    kind = str(item.get("kind"))
    ntfy.send(str(item.get("title", "")), KIND_LABELS.get(kind, kind), item_url(config, item_id))
    print(f"notify: sent item {item_id}", file=out)
    inbox.mark_notified(item_id)
