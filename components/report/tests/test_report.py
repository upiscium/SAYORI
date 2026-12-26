import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import sayori_report

TOKEN = "TOKEN-MARKER-0123456789"
SECRET = "SECRET-PROMPT"


class ReportTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "config" / "sessions").mkdir(parents=True)
        (self.dir / "token").write_text(TOKEN + "\n")
        self.got: list[dict[str, Any]] = []
        self.status = 200
        self.location: str | None = None
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                test.got.append(
                    {"path": self.path, "auth": self.headers["Authorization"], "raw": body.decode()}
                )
                self.send_response(test.status)
                if test.location:
                    self.send_header("Location", test.location)
                self.end_headers()
                self.wfile.write(b'"LEAK-IN-ANSWER"')

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.env = {
            "HOME": str(self.dir),
            "CLAUDE_CONFIG_DIR": str(self.dir / "config"),
            "SAYORI_REPORT_URL": f"http://127.0.0.1:{server.server_address[1]}/hosts/report",
            "SAYORI_REPORT_TOKEN_FILE": str(self.dir / "token"),
            "SAYORI_CLAUDE_BIN": str(self.dir / "claude"),
        }
        self.claude([])

    def claude(self, found: Any, code: int = 0) -> None:
        """A `claude` that answers `agents --json`, and nothing else."""
        text = found if isinstance(found, str) else json.dumps(found)
        path = self.dir / "claude"
        path.write_text(
            f"#!{sys.executable}\nimport sys\n"
            f"assert sys.argv[1:] == ['agents', '--json', '--all']\n"
            f"sys.stdout.write({text!r})\nsys.exit({code})\n"
        )
        path.chmod(0o755)

    def entry(self, sid: str = "s1", pid: int = 7, **more: Any) -> dict[str, Any]:
        return {
            "sessionId": sid,
            "pid": pid,
            "cwd": "/home/someone/private/project",
            "kind": "interactive",
            "startedAt": 1,
            "name": "the name",
            "status": "waiting",
            "waitingFor": "input needed",
        } | more

    def record(self, pid: int = 7, sid: str = "s1", **more: Any) -> None:
        text = json.dumps({"pid": pid, "sessionId": sid, "nameSource": "auto"} | more)
        (self.dir / "config" / "sessions" / f"{pid}.json").write_text(text)

    def run_main(self, code: int = 0) -> str:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(sayori_report.main(self.env), code)
        printed = out.getvalue() + err.getvalue()
        for secret in (TOKEN, SECRET, "LEAK-IN-ANSWER", "127.0.0.1", "someone"):
            self.assertNotIn(secret, printed)
        return printed

    def sent(self) -> Any:
        self.assertEqual(len(self.got), 1)
        self.assertEqual(self.got[0]["auth"], f"Bearer {TOKEN}")
        self.assertEqual(self.got[0]["path"], "/hosts/report")
        return json.loads(self.got[0]["raw"])["sessions"]

    def test_sends_the_list_with_the_folder_name_only(self) -> None:
        self.record(bridgeSessionId="session_01Ab")
        self.claude([self.entry()])
        self.assertEqual(self.run_main(), "")
        self.assertEqual(
            self.sent(),
            [
                {
                    "id": "s1",
                    "name": "the name",
                    "folder": "project",
                    "remote_id": "session_01Ab",
                    "status": "waiting",
                    "waiting_for": "input needed",
                    "state": None,
                }
            ],
        )
        self.assertNotIn("someone", self.got[0]["raw"])

    def test_a_name_that_is_still_the_prompt_is_not_sent(self) -> None:
        self.record(nameSource=None)
        self.claude([self.entry(name=SECRET), self.entry("s2", 8, name=SECRET)])
        self.run_main()
        self.assertEqual([s["name"] for s in self.sent()], [None, None])
        self.assertNotIn(SECRET, self.got[0]["raw"])

    def test_a_record_of_another_session_is_not_used(self) -> None:
        self.record(sid="other", bridgeSessionId="session_01Ab")
        self.claude([self.entry()])
        self.run_main()
        self.assertIsNone(self.sent()[0]["remote_id"])

    def test_the_folders_of_the_workers_are_left_out(self) -> None:
        self.env["SAYORI_REPORT_EXCLUDE"] = "/w/worktrees:/home/me/main"
        folders = ["/w/worktrees/70/x", "/w/worktrees", "/home/me/main", "/home/me/main2", "/w"]
        self.claude([self.entry(f"s{i}", cwd=cwd) for i, cwd in enumerate(folders)])
        self.run_main()
        self.assertEqual([s["id"] for s in self.sent()], ["s3", "s4"])

    def test_no_session_is_an_empty_list(self) -> None:
        self.run_main()
        self.assertEqual(self.sent(), [])

    def test_a_list_that_cannot_be_read_is_not_sent_as_empty(self) -> None:
        shapes = {
            "not json": "<html>" + SECRET,
            "an object": {"sessions": []},
            "too long": [self.entry()] * 201,
        }
        for name, found in shapes.items():
            with self.subTest(name):
                self.got.clear()
                self.claude(found)
                self.assertIn("report: ", self.run_main(1))
                self.assertIsNone(self.sent())

    def test_an_entry_that_cannot_be_read_makes_the_list_partial(self) -> None:
        for missing in ("sessionId", "status", "cwd"):
            with self.subTest(missing):
                self.got.clear()
                bad = {k: v for k, v in self.entry("bad").items() if k != missing}
                self.claude([bad, self.entry()])
                self.assertIn("some entries", self.run_main(1))
                self.assertEqual([s["id"] for s in self.sent()], ["s1"])
                self.assertIs(json.loads(self.got[0]["raw"])["partial"], True)

    def test_a_background_session_without_a_session_id_goes_by_its_short_one(self) -> None:
        self.claude([self.entry(None, id="1a2b3c4d")])
        self.run_main()
        self.assertEqual(self.sent()[0]["id"], "1a2b3c4d")
        self.assertIs(json.loads(self.got[0]["raw"])["partial"], False)

    def test_only_the_oldest_ended_sessions_are_left_out(self) -> None:
        ended = [
            {"sessionId": f"e{i}", "cwd": "/w", "state": "done", "startedAt": i} for i in range(250)
        ]
        self.claude([*ended, self.entry(name="あ" * 80, cwd="/" + "い" * 80)])
        self.run_main()
        ids = [s["id"] for s in self.sent()]
        self.assertEqual((len(ids), ids[0], ids[-1]), (200, "e51", "s1"))

    def test_the_folders_left_out_take_no_room(self) -> None:
        self.env["SAYORI_REPORT_EXCLUDE"] = "/w/worktrees"
        workers = [self.entry(f"w{i}", cwd="/w/worktrees/1") for i in range(250)]
        self.claude([*workers, self.entry()])
        self.run_main()
        self.assertEqual([s["id"] for s in self.sent()], ["s1"])

    def test_the_largest_report_fits(self) -> None:
        self.record(bridgeSessionId="session_" + "x" * 80)
        entry = self.entry("a" * 36, name="あ" * 90, cwd="/" + "い" * 80, state="blocked")
        self.claude([entry] * 200)
        self.run_main()
        self.assertLess(len(self.got[0]["raw"].encode()), 128 * 1024)

    def test_a_claude_that_fails_or_is_missing(self) -> None:
        self.claude([], code=3)
        self.assertIn("ended with 3", self.run_main(1))
        self.assertIsNone(self.sent())
        self.got.clear()
        (self.dir / "claude").unlink()
        self.assertIn("did not start", self.run_main(1))
        self.assertIsNone(self.sent())

    def test_a_refused_report_is_said(self) -> None:
        self.status = 401
        self.assertIn("not sent, status 401", self.run_main(1))

    def test_a_redirect_is_not_followed(self) -> None:
        self.status, self.location = 307, self.env["SAYORI_REPORT_URL"]
        self.assertIn("status 307", self.run_main(1))
        self.assertEqual(len(self.got), 1)

    def test_nobody_listens(self) -> None:
        self.env["SAYORI_REPORT_URL"] = "http://127.0.0.1:1/hosts/report"
        self.assertIn("not sent, no answer", self.run_main(1))

    def test_the_token_never_crosses_the_network_in_the_clear(self) -> None:
        for url in ("http://sayori.test/hosts/report", "ftp://127.0.0.1/", ""):
            with self.subTest(url):
                self.env["SAYORI_REPORT_URL"] = url
                self.assertIn("must be https", self.run_main(2))
        self.assertEqual(self.got, [])

    def test_no_token(self) -> None:
        for text in ("", "a\nb"):
            (self.dir / "token").write_text(text)
            self.assertIn("SAYORI_REPORT_TOKEN_FILE", self.run_main(2))
        (self.dir / "token").unlink()
        self.assertIn("SAYORI_REPORT_TOKEN_FILE", self.run_main(2))
        self.assertEqual(self.got, [])


if __name__ == "__main__":
    unittest.main()
