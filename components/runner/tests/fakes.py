"""Fake HTTP servers for the tests: one plays inbox-api, one plays ntfy."""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote


class _Fake:
    """A server on a free local port. `requests` holds every request it received."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                record = {
                    "method": self.command,
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "raw": raw.decode("utf-8"),
                    "json": json.loads(raw) if raw else None,
                }
                with fake.lock:
                    fake.requests.append(record)
                    status, body, headers = fake.respond(record)
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the client gave up (timeout test)

            do_GET = do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()

    def respond(self, record: dict[str, Any]) -> tuple[int, Any, dict[str, str]]:
        raise NotImplementedError

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class FakeInbox(_Fake):
    """Enough of inbox-api's `/internal/*` for the runner: create, by-key, notified."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.items: list[dict[str, Any]] = []
        self.fail_status: int | None = None  # answer every request with this status
        super().__init__()

    def respond(self, record: dict[str, Any]) -> tuple[int, Any, dict[str, str]]:
        if self.fail_status is not None:
            # A careless client would print this; the tests check that the runner does not.
            return self.fail_status, {"detail": "LEAK-IN-ERROR-BODY"}, {}
        if record["authorization"] != f"Bearer {self.token}":
            return 401, {"detail": "unauthorized"}, {}
        method, path = record["method"], record["path"]
        if method == "POST" and path == "/internal/items":
            data = record["json"]
            for item in self.items:
                if item["dedupe_key"] == data["dedupe_key"]:
                    return 200, item, {}
            item = {
                "id": len(self.items) + 12,
                "kind": data["kind"],
                "state": "unread",
                "title": data["title"],
                "source": data["source"],
                "body": data["body"],
                "draft": None,
                "dedupe_key": data["dedupe_key"],
                "events": [{"type": "created", "actor": "sayori"}],
            }
            self.items.append(item)
            return 201, item, {}
        if method == "GET" and path.startswith("/internal/items/by-key/"):
            key = unquote(path.removeprefix("/internal/items/by-key/"))
            for item in self.items:
                if item["dedupe_key"] == key:
                    return 200, item, {}
            return 404, {"detail": "not found"}, {}
        if method == "POST" and path.startswith("/internal/items/") and path.endswith("/notified"):
            item_id = int(path.split("/")[3])
            for item in self.items:
                if item["id"] == item_id:
                    first = not self.notified(item)
                    if first:
                        item["events"].append({"type": "notified", "actor": "sayori"})
                    return 200, {"first": first, "item": item}, {}
            return 404, {"detail": "not found"}, {}
        return 404, {"detail": "no such route"}, {}

    @staticmethod
    def notified(item: dict[str, Any]) -> bool:
        return any(e["type"] == "notified" for e in item["events"])

    def add_item(self, **fields: Any) -> dict[str, Any]:
        item = {
            "id": len(self.items) + 12,
            "kind": "notice",
            "state": "unread",
            "title": "題",
            "source": "sayori",
            "body": "",
            "draft": None,
            "dedupe_key": None,
            "events": [{"type": "created", "actor": "sayori"}],
        } | fields
        self.items.append(item)
        return item


class FakeNtfy(_Fake):
    """ntfy's JSON publishing endpoint (`POST /`). `messages` holds what was accepted."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.messages: list[dict[str, Any]] = []
        self.status = 200
        self.headers: dict[str, str] = {}
        self.delay = 0.0
        super().__init__()

    def respond(self, record: dict[str, Any]) -> tuple[int, Any, dict[str, str]]:
        if self.delay:
            time.sleep(self.delay)
        if record["authorization"] != f"Bearer {self.token}":
            return 401, {"error": "unauthorized"}, {}
        if record["method"] != "POST" or record["path"] != "/":
            return 404, {"error": "not found"}, {}
        if self.status != 200:
            return self.status, {"error": "LEAK-IN-ERROR-BODY"}, self.headers
        self.messages.append(record["json"])
        return 200, {"id": "x"}, {}


def closed_port_url() -> str:
    """A local address nothing listens on (connections are refused)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}"
