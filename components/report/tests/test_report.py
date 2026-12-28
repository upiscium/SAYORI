import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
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

    def run_main(self, code: int = 0, now: float | None = None) -> str:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(sayori_report.main(self.env, now), code)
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

    # --- the state files (section 14)

    SID = "11111111-2222-4333-8444-555555555555"
    NOW = 1_800_000_000  # a fifth minute

    def put_state(self, name: str, hours: float = 1, **fields: str) -> None:
        written = datetime.fromtimestamp(self.NOW, UTC) - timedelta(hours=hours)
        values = {
            "schema": "claude-handoff.status/1",
            "updated_at": written.isoformat(),
            "updated_by": f"{self.SID}（名前）",
            "state": "waiting_human",
        } | fields
        head = "".join(f"{k}: {v}\n" for k, v in values.items())
        path = self.dir / "status" / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\n{head}---\n## 未決事項\n- [ ] A か\n\n## 再開手順\n{SECRET}\n\n## 状況\n書いた\n"
        )
        self.env["SAYORI_REPORT_STATES"] = str(self.dir / "status")

    def states(self, minute: int = 0, code: int = 0) -> Any:
        self.got.clear()
        self.printed = self.run_main(code, self.NOW + minute * 60)
        return json.loads(self.got[0]["raw"])

    def names(self) -> list[str]:
        return [s["name"] for s in self.states()["states"]]

    def test_only_the_files_that_wait_and_not_how_to_go_on(self) -> None:
        self.put_state("app/ok")
        self.put_state("app/newer", hours=0.5)
        self.put_state("app/old", hours=73)
        self.put_state("app/active", state="active")
        self.put_state("app/other", schema="another/1")
        (self.dir / "status" / "app" / "notes.md").write_text(SECRET)
        (self.dir / "status" / "app" / "ok.md.bak").write_text(SECRET)
        self.assertEqual(self.names(), ["app/newer", "app/ok"])
        report = self.states()
        self.assertFalse(report["states_partial"])
        self.assertIn("A か", report["states"][0]["text"])
        self.assertIn("書いた", report["states"][0]["text"])
        self.assertNotIn(SECRET, self.got[0]["raw"])
        self.assertEqual(self.printed, "")

    def test_only_what_is_named_leaves_the_host(self) -> None:
        self.put_state("app/ok", worktree=SECRET, branch=SECRET, repo="octo/app")
        path = self.dir / "status" / "app" / "ok.md"
        head = path.read_text().split("---\n")[1]
        links = f"links:\n  - https://github.com/octo/app/pull/5\n  - /home/{SECRET}\n"
        for hidden in (
            f"## 再開手順\n```sh\n## {SECRET}\n```\n{SECRET}\n",
            f"## 再開手順\n```sh\n## 状況 {SECRET}\n```\n",
            f"### 再開手順\n{SECRET}\n",
            f"## 5. 再開手順\n{SECRET}\n",
            f"##  再開手順\n{SECRET}\n",
            f"  ## 再開手順\n{SECRET}\n",
            f"# 再開手順\n{SECRET}\n",
            f"## メモ\n{SECRET}\n",
            f"再開手順\n----\n{SECRET}\n",
            f"**再開手順**\n{SECRET}\n",
            f"> ## 再開手順\n{SECRET}\n",
            f"```make test```\n## 環境\n{SECRET}\n```\n",
            f"````\n```\n````\n## 環境\n{SECRET}\n```\n",
            f"```\n~~~\n```\n## 環境\n{SECRET}\n~~~\n",
            f"```\n## 環境\n{SECRET}\n",
            f"```\n## 再開手順\n{SECRET}\n",  # the block before it was never closed
        ):
            path.write_text(
                f"---\n{head}{links}---\n{SECRET}\n## 未決事項（1 件）\n- [ ] A か\n{hidden}"
            )
            text = self.states()["states"][0]["text"]
            self.assertNotIn(SECRET, self.got[0]["raw"], hidden)
            self.assertIn("- [ ] A か", text)
            self.assertIn("repo: octo/app", text)
            self.assertIn("  - octo/app#5", text)
        path.write_text(f"---\n{head}---\n## 再開手順\n{SECRET}\n## 次の一手\n### 細目\nB\n")
        self.assertIn("## 次の一手\n### 細目\nB\n", self.states()["states"][0]["text"])

    def test_a_question_is_sent_or_said_to_be_missing(self) -> None:
        self.put_state("app/ok")
        path = self.dir / "status" / "app" / "ok.md"
        head = path.read_text().split("---\n")[1]
        for body, whole in (
            ("## 未決事項（再開手順の前に決める）\n- [ ] Q\n", True),
            ("## 未決事項\n- [x] A\n### 配信の再開\n- [ ] Q\n", True),
            ("## 未決事項\n- [ ] A\n  #12 の再開手順\n- [ ] Q\n", True),
            ("## 未決事項\n- [ ] A\n  ```\n  ## x\n  ```\n- [ ] Q\n", True),
            ("## メモ\n```\n## 未決事項\n- [ ] Q\n", True),  # never closed
            ("## 未決事項\n### 再開手順を変えるか\n- [ ] Q\n", False),
            ("## メモ\n```\n## 未決事項\n- [ ] Q\n```\n", False),
        ):
            path.write_text(f"---\n{head}---\n{body}")
            report = self.states()
            self.assertEqual("- [ ] Q" in report["states"][0]["text"], whole, body)
            self.assertEqual(report["states_partial"], not whole, body)

    def test_nothing_outside_the_folder_and_nothing_that_is_no_file(self) -> None:
        self.put_state("app/ok")
        text = (self.dir / "status" / "app" / "ok.md").read_text()
        (self.dir / "away").mkdir()
        (self.dir / "away" / "out.md").write_text(text)
        for make in (
            lambda p: (p / "app" / "link.md").symlink_to(self.dir / "away" / "out.md"),
            lambda p: (p / "linked").symlink_to(self.dir / "away"),
            lambda p: os.mkfifo(p / "app" / "pipe.md"),
            lambda p: (p / "app" / "long.md").write_text(text + "x" * 1_000_001),
        ):
            self.assertFalse(self.states()["states_partial"])
            make(self.dir / "status")
            report = self.states()
            self.assertEqual([s["name"] for s in report["states"]], ["app/ok"])
            self.assertTrue(report["states_partial"])
            for path in ("app/link.md", "linked", "app/pipe.md", "app/long.md"):
                (self.dir / "status" / path).unlink(missing_ok=True)

    def test_a_time_that_cannot_be_is_said_and_not_sent(self) -> None:
        self.put_state("app/ok")
        for wrong in (
            "9999-12-31T23:59:59+00:00",
            "2099-01-01T00:00:00+09:00",
            "yesterday",
            "2027-01-15T00:00:00",  # of which zone?
        ):
            self.put_state("app/wrong", updated_at=wrong)
            report = self.states()
            self.assertEqual([s["name"] for s in report["states"]], ["app/ok"])
            self.assertTrue(report["states_partial"])

    def test_the_bounds_of_what_is_sent(self) -> None:
        self.put_state("app/ok")
        self.put_state("app/long", next_action="x" * 30_000)
        self.put_state("app/" + "n" * 101)
        report = self.states()
        self.assertEqual([s["name"] for s in report["states"]], ["app/ok"])
        self.assertTrue(report["states_partial"])
        for n in range(60):
            self.put_state(f"many/{n}")
        self.assertEqual(len(self.states()["states"]), 50)

    def test_the_sessions_go_alone_when_the_files_are_refused(self) -> None:
        self.put_state("app/ok")
        self.claude([self.entry()])
        for status in (413, 422, 500):
            self.status = status
            self.got.clear()
            self.run_main(1, self.NOW)
            first, second = (json.loads(g["raw"]) for g in self.got)
            self.assertIn("states", first)
            self.assertEqual(set(second), {"sessions", "partial"})
            self.assertEqual(second["sessions"], first["sessions"])

    def test_an_address_that_cannot_be_used_is_not_printed(self) -> None:
        for address in (
            "https://[secret.host]/x",
            "https://secret．host/x",
            "https://秘密.example/x",
            "https://.secret/x",
            f"https://{'secret' * 12}/x",
            "https://secret.example/a b",
        ):
            self.env["SAYORI_REPORT_URL"] = address
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertIn(sayori_report.main(self.env), (1, 2))
            self.assertNotRegex(out.getvalue() + err.getvalue(), "secret|秘密")

    def test_the_file_of_a_session_that_waits_is_sent(self) -> None:
        self.put_state("app/active", state="active")
        for entry, expected in (
            (self.entry(self.SID), ["app/active"]),
            (self.entry(self.SID, status="busy"), []),
            (self.entry(self.SID, status=None, state="blocked"), ["app/active"]),
        ):
            self.claude([entry])
            self.assertEqual(self.names(), expected)

    def test_every_fifth_minute_and_only_where_it_is_set(self) -> None:
        self.put_state("app/ok")
        self.assertEqual([m for m in range(10) if "states" in self.states(m)], [0, 5])
        del self.env["SAYORI_REPORT_STATES"]
        self.assertNotIn("states", self.states())

    def test_what_cannot_be_read_or_has_no_room_is_said(self) -> None:
        self.put_state("app/ok")
        (self.dir / "status" / "app" / "bad.md").write_bytes(b"---\n\xff")
        report = self.states()
        self.assertEqual((len(report["states"]), report["states_partial"]), (1, True))
        self.assertIn("some state files", self.printed)
        (self.dir / "status" / "app" / "bad.md").unlink()
        for n in range(60):
            self.put_state(f"many/{n}", hours=2, next_action="x" * 7000)
        report = self.states()
        self.assertTrue(report["states_partial"])
        self.assertEqual(report["states"][0]["name"], "app/ok")
        self.assertLess(len(self.got[0]["raw"].encode()), 320_000)

    def test_a_folder_that_is_not_there_is_not_an_empty_one(self) -> None:
        self.env["SAYORI_REPORT_STATES"] = str(self.dir / "nowhere")
        report = self.states()
        self.assertEqual((report["states"], report["sessions"]), (None, []))

    def test_the_files_go_when_the_list_cannot_be_read(self) -> None:
        self.put_state("app/ok")
        self.claude("broken")
        report = self.states(code=1)
        self.assertEqual((report["sessions"], len(report["states"])), (None, 1))
        self.assertTrue(report["states_partial"])  # which others wait is not known

    def test_the_address_can_come_from_a_file(self) -> None:
        url = self.env.pop("SAYORI_REPORT_URL")
        self.env["SAYORI_REPORT_URL_FILE"] = str(self.dir / "url")
        self.assertIn("cannot be read", self.run_main(2))
        (self.dir / "url").write_text(url + "\n")
        self.run_main()
        self.assertEqual(self.sent(), [])
        (self.dir / "url").write_text("http://sayori.example/hosts/report")
        self.assertNotIn("sayori.example", self.run_main(2))  # not in the open, from a file too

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
