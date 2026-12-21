"""The commands, run through `main` against the fake inbox-api and the fake ntfy."""

import io
import json
import subprocess
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from sayori_runner import transport
from sayori_runner.cli import default_collectors, main
from sayori_runner.collect import Entry, Result, gmail_placeholder
from sayori_runner.config import load

from .fakes import FakeGh, FakeInbox, FakeNtfy, closed_port_url, gh_pr

INBOX_TOKEN = "inbox-token-SECRET-1"
NTFY_TOKEN = "ntfy-token-SECRET-2"
BODY = "BODY-SECRET-3 メールの中身"
PUBLIC_URL = "https://sayori.example.test"
NOW = datetime(2026, 12, 14, 23, 30, tzinfo=UTC)  # 2026-12-15 08:30 in Japan
# What the collectors of these tests return: one line for the digest, no single item.
INFO = Entry("mail", "差出人", BODY, "https://mail.example.test/t/1", "gmail:t1")
COLLECTORS = {
    "github": lambda since: Result(ok=True),
    "gmail": lambda since: Result(ok=True, info=(INFO,)),
}
DIGEST_LINES = [
    "digest: github ok (0 action, 0 info)",
    "digest: gmail ok (0 action, 1 info)",
    "digest: created 0 items",
]


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.inbox = FakeInbox(INBOX_TOKEN)
        self.addCleanup(self.inbox.close)
        self.ntfy = FakeNtfy(NTFY_TOKEN)
        self.addCleanup(self.ntfy.close)
        self.env = {
            "SAYORI_INBOX_URL": self.inbox.url,
            "SAYORI_INBOX_INTERNAL_TOKEN": INBOX_TOKEN,
            "SAYORI_PUBLIC_URL": PUBLIC_URL,
            "SAYORI_NTFY_URL": self.ntfy.url,
            "SAYORI_NTFY_TOPIC": "sayori-test",
            "SAYORI_NTFY_TOKEN": NTFY_TOKEN,
            "SAYORI_GITHUB_OWNER": "octo",
        }
        self.printed = ""  # everything any run wrote to stdout and stderr

    def run_main(self, *argv: str, now: datetime = NOW, collectors=None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = main(
            list(argv),
            env=self.env,
            now=lambda: now,
            collectors=COLLECTORS if collectors is None else collectors,
            stdout=out,
            stderr=err,
        )
        self.printed += out.getvalue() + err.getvalue()
        return code, out.getvalue(), err.getvalue()

    def notified_calls(self) -> list[str]:
        return [r["path"] for r in self.inbox.requests if r["path"].endswith("/notified")]

    def assert_no_secrets_printed(self) -> None:
        for secret in (INBOX_TOKEN, NTFY_TOKEN, "BODY-SECRET", "LEAK-IN-ERROR-BODY", "Bearer"):
            self.assertNotIn(secret, self.printed)


class DigestTest(RunnerTestCase):
    def test_creates_one_item_and_notifies_once(self) -> None:
        code, out, err = self.run_main("digest", "--slot", "morning")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(
            out.splitlines(),
            [
                *DIGEST_LINES,
                "digest: created item 12",
                "digest: recorded state on item 12",
                "notify: sent item 12",
            ],
        )
        self.assertEqual(len(self.inbox.items), 1)
        item = self.inbox.items[0]
        self.assertEqual(
            {k: item[k] for k in ("kind", "source", "title", "dedupe_key")},
            {
                "kind": "notice",
                "source": "sayori",
                "title": "12/15 朝のまとめ",
                "dedupe_key": "digest:2026-12-15:morning",
            },
        )
        self.assertIn(BODY, item["body"])
        self.assertTrue(self.inbox.notified(item))
        self.assertEqual(len(self.ntfy.requests), 1)
        self.assertEqual(self.notified_calls(), ["/internal/items/12/notified"])

    def test_second_start_of_the_same_run_adds_nothing(self) -> None:
        self.assertEqual(self.run_main("digest", "--slot", "morning")[0], 0)
        code, out, _ = self.run_main("digest", "--slot", "morning")
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            [*DIGEST_LINES, "digest: item 12 already exists", "notify: already sent item 12"],
        )
        self.assertEqual(len(self.inbox.items), 1)
        self.assertEqual(len(self.ntfy.requests), 1)
        self.assertEqual(len(self.notified_calls()), 1)

    def test_other_slot_and_other_day_are_separate_runs(self) -> None:
        self.run_main("digest", "--slot", "morning")
        self.run_main("digest", "--slot", "evening")
        self.run_main("digest", "--slot", "morning", now=datetime(2026, 12, 15, 23, 30, tzinfo=UTC))
        self.assertEqual(
            [(i["dedupe_key"], i["title"]) for i in self.inbox.items],
            [
                ("digest:2026-12-15:morning", "12/15 朝のまとめ"),
                ("digest:2026-12-15:evening", "12/15 夕のまとめ"),
                ("digest:2026-12-16:morning", "12/16 朝のまとめ"),
            ],
        )
        self.assertEqual(len(self.ntfy.messages), 3)

    def test_default_collectors_are_github_and_gmail(self) -> None:
        # Not called here: the defaults would run the real `gh` and the real Claude CLI.
        collectors = default_collectors(load(self.env, digest=True), self.env)
        self.assertEqual(set(collectors), {"github", "github-oracle", "gmail"})
        self.assertIsNot(collectors["gmail"], gmail_placeholder)
        self.assertEqual(gmail_placeholder(NOW), Result(ok=True, action=(), info=(), usage=None))

    def test_collector_exception_counts_as_that_source_failing(self) -> None:
        def broken(since: datetime) -> Result:
            raise RuntimeError("BODY-SECRET in the exception message")

        collectors = {"github": broken, "gmail": COLLECTORS["gmail"]}
        code, _, err = self.run_main("digest", "--slot", "morning", collectors=collectors)
        self.assertEqual(code, 0)
        self.assertIn("digest: github failed (RuntimeError)", err)
        self.assertIn("> GitHub を読めませんでした。", self.inbox.items[0]["body"])
        self.assert_no_secrets_printed()

    def test_inbox_failure_exits_1_without_notifying(self) -> None:
        for status in (500, 401):
            with self.subTest(status=status):
                self.inbox.fail_status = status
                code, _, err = self.run_main("digest", "--slot", "morning")
                self.assertEqual(code, 1)
                self.assertIn(f"status {status}", err)
                self.assertEqual(self.ntfy.requests, [])
        self.assert_no_secrets_printed()


class WatchdogTest(RunnerTestCase):
    def test_digest_present_creates_and_sends_nothing(self) -> None:
        self.inbox.add_item(dedupe_key="digest:2026-12-15:morning", body=BODY)
        code, out, err = self.run_main("watchdog", "--slot", "morning")
        self.assertEqual((code, out, err), (0, "watchdog: digest present\n", ""))
        self.assertEqual(len(self.inbox.items), 1)
        self.assertEqual([r["method"] for r in self.inbox.requests], ["GET"])
        self.assertEqual(
            self.inbox.requests[0]["path"], "/internal/items/by-key/digest%3A2026-12-15%3Amorning"
        )
        self.assertEqual(self.ntfy.requests, [])

    def test_digest_missing_creates_one_notice_and_notifies_once(self) -> None:
        # Another slot's digest does not count as this run's digest.
        self.inbox.add_item(dedupe_key="digest:2026-12-15:evening")
        code, out, err = self.run_main("watchdog", "--slot", "morning")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(
            out.splitlines(),
            ["watchdog: digest missing", "watchdog: created item 13", "notify: sent item 13"],
        )
        self.assertEqual(len(self.inbox.items), 2)
        notice = self.inbox.items[1]
        self.assertEqual(notice["kind"], "notice")
        self.assertEqual(notice["source"], "sayori")
        self.assertEqual(notice["title"], "12/15 朝のまとめを作れませんでした")
        self.assertEqual(notice["dedupe_key"], "digest-missed:2026-12-15:morning")
        self.assertIn(
            "予定の時刻から 30 分たっても、まとめが受信箱に入りませんでした。", notice["body"]
        )
        self.assertEqual(len(self.ntfy.messages), 1)
        self.assertEqual(self.ntfy.messages[0]["title"], "12/15 朝のまとめを作れませんでした")
        self.assertEqual(self.ntfy.messages[0]["click"], f"{PUBLIC_URL}/?item=13")
        self.assertTrue(self.inbox.notified(notice))

        # A second start of the same run adds neither a notice nor a notification.
        self.assertEqual(self.run_main("watchdog", "--slot", "morning")[0], 0)
        self.assertEqual(len(self.inbox.items), 2)
        self.assertEqual(len(self.ntfy.requests), 1)

    def assert_unreachable_alert(self) -> None:
        code, out, err = self.run_main("watchdog", "--slot", "morning")
        self.assertEqual(code, 1)
        self.assertIn("inbox unreachable", err)
        self.assertEqual(len(self.ntfy.messages), 1)
        message = self.ntfy.messages[0]
        self.assertEqual(message["title"], "受信箱に繋がりません")
        self.assertEqual(message["topic"], "sayori-test")
        self.assertNotIn("click", message)
        self.assertEqual(self.inbox.items, [])
        self.assert_no_secrets_printed()

    def test_inbox_connection_refused_sends_only_the_alert(self) -> None:
        self.env["SAYORI_INBOX_URL"] = closed_port_url()
        self.assert_unreachable_alert()
        self.assertEqual(self.inbox.requests, [])

    def test_inbox_5xx_sends_only_the_alert(self) -> None:
        self.inbox.fail_status = 503
        self.assert_unreachable_alert()

    def test_inbox_unreachable_and_ntfy_down_still_exits_1(self) -> None:
        self.env["SAYORI_INBOX_URL"] = closed_port_url()
        self.ntfy.status = 500
        code, _, err = self.run_main("watchdog", "--slot", "morning")
        self.assertEqual(code, 1)
        self.assertIn("ntfy failed", err)
        self.assert_no_secrets_printed()


class NtfyFailureTest(RunnerTestCase):
    def test_non_200_leaves_notified_unrecorded_and_next_start_sends(self) -> None:
        for status in (500, 403, 204):
            with self.subTest(status=status):
                self.inbox.items.clear()
                self.ntfy.status = status
                code, out, err = self.run_main("digest", "--slot", "morning")
                self.assertEqual(code, 1)
                self.assertIn(f"ntfy failed (status {status})", err)
                self.assertNotIn("notify: sent", out)
                self.assertEqual(len(self.inbox.items), 1)  # the item stays in the inbox
                self.assertFalse(self.inbox.notified(self.inbox.items[0]))
                self.assertEqual(self.notified_calls(), [])
                self.assertEqual(self.ntfy.messages, [])

                self.ntfy.status = 200
                code, out, _ = self.run_main("digest", "--slot", "morning")
                self.assertEqual(code, 0)
                self.assertIn("notify: sent item 12", out)
                self.assertEqual(len(self.inbox.items), 1)
                self.assertEqual(len(self.ntfy.messages), 1)
                self.assertTrue(self.inbox.notified(self.inbox.items[0]))
                self.ntfy.messages.clear()
                self.inbox.requests.clear()
        self.assert_no_secrets_printed()

    def test_connection_refused_exits_1_without_notified(self) -> None:
        self.env["SAYORI_NTFY_URL"] = closed_port_url()
        code, _, err = self.run_main("digest", "--slot", "morning")
        self.assertEqual(code, 1)
        self.assertIn("ntfy failed (connection failed)", err)
        self.assertEqual(self.notified_calls(), [])

    def test_timeout_exits_1_without_notified(self) -> None:
        self.ntfy.delay = 1.0
        with mock.patch.object(transport, "TIMEOUT_SECONDS", 0.2):
            code, _, err = self.run_main("digest", "--slot", "morning")
        self.assertEqual(code, 1)
        self.assertIn("ntfy failed (timed out)", err)
        self.assertEqual(self.notified_calls(), [])

    def test_redirect_is_not_followed(self) -> None:
        other = FakeNtfy(NTFY_TOKEN)
        self.addCleanup(other.close)
        self.ntfy.status = 307
        self.ntfy.headers = {"Location": other.url + "/"}
        code, _, err = self.run_main("digest", "--slot", "morning")
        self.assertEqual(code, 1)
        self.assertIn("ntfy failed (status 307)", err)
        self.assertEqual(other.requests, [])
        self.assertEqual(self.notified_calls(), [])

    def test_no_retry(self) -> None:
        self.ntfy.status = 500
        self.run_main("digest", "--slot", "morning")
        self.assertEqual(len(self.ntfy.requests), 1)

    def test_timeout_is_ten_seconds(self) -> None:
        self.assertEqual(transport.TIMEOUT_SECONDS, 10)

    def test_watchdog_notice_also_fails_with_1(self) -> None:
        self.ntfy.status = 500
        code, _, _ = self.run_main("watchdog", "--slot", "morning")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.inbox.items), 1)
        self.assertFalse(self.inbox.notified(self.inbox.items[0]))


class NtfyContentTest(RunnerTestCase):
    def test_only_title_kind_and_link_are_sent(self) -> None:
        self.run_main("digest", "--slot", "morning")
        self.assertEqual(
            self.ntfy.messages,
            [
                {
                    "topic": "sayori-test",
                    "title": "12/15 朝のまとめ",
                    "message": "知らせ",
                    "click": f"{PUBLIC_URL}/?item=12",
                }
            ],
        )
        self.assertEqual(self.ntfy.requests[0]["authorization"], f"Bearer {NTFY_TOKEN}")
        self.assertNotIn("BODY-SECRET", self.ntfy.requests[0]["raw"])
        self.assertNotIn(INBOX_TOKEN, self.ntfy.requests[0]["raw"])

    def test_approval_item_sends_neither_body_nor_draft(self) -> None:
        # The digest's key already belongs to an approval item with a draft.
        self.inbox.add_item(
            kind="approval",
            title="返信の下書き",
            body=BODY,
            draft="DRAFT-SECRET-4 下書き",
            dedupe_key="digest:2026-12-15:morning",
        )
        self.env["SAYORI_PUBLIC_URL"] = PUBLIC_URL + "/"  # a trailing slash is not doubled
        self.assertEqual(self.run_main("digest", "--slot", "morning")[0], 0)
        self.assertEqual(
            self.ntfy.messages,
            [
                {
                    "topic": "sayori-test",
                    "title": "返信の下書き",
                    "message": "GO 待ち",
                    "click": f"{PUBLIC_URL}/?item=12",
                }
            ],
        )
        raw = self.ntfy.requests[0]["raw"]
        self.assertNotIn("BODY-SECRET", raw)
        self.assertNotIn("DRAFT-SECRET", raw)
        self.assertNotIn("DRAFT-SECRET", self.printed)
        self.assert_no_secrets_printed()


class NotifyCommandTest(RunnerTestCase):
    def test_sends_with_the_id_as_title_and_records_notified(self) -> None:
        self.inbox.add_item(title="本当の題", body=BODY)
        code, out, err = self.run_main("notify", "--item", "12")
        self.assertEqual((code, out, err), (0, "notify: sent item 12\n", ""))
        self.assertEqual(len(self.ntfy.messages), 1)
        self.assertEqual(self.ntfy.messages[0]["title"], "項目 12")
        self.assertEqual(self.ntfy.messages[0]["click"], f"{PUBLIC_URL}/?item=12")
        self.assertNotIn("BODY-SECRET", self.ntfy.requests[0]["raw"])
        self.assertEqual([r["path"] for r in self.inbox.requests], ["/internal/items/12/notified"])
        self.assertTrue(self.inbox.notified(self.inbox.items[0]))

    def test_first_false_is_not_a_failure(self) -> None:
        self.inbox.add_item()
        self.run_main("notify", "--item", "12")
        code, out, _ = self.run_main("notify", "--item", "12")
        self.assertEqual(code, 0)
        self.assertIn("notify: sent item 12", out)
        self.assertEqual(len(self.ntfy.messages), 2)  # `events` is not checked by this command

    def test_ntfy_failure_does_not_record_notified(self) -> None:
        self.inbox.add_item()
        self.ntfy.status = 500
        self.assertEqual(self.run_main("notify", "--item", "12")[0], 1)
        self.assertEqual(self.inbox.requests, [])

    def test_unknown_item_exits_1(self) -> None:
        code, _, err = self.run_main("notify", "--item", "99")
        self.assertEqual(code, 1)
        self.assertIn("inbox failed (status 404)", err)


class MissingSettingsTest(RunnerTestCase):
    REQUIRED = ("SAYORI_INBOX_INTERNAL_TOKEN", "SAYORI_PUBLIC_URL", "SAYORI_NTFY_TOKEN")
    OWNER = "SAYORI_GITHUB_OWNER"
    COMMANDS = (("digest", "--slot", "morning"), ("watchdog", "--slot", "morning"))

    def test_each_missing_variable_exits_2_without_any_request(self) -> None:
        full = dict(self.env)
        for name in self.REQUIRED:
            for value in (None, "", "  "):
                for argv in (*self.COMMANDS, ("notify", "--item", "12")):
                    with self.subTest(name=name, value=value, command=argv[0]):
                        self.env = {k: v for k, v in full.items() if k != name}
                        if value is not None:
                            self.env[name] = value
                        code, out, err = self.run_main(*argv)
                        self.assertEqual(code, 2)
                        self.assertEqual(out, "")
                        self.assertIn(name, err)
                        for other in self.REQUIRED:
                            if other != name:
                                self.assertNotIn(other, err)
        self.assertEqual(self.inbox.requests, [])
        self.assertEqual(self.ntfy.requests, [])
        self.assert_no_secrets_printed()

        # With every variable set, the same commands do send requests.
        self.env = full
        self.assertEqual(self.run_main("digest", "--slot", "morning")[0], 0)
        self.assertTrue(self.inbox.requests)
        self.assertTrue(self.ntfy.requests)

    def test_github_owner_is_required_by_digest_only(self) -> None:
        full = dict(self.env)
        for value in (None, "", "  "):
            with self.subTest(value=value):
                self.env = {k: v for k, v in full.items() if k != self.OWNER}
                if value is not None:
                    self.env[self.OWNER] = value
                code, out, err = self.run_main("digest", "--slot", "morning")
                self.assertEqual((code, out), (2, ""))
                self.assertIn(self.OWNER, err)
                for other in self.REQUIRED:
                    self.assertNotIn(other, err)
                self.assertEqual(self.inbox.requests, [])
                self.assertEqual(self.ntfy.requests, [])
        # `watchdog` and `notify` work as before without it.
        self.assertEqual(self.run_main("watchdog", "--slot", "morning")[0], 0)
        self.assertEqual(self.run_main("notify", "--item", "12")[0], 0)
        self.assertEqual(load(full, digest=True).github_owner, "octo")

    def test_all_missing_names_are_listed(self) -> None:
        self.env = {"SAYORI_INBOX_URL": self.inbox.url, "SAYORI_NTFY_URL": self.ntfy.url}
        code, _, err = self.run_main("digest", "--slot", "morning")
        self.assertEqual(code, 2)
        for name in (*self.REQUIRED, self.OWNER):
            self.assertIn(name, err)

    def test_defaults_for_the_optional_variables(self) -> None:
        config = load(
            {
                "SAYORI_INBOX_INTERNAL_TOKEN": INBOX_TOKEN,
                "SAYORI_PUBLIC_URL": PUBLIC_URL,
                "SAYORI_NTFY_TOKEN": NTFY_TOKEN,
            }
        )
        self.assertEqual(config.inbox_url, "http://127.0.0.1:8400")
        self.assertEqual(config.ntfy_url, "http://127.0.0.1:3401")
        self.assertEqual(config.ntfy_topic, "sayori")
        self.assertNotIn(INBOX_TOKEN, repr(config))
        self.assertNotIn(NTFY_TOKEN, repr(config))

    def test_bad_command_line_exits_2(self) -> None:
        for argv in (["digest"], ["digest", "--slot", "noon"], ["notify", "--item", "abc"], []):
            with self.subTest(argv=argv), mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(argv, env=self.env)
                self.assertEqual(raised.exception.code, 2)
        self.assertEqual(self.inbox.requests, [])


class OutputTest(RunnerTestCase):
    def test_no_body_key_or_token_in_stdout_or_stderr(self) -> None:
        # Successes.
        self.run_main("digest", "--slot", "morning")
        self.run_main("digest", "--slot", "morning")
        self.run_main("watchdog", "--slot", "morning")
        self.run_main("watchdog", "--slot", "evening")
        self.run_main("notify", "--item", "12")
        # ntfy failures.
        self.ntfy.status = 500
        self.run_main("digest", "--slot", "evening")
        self.run_main("notify", "--item", "12")
        self.env["SAYORI_NTFY_URL"] = closed_port_url()
        self.run_main("digest", "--slot", "evening")
        # inbox failures (the fake puts a marker into its error bodies).
        for status in (500, 401, 422):
            self.inbox.fail_status = status
            self.run_main("digest", "--slot", "evening")
            self.run_main("watchdog", "--slot", "evening")
            self.run_main("notify", "--item", "12")
        self.assertIn("digest: created item 12", self.printed)
        self.assertIn("ntfy failed", self.printed)
        self.assertIn("inbox failed", self.printed)
        self.assertIn("inbox unreachable", self.printed)
        self.assert_no_secrets_printed()
        self.assertNotIn("新しいもの", self.printed)
        self.assertNotIn("mail.example.test", self.printed)
        self.assertNotIn("30 分たっても", self.printed)


class ModuleEntryTest(unittest.TestCase):
    """`python3 -m sayori_runner` as a child process, with the real environment handling."""

    ROOT = Path(__file__).resolve().parent.parent

    def run_module(self, env: dict[str, str], *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "sayori_runner", *argv],
            cwd=self.ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_runs_with_settings_and_exits_2_without(self) -> None:
        inbox, ntfy, gh = FakeInbox(INBOX_TOKEN), FakeNtfy(NTFY_TOKEN), FakeGh()
        self.addCleanup(inbox.close)
        self.addCleanup(ntfy.close)
        self.addCleanup(gh.close)
        gh.prs = [gh_pr("octo/app", 7, "PR-TITLE-SECRET")]
        gh.write()
        # A fake Claude CLI next to the fake `gh`: it finds no unread mail.
        claude = Path(gh.dir) / "claude"
        tools = ["mcp__claude_ai_Gmail__search_threads", "mcp__claude_ai_Gmail__get_thread"]
        use = {"type": "tool_use", "id": "t1", "name": tools[0]}
        events = [
            {"type": "system", "subtype": "init", "tools": tools},
            {"type": "assistant", "message": {"content": [use]}},
            {
                "type": "user",
                "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]},
            },
            {
                "type": "result",
                "is_error": False,
                "structured_output": {"threads": [], "truncated": False},
            },
        ]
        stream = "\n".join(json.dumps(event) for event in events)
        claude.write_text(
            f"#!{sys.executable}\nimport sys\nsys.stdout.write({stream!r})\n", encoding="utf-8"
        )
        claude.chmod(0o755)
        env = {
            "PATH": str(gh.dir),  # the only `gh` and `claude` the child can find are the fakes
            "SAYORI_GITHUB_OWNER": "octo",
            "SAYORI_INBOX_URL": inbox.url,
            "SAYORI_PUBLIC_URL": PUBLIC_URL,
            "SAYORI_NTFY_URL": ntfy.url,
        }
        done = self.run_module(env, "digest", "--slot", "morning")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stdout, "")
        self.assertIn("SAYORI_INBOX_INTERNAL_TOKEN", done.stderr)
        self.assertIn("SAYORI_NTFY_TOKEN", done.stderr)
        self.assertNotIn("SAYORI_PUBLIC_URL", done.stderr)
        self.assertEqual(inbox.requests + ntfy.requests, [])
        self.assertEqual(gh.calls, [])

        env |= {"SAYORI_INBOX_INTERNAL_TOKEN": INBOX_TOKEN, "SAYORI_NTFY_TOKEN": NTFY_TOKEN}
        done = self.run_module(env, "digest", "--slot", "morning")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            done.stdout.splitlines(),
            [
                "digest: github ok (1 action, 0 info)",
                "digest: github-oracle ok (0 action, 0 info)",
                "digest: gmail ok (0 action, 0 info)",
                "digest: created 1 items",
                "digest: created item 13",
                "digest: recorded state on item 13",
                "notify: sent item 13",
            ],
        )
        self.assertEqual(inbox.items[0]["dedupe_key"], "github:pr:octo/app#7")
        self.assertRegex(inbox.items[1]["dedupe_key"], r"\Adigest:\d{4}-\d\d-\d\d:morning\Z")
        self.assertIn("--owner=octo", gh.calls[0])
        self.assertEqual(len(ntfy.messages), 1)
        for secret in (INBOX_TOKEN, NTFY_TOKEN, "PR-TITLE-SECRET", "github.com"):
            self.assertNotIn(secret, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
