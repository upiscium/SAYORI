"""Calls to inbox-api (`/internal/*`)."""

from typing import Any
from urllib.parse import quote

from . import transport
from .config import Config


class InboxError(Exception):
    """inbox-api answered in a way the runner cannot use. The message has no response body."""


class InboxUnreachable(InboxError):
    """Connection failure, timeout, or 5xx."""


class InboxClient:
    def __init__(self, config: Config) -> None:
        self._base = config.inbox_url
        self._token = config.inbox_token

    def _call(self, method: str, path: str, payload: Any = None) -> transport.Response:
        try:
            res = transport.request(method, self._base + path, self._token, payload)
        except transport.TransportError as exc:
            raise InboxUnreachable(str(exc)) from None
        if res.status >= 500:
            raise InboxUnreachable(f"status {res.status}")
        return res

    @staticmethod
    def _json(res: transport.Response) -> dict[str, Any]:
        try:
            data = res.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise InboxError("response is not a JSON object")
        return data

    @classmethod
    def _item(cls, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            raise InboxError("response has no item")
        return data

    def create_notice(
        self,
        title: str,
        body: str,
        dedupe_key: str,
        *,
        source: str = "sayori",
        source_ref: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Create a notice. Returns (item, created); `created` is False when an item with the
        same `dedupe_key` was already there."""
        payload = {
            "kind": "notice",
            "source": source,
            "title": title,
            "body": body,
            "dedupe_key": dedupe_key,
        }
        if source_ref is not None:
            payload["source_ref"] = source_ref
        res = self._call("POST", "/internal/items", payload)
        if res.status not in (200, 201):
            raise InboxError(f"status {res.status}")
        return self._item(self._json(res)), res.status == 201

    def get_by_key(self, dedupe_key: str) -> dict[str, Any] | None:
        """The item with this `dedupe_key`, or None when there is none (404)."""
        res = self._call("GET", "/internal/items/by-key/" + quote(dedupe_key, safe=""))
        if res.status == 404:
            return None
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return self._item(self._json(res))

    def latest(self, key_prefix: str) -> dict[str, Any] | None:
        """The newest item whose `dedupe_key` starts with `key_prefix`, or None (404)."""
        res = self._call("GET", "/internal/items/latest?key_prefix=" + quote(key_prefix, safe=""))
        if res.status == 404:
            return None
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return self._item(self._json(res))

    def add_comment(self, item_id: int, body: str) -> None:
        """Add one `comment` record to the item."""
        res = self._call("POST", f"/internal/items/{item_id}/comments", {"body": body})
        if res.status != 200:
            raise InboxError(f"status {res.status}")

    def mark_notified(self, item_id: int) -> bool:
        """Record that the notification was sent. Returns `first` from the response."""
        res = self._call("POST", f"/internal/items/{item_id}/notified")
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return bool(self._json(res).get("first"))
