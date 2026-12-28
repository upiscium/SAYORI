"""Fake HTTP servers for the tests: one plays inbox-api, one plays ntfy."""

import json
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit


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
    """Enough of inbox-api's `/internal/*` for the runner: create, by-key, latest, comments,
    notified."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.items: list[dict[str, Any]] = []
        self.fail_status: int | None = None  # answer every request with this status
        self.fail_comments: int | None = None  # answer only `comments` with this status
        # What the hosts reported. None: an inbox-api from before that.
        self.waiting: dict[str, Any] | None = {"waiting": [], "ended": [], "hosts": []}
        self.host_states: list[dict[str, Any]] | None = []  # None: from before this
        self.has_workers = True  # False: an inbox-api from before the workers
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
                "source_ref": data.get("source_ref"),
                "body": data["body"],
                "draft": None,
                "dedupe_key": data["dedupe_key"],
                "events": [{"type": "created", "actor": "sayori"}],
            }
            self.items.append(item)
            return 201, item, {}
        if method == "GET" and path.startswith("/internal/items?"):
            wanted = parse_qs(urlsplit(path).query)["state"][0]
            kinds = ("notice", "approval")
            rows = [i for i in self.items if i["kind"] in kinds]
            return 200, [i for i in rows if wanted in ("any", i["state"])], {}
        if method == "GET" and path.startswith("/internal/items/latest?"):
            prefix = parse_qs(urlsplit(path).query)["key_prefix"][0]
            for item in reversed(self.items):
                if (item["dedupe_key"] or "").startswith(prefix):
                    return 200, item, {}
            return 404, {"detail": "not found"}, {}
        if method == "POST" and path.startswith("/internal/items/") and path.endswith("/comments"):
            if self.fail_comments is not None:
                return self.fail_comments, {"detail": "LEAK-IN-ERROR-BODY"}, {}
            item_id = int(path.split("/")[3])
            body = record["json"]["body"]
            if not 1 <= len(body) <= 4000:
                return 422, {"detail": "bad body"}, {}
            for item in self.items:
                if item["id"] == item_id:
                    item["events"].append({"type": "comment", "actor": "sayori", "body": body})
                    return 200, item, {}
            return 404, {"detail": "not found"}, {}
        if path.startswith("/internal/hosts/"):
            if self.waiting is None:
                return 404, {"detail": "Not Found"}, {}
            if method == "GET" and path == "/internal/hosts/states":
                if self.host_states is None:
                    return 404, {"detail": "Not Found"}, {}
                return 200, {"hosts": self.host_states}, {}
            if method == "GET" and path == "/internal/hosts/waiting":
                return 200, self.waiting, {}
            if method == "POST" and path == "/internal/hosts/told":
                for told in record["json"]["sessions"]:
                    for session in self.waiting["waiting"]:
                        if {k: session[k] for k in ("host", "id", "since")} == told:
                            session["told"] = True
                for host in self.waiting["hosts"]:
                    host["told"] = host["told"] or host["host"] in record["json"]["hosts"]
                return 200, {"ok": True}, {}
        if method == "GET" and path.startswith("/internal/worker/"):
            if not self.has_workers:
                return 404, {"detail": "Not Found"}, {}
            kind = {"asks": "worker_ask", "tasks": "worker_task"}[urlsplit(path).path.split("/")[3]]
            wanted = parse_qs(urlsplit(path).query)["state"][0]
            states = {
                "open": ("needs_answer", "awaiting_go"),
                "active": ("queued", "running", "waiting"),
            }.get(wanted, (wanted,))
            # The real list has no events: they come with the single item only.
            return (
                200,
                [
                    {k: v for k, v in i.items() if k != "events"}
                    for i in self.items
                    if i["kind"] == kind and i["state"] in states
                ],
                {},
            )
        if method == "GET" and path.removeprefix("/internal/items/").isdigit():
            for item in self.items:
                if item["id"] == int(path.split("/")[3]):
                    return 200, item, {}
            return 404, {"detail": "not found"}, {}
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

    @staticmethod
    def comments(item: dict[str, Any]) -> list[str]:
        return [e["body"] for e in item["events"] if e["type"] == "comment"]

    def add_item(self, **fields: Any) -> dict[str, Any]:
        item = {
            "id": len(self.items) + 12,
            "kind": "notice",
            "state": "unread",
            "title": "題",
            "source": "sayori",
            "source_ref": None,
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


_GH_SCRIPT = r"""#!{python}
import json
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

here = Path(__file__).resolve().parent
conf = json.loads((here / "conf.json").read_text(encoding="utf-8"))
argv = sys.argv[1:]
with open(here / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps(argv) + "\n")
if argv[:2] == ["search", "prs"]:
    what = "prs"
elif argv[:2] == ["search", "issues"]:
    what = "issues"
elif argv[:1] == ["api"] and argv[1].startswith("notifications?"):
    what = "notifications"
elif argv[:1] == ["api"] and argv[1].startswith("search/issues?"):
    what = "oracle_search"
elif argv[:1] == ["api"] and "/comments?" in argv[1]:
    what = "oracle_comments"
else:
    sys.exit(64)
mode = conf["modes"].get(what, "ok")
if mode == "exit":
    print("LEAK-IN-GH-STDERR", file=sys.stderr)
    sys.exit(1)
if mode == "sleep":
    time.sleep(30)
if mode == "garbage":
    print("<html>LEAK-IN-GH-STDOUT")
    sys.exit(0)
if what == "oracle_search":
    print(json.dumps({{"items": conf["oracle_issues"]}}))
    sys.exit(0)
if what == "oracle_comments":
    key = argv[1].split("?")[0].split("/")
    comments = conf["oracle_comments"].get(key[1] + "/" + key[2] + "#" + key[4], [])
    page = int(parse_qs(urlsplit(argv[1]).query)["page"][0])
    print(json.dumps(comments[(page - 1) * 100 : page * 100]))
    sys.exit(0)
rows = conf[what]
if not isinstance(rows, list):
    pass
elif what == "notifications":
    query = parse_qs(urlsplit(argv[1]).query)
    size, page = int(query["per_page"][0]), int(query["page"][0])
    rows = rows[(page - 1) * size : page * size]
else:
    limit = [int(a.split("=")[1]) for a in argv if a.startswith("--limit=")][0]
    rows = rows[:limit]
print(json.dumps(rows))
"""


class FakeGh:
    """A `gh` executable in a temporary directory. It answers `search prs`, `search issues`
    and `api notifications?...` from the lists below, ignores every filter (the collector must
    not rely on `gh` alone for the time and the reason), and logs its arguments."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = str(self.dir / "gh")
        (self.dir / "gh").write_text(_GH_SCRIPT.format(python=sys.executable), encoding="utf-8")
        (self.dir / "gh").chmod(0o755)
        self.prs: list[Any] = []
        self.issues: list[Any] = []
        self.notifications: list[Any] = []
        self.oracle_issues: list[Any] = []
        self.oracle_comments: dict[str, list[Any]] = {}  # "owner/repo#number" -> comments
        self.modes: dict[str, str] = {}  # per call: "exit", "sleep" or "garbage"
        self.write()

    def write(self) -> None:
        """Make the executable use the current lists and modes."""
        conf = {
            "prs": self.prs,
            "issues": self.issues,
            "notifications": self.notifications,
            "oracle_issues": self.oracle_issues,
            "oracle_comments": self.oracle_comments,
            "modes": self.modes,
        }
        (self.dir / "conf.json").write_text(json.dumps(conf), encoding="utf-8")

    @property
    def calls(self) -> list[list[str]]:
        log = self.dir / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def close(self) -> None:
        self._tmp.cleanup()


def gh_pr(repo: str, number: int, title: str = "題", **fields: Any) -> dict[str, Any]:
    """One row of `gh search prs --json`."""
    return {
        "number": number,
        "title": title,
        "url": f"https://github.com/{repo}/pull/{number}",
        "repository": {"name": repo.split("/")[1], "nameWithOwner": repo},
        "isDraft": False,
    } | fields


def gh_oracle_issue(repo: str, number: int) -> dict[str, Any]:
    """One item of `gh api search/issues`."""
    return {"number": number, "repository_url": f"https://api.github.com/repos/{repo}"}


def gh_comment(
    cid: int, body: str, created_at: str, login: str = "octo", repo: str = "octo/app", n: int = 1
) -> dict[str, Any]:
    """One comment of `gh api repos/{owner}/{repo}/issues/{n}/comments`."""
    return {
        "id": cid,
        "body": body,
        "created_at": created_at,
        "user": {"login": login},
        "html_url": f"https://github.com/{repo}/issues/{n}#issuecomment-{cid}",
    }


def gh_issue(repo: str, number: int, title: str = "題") -> dict[str, Any]:
    """One row of `gh search issues --json`."""
    return {
        "number": number,
        "title": title,
        "url": f"https://github.com/{repo}/issues/{number}",
        "repository": {"name": repo.split("/")[1], "nameWithOwner": repo},
    }


def gh_notification(
    thread_id: str,
    reason: str,
    updated_at: str,
    repo: str = "octo/app",
    subject_type: str = "Issue",
    number: int | None = 1,
    title: str = "題",
) -> dict[str, Any]:
    """One thread of `gh api notifications`."""
    path = {"PullRequest": "pulls", "Issue": "issues"}.get(subject_type, "things")
    url = None if number is None else f"https://api.github.com/repos/{repo}/{path}/{number}"
    return {
        "id": thread_id,
        "unread": True,
        "reason": reason,
        "updated_at": updated_at,
        "subject": {"title": title, "url": url, "type": subject_type},
        "repository": {"full_name": repo, "html_url": f"https://github.com/{repo}"},
    }
