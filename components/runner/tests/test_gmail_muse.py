"""Gmail for the digest through 澪 (docs/gmail-muse/DESIGN.md), with made-up answers only."""

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sayori_runner import gmail_muse, gmail_triage, muse, slack, transport
from sayori_runner.cli import default_collectors
from sayori_runner.collect import Result, TwoStep
from sayori_runner.config import load
from sayori_runner.inbox import InboxError
from sayori_runner.muse import JobGroup, Muse

from .test_digest import NOW, PR, DigestCommandTestCase

WAY = Muse("http://ntfy.example.test", "muse-token-SECRET-9", connector=True)
SINCE = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)
ACCOUNT = "ACCOUNT-SECRET@example.test"
SENDER, SUBJECT, SUMMARY = "SENDER-SECRET 山田", "SUBJECT-SECRET 打合せ", "SUMMARY-SECRET 日程"
THREAD = {
    "thread_id": "abc123def4567890",
    "from": SENDER,
    "subject": SUBJECT,
    "category": "action",
    "summary": SUMMARY,
    "needs_reply": False,
    "urgent": False,
}
INFO = THREAD | {"thread_id": "0011223344556677", "category": "info"}
DROP = THREAD | {"thread_id": "8899aabbccddeeff", "category": "drop", "summary": ""}
POST = {"channel": "#seminar", "from": "POSTER-SECRET", "ts": "t1", "summary": "SLACK-SECRET"}
ENV = {gmail_muse.SWITCH: "true", gmail_muse.ACCOUNT: ACCOUNT, "HOME": "/nonexistent"}


def good(*threads: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"ok": True, "searched": True, "truncated": False, "threads": list(threads)} | more


class FakeJobs:
    """Plays inbox-api's job routes for several jobs. `answers[kind]` is what the job of that
    kind becomes after `after` seconds (None: never answered). A fake clock is shared."""

    def __init__(self, answers: dict[str, Any], after: float = 30.0) -> None:
        self.answers = answers
        self.after = after
        self.now = 0.0
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.events: list[str] = []  # "put:<kind>" and "look:<kind>", in order
        self.kinds: dict[str, str] = {}
        self.wakes: list[dict[str, Any]] = []

    def create_job(self, kind: str, request: dict[str, Any]) -> dict[str, Any]:
        ref = f"ref-{len(self.created)}"
        self.created.append((kind, request))
        self.kinds[ref] = kind
        self.events.append(f"put:{kind}")
        return {"ref": ref, "state": "pending"}

    def get_job(self, ref: str) -> dict[str, Any]:
        kind = self.kinds[ref]
        self.events.append(f"look:{kind}")
        answer = self.answers.get(kind)
        if answer is None or self.now < self.after:
            return {"ref": ref, "state": "taken", "answer": None}
        return {"ref": ref, "state": "answered", "answer": answer}

    def request(self, method: str, url: str, token: str, payload: Any = None) -> Any:
        self.wakes.append(payload)
        return transport.Response(200, b"{}")

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def group(self) -> JobGroup:
        return JobGroup(
            self,  # type: ignore[arg-type]
            WAY,
            request=self.request,
            sleep=self.sleep,
            clock=lambda: self.now,
            wall=lambda: 1_800_000_000.0,
        )


def no_drafts(triage: Any, env: Any, sleep: Any) -> gmail_triage.Drafts:
    return gmail_triage.Drafts(by_thread={}, missing=frozenset(), usage={})


def collect(answer: Any, env: dict[str, str] = ENV) -> tuple[Result, FakeJobs]:
    jobs = FakeJobs({gmail_muse.JOB_KIND: answer})
    result = gmail_muse.collector(jobs.group(), env, jobs.sleep, drafts=no_drafts)(SINCE)
    return result, jobs


class CheckTest(unittest.TestCase):
    def test_answers_not_ok_not_searched_or_of_another_shape_fail(self) -> None:
        bad_thread = THREAD | {"thread_id": "NOT-AN-ID"}
        cases = {
            "not ok": good(THREAD, ok=False),
            "ok missing": {"searched": True, "truncated": False, "threads": []},
            "not searched": good(THREAD, searched=False),
            "searched missing": {"ok": True, "truncated": False, "threads": []},
            "searched as text": good(searched="true"),
            "threads not a list": good() | {"threads": {}},
            "truncated missing": {"ok": True, "searched": True, "threads": []},
            "bad thread id": good(bad_thread),
            "bad category": good(THREAD | {"category": "spam"}),
            "needs_reply not bool": good(THREAD | {"needs_reply": "no"}),
            "thread not an object": good() | {"threads": ["x"]},
            "too many": good(*[THREAD | {"thread_id": f"{i:016x}"} for i in range(51)]),
        }
        for name, answer in cases.items():
            with self.subTest(name):
                result, _ = collect(answer)
                self.assertFalse(result.ok)
                self.assertEqual((result.action, result.info), ((), ()))

    def test_a_thread_given_twice_is_one_entry(self) -> None:
        result, _ = collect(good(THREAD | {"category": "info"}, THREAD | {"category": "action"}))
        self.assertTrue(result.ok)
        self.assertEqual((len(result.action), len(result.info)), (1, 0))

    def test_searched_with_no_mail_succeeds(self) -> None:
        result, _ = collect(good())
        self.assertTrue(result.ok)
        self.assertEqual((result.action, result.info, result.note), ((), (), None))

    def test_a_good_answer_becomes_the_same_triage_as_the_cli_gives(self) -> None:
        triage = gmail_muse.check(good(THREAD, INFO, DROP, truncated=True))
        self.assertIsInstance(triage, gmail_triage.Triage)
        self.assertEqual([t.category for t in triage.threads], ["action", "info", "drop"])
        self.assertTrue(triage.truncated)
        result, _ = collect(good(THREAD, INFO, DROP))
        (action,), (info,) = result.action, result.info
        # The same dedupe key and the same link as through the CLI.
        self.assertEqual(action.dedupe_key, "gmail:abc123def4567890")
        self.assertEqual(action.url, "https://mail.google.com/mail/u/0/#all/abc123def4567890")
        self.assertEqual(info.dedupe_key, "gmail:0011223344556677")
        cli = gmail_triage.to_result(triage)
        self.assertEqual(cli.action[0].dedupe_key, action.dedupe_key)
        self.assertEqual(cli.action[0].url, action.url)

    def test_a_link_from_her_answer_is_not_used(self) -> None:
        result, _ = collect(good(THREAD | {"url": "https://evil.example.test/"}))
        self.assertTrue(result.ok)
        self.assertEqual(
            result.action[0].url, "https://mail.google.com/mail/u/0/#all/abc123def4567890"
        )

    def test_drafts_are_still_written_for_threads_that_need_a_reply(self) -> None:
        seen: list[Any] = []

        def drafts(triage: Any, env: Any, sleep: Any) -> gmail_triage.Drafts:
            seen.append(triage)
            return gmail_triage.Drafts({}, frozenset({THREAD["thread_id"]}), {})

        jobs = FakeJobs({gmail_muse.JOB_KIND: good(THREAD | {"needs_reply": True})})
        result = gmail_muse.collector(jobs.group(), ENV, jobs.sleep, drafts=drafts)(SINCE)
        self.assertEqual(len(seen), 1)
        self.assertEqual(result.action[0].caution, gmail_triage.NO_DRAFT)


class RequestTest(unittest.TestCase):
    def test_the_job_names_the_account_the_time_the_limit_and_the_criteria(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            own = Path(home) / ".config" / "sayori" / "triage.md"
            own.parent.mkdir(parents=True)
            own.write_text("OWN-CRITERIA 研究室からは action", encoding="utf-8")
            result, jobs = collect(good(), ENV | {"HOME": home})
        self.assertTrue(result.ok)
        ((kind, request),) = jobs.created
        self.assertEqual(kind, "gmail_triage")
        self.assertEqual(request["account"], ACCOUNT)
        self.assertEqual(request["since"], int(SINCE.timestamp()))
        self.assertEqual(request["limit"], 50)
        self.assertEqual(request["query"], f"is:unread in:inbox after:{int(SINCE.timestamp())}")
        self.assertIn("2026-12-17 18:30（日本時間）", request["text"])
        default = gmail_triage.DEFAULT_CRITERIA.read_text(encoding="utf-8").strip()
        # The owner's file comes after the default criteria, as for the CLI.
        self.assertTrue(request["criteria"].startswith(default))
        self.assertTrue(request["criteria"].endswith("OWN-CRITERIA 研究室からは action"))
        # The wake-up carries no content.
        self.assertNotIn(ACCOUNT, json.dumps(jobs.wakes, ensure_ascii=False))

    def test_without_the_account_muse_is_not_asked_and_gmail_fails(self) -> None:
        for env in ({gmail_muse.SWITCH: "true"}, ENV | {gmail_muse.ACCOUNT: "  "}):
            with self.subTest(env=env):
                result, jobs = collect(good(), env)
                self.assertEqual((result.ok, result.error), (False, "gmail_account_missing"))
                self.assertEqual((jobs.created, jobs.wakes), ([], []))

    def test_without_the_way_to_her_gmail_fails(self) -> None:
        result = gmail_muse.collector(None, ENV)(SINCE)
        self.assertEqual((result.ok, result.error), (False, "muse_not_connected"))


class WiringTest(unittest.TestCase):
    BASE = {
        "SAYORI_INBOX_INTERNAL_TOKEN": "a",
        "SAYORI_PUBLIC_URL": "https://s.example.test",
        "SAYORI_NTFY_TOKEN": "b",
        "SAYORI_GITHUB_OWNER": "octo",
        "SAYORI_MUSE_NTFY_URL": "http://n",
        "SAYORI_MUSE_NTFY_TOKEN": "t",
        "SAYORI_MUSE_CONNECTOR": "true",
        gmail_muse.ACCOUNT: ACCOUNT,
    }

    def collectors(self, env: dict[str, str]) -> dict[str, Any]:
        return dict(default_collectors(load(env, digest=True), env))

    def test_only_the_switch_sends_gmail_to_her(self) -> None:
        without = self.collectors(self.BASE)
        self.assertNotIsInstance(without["gmail"], TwoStep)
        self.assertNotIsInstance(without["slack"], TwoStep)
        for value in ("false", "", "yes"):
            got = self.collectors(self.BASE | {gmail_muse.SWITCH: value})
            self.assertNotIsInstance(got["gmail"], TwoStep)
        on = self.collectors(self.BASE | {gmail_muse.SWITCH: "true"})
        self.assertEqual(list(on), ["github", "github-oracle", "gmail", "slack", "muse"])
        self.assertIsInstance(on["gmail"], TwoStep)
        self.assertIsInstance(on["slack"], TwoStep)

    def test_with_the_switch_but_without_the_connector_gmail_fails(self) -> None:
        env = self.BASE | {gmail_muse.SWITCH: "true", "SAYORI_MUSE_CONNECTOR": ""}
        result = self.collectors(env)["gmail"](SINCE)
        self.assertEqual((result.ok, result.error), (False, "muse_not_connected"))


class GroupTest(unittest.TestCase):
    def test_a_job_that_cannot_be_put_fails_only_its_own_source(self) -> None:
        jobs = FakeJobs({"slack_digest": {"ok": True, "info": [POST]}})
        group = jobs.group()

        def fail(kind: str, request: dict[str, Any]) -> dict[str, Any]:
            raise InboxError("status 503 LEAK")

        gmail = gmail_muse.collector(group, ENV, jobs.sleep, drafts=no_drafts)
        jobs.create_job, real = fail, jobs.create_job  # type: ignore[method-assign]
        gmail.start(SINCE)
        jobs.create_job = real  # type: ignore[method-assign]
        result = gmail(SINCE)
        self.assertEqual((result.ok, result.error), (False, "inbox_failed"))
        self.assertTrue(slack.grouped_collector(group, {})(SINCE).ok)


class DigestTest(DigestCommandTestCase):
    """`digest` with Gmail and Slack through 澪, against the fake inbox for the items."""

    def setUp(self) -> None:
        super().setUp()
        self.answers: dict[str, Any] = {
            "gmail_triage": good(THREAD, INFO),
            "slack_digest": {"ok": True, "info": [POST]},
        }
        self.jobs: list[FakeJobs] = []

    def collectors(self) -> dict:
        jobs = FakeJobs(dict(self.answers))
        self.jobs.append(jobs)
        group = jobs.group()
        return {
            "github": lambda since: Result(ok=True, action=(PR,)),
            "gmail": gmail_muse.collector(group, ENV, jobs.sleep, drafts=no_drafts),
            "slack": slack.grouped_collector(group, {}),
        }

    def test_both_jobs_are_put_before_either_is_waited_for(self) -> None:
        code, out, err = self.digest()
        self.assertEqual((code, err), (0, ""))
        (jobs,) = self.jobs
        self.assertEqual(jobs.events[:2], ["put:gmail_triage", "put:slack_digest"])
        (digest,) = self.digests()
        self.assertIn("SUBJECT-SECRET", digest["body"])
        self.assertIn("SLACK-SECRET", digest["body"])
        keys = [i["dedupe_key"] for i in self.singles()]
        self.assertIn("gmail:abc123def4567890", keys)

    def test_without_any_answer_the_wait_is_at_most_13_minutes_and_the_rest_is_made(self) -> None:
        self.answers = {"gmail_triage": None, "slack_digest": None}
        code, out, err = self.digest()
        self.assertEqual(code, 0)
        (jobs,) = self.jobs
        self.assertLessEqual(jobs.now, muse.TIMEOUT_SECONDS)
        self.assertLessEqual(muse.TIMEOUT_SECONDS, 13 * 60)
        self.assertIn("digest: gmail failed (no_reply)", err)
        self.assertIn("digest: slack failed (no_reply)", err)
        (digest,) = self.digests()
        self.assertIn("TITLE-SECRET", digest["body"])
        self.assertIn("Gmail", digest["body"].split("\n## ")[0])  # 読めませんでした first

    def test_when_only_one_answers_the_other_is_still_in_the_digest(self) -> None:
        for missing, present in (("gmail_triage", "SLACK-SECRET"), ("slack_digest", "SUBJECT")):
            with self.subTest(missing=missing):
                self.inbox.items.clear()
                self.jobs.clear()
                self.answers = {
                    "gmail_triage": good(THREAD, INFO),
                    "slack_digest": {"ok": True, "info": [POST]},
                    missing: None,
                }
                code, _, _ = self.digest()
                self.assertEqual(code, 0)
                self.assertLessEqual(self.jobs[0].now, muse.TIMEOUT_SECONDS)
                (digest,) = self.digests()
                self.assertIn(present, digest["body"])

    def test_a_gmail_failure_keeps_its_time_so_the_next_digest_looks_again(self) -> None:
        self.answers["gmail_triage"] = good(THREAD, searched=False)
        self.assertEqual(self.digest()[0], 0)
        first = self.recorded(self.digests()[0])["cursors"]
        back = (NOW - timedelta(hours=24)).isoformat().replace("+00:00", "Z")
        self.assertEqual(first["gmail"], back)  # not moved on
        self.assertEqual(first["slack"], "2026-12-14T23:30:00Z")
        # The evening digest asks again from the same time.
        self.answers["gmail_triage"] = good(THREAD)
        later = NOW + timedelta(hours=9)
        self.assertEqual(self.digest("evening", later)[0], 0)
        (kind, request), _ = self.jobs[1].created
        self.assertEqual(kind, "gmail_triage")
        self.assertEqual(request["since"], int((NOW - timedelta(hours=24)).timestamp()))
        second = self.recorded(self.digests()[1])["cursors"]
        self.assertEqual(second["gmail"], later.isoformat().replace("+00:00", "Z"))

    def test_the_log_carries_no_sender_subject_summary_or_account(self) -> None:
        self.digest()
        self.answers["gmail_triage"] = good(THREAD, THREAD)  # a failure too
        self.inbox.items.clear()
        self.digest()
        for secret in ("SENDER-SECRET", "SUBJECT-SECRET", "SUMMARY-SECRET", ACCOUNT):
            self.assertNotIn(secret, self.printed)


class DocsTest(unittest.TestCase):
    def test_the_settings_are_written_down(self) -> None:
        deploy = Path(__file__).resolve().parents[3] / "deploy"
        for name in ("sayori.env.example", "README.md"):
            text = (deploy / name).read_text(encoding="utf-8")
            for setting in (gmail_muse.SWITCH, gmail_muse.ACCOUNT):
                with self.subTest(file=name, setting=setting):
                    self.assertIn(setting, text)


if __name__ == "__main__":
    unittest.main()
