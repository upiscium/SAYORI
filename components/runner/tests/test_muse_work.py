"""澪's items in `work` and in the digest, against an in-memory inbox."""

import io
import unittest
from datetime import UTC, datetime
from typing import Any
from unittest import mock

from sayori_runner import muse_work, render, work
from sayori_runner.commands import Context
from sayori_runner.config import Config
from sayori_runner.inbox import InboxError
from sayori_runner.muse import Muse, MuseError
from sayori_runner.ntfy import NtfyError

WAY = Muse("http://ntfy.example.test", "token", connector=True)
CONFIG = Config("http://inbox", "http://sayori.example.test", "http://ntfy", "t", "a", "b")
DRAFT = "承認した文面 DRAFT-SECRET"


class Box:
    """The inbox as the runner sees it: items with records, and jobs."""

    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.jobs: dict[str, dict[str, Any]] = {}
        self.created: list[tuple[str, dict[str, Any], int | None]] = []
        self.fail_comment = False

    def add(self, item_id: int, state: str, kind: str = "approval", **more: Any) -> dict[str, Any]:
        row = {
            "id": item_id,
            "kind": kind,
            "state": state,
            "source": "muse",
            "title": f"題 {item_id}",
            "body": "用件",
            "draft_version": 1,
            "draft": {"version": 1, "body": DRAFT},
            "events": [{"type": "created"}],
        } | more
        self.rows[item_id] = row
        return row

    def event(self, item_id: int, type_: str, body: str | None = None) -> None:
        self.rows[item_id]["events"].append({"type": type_, "body": body})

    def comments(self, item_id: int) -> list[str]:
        return [e["body"] for e in self.rows[item_id]["events"] if e["type"] == "comment"]

    # --- what InboxClient offers
    def items(self, **filters: str) -> list[dict[str, Any]]:
        return [
            r
            for r in self.rows.values()
            if filters.get("state") in ("any", r["state"])
            and filters.get("source", r["source"]) == r["source"]
            and filters.get("kind", r["kind"]) == r["kind"]
        ]

    def get_item(self, item_id: int) -> dict[str, Any]:
        return self.rows[item_id]

    def create_job(self, kind: str, request: dict[str, Any], item_id: int | None = None) -> dict:
        self.created.append((kind, request, item_id))
        for ref, job in self.jobs.items():
            if job["key"] == (kind, item_id) and job["state"] in ("pending", "taken"):
                return {"ref": ref, "state": job["state"]}
        ref = f"ref{len(self.jobs) + 1}"
        self.jobs[ref] = {"key": (kind, item_id), "state": "pending", "answer": None}
        return {"ref": ref, "state": "pending"}

    def get_job(self, ref: str) -> dict[str, Any]:
        return {"ref": ref} | self.jobs[ref]

    def add_comment(self, item_id: int, body: str) -> None:
        if self.fail_comment:
            raise InboxError("status 503")
        self.event(item_id, "comment", body)

    def mark_sent(self, item_id: int, detail: str) -> None:
        self.rows[item_id]["state"] = "sent"
        self.event(item_id, "sent", detail)

    def mark_send_failed(self, item_id: int, detail: str) -> None:
        self.rows[item_id]["state"] = "send_failed"
        self.event(item_id, "send_failed", detail)

    def deliver_revision(self, item_id: int, base: int, body: str) -> bool:
        row = self.rows[item_id]
        assert row["draft_version"] == base
        row.update(state="awaiting_go", draft_version=base + 1, draft={"body": body})
        self.event(item_id, "revised")
        return True

    def open_returns(self) -> list[dict[str, Any]]:
        return [
            {
                "item_id": r["id"],
                "base_version": r["draft_version"],
                "source": r["source"],
                "draft": r["draft"]["body"],
                "instruction": "短く",
                "title": r["title"],
                "body": r["body"],
                "dedupe_key": None,
            }
            for r in self.rows.values()
            if r["state"] == "revising"
        ]

    def go_given(self) -> list[dict[str, Any]]:
        return self.items(state="go_given")

    def open_requests(self) -> list[dict[str, Any]]:
        return []

    def mark_notified(self, item_id: int) -> bool:
        self.event(item_id, "notified")
        return True


class Ntfy:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str | None]] = []
        self.fail = False

    def send(self, title: str, message: str, click: str | None = None) -> None:
        if self.fail:
            raise NtfyError("status 500")
        self.sent.append((title, message, click))


class MuseWorkTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.box, self.ntfy = Box(), Ntfy()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.ctx = Context(CONFIG, self.box, self.ntfy, self.out, self.err)  # type: ignore[arg-type]
        patcher = mock.patch.object(muse_work.muse_client, "wake")
        self.wake = patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, ref: str, answer: Any) -> None:
        self.box.jobs[ref].update(state="answered", answer=answer)


class NotifyTest(MuseWorkTestCase):
    def test_a_new_item_that_waits_for_go_is_notified_once(self) -> None:
        self.box.add(1, "awaiting_go")
        self.box.add(2, "unread", kind="notice")
        self.box.add(3, "awaiting_go", source="gmail")
        self.assertTrue(muse_work.notify_new(self.ctx))
        self.assertTrue(muse_work.notify_new(self.ctx))
        self.assertEqual(
            self.ntfy.sent, [("題 1", "GO 待ち", "http://sayori.example.test/?item=1")]
        )

    def test_a_failed_notification_is_tried_again_next_round(self) -> None:
        self.box.add(1, "awaiting_go")
        self.ntfy.fail = True
        self.assertFalse(muse_work.notify_new(self.ctx))
        self.ntfy.fail = False
        self.assertTrue(muse_work.notify_new(self.ctx))
        self.assertEqual(len(self.ntfy.sent), 1)


class GoTest(MuseWorkTestCase):
    def given_go(self) -> dict[str, Any]:
        row = self.box.add(1, "go_given")
        self.box.event(1, "go")
        return row

    def test_go_puts_one_job_with_the_approved_draft_and_wakes_her(self) -> None:
        row = self.given_go()
        self.assertTrue(muse_work.put_out(row, self.ctx, WAY))
        ((kind, request, item_id),) = self.box.created
        self.assertEqual((kind, item_id), ("go", 1))
        self.assertEqual((request["draft"], request["draft_version"]), (DRAFT, 1))
        self.assertEqual((request["title"], request["text"]), ("題 1", muse_work.GO_TEXT))
        self.wake.assert_called_once_with(WAY, "ref1")
        self.assertEqual(self.box.comments(1), ["sayori-muse-job: ref1"])
        # The next rounds wait for her: no second job, no second wake-up.
        self.assertTrue(muse_work.put_out(row, self.ctx, WAY))
        self.box.jobs["ref1"]["state"] = "taken"
        self.assertTrue(muse_work.put_out(row, self.ctx, WAY))
        self.assertEqual((len(self.box.created), self.wake.call_count), (1, 1))
        self.assertEqual(row["state"], "go_given")
        self.assertNotIn("DRAFT-SECRET", self.out.getvalue() + self.err.getvalue())

    def test_her_report_becomes_sent_and_says_that_it_is_a_report(self) -> None:
        row = self.given_go()
        muse_work.put_out(row, self.ctx, WAY)
        self.answer("ref1", {"ok": True})
        self.assertTrue(muse_work.put_out(row, self.ctx, WAY))
        self.assertEqual(row["state"], "sent")
        self.assertEqual(row["events"][-1]["body"], muse_work.SENT)
        self.assertEqual(self.ntfy.sent, [])

    def test_she_could_not_or_did_not_answer(self) -> None:
        cases = {
            "said no": (
                {"ok": False, "note": "相手が\n見つからない"},
                "answered",
                muse_work.NOT_SENT + "（澪 の説明：相手が 見つからない）",
            ),
            "odd answer": ({"ok": "yes"}, "answered", muse_work.NOT_SENT),
            "no answer": (None, "expired", muse_work.NO_ANSWER),
        }
        for name, (answer, state, detail) in cases.items():
            with self.subTest(name):
                self.setUp()
                row = self.given_go()
                muse_work.put_out(row, self.ctx, WAY)
                self.box.jobs["ref1"].update(state=state, answer=answer)
                self.assertFalse(muse_work.put_out(row, self.ctx, WAY))
                self.assertEqual(row["state"], "send_failed")
                self.assertEqual(row["events"][-1]["body"], detail)
                self.assertEqual(
                    self.ntfy.sent,
                    [("項目 1", "出せなかった", "http://sayori.example.test/?item=1")],
                )

    def test_a_second_go_after_a_failure_gets_a_new_job(self) -> None:
        row = self.given_go()
        muse_work.put_out(row, self.ctx, WAY)
        self.answer("ref1", {"ok": False})
        muse_work.put_out(row, self.ctx, WAY)
        row["state"] = "go_given"
        self.box.event(1, "go")
        self.assertTrue(muse_work.put_out(row, self.ctx, WAY))
        self.assertEqual(self.box.comments(1)[-1], "sayori-muse-job: ref2")
        self.answer("ref2", {"ok": True})
        muse_work.put_out(row, self.ctx, WAY)
        self.assertEqual(row["state"], "sent")

    def test_if_she_cannot_be_woken_the_same_job_is_used_again(self) -> None:
        row = self.given_go()
        self.wake.side_effect = MuseError("send_failed")
        self.assertFalse(muse_work.put_out(row, self.ctx, WAY))
        self.assertEqual(self.box.comments(1), [])
        self.assertIn("send_failed", self.err.getvalue())
        self.wake.side_effect = None
        self.assertTrue(muse_work.put_out(row, self.ctx, WAY))
        self.assertEqual(list(self.box.jobs), ["ref1"])  # not a second job
        self.assertEqual(self.box.comments(1), ["sayori-muse-job: ref1"])

    def test_if_the_ref_cannot_be_noted_the_same_job_is_used_again(self) -> None:
        row = self.given_go()
        self.box.fail_comment = True
        self.assertFalse(muse_work.put_out(row, self.ctx, WAY))
        self.box.fail_comment = False
        self.assertTrue(muse_work.put_out(row, self.ctx, WAY))
        self.assertEqual(list(self.box.jobs), ["ref1"])

    def test_an_item_without_a_draft_fails_without_asking_her(self) -> None:
        row = self.box.add(1, "go_given", draft=None)
        self.assertFalse(muse_work.put_out(row, self.ctx, WAY))
        self.assertEqual((row["state"], self.box.created), ("send_failed", []))


class RewriteTest(MuseWorkTestCase):
    def returned(self) -> dict[str, Any]:
        self.box.add(1, "revising")
        self.box.event(1, "returned", "短く")
        return {
            "item_id": 1,
            "base_version": 1,
            "title": "題 1",
            "body": "用件",
            "draft": DRAFT,
            "instruction": "短く",
            "source": "muse",
        }

    def test_a_return_goes_to_her_and_her_draft_becomes_the_next_version(self) -> None:
        row = self.returned()
        self.assertTrue(muse_work.rewrite(row, self.ctx, WAY))
        ((kind, request, item_id),) = self.box.created
        self.assertEqual((kind, item_id), ("revise", 1))
        self.assertEqual((request["instruction"], request["draft"]), ("短く", DRAFT))
        self.assertTrue(muse_work.rewrite(row, self.ctx, WAY))  # waiting
        self.answer("ref1", {"ok": True, "draft": "短くした文面"})
        self.assertTrue(muse_work.rewrite(row, self.ctx, WAY))
        item = self.box.rows[1]
        self.assertEqual((item["state"], item["draft"]["body"]), ("awaiting_go", "短くした文面"))
        self.assertEqual(len(self.box.created), 1)

    def test_when_she_cannot_rewrite_the_record_says_so_once(self) -> None:
        answers = [
            ({"ok": False}, "answered"),
            ({"ok": True, "draft": " "}, "answered"),
            ({"ok": True, "draft": "長" * 20001}, "answered"),
            (None, "expired"),
        ]
        for answer, state in answers:
            with self.subTest(answer=str(answer)[:30]):
                self.setUp()
                row = self.returned()
                muse_work.rewrite(row, self.ctx, WAY)
                self.box.jobs["ref1"].update(state=state, answer=answer)
                self.assertFalse(muse_work.rewrite(row, self.ctx, WAY))
                self.assertTrue(muse_work.rewrite(row, self.ctx, WAY))  # not tried again
                self.assertEqual(self.box.rows[1]["state"], "revising")
                self.assertEqual(self.box.comments(1).count(muse_work.NOT_REVISED), 1)
                self.assertEqual(len(self.box.created), 1)


class WorkRoutingTest(MuseWorkTestCase):
    ENV = {"SAYORI_MUSE_NTFY_URL": "http://ntfy.example.test", "SAYORI_MUSE_NTFY_TOKEN": "t"}

    def test_one_round_looks_after_her_items_without_a_model(self) -> None:
        self.box.add(1, "awaiting_go")
        self.box.add(2, "go_given")
        self.box.event(2, "go")
        self.box.add(3, "revising")
        self.box.event(3, "returned", "短く")
        with mock.patch.object(work.claude_cli, "with_retry") as model:
            code = work.work(self.ctx, self.ENV | {"SAYORI_MUSE_CONNECTOR": "true"})
        self.assertEqual(code, 0)
        model.assert_not_called()
        self.assertEqual([kind for kind, _, _ in self.box.created], ["revise", "go"])
        self.assertEqual([title for title, _, _ in self.ntfy.sent], ["題 1"])

    def test_without_the_connector_her_items_are_not_given_to_gmail(self) -> None:
        self.box.add(1, "awaiting_go")
        self.box.add(2, "go_given")
        self.box.add(3, "revising")
        with mock.patch.object(work.claude_cli, "with_retry") as model:
            code = work.work(self.ctx, self.ENV)
        self.assertEqual(code, 1)
        model.assert_not_called()
        self.assertEqual((self.box.created, self.ntfy.sent), ([], []))
        self.assertEqual(self.box.rows[2]["state"], "send_failed")
        self.assertEqual(self.box.rows[2]["events"][-1]["body"], work.NO_WAY)
        self.assertEqual(self.box.rows[3]["state"], "revising")

    def test_a_quiet_round_prints_nothing(self) -> None:
        self.assertEqual(work.work(self.ctx, self.ENV | {"SAYORI_MUSE_CONNECTOR": "true"}), 0)
        self.assertEqual(self.out.getvalue() + self.err.getvalue(), "")


class DigestTest(MuseWorkTestCase):
    def test_her_notices_are_one_line_each(self) -> None:
        self.box.add(1, "unread", kind="notice", title="調べた *結果*")
        self.box.add(2, "awaiting_go")
        seen: dict[str, str] = {}
        self.box.items = lambda **f: (seen.update(f), [self.box.rows[1]])[1]  # type: ignore[method-assign]
        result = muse_work.collector(self.box)(datetime(2026, 12, 19, 9, 30, tzinfo=UTC))  # type: ignore[arg-type]
        self.assertEqual(
            seen,
            {
                "state": "any",
                "source": "muse",
                "kind": "notice",
                "created_after": "2026-12-19T09:30:00.000000+00:00",
            },
        )
        (entry,) = result.info
        self.assertEqual((result.action, entry.dedupe_key), ((), "muse-item:1"))
        self.assertEqual(render.entry_line(entry), "- **[澪]** 知らせ：調べた \\*結果\\*")

    def test_an_inbox_failure_fails_the_source(self) -> None:
        def broken(**filters: str) -> list:
            raise InboxError("status 503")

        self.box.items = broken  # type: ignore[method-assign]
        result = muse_work.collector(self.box)(datetime(2026, 12, 19, tzinfo=UTC))  # type: ignore[arg-type]
        self.assertEqual((result.ok, result.error), (False, "inbox_failed"))


if __name__ == "__main__":
    unittest.main()
