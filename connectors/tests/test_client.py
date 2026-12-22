"""custom.sayori's client, run as a process against a fake of SAYORI's `/muse/` routes."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CLIENT = Path(__file__).resolve().parent.parent / "custom.sayori" / "bin" / "client.py"
TOKEN = "TOKEN-MARKER-0123456789abcdefghijklmnop"
REF = "0123456789abcdef0123456789abcdef"
JOB = {
    "ref": REF,
    "kind": "slack_digest",
    "request": {"text": "読む"},
    "expires_at": 1.0,
}


class FakeSayori:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.status = 200
        self.errands: list[dict] = []  # what the reads of an errand return, in order
        self.posted: dict | None = None  # what a POST of an errand returns
        self.fail_reads = False
        self.cut_reads = False  # answer a read with half a body
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                fake.requests.append(
                    {
                        "method": "GET",
                        "path": self.path,
                        "json": None,
                        "authorization": self.headers.get("Authorization"),
                    }
                )
                if self.path.startswith("/muse/requests/") and fake.cut_reads:
                    self.send_response(200)
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(b'{"id"')
                    self.close_connection = True
                    return
                if self.path.startswith("/muse/requests/") and fake.fail_reads:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path.startswith("/muse/requests/") and fake.errands:
                    data = json.dumps(fake.errands.pop(0), ensure_ascii=False).encode()
                else:
                    data = json.dumps({"items": [], "path": self.path}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("Authorization"),
                        "json": json.loads(raw),
                    }
                )
                if fake.status == 200 and self.path == "/muse/items":
                    data = json.dumps({"id": 7, "created": True}).encode()
                    self.send_response(201)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if fake.status == 200 and self.path.startswith("/muse/requests"):
                    first = fake.posted or {"id": 9, "state": "requested", "talk": []}
                    data = json.dumps(first, ensure_ascii=False).encode()
                    self.send_response(201)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if fake.status != 200:
                    self.send_response(fake.status)
                    self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/muse/jobs/take":
                    data = json.dumps([JOB], ensure_ascii=False).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(204)
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class ClientTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sayori = FakeSayori()
        self.addCleanup(self.sayori.close)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.token_file = Path(self.dir.name) / "token"
        self.token_file.write_text(TOKEN + "\n")
        self.token_file.chmod(0o600)
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "SAYORI_TOKEN_FILE": str(self.token_file),
            "SAYORI_DEV_BASE": self.sayori.url,
        }

    def run_client(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(CLIENT), *argv],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def answer_file(self, value) -> str:
        path = Path(self.dir.name) / "answer.json"
        path.write_text(json.dumps(value, ensure_ascii=False))
        return str(path)

    def test_take_prints_the_waiting_requests(self) -> None:
        done = self.run_client("take")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout), [JOB])
        (request,) = self.sayori.requests
        self.assertEqual(request["path"], "/muse/jobs/take")
        self.assertEqual(request["authorization"], f"Bearer {TOKEN}")

    def test_answer_delivers_the_object_for_the_ref(self) -> None:
        done = self.run_client(
            "answer", "--ref", REF, "--file", self.answer_file({"ok": True})
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        (request,) = self.sayori.requests
        self.assertEqual(request["path"], f"/muse/jobs/{REF}/answer")
        self.assertEqual(request["json"], {"answer": {"ok": True}})

    def test_put_item_sends_the_object_and_prints_the_id(self) -> None:
        item = {"kind": "notice", "title": "調べた結果", "body": "本文"}
        done = self.run_client("put-item", "--file", self.answer_file(item))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout), {"id": 7, "created": True})
        (request,) = self.sayori.requests
        self.assertEqual((request["path"], request["json"]), ("/muse/items", item))

    def test_the_inbox_is_read_with_get(self) -> None:
        listed = self.run_client("list-items")
        one = self.run_client("get-item", "--id", "12")
        self.assertEqual((listed.returncode, one.returncode), (0, 0))
        self.assertEqual(json.loads(one.stdout)["path"], "/muse/items/12")
        self.assertEqual(
            [(r["method"], r["path"]) for r in self.sayori.requests],
            [("GET", "/muse/items"), ("GET", "/muse/items/12")],
        )
        self.assertEqual(self.sayori.requests[0]["authorization"], f"Bearer {TOKEN}")
        self.assertNotEqual(self.run_client("get-item", "--id", "0").returncode, 0)
        self.assertNotEqual(
            self.run_client("get-item", "--id", "../jobs/take").returncode, 0
        )
        self.assertEqual(len(self.sayori.requests), 2)

    def test_a_bad_ref_or_answer_is_not_sent(self) -> None:
        cases = [
            ("../../api/items", {"ok": True}),
            ("XYZ", {"ok": True}),
            (REF, ["not", "an", "object"]),
            (REF, {"text": "x" * (256 * 1024)}),
        ]
        for ref, value in cases:
            with self.subTest(ref=ref):
                done = self.run_client(
                    "answer", "--ref", ref, "--file", self.answer_file(value)
                )
                self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.sayori.requests, [])

    def test_refusals_are_explained_without_the_token(self) -> None:
        for status, words in (
            (401, "token is wrong"),
            (409, "already answered"),
            (503, "down"),
        ):
            self.sayori.status = status
            done = self.run_client("take")
            self.assertEqual(done.returncode, 1)
            self.assertIn(f"HTTP {status}", done.stderr)
            self.assertIn(words, done.stderr)
            self.assertNotIn(TOKEN, done.stdout + done.stderr)

    def test_redirects_are_not_followed(self) -> None:
        self.sayori.status = 302
        done = self.run_client("take")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(self.sayori.requests), 1)

    def test_the_token_file_must_be_private(self) -> None:
        self.token_file.chmod(0o644)
        done = self.run_client("take")
        self.assertEqual(done.returncode, 1)
        self.assertIn("mode 0600", done.stderr)
        self.assertEqual(self.sayori.requests, [])

    def test_without_a_token_file_the_fixed_address_and_the_platform_credential_are_needed(
        self,
    ) -> None:
        # No dev address without a token file; the unfilled address is refused before any call.
        self.env = {"PATH": self.env["PATH"], "SAYORI_DEV_BASE": self.sayori.url}
        done = self.run_client("take")
        self.assertEqual(done.returncode, 1)
        self.assertIn("BASE", done.stderr)
        self.assertEqual(self.sayori.requests, [])

    def test_the_dev_address_must_be_this_machine(self) -> None:
        self.env["SAYORI_DEV_BASE"] = "http://example.test:8400"
        done = self.run_client("take")
        self.assertEqual(done.returncode, 1)
        self.assertIn("127.0.0.1", done.stderr)


def errand(state: str, *said: str) -> dict:
    talk = [{"type": "asked", "body": "頼んだ文"}]
    talk += [{"type": "answered", "body": text} for text in said]
    return {"id": 9, "state": state, "title": "t", "talk": talk}


class AskTest(unittest.TestCase):
    setUp = ClientTest.setUp
    run_client = ClientTest.run_client

    def poll_fast(self) -> None:
        self.env["SAYORI_POLL_SECONDS"] = "0.05"

    def text_file(self, text: str) -> str:
        path = Path(self.dir.name) / "ask.txt"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def posts(self) -> list[dict]:
        return [r for r in self.sayori.requests if r.get("method") != "GET"]

    def test_ask_sends_the_words_once_and_waits_for_the_result(self) -> None:
        self.poll_fast()
        self.sayori.errands = [errand("requested"), errand("done", "入れました")]
        done = self.run_client("ask", "--file", self.text_file("明日 15 時に歯医者\n"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            json.loads(done.stdout),
            {
                "id": 9,
                "state": "done",
                "result": "入れました",
                "pending": False,
                "waited": True,
            },
        )
        self.assertEqual(
            [(r["path"], r["json"]) for r in self.posts()],
            [("/muse/requests", {"text": "明日 15 時に歯医者"})],
        )
        reads = [r["path"] for r in self.sayori.requests if r.get("method") == "GET"]
        self.assertEqual(reads, ["/muse/requests/9", "/muse/requests/9"])
        self.assertNotIn(TOKEN, done.stdout + done.stderr)

    def test_ask_gives_up_waiting_and_says_that_it_is_still_pending(self) -> None:
        self.poll_fast()
        self.sayori.errands = [errand("requested")] * 50
        done = self.run_client("ask", "--wait", "1", "--file", self.text_file("x"))
        self.assertEqual(done.returncode, 0)
        out = json.loads(done.stdout)
        self.assertEqual(
            (out["state"], out["result"], out["pending"]), ("requested", None, True)
        )
        self.assertEqual(len(self.posts()), 1)

    def test_an_old_answer_is_not_shown_as_the_result_of_a_follow_up(self) -> None:
        old = errand("requested", "どちらですか？")
        self.sayori.posted = old
        done = self.run_client(
            "ask-more", "--id", "9", "--wait", "0", "--file", self.text_file("1")
        )
        out = json.loads(done.stdout)
        self.assertEqual(
            (out["result"], out["pending"], out["waited"]), (None, True, False)
        )
        self.assertEqual(self.sayori.requests[0]["path"], "/muse/requests/9/followups")
        self.assertEqual(self.sayori.requests[0]["json"], {"text": "1"})
        self.sayori.errands = [old] * 50
        self.poll_fast()
        done = self.run_client(
            "ask-more", "--id", "9", "--wait", "1", "--file", self.text_file("1")
        )
        out = json.loads(done.stdout)
        self.assertEqual(
            (out["result"], out["pending"], out["waited"]), (None, True, True)
        )
        self.assertEqual(done.returncode, 0)

    def test_a_failed_read_after_the_errand_was_taken_still_prints_its_id(self) -> None:
        self.sayori.fail_reads = True
        self.poll_fast()
        done = self.run_client("ask", "--wait", "1", "--file", self.text_file("x"))
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual((out["id"], out["result"], out["pending"]), (9, None, True))
        self.assertEqual(len(self.posts()), 1)

    def test_a_read_that_is_cut_off_still_prints_the_id(self) -> None:
        self.sayori.cut_reads = True
        self.poll_fast()
        done = self.run_client("ask", "--wait", "1", "--file", self.text_file("x"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["id"], 9)
        self.assertIn("note: the errand was taken", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertNotIn(TOKEN, done.stderr)

    def test_a_question_and_a_wait_for_go_are_passed_on(self) -> None:
        for state, said in (
            ("needs_answer", "どちらですか？"),
            ("awaiting_go", "消します"),
        ):
            self.sayori.errands = [errand(state, said)]
            done = self.run_client("ask-result", "--id", "9")
            out = json.loads(done.stdout)
            self.assertEqual(
                (out["state"], out["result"], out["pending"]), (state, said, False)
            )
        self.assertEqual(self.posts(), [])

    def test_a_state_that_is_not_known_is_pending(self) -> None:
        for state, pending in (("working", True), ("undone", False), ("closed", False)):
            self.sayori.errands = [errand(state, "old")]
            out = json.loads(self.run_client("ask-result", "--id", "9").stdout)
            self.assertEqual(out["pending"], pending)
            self.assertEqual(out["result"], None if pending else "old")

    def test_an_empty_or_too_long_errand_or_a_bad_id_is_not_sent(self) -> None:
        for text in ("  \n", "あ" * 2001):
            done = self.run_client("ask", "--file", self.text_file(text))
            self.assertEqual(done.returncode, 1)
        more = self.run_client("ask-more", "--id", "0", "--file", self.text_file("x"))
        self.assertEqual(more.returncode, 2)
        self.assertEqual(self.run_client("ask-result", "--id", "0").returncode, 2)
        self.assertEqual(self.sayori.requests, [])

    def test_the_limit_is_explained(self) -> None:
        self.sayori.status = 429
        done = self.run_client("ask", "--file", self.text_file("x"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("errands today", done.stderr)


if __name__ == "__main__":
    unittest.main()
