"""The disk stops for a while (docs/inbox/WAL.md): reading goes on. Seen on the real host."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from conftest import INTERNAL

COMPILER = shutil.which("cc")
if COMPILER is None and os.environ.get("CI"):
    raise RuntimeError("no C compiler: this test must not be left out here")
pytestmark = pytest.mark.skipif(COMPILER is None, reason="no C compiler")


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    made = tmp_path_factory.mktemp("lib") / "slow_disk.so"
    source = Path(__file__).with_name("slow_disk.c")
    subprocess.run([COMPILER, "-shared", "-fPIC", "-o", made, source, "-ldl"], check=True)
    return made


class Inbox:
    """The real server in a process of its own, on a disk that can be stopped."""

    def __init__(self, library, folder):
        self.flag = folder / "stopped"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        env = {
            **os.environ,
            "SAYORI_INBOX_DB": str(folder / "t.sqlite3"),
            "LD_PRELOAD": str(library),
            "SLOW_DISK": str(self.flag),
        }
        command = ["uvicorn", "sayori_inbox.app:create_app", "--factory", "--port", str(self.port)]
        self.process = subprocess.Popen([sys.executable, "-m", *command], env=env)

    def call(self, path, body=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode() if body else None,
            headers={**INTERNAL, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                return answer.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def add(self, name):
        item = {"kind": "notice", "title": name, "source": "manual", "body": "b"}
        return self.call("/internal/items", {**item, "dedupe_key": name})

    def wait(self):
        for _ in range(200):
            try:
                return self.call("/healthz")
            except OSError:
                time.sleep(0.05)
        raise AssertionError("it did not start")


@pytest.fixture
def inbox(library, tmp_path):
    inbox = Inbox(library, tmp_path)
    try:
        inbox.wait()
        yield inbox
    finally:
        inbox.flag.unlink(missing_ok=True)
        inbox.process.terminate()
        inbox.process.wait(timeout=20)


# All of the disk; or only the database file, which is written when a log is brought in.
@pytest.mark.parametrize("only", ["", ".sqlite3"])
def test_reading_goes_on_while_a_write_waits_for_the_disk(inbox, only):
    assert inbox.add("before") == 201
    inbox.flag.write_text(only)
    answers = []
    writer = threading.Thread(target=lambda: answers.append(inbox.add("during")))
    writer.start()
    time.sleep(0.5)
    begun = time.monotonic()
    for _ in range(5):
        assert inbox.call("/internal/worker/asks?state=open") == 200
        assert inbox.call("/health") == 200
    assert time.monotonic() - begun < 3
    # What is not on the disk is not answered for.
    assert answers == ([] if only == "" else [201])
    inbox.flag.unlink()
    writer.join(timeout=20)
    assert answers == [201]
