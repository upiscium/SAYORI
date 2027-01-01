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

    def create_approval(
        self,
        title: str,
        body: str,
        draft: str,
        dedupe_key: str,
        *,
        source: str,
        source_ref: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Create an item that waits for GO, with its first draft. Returns (item, created)."""
        payload = {
            "kind": "approval",
            "source": source,
            "title": title,
            "body": body,
            "draft": draft,
            "dedupe_key": dedupe_key,
        }
        if source_ref is not None:
            payload["source_ref"] = source_ref
        res = self._call("POST", "/internal/items", payload)
        if res.status not in (200, 201):
            raise InboxError(f"status {res.status}")
        return self._item(self._json(res)), res.status == 201

    def _list(self, path: str) -> list[dict[str, Any]]:
        res = self._call("GET", path)
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        try:
            data = res.json()
        except ValueError:
            data = None
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise InboxError("response is not a JSON list")
        return data

    def open_returns(self) -> list[dict[str, Any]]:
        """Items the owner returned and that still wait for a rewritten draft."""
        return self._list("/internal/returns?state=open")

    def go_given(self) -> list[dict[str, Any]]:
        """Items the owner gave GO to and that are not yet put out."""
        return self._list("/internal/items?state=go_given")

    def deliver_revision(self, item_id: int, base_version: int, body: str) -> bool:
        """Deliver a rewritten draft. True when it became the current draft."""
        payload = {"base_version": base_version, "body": body}
        res = self._call("POST", f"/internal/items/{item_id}/revisions", payload)
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return bool(self._json(res).get("current"))

    def mark_sent(self, item_id: int, detail: str) -> None:
        self._outcome(item_id, "sent", detail)

    def mark_send_failed(self, item_id: int, detail: str) -> None:
        self._outcome(item_id, "send-failed", detail)

    def _outcome(self, item_id: int, what: str, detail: str) -> None:
        res = self._call("POST", f"/internal/items/{item_id}/{what}", {"detail": detail})
        if res.status != 200:
            raise InboxError(f"status {res.status}")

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

    def add_comment(self, item_id: int, body: str) -> dict[str, Any]:
        """Add one `comment` record to the item. Returns the item as it is then."""
        res = self._call("POST", f"/internal/items/{item_id}/comments", {"body": body})
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return self._item(self._json(res))

    def mark_notified(self, item_id: int) -> bool:
        """Record that the notification was sent. Returns `first` from the response."""
        res = self._call("POST", f"/internal/items/{item_id}/notified")
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return bool(self._json(res).get("first"))

    def items(self, **filters: str) -> list[dict[str, Any]]:
        """Items by `state` (`any` for all), `source`, `kind`, `created_after`."""
        query = "&".join(f"{name}={quote(value, safe='')}" for name, value in filters.items())
        return self._list("/internal/items?" + query)

    def get_item(self, item_id: int) -> dict[str, Any]:
        """One item with its records."""
        res = self._call("GET", f"/internal/items/{item_id}")
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return self._item(self._json(res))

    def create_job(
        self, kind: str, request: dict[str, Any], item_id: int | None = None
    ) -> dict[str, Any]:
        """Put one job for 澪 (docs/muse/DESIGN.md). Returns the job; its `ref` names it.
        With `item_id`, a job of this kind that is still open for the item is returned instead."""
        payload: dict[str, Any] = {"kind": kind, "request": request}
        if item_id is not None:
            payload["item_id"] = item_id
        res = self._call("POST", "/internal/muse/jobs", payload)
        if res.status != 201:
            raise InboxError(f"status {res.status}")
        return self._job(res)

    def get_job(self, ref: str) -> dict[str, Any]:
        res = self._call("GET", f"/internal/muse/jobs/{quote(ref, safe='')}")
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        return self._job(res)

    @classmethod
    def _job(cls, res: transport.Response) -> dict[str, Any]:
        data = cls._json(res)
        if not isinstance(data.get("ref"), str) or not isinstance(data.get("state"), str):
            raise InboxError("response has no job")
        return data

    # --- 頼んだ用件 (docs/ask/DESIGN.md)

    def open_requests(self) -> list[dict[str, Any]]:
        """Requests that wait for the runner (asked, GO given, undo asked), oldest first."""
        return self._list("/internal/requests?state=open")

    def stale_requests(self, older_than_seconds: int) -> list[dict[str, Any]]:
        """Requests that have waited for the runner longer than this."""
        return self._list(f"/internal/requests?state=stale&older_than_seconds={older_than_seconds}")

    def deliver_result(
        self,
        item_id: int,
        expected_state: str,
        outcome: str,
        text: str,
        actions: list[dict[str, Any]],
    ) -> str:
        """Deliver what came of a request. Empty when the request had moved on meanwhile, else
        `applied`; or, when the owner wrote more meanwhile, `again` (the request waits for the
        runner with it) or `unused` (it could not be used, and the result says so)."""
        payload = {
            "expected_state": expected_state,
            "outcome": outcome,
            "text": text,
            "actions": actions,
        }
        res = self._call("POST", f"/internal/requests/{item_id}/results", payload)
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        data = self._json(res)
        # An inbox-api of the version before says only whether it was applied.
        return str(data.get("texts") or "applied") if data.get("applied") else ""

    # --- 作業役 (docs/worker/DESIGN.md)

    def worker_items(self, path: str) -> list[dict[str, Any]]:
        """`asks?state=open|answered` or `tasks?state=active|done|failed`, with details."""
        return self._list("/internal/worker/" + path)

    # --- 返事を待っているセッション (docs/waiting/DESIGN.md)

    def waiting_sessions(self) -> dict[str, Any]:
        """`waiting`, `ended` and `hosts`, as the screen shows them."""
        res = self._call("GET", "/internal/hosts/waiting")
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        data = self._json(res)
        if not isinstance(data.get("waiting"), list) or not isinstance(data.get("hosts"), list):
            raise InboxError("response has no sessions")
        return data

    def host_states(self) -> list[dict[str, Any]]:
        """The state files that other hosts sent: `host`, `at`, `partial`, `states`."""
        res = self._call("GET", "/internal/hosts/states")
        if res.status != 200:
            raise InboxError(f"status {res.status}")
        hosts = self._json(res).get("hosts")
        if not isinstance(hosts, list):
            raise InboxError("response has no hosts")
        return hosts

    def told_waiting(self, sessions: list[dict[str, str]], hosts: list[str]) -> None:
        payload = {"sessions": sessions, "hosts": hosts}
        res = self._call("POST", "/internal/hosts/told", payload)
        if res.status != 200:
            raise InboxError(f"status {res.status}")
