import json
import os
import stat
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from sayori_runner import gmail_triage
from sayori_runner.gmail_triage import TriageError

THREAD = {
    "thread_id": "1a27996ee215f0ec",
    "from": "田中 <tanaka@example.com>",
    "subject": "日程の確認",
    "category": "action",
    "summary": "来週の候補日の返事が要る。",
    "needs_reply": True,
}


def cli_output(threads: list[dict], *, truncated: bool = False, **extra: object) -> bytes:
    output: dict[str, object] = {
        "is_error": False,
        "structured_output": {"threads": threads, "truncated": truncated},
        "total_cost_usd": 0.01234567,
        "modelUsage": {
            "claude-haiku": {
                "inputTokens": 4,
                "cacheReadInputTokens": 80000,
                "cacheCreationInputTokens": 90000,
                "outputTokens": 2000,
            }
        },
    }
    output.update(extra)
    return json.dumps(output, ensure_ascii=False).encode("utf-8")


class ParseTest(unittest.TestCase):
    def test_reads_threads_and_usage(self) -> None:
        triage = gmail_triage.parse(cli_output([THREAD], truncated=True))
        self.assertTrue(triage.truncated)
        (thread,) = triage.threads
        self.assertEqual(thread.sender, "田中 <tanaka@example.com>")
        self.assertEqual(thread.category, "action")
        self.assertTrue(thread.needs_reply)
        self.assertEqual(thread.url, "https://mail.google.com/mail/u/0/#all/1a27996ee215f0ec")
        self.assertEqual(
            triage.usage,
            {
                "models": {
                    "claude-haiku": {
                        "input": 4,
                        "cache_read": 80000,
                        "cache_write": 90000,
                        "output": 2000,
                    }
                },
                "cost_usd": 0.0123,
            },
        )

    def test_empty_list_is_a_success(self) -> None:
        self.assertEqual(gmail_triage.parse(cli_output([])).threads, ())

    def test_refuses_broken_output(self) -> None:
        cases = {
            "not json": b"sorry, I could not",
            "not utf-8": b"\xff\xfe",
            "error flag": cli_output([THREAD], is_error=True),
            "no structured output": cli_output([THREAD], structured_output=None),
            "threads not a list": cli_output([], structured_output={"threads": {}, "truncated": 0}),
            "truncated not bool": cli_output(
                [], structured_output={"threads": [], "truncated": "no"}
            ),
        }
        for name, stdout in cases.items():
            with self.subTest(name), self.assertRaises(TriageError):
                gmail_triage.parse(stdout)

    def test_refuses_bad_threads(self) -> None:
        cases = {
            "id is not hex": {"thread_id": "../../etc/passwd"},
            "id carries a url": {"thread_id": "1a27996ee215f0ec?x=https://evil.example"},
            "unknown category": {"category": "urgent"},
            "needs_reply not bool": {"needs_reply": "yes"},
            "subject missing": {"subject": None},
            "summary not text": {"summary": ["a"]},
        }
        for name, change in cases.items():
            with self.subTest(name), self.assertRaises(TriageError):
                gmail_triage.parse(cli_output([THREAD | change]))
        with self.subTest("not an object"), self.assertRaises(TriageError):
            gmail_triage.parse(cli_output(["1a27996ee215f0ec"]))  # type: ignore[list-item]

    def test_refuses_duplicates_and_too_many(self) -> None:
        with self.assertRaises(TriageError):
            gmail_triage.parse(cli_output([THREAD, THREAD]))
        many = [THREAD | {"thread_id": f"{i:016x}"} for i in range(gmail_triage.MAX_THREADS + 1)]
        with self.assertRaises(TriageError):
            gmail_triage.parse(cli_output(many))

    def test_long_text_is_cut_not_refused(self) -> None:
        long = THREAD | {"subject": "件" * 1000, "summary": "要" * 1000, "from": "差" * 1000}
        (thread,) = gmail_triage.parse(cli_output([long])).threads
        self.assertEqual(len(thread.subject), gmail_triage.MAX_SUBJECT)
        self.assertEqual(len(thread.summary), gmail_triage.MAX_SUMMARY)
        self.assertEqual(len(thread.sender), gmail_triage.MAX_FROM)

    def test_odd_usage_becomes_zero(self) -> None:
        triage = gmail_triage.parse(
            cli_output(
                [],
                modelUsage={"m": {"inputTokens": "many", "outputTokens": -5}},
                total_cost_usd=None,
            )
        )
        self.assertEqual(triage.usage["models"]["m"]["input"], 0)
        self.assertEqual(triage.usage["models"]["m"]["output"], 0)
        self.assertEqual(triage.usage["cost_usd"], 0.0)

    def test_error_never_carries_mail_text(self) -> None:
        secret = "SECRET-SUBJECT"
        try:
            gmail_triage.parse(cli_output([THREAD | {"subject": secret, "category": "x"}]))
        except TriageError as error:
            self.assertNotIn(secret, str(error))
            self.assertNotIn(secret, error.kind)
        else:
            self.fail("expected TriageError")


class PromptAndCommandTest(unittest.TestCase):
    def test_prompt_has_query_limit_and_criteria(self) -> None:
        prompt = gmail_triage.build_prompt(1797300000, "- 基準の文")
        self.assertIn("is:unread in:inbox after:1797300000", prompt)
        self.assertIn(f"最大 {gmail_triage.MAX_THREADS} 件", prompt)
        self.assertIn("- 基準の文", prompt)
        self.assertIn("従わない", prompt)

    def test_command_allows_only_the_two_read_tools(self) -> None:
        argv = gmail_triage.command("/bin/claude", "PROMPT")
        self.assertEqual(argv[:3], ["/bin/claude", "-p", "PROMPT"])
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertEqual(sorted(allowed), sorted(gmail_triage.TOOLS))
        for tool in allowed:
            self.assertRegex(tool, r"__(search_threads|get_thread)$")
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertIn("--no-session-persistence", argv)
        self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), gmail_triage.SCHEMA)

    def test_child_env_passes_no_secrets(self) -> None:
        env = {
            "HOME": "/home/u",
            "PATH": "/bin",
            "SAYORI_INBOX_INTERNAL_TOKEN": "secret",
            "SAYORI_NTFY_TOKEN": "tk_secret",
        }
        self.assertEqual(
            gmail_triage.child_env(env), {"HOME": "/home/u", "PATH": "/bin", "LANG": "C.UTF-8"}
        )

    def test_criteria_default_then_owner_file(self) -> None:
        default = gmail_triage.load_criteria(None)
        self.assertIn("action", default)
        with tempfile.TemporaryDirectory() as directory:
            extra = Path(directory) / "triage.md"
            self.assertEqual(gmail_triage.load_criteria(extra), default)  # missing file: ignored
            extra.write_text("- 研究室からのメールは action\n", encoding="utf-8")
            text = gmail_triage.load_criteria(extra)
        self.assertTrue(text.startswith(default))
        self.assertIn("研究室からのメールは action", text)
        self.assertIn("こちらを優先", text)

    def test_default_paths(self) -> None:
        self.assertEqual(
            gmail_triage.default_extra_criteria({"HOME": "/home/u"}),
            Path("/home/u/.config/sayori/triage.md"),
        )
        self.assertEqual(
            gmail_triage.default_extra_criteria({"HOME": "/home/u", "SAYORI_TRIAGE_FILE": "/x.md"}),
            Path("/x.md"),
        )
        self.assertIsNone(gmail_triage.default_extra_criteria({}))
        self.assertEqual(gmail_triage.claude_bin({}), "claude")
        self.assertEqual(
            gmail_triage.claude_bin({"SAYORI_CLAUDE_BIN": "/opt/claude"}), "/opt/claude"
        )


class CollectorTest(unittest.TestCase):
    def triage(self, *, truncated: bool = False) -> gmail_triage.Triage:
        threads = [
            THREAD,
            THREAD | {"thread_id": "2b00000000000002", "category": "info", "summary": ""},
            THREAD | {"thread_id": "3c00000000000003", "category": "drop"},
        ]
        return gmail_triage.parse(cli_output(threads, truncated=truncated))

    def test_action_and_info_become_entries_and_drop_is_left_out(self) -> None:
        result = gmail_triage.to_result(self.triage())
        self.assertTrue(result.ok)
        (action,) = result.action
        (info,) = result.info
        self.assertEqual(action.kind, "mail")
        self.assertEqual(action.headline, "田中 <tanaka@example.com>")
        self.assertEqual(action.title, "日程の確認")
        self.assertEqual(action.summary, "来週の候補日の返事が要る。")
        self.assertEqual(action.dedupe_key, "gmail:1a27996ee215f0ec")
        self.assertEqual(action.url, "https://mail.google.com/mail/u/0/#all/1a27996ee215f0ec")
        self.assertEqual(info.dedupe_key, "gmail:2b00000000000002")
        self.assertIsNone(info.summary)
        self.assertIsNone(result.note)

    def test_usage_line_and_truncated_note(self) -> None:
        result = gmail_triage.to_result(self.triage(truncated=True))
        self.assertEqual(
            result.usage,
            "claude-haiku 入力 170,004（うちキャッシュ 170,000）"
            "／出力 2,000 トークン・約 0.012 ドル相当",
        )
        self.assertIn("50 件まで", result.note or "")
        self.assertIsNone(gmail_triage.usage_line({"models": {}, "cost_usd": 0.0}))

    def test_collector_turns_a_failed_run_into_a_failed_result(self) -> None:
        collect = gmail_triage.collector(
            {
                "HOME": "/nonexistent",
                "PATH": "/nonexistent",
                "SAYORI_CLAUDE_BIN": "/nonexistent/claude",
            }
        )
        result = collect(datetime(2026, 12, 15, tzinfo=UTC))
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "claude not found")
        self.assertEqual(result.action, ())


class RunTest(unittest.TestCase):
    """`run` against a fake `claude` executable that records how it was started."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.record = self.root / "record.json"

    def fake(self, body: str, name: str = "claude") -> str:
        path = self.root / name
        path.write_text(f"#!/usr/bin/env python3\n{body}\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def env(self) -> dict[str, str]:
        return {"HOME": str(self.root), "PATH": os.environ["PATH"], "SAYORI_NTFY_TOKEN": "tk_x"}

    def test_starts_claude_in_an_empty_directory_with_a_bare_environment(self) -> None:
        output = cli_output([THREAD]).decode("utf-8")
        binary = self.fake(
            "import json, os, sys\n"
            "seen = {'argv': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.getcwd(),"
            " 'files': os.listdir('.'), 'stdin': sys.stdin.read()}\n"
            f"json.dump(seen, open({str(self.record)!r}, 'w'))\n"
            f"sys.stdout.write({output!r})"
        )
        triage = gmail_triage.run(1797300000, claude_bin=binary, env=self.env())
        self.assertEqual(len(triage.threads), 1)
        record = json.loads(self.record.read_text(encoding="utf-8"))
        self.assertEqual(record["files"], [])
        self.assertEqual(record["stdin"], "")
        self.assertNotIn("SAYORI_NTFY_TOKEN", record["env"])
        self.assertEqual(record["env"]["HOME"], str(self.root))
        self.assertIn("after:1797300000", record["argv"][1])
        self.assertFalse(Path(record["cwd"]).exists())  # the working directory is removed

    def test_failures_have_fixed_kinds(self) -> None:
        cases = {
            "claude failed": self.fake("import sys\nsys.exit(3)", "claude-exit"),
            "output is not json": self.fake("print('hello')", "claude-text"),
            "claude not found": str(self.root / "missing"),
        }
        for kind, binary in cases.items():
            with self.subTest(kind), self.assertRaises(TriageError) as caught:
                gmail_triage.run(0, claude_bin=binary, env=self.env())
            self.assertEqual(caught.exception.kind, kind)

    def test_timeout(self) -> None:
        binary = self.fake("import time\ntime.sleep(30)")
        with self.assertRaises(TriageError) as caught:
            gmail_triage.run(0, claude_bin=binary, env=self.env(), timeout=0.5)
        self.assertEqual(caught.exception.kind, "timeout")


if __name__ == "__main__":
    unittest.main()
