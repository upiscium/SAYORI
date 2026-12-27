"""Does the version before still work with data the new version has opened?

    python3 run.py --old <tree of the old version> [--new <tree>] [--then <SQL>]

old: make the data -> new: open it and add to it -> old: open it again and bring all to its end.
Tasks, questions and checks are left waiting the whole time. The inbox-api and the runner are the
real ones of each version, over HTTP, with a stand-in for ntfy. (docs/self-change/DESIGN.md, 7.3)

`--then` runs on the file after the new version closed it, as if the new version had done it:
the test of this test (`selftest.py`).
"""

import argparse
import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
OWN = Path("components/previous-version/steps.py")


def load(tree: Path) -> ModuleType:
    """The steps of that version. One from before this test is spoken to with ours."""
    path = tree / OWN
    if not path.exists():
        path = HERE / "steps.py"
    spec = importlib.util.spec_from_file_location(f"steps_{abs(hash(str(path)))}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_port() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Ntfy:
    """Takes the notifications, and keeps them."""

    def __init__(self) -> None:
        self.told: list[dict[str, Any]] = []
        told = self.told

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                told.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_: Any) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Version:
    def __init__(self, name: str, tree: Path, db: Path, ntfy: Ntfy) -> None:
        self.name, self.tree, self.db, self.ntfy = name, tree.resolve(), db, ntfy
        self.steps = load(self.tree)
        self.url = ""

    def _env(self) -> dict[str, str]:
        # Nothing of the host's own settings: a real key must not reach this test.
        env = {k: v for k, v in os.environ.items() if not k.startswith("SAYORI_")}
        env.pop("VIRTUAL_ENV", None)
        return env | {"PYTHONDONTWRITEBYTECODE": "1"}

    def _api(self, *command: str) -> list[str]:
        project = str(self.tree / "components/inbox-api")
        return ["uv", "run", "--quiet", "--locked", "--project", project, *command]

    @contextmanager
    def api(self) -> Iterator[Any]:
        s = self.steps
        done = subprocess.run(
            self._api("python", "-m", "sayori_inbox.passphrase"),
            input=s.PASSPHRASE + "\n",
            env=self._env(),
            text=True,
            capture_output=True,
            check=True,
        )
        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        env = self._env() | {
            "SAYORI_INBOX_DB": str(self.db),
            "SAYORI_INBOX_PASSPHRASE_HASH": done.stdout.strip(),
            "SAYORI_INBOX_ALLOWED_ORIGINS": s.ORIGIN,
            "SAYORI_INBOX_INTERNAL_TOKEN": s.INTERNAL_TOKEN,
            "SAYORI_HOST_TOKENS": f"ci={s.HOST_TOKEN}",
        }
        command = ("uvicorn", "sayori_inbox.app:create_app", "--factory", "--port", str(port))
        server = subprocess.Popen(self._api(*command, "--log-level", "warning"), env=env)
        try:
            self._wait(server)
            yield s.Api(self.url)
        finally:
            server.terminate()
            server.wait(20)

    def _wait(self, server: subprocess.Popen) -> None:
        for _ in range(300):
            if server.poll() is not None:
                break
            try:
                urllib.request.urlopen(self.url + "/healthz", timeout=2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise self.steps.Failed("the inbox-api did not start")

    def runner(self, command: str) -> int:
        # `work` starts Claude for what the owner asked, with tools that write to the calendar.
        # Only a stand-in can be found from here: no PATH, no HOME with a login.
        home = self.db.parent / "home"
        home.mkdir(exist_ok=True)
        claude = home / "claude"
        claude.write_text("#!/bin/sh\nexit 1\n")
        claude.chmod(0o755)
        env = {
            "HOME": str(home),
            "PATH": str(home),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "SAYORI_CLAUDE_BIN": str(claude),
            "SAYORI_INBOX_URL": self.url,
            "SAYORI_PUBLIC_URL": self.steps.ORIGIN,
            "SAYORI_INBOX_INTERNAL_TOKEN": self.steps.INTERNAL_TOKEN,
            "SAYORI_NTFY_URL": self.ntfy.url,
            "SAYORI_NTFY_TOKEN": "tk_test",
        }
        return subprocess.run(
            [sys.executable, "-m", "sayori_runner", command],
            cwd=self.tree / "components/runner",
            env=env,
            timeout=60,
        ).returncode


def make_past(db: Path) -> None:
    """Everything has waited for an hour: the checks are due, and the watches speak."""
    ago = datetime.now(UTC) - timedelta(hours=1)
    stamp = ago.isoformat(timespec="microseconds")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE items SET created_at = ?, updated_at = ?", (stamp, stamp))
        conn.execute("UPDATE worker_checks SET due_at = ?", (stamp,))
        conn.execute("UPDATE waiting_sessions SET since = ?", (ago.timestamp(),))


def differences(before: Any, after: Any, path: str = "") -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        keys = sorted(before.keys() | after.keys())
        return [d for k in keys for d in differences(before.get(k), after.get(k), f"{path}/{k}")]
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        pairs = enumerate(zip(before, after, strict=True))
        return [d for i, (b, a) in pairs for d in differences(b, a, f"{path}/{i}")]
    return [] if before == after else [f"{path}: {before!r} -> {after!r}"]


def check(old_tree: Path, new_tree: Path, then: str | None) -> None:
    with tempfile.TemporaryDirectory() as folder:
        db, ntfy = Path(folder) / "inbox.sqlite3", Ntfy()
        old, new = Version("old", old_tree, db, ntfy), Version("new", new_tree, db, ntfy)

        print("1/3 old: make the data", flush=True)
        with old.api() as api:
            first = old.steps.seed(api, "one")
            old.steps.report(api, [first["session"]])
        make_past(db)
        with old.api() as api:
            before = old.steps.snapshot(api, first)

        print("2/3 new: open it and add to it", flush=True)
        with new.api() as api:
            new.steps.snapshot(api, first)
            second = new.steps.seed(api, "two")
            new.steps.report(api, [first["session"], second["session"]])
        make_past(db)
        if then is not None:
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript(then)

        print("3/3 old: open it again and go on", flush=True)
        with old.api() as api:
            changed = differences(before, old.steps.snapshot(api, first))
            # `make_past` set these again.
            changed = [c for c in changed if c.split(":")[0].rsplit("/", 1)[-1] not in TIMES]
            lines = "\n  ".join(changed)
            old.steps.need(not changed, f"the old version reads other values:\n  {lines}")
            old.steps.watch([first, second], old.runner, lambda: list(ntfy.told))
            for ids in (first, second):
                old.steps.go_on(api, ids)


TIMES = {"created_at", "updated_at", "due_at", "since"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--new", type=Path, default=HERE.parents[1])
    parser.add_argument("--then")
    args = parser.parse_args()
    try:
        check(args.old, args.new, args.then)
    except Exception as exc:
        if type(exc).__name__ != "Failed":  # each version has its own class
            raise
        print(f"NG: {exc}")
        return 1
    print("OK: the version before works with the data of the new one")
    return 0


if __name__ == "__main__":
    sys.exit(main())
