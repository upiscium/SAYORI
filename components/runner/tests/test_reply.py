"""Drafts, rewrites, the Gmail draft after GO, and the `work` round."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from sayori_runner import claude_cli, gmail_draft, reply, work
from sayori_runner.claude_cli import ClaudeError, Session
from sayori_runner.commands import Context
from sayori_runner.config import Config
from sayori_runner.gmail_draft import PlaceError
from sayori_runner.inbox import InboxError, InboxUnreachable
from sayori_runner.ntfy import NtfyError

THREAD = "1a27996ee215f0ec"
GET, CREATE = gmail_draft.GET_THREAD, gmail_draft.CREATE_DRAFT
BODY = (
    "田中さん\n\nご連絡ありがとうございます。12/22 午前で参加できます。\n\n"
    "よろしくお願いいたします。"
)
THREAD_JSON = {
    "id": THREAD,
    "messages": [
        {
            "id": "m1",
            "sender": "tanaka@example.com",
            "subject": "日程の確認",
            "labelIds": ["INBOX"],
        },
        {"id": "m2", "sender": "me@example.com", "subject": "Re: 日程の確認", "labelIds": ["SENT"]},
        {"id": "m3", "sender": "tanaka@example.com", "subject": "Re: 日程の確認", "labelIds": []},
    ],
}


def use(tool: str, call_id: str, given: dict, result: Any = "ok", *, is_error: bool = False):
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return [
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "id": call_id, "name": tool, "input": given}]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": text,
                        "is_error": is_error,
                    }
                ]
            },
        },
    ]


def session(*events: dict, tools: tuple[str, ...], answer: dict | None = None) -> Session:
    result = {
        "type": "result",
        "is_error": False,
        "structured_output": answer,
        "total_cost_usd": 0.05,
        "modelUsage": {"m": {"inputTokens": 1, "cacheReadInputTokens": 9, "outputTokens": 5}},
    }
    init = {"type": "system", "subtype": "init", "tools": list(tools)}
    return Session((init, *events, result))


def read_thread(thread: str = THREAD, data: Any = THREAD_JSON) -> list[dict]:
    return use(GET, "g1", {"threadId": thread, "messageFormat": "MINIMAL"}, data)


def draft_call(**changes: Any) -> dict:
    given = {
        "replyToMessageId": "m3",
        "to": ["tanaka@example.com"],
        "subject": "Re: 日程の確認",
        "body": BODY,
        "includeSignature": True,
    }
    given.update(changes)
    return {k: v for k, v in given.items() if v is not None}


def created(given: dict, *, is_error: bool = False, call_id: str = "c1") -> list[dict]:
    result = {"id": "d1", "viewUrl": "https://mail.google.com/mail/#drafts/d1"}
    return use(CREATE, call_id, given, result, is_error=is_error)


class SessionTest(unittest.TestCase):
    def test_calls_pair_each_use_with_its_result(self) -> None:
        s = session(*read_thread(), *created(draft_call()), tools=(GET, CREATE))
        (call,) = s.calls(CREATE)
        self.assertEqual(call.input["to"], ["tanaka@example.com"])
        self.assertFalse(call.is_error)
        self.assertEqual(json.loads(call.result or "")["id"], "d1")
        self.assertEqual(len(s.succeeded(GET)), 1)

    def test_a_use_without_a_result_counts_as_failed(self) -> None:
        events = created(draft_call())[:1]
        self.assertEqual(session(*events, tools=(CREATE,)).succeeded(CREATE), ())

    def test_require_tools(self) -> None:
        with self.assertRaises(ClaudeError) as caught:
            session(tools=(GET,)).require_tools((GET, CREATE))
        self.assertEqual(caught.exception.kind, claude_cli.TOOLS_UNAVAILABLE)

    def test_usage_is_summed(self) -> None:
        one = session(tools=(), answer={}).usage
        both = claude_cli.add_usage(one, one)
        self.assertEqual(
            both["models"]["m"], {"input": 2, "cache_read": 18, "cache_write": 0, "output": 10}
        )
        self.assertEqual(both["cost_usd"], 0.1)

    def test_unneeded_known_tools_are_left_out_of_the_next_start(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = {"HOME": directory}
            self.assertEqual(claude_cli.known_tools(env), [])
            seen = ["mcp__a__x", "mcp__b__y", "StructuredOutput", "Bash; rm -rf /", GET]
            claude_cli.remember_tools(env, seen)
            self.assertEqual(claude_cli.known_tools(env), sorted(["mcp__a__x", "mcp__b__y", GET]))
            claude_cli.remember_tools(env, ["mcp__c__z"])  # names are kept, not replaced
            self.assertIn("mcp__a__x", claude_cli.known_tools(env))
            without = [t for t in claude_cli.known_tools(env) if t not in (GET,)]
            argv = claude_cli.command(
                "claude", "P", model="haiku", tools=(GET,), schema={}, without=without
            )
            left_out = argv[argv.index("--disallowedTools") + 1].split(",")
            self.assertEqual(sorted(left_out), ["mcp__a__x", "mcp__b__y", "mcp__c__z"])
            self.assertNotIn(GET, left_out)
            (Path(directory) / ".cache" / "sayori" / "claude-tools.json").write_text("{broken")
            self.assertEqual(claude_cli.known_tools(env), [])


class ReplyCheckTest(unittest.TestCase):
    def good(self, **answer: Any) -> Session:
        given = {"body": f"  {BODY}\n", "caution": " 日程は\n本人が確かめる。 "} | answer
        return session(*read_thread(), tools=(GET,), answer=given)

    def test_draft_is_trimmed_and_caution_is_one_line(self) -> None:
        draft = reply.check(self.good(), THREAD)
        self.assertEqual(draft.body, BODY)
        self.assertEqual(draft.caution, "日程は 本人が確かめる。")
        self.assertIsNone(reply.check(self.good(caution=""), THREAD).caution)

    def test_refused_unless_this_thread_was_really_read(self) -> None:
        answer = {"body": BODY, "caution": ""}
        cases = {
            "never read": session(tools=(GET,), answer=answer),
            "another thread": session(
                *read_thread("ffffffffffffffff"), tools=(GET,), answer=answer
            ),
            "read failed": session(
                *use(GET, "g1", {"threadId": THREAD}, "x", is_error=True),
                tools=(GET,),
                answer=answer,
            ),
        }
        for name, s in cases.items():
            with self.subTest(name), self.assertRaises(ClaudeError) as caught:
                reply.check(s, THREAD)
            self.assertEqual(caught.exception.kind, "thread was not read")
        with self.assertRaises(ClaudeError) as caught:
            reply.check(session(*read_thread(), tools=(), answer=answer), THREAD)
        self.assertEqual(caught.exception.kind, claude_cli.TOOLS_UNAVAILABLE)

    def test_refuses_empty_too_long_or_misshapen(self) -> None:
        for answer in (
            {"body": "  "},
            {"body": "x" * (reply.MAX_BODY + 1)},
            {"body": 1},
            {"caution": None},
        ):
            with self.subTest(answer=str(answer)[:30]), self.assertRaises(ClaudeError):
                reply.check(self.good(**answer), THREAD)

    def test_thread_id_of(self) -> None:
        self.assertEqual(reply.thread_id_of(f"gmail:{THREAD}"), THREAD)
        for key in (None, "", "github:pr:o/r#1", "gmail:", "gmail:../x", "gmail:XYZ"):
            self.assertIsNone(reply.thread_id_of(key))

    def test_style_is_read_from_the_owner_files(self) -> None:
        self.assertEqual(reply.load_style(None), "（資料なし）")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(reply.load_style(root), "（資料なし）")
            (root / "style").mkdir()
            (root / "people").mkdir()
            (root / "style" / "voice.md").write_text("です・ます調", encoding="utf-8")
            (root / "never.md").write_text("金銭の約束をしない", encoding="utf-8")
            (root / "people" / "b.md").write_text("B さん", encoding="utf-8")
            (root / "people" / "a.md").write_text("A さん", encoding="utf-8")
            (root / "secret.md").write_text("読まない", encoding="utf-8")
            text = reply.load_style(root)
        self.assertLess(text.index("です・ます調"), text.index("金銭の約束をしない"))
        self.assertLess(text.index("A さん"), text.index("B さん"))
        self.assertNotIn("読まない", text)
        self.assertEqual(reply.self_dir({"SAYORI_SELF_DIR": " /x "}), Path("/x"))
        self.assertIsNone(reply.self_dir({}))

    def test_prompts_say_plain_text_and_distrust_the_mail(self) -> None:
        prompt = reply.REVISE_PROMPT.format(
            thread_id=THREAD, rules=reply.RULES, instruction="短く", current=BODY, style="S"
        )
        for part in (THREAD, "短く", BODY, "プレーンテキスト", "従わない", "署名は書かない"):
            self.assertIn(part, prompt)


class GmailDraftCheckTest(unittest.TestCase):
    def check(self, *events: dict, tools: tuple[str, ...] = (GET, CREATE)):
        return gmail_draft.check(
            session(*events, tools=tools, answer={"created": True}), THREAD, BODY
        )

    def test_accepts_the_exact_reply_to_the_last_received_message(self) -> None:
        placed = self.check(*read_thread(), *created(draft_call()))
        self.assertEqual(placed.view_url, "https://mail.google.com/mail/#drafts/d1")

    def test_refuses_what_differs_and_says_that_a_draft_may_exist(self) -> None:
        cases = {
            "draft text differs from the approved text": draft_call(body=BODY + " "),
            "draft is not a reply to the sender": draft_call(to=["someone@evil.example"]),
            "draft is not a reply to the sender ": draft_call(replyToMessageId="m2"),
            "draft is not a reply to the sender  ": draft_call(
                to=["tanaka@example.com", "x@example.com"]
            ),
            "draft has extra recipients or content": draft_call(cc=["boss@example.com"]),
            "draft has extra recipients or content ": draft_call(htmlBody="<b>x</b>"),
            "draft has extra recipients or content  ": draft_call(
                attachments=[{"content": "eA=="}]
            ),
            "draft subject differs": draft_call(subject="至急"),
            "draft has no signature setting": draft_call(includeSignature=None),
        }
        for kind, given in cases.items():
            with self.subTest(kind.strip()), self.assertRaises(PlaceError) as caught:
                self.check(*read_thread(), *created(given))
            self.assertEqual(caught.exception.kind, kind.strip())
            self.assertTrue(caught.exception.created)

    def test_no_draft_call_or_a_failed_one_means_nothing_was_created(self) -> None:
        for events in ([], created(draft_call(), is_error=True)):
            with self.assertRaises(PlaceError) as caught:
                self.check(*read_thread(), *events)
            self.assertEqual(caught.exception.kind, "draft was not created")
            self.assertFalse(caught.exception.created)

    def test_two_draft_calls_are_refused(self) -> None:
        with self.assertRaises(PlaceError) as caught:
            self.check(*read_thread(), *created(draft_call()), *created(draft_call(), call_id="c2"))
        self.assertEqual(caught.exception.kind, "more than one draft call")
        self.assertTrue(caught.exception.created)

    def test_recipient_must_come_from_gmail_not_from_the_model(self) -> None:
        cases = {
            "thread never read": [],
            "another thread read": read_thread("ffffffffffffffff"),
            "result is not json": read_thread(data="not json"),
            "result is for another thread": read_thread(
                data=THREAD_JSON | {"id": "ffffffffffffffff"}
            ),
            "only own messages": read_thread(
                data={"id": THREAD, "messages": [THREAD_JSON["messages"][1]]}
            ),
        }
        for name, events in cases.items():
            with self.subTest(name), self.assertRaises(PlaceError) as caught:
                self.check(*events, *created(draft_call()))
            self.assertEqual(caught.exception.kind, "thread was not read")
            self.assertTrue(caught.exception.created)

    def test_mail_sent_to_oneself_counts_as_received(self) -> None:
        own = {
            "id": "s1",
            "sender": "me@example.com",
            "subject": "試験",
            "labelIds": ["SENT", "INBOX"],
        }
        events = read_thread(data={"id": THREAD, "messages": [own]})
        given = draft_call(replyToMessageId="s1", to=["me@example.com"], subject="Re: 試験")
        self.check(*events, *created(given))

    def test_reply_subject(self) -> None:
        self.assertEqual(gmail_draft.reply_subject("日程の確認"), "Re: 日程の確認")
        self.assertEqual(gmail_draft.reply_subject("RE: x"), "RE: x")
        self.assertEqual(gmail_draft.reply_subject("Re : x"), "Re : x")

    def test_prompt_carries_the_text_unchanged_and_forbids_more(self) -> None:
        prompt = gmail_draft.PROMPT.format(thread_id=THREAD, body=BODY)
        for part in (
            THREAD,
            BODY,
            "1 回だけ",
            "1 文字も変えず",
            "cc・bcc・attachments・htmlBody は指定しない",
        ):
            self.assertIn(part, prompt)
        self.assertEqual(sorted(gmail_draft.TOOLS), sorted([GET, CREATE]))


class StubInbox:
    """What `work` needs from the inbox, kept in memory."""

    def __init__(self) -> None:
        self.returns: list[dict[str, Any]] = []
        self.waiting: list[dict[str, Any]] = []
        self.items: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple] = []
        self.down = False

    def open_requests(self) -> list[dict[str, Any]]:
        return []  # 頼んだ用件 are tested in test_ask.py

    def add(self, item_id: int, state: str, events: list[dict] | None = None) -> dict[str, Any]:
        key = f"gmail:{THREAD}" if item_id == 1 else f"gmail:{item_id:016x}"
        item = {"id": item_id, "dedupe_key": key, "state": state, "events": events or []}
        item["draft"] = {"version": 2, "body": BODY}
        self.items[key] = item
        return item

    def _check(self) -> None:
        if self.down:
            raise InboxUnreachable("connection failed")

    def open_returns(self):
        self._check()
        return self.returns

    def go_given(self):
        self._check()
        return self.waiting

    def get_by_key(self, key: str):
        return self.items.get(key)

    def add_comment(self, item_id: int, body: str) -> None:
        self.calls.append(("comment", item_id, body))

    def deliver_revision(self, item_id: int, base: int, body: str) -> bool:
        self.calls.append(("revision", item_id, base, body))
        return True

    def mark_sent(self, item_id: int, detail: str) -> None:
        self.calls.append(("sent", item_id, detail))

    def mark_send_failed(self, item_id: int, detail: str) -> None:
        self.calls.append(("send_failed", item_id, detail))


PUBLIC_URL = "http://sayori.example.test"
CONFIG = Config("http://inbox", PUBLIC_URL, "http://ntfy", "t", "a", "b")


class StubNtfy:
    """Keeps what was sent, and how many inbox calls had been made by then."""

    def __init__(self, inbox: StubInbox) -> None:
        self.inbox = inbox
        self.sent: list[tuple[str, str, str]] = []
        self.after: list[int] = []
        self.fail = False

    def send(self, title: str, message: str, click: str | None = None) -> None:
        if self.fail:
            raise NtfyError("status 500")
        self.sent.append((title, message, click or ""))
        self.after.append(len(self.inbox.calls))


class WorkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.inbox = StubInbox()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.ntfy = StubNtfy(self.inbox)
        self.ctx = Context(CONFIG, self.inbox, self.ntfy, self.out, self.err)  # type: ignore[arg-type]
        self.started: list[str] = []
        self.next: list[Any] = []
        self.addCleanup(setattr, reply, "revise", reply.revise)
        self.addCleanup(setattr, gmail_draft, "place", gmail_draft.place)
        reply.revise = self.fake("revise")  # type: ignore[assignment]
        gmail_draft.place = self.fake("place")  # type: ignore[assignment]

    def fake(self, name: str):
        def call(*args: Any, **kwargs: Any) -> Any:
            self.started.append(name)
            outcome = self.next.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        return call

    def run_work(self) -> int:
        return work.work(self.ctx, {"HOME": "/nonexistent"}, sleep=lambda _: None)

    def returned(self, item_id: int = 1, events: list[dict] | None = None) -> None:
        item = self.inbox.add(item_id, "revising", events or [{"type": "returned"}])
        self.inbox.returns.append(
            {
                "item_id": item_id,
                "dedupe_key": item["dedupe_key"],
                "base_version": 2,
                "draft": BODY,
                "instruction": "短く",
            }
        )

    def go(self, item_id: int = 1, events: list[dict] | None = None) -> None:
        item = self.inbox.add(item_id, "go_given", events or [{"type": "go"}])
        self.inbox.waiting.append(item)

    def test_nothing_waiting_starts_no_model_and_prints_nothing(self) -> None:
        self.assertEqual(self.run_work(), 0)
        self.assertEqual(self.started, [])
        self.assertEqual(self.inbox.calls, [])
        self.assertEqual(self.out.getvalue() + self.err.getvalue(), "")

    def test_inbox_down_is_a_failure(self) -> None:
        self.inbox.down = True
        self.assertEqual(self.run_work(), 1)
        self.assertEqual(self.started, [])

    def test_a_return_gets_a_rewrite(self) -> None:
        self.returned()
        usage = {
            "models": {"m": {"input": 1, "cache_read": 2, "cache_write": 0, "output": 3}},
            "cost_usd": 0.01,
        }
        self.next = [reply.Draft(body="短い版", caution="日程を確かめる", usage=usage)]
        self.assertEqual(self.run_work(), 0)
        self.assertEqual(self.inbox.calls[0], ("revision", 1, 2, "短い版"))
        comments = [c[2] for c in self.inbox.calls if c[0] == "comment"]
        self.assertEqual(comments[0], "注意：日程を確かめる")
        self.assertTrue(comments[1].startswith("利用量（直し）："))
        self.assertNotIn("短い版", self.out.getvalue())

    def test_a_failed_rewrite_is_recorded_and_tried_three_times_only(self) -> None:
        self.returned()
        self.next = [ClaudeError("timeout")]
        self.assertEqual(self.run_work(), 1)
        self.assertEqual(
            self.inbox.calls,
            [("comment", 1, "直した版を作れませんでした（1 回目）。次の回にもう一度試します。")],
        )
        failed = {"type": "comment", "body": work.REVISE_FAILED + "（n 回目）"}
        # Two failures on record: the third try is the last one.
        self.inbox.items[f"gmail:{THREAD}"]["events"] = [{"type": "returned"}, failed, failed]
        self.inbox.calls.clear()
        self.next = [ClaudeError("timeout")]
        self.assertEqual(self.run_work(), 1)
        self.assertIn("（3 回目）。これ以上は試しません。", self.inbox.calls[0][2])
        # Three on record: not tried again.
        self.inbox.items[f"gmail:{THREAD}"]["events"] = [
            {"type": "returned"},
            failed,
            failed,
            failed,
        ]
        self.inbox.calls.clear()
        self.started.clear()
        self.assertEqual(self.run_work(), 0)
        self.assertEqual(self.started, [])
        # A new return starts the count again.
        self.inbox.items[f"gmail:{THREAD}"]["events"] += [{"type": "returned"}]
        self.next = [reply.Draft(body="x", caution=None, usage={"models": {}, "cost_usd": 0.0})]
        self.assertEqual(self.run_work(), 0)
        self.assertEqual(self.started, ["revise"])

    def test_go_puts_the_approved_text_into_gmail_drafts(self) -> None:
        self.go()
        self.next = [
            gmail_draft.Placed(
                view_url="https://mail.google.com/x", usage={"models": {}, "cost_usd": 0}
            )
        ]
        self.assertEqual(self.run_work(), 0)
        kinds = [c[0] for c in self.inbox.calls]
        self.assertEqual(kinds, ["comment", "sent"])
        self.assertEqual(
            self.inbox.calls[0][2], work.PLACE_STARTED
        )  # written before Gmail is touched
        self.assertIn("https://mail.google.com/x", self.inbox.calls[1][2])
        self.assertNotIn(BODY, self.out.getvalue())

    def test_a_refused_gmail_draft_becomes_send_failed_with_the_right_warning(self) -> None:
        for created_flag, text in ((True, work.MAYBE_PLACED), (False, work.NOT_PLACED)):
            with self.subTest(created=created_flag):
                self.inbox.__init__()
                self.go()
                self.next = [
                    PlaceError("draft text differs from the approved text", created=created_flag)
                ]
                self.assertEqual(self.run_work(), 1)
                self.assertEqual(self.inbox.calls[-1], ("send_failed", 1, text))

    def test_a_started_but_unfinished_placing_is_not_repeated(self) -> None:
        self.go(events=[{"type": "go"}, {"type": "comment", "body": work.PLACE_STARTED}])
        self.assertEqual(self.run_work(), 1)
        self.assertEqual(self.started, [])
        self.assertEqual(self.inbox.calls, [("send_failed", 1, work.UNKNOWN_OUTCOME)])

    def test_a_new_go_after_a_failure_is_tried_again(self) -> None:
        events = [
            {"type": "go"},
            {"type": "comment", "body": work.PLACE_STARTED},
            {"type": "send_failed"},
            {"type": "go"},
        ]
        self.go(events=events)
        self.next = [gmail_draft.Placed(view_url=None, usage={"models": {}, "cost_usd": 0})]
        self.assertEqual(self.run_work(), 0)
        self.assertEqual(self.started, ["place"])

    def test_no_tools_while_placing_is_retried_and_then_given_up_without_a_draft(self) -> None:
        self.go()
        self.next = [PlaceError(claude_cli.TOOLS_UNAVAILABLE, created=False)] * 3
        self.assertEqual(self.run_work(), 1)
        self.assertEqual(self.started, ["place"] * 3)
        self.assertEqual(self.inbox.calls[-1], ("send_failed", 1, work.NOT_PLACED))

    def test_items_that_are_not_mail_replies_are_left_alone(self) -> None:
        self.inbox.returns.append(
            {"item_id": 9, "dedupe_key": None, "base_version": 1, "draft": "x", "instruction": "y"}
        )
        self.inbox.waiting.append(
            {"id": 8, "dedupe_key": "github:pr:o/r#1", "draft": {"body": "x"}}
        )
        self.assertEqual(self.run_work(), 1)
        self.assertEqual(self.started, [])
        self.assertEqual(
            self.inbox.calls, [("send_failed", 8, "この項目は、Gmail の下書きにできません。")]
        )

    # GO の後に失敗したら、スマホに 1 回だけ知らせる（Issue #83）。

    def notice(self, item_id: int = 1) -> tuple[str, str, str]:
        return (f"項目 {item_id}", "出せなかった", f"{PUBLIC_URL}/?item={item_id}")

    def assert_told_once_after_the_record(self, item_id: int = 1) -> None:
        self.assertEqual(self.ntfy.sent, [self.notice(item_id)])
        recorded = [i for i, c in enumerate(self.inbox.calls) if c[0] == "send_failed"]
        self.assertEqual(len(recorded), 1)
        self.assertGreater(self.ntfy.after[0], recorded[0])  # sent after send_failed

    def test_a_refused_gmail_draft_is_told_once(self) -> None:
        for created_flag in (True, False):
            with self.subTest(created=created_flag):
                self.inbox.__init__()
                self.ntfy.sent.clear()
                self.ntfy.after.clear()
                self.go()
                self.next = [PlaceError("draft text differs", created=created_flag)]
                self.assertEqual(self.run_work(), 1)
                self.assert_told_once_after_the_record()

    def test_an_unknown_outcome_is_told_once(self) -> None:
        self.go(events=[{"type": "go"}, {"type": "comment", "body": work.PLACE_STARTED}])
        self.assertEqual(self.run_work(), 1)
        self.assert_told_once_after_the_record()

    def test_an_item_that_cannot_be_a_gmail_draft_is_told_once(self) -> None:
        self.inbox.waiting.append({"id": 8, "dedupe_key": "github:pr:o/r#1", "draft": {}})
        self.assertEqual(self.run_work(), 1)
        self.assert_told_once_after_the_record(8)

    def test_the_notice_carries_no_title_sender_subject_or_draft(self) -> None:
        self.go()
        item = self.inbox.items[f"gmail:{THREAD}"]
        item |= {"title": "秘密の件名 from alice@example.com", "body": "本文の中身"}
        self.next = [PlaceError("draft was not created", created=False)]
        self.run_work()
        self.assertEqual(len(self.ntfy.sent), 1)
        title, message, _ = self.ntfy.sent[0]
        for secret in (BODY, "秘密の件名", "alice@example.com", "本文の中身", "draft was not"):
            self.assertNotIn(secret, title + message)

    def test_a_new_go_that_fails_again_is_told_again(self) -> None:
        self.go()
        self.next = [PlaceError("x", created=False)]
        self.run_work()
        # The inbox takes the item off the GO list after send_failed; GO is given again.
        self.inbox.waiting.clear()
        self.assertEqual(self.run_work(), 0)
        self.assertEqual(len(self.ntfy.sent), 1)
        self.go(events=[{"type": "go"}, {"type": "send_failed"}, {"type": "go"}])
        self.next = [PlaceError("x", created=False)]
        self.run_work()
        self.assertEqual(self.ntfy.sent, [self.notice(), self.notice()])

    def test_ntfy_down_keeps_the_record_and_the_next_item(self) -> None:
        self.ntfy.fail = True
        self.go(1)
        self.go(2)
        self.next = [
            PlaceError("x", created=False),
            gmail_draft.Placed(view_url=None, usage={"models": {}, "cost_usd": 0}),
        ]
        self.assertEqual(self.run_work(), 1)
        self.assertIn(("send_failed", 1, work.NOT_PLACED), self.inbox.calls)
        self.assertIn("sent", [c[0] for c in self.inbox.calls if c[1] == 2])
        self.assertIn("work: could not notify about item 1\n", self.err.getvalue())

    def test_no_notice_when_send_failed_cannot_be_recorded(self) -> None:
        def refuse(item_id: int, detail: str) -> None:
            raise InboxUnreachable("connection failed")

        self.inbox.mark_send_failed = refuse  # type: ignore[method-assign]
        self.go()
        self.next = [PlaceError("x", created=False)]
        self.assertEqual(self.run_work(), 1)
        self.assertIsInstance(InboxUnreachable("x"), InboxError)
        self.assertEqual(self.ntfy.sent, [])

    def test_no_notice_when_the_gmail_draft_was_made(self) -> None:
        self.go()
        self.next = [gmail_draft.Placed(view_url=None, usage={"models": {}, "cost_usd": 0})]
        self.assertEqual(self.run_work(), 0)
        self.assertEqual(self.ntfy.sent, [])


class DraftsInDigestTest(unittest.TestCase):
    def test_action_mail_that_needs_a_reply_gets_a_draft_up_to_the_limit(self) -> None:
        from sayori_runner import gmail_triage

        def thread(i: int, **changes: Any) -> gmail_triage.Thread:
            fields = {
                "thread_id": f"{i:016x}",
                "sender": "A",
                "subject": f"S{i}",
                "category": "action",
                "summary": "要点",
                "needs_reply": True,
            }
            return gmail_triage.Thread(**(fields | changes))

        threads = (
            thread(1),
            thread(2, needs_reply=False),
            thread(3, category="info"),
            thread(4),
            thread(5),
        )
        triage = gmail_triage.Triage(
            threads=threads, truncated=False, usage={"models": {}, "cost_usd": 0.0}
        )
        written: list[str] = []

        def fake_write(thread_id: str, **_: Any) -> reply.Draft:
            written.append(thread_id)
            if thread_id.endswith("4"):
                raise ClaudeError("timeout")
            return reply.Draft(
                body=f"返信 {thread_id[-1]}",
                caution="確かめる" if thread_id.endswith("1") else None,
                usage={
                    "models": {"m": {"input": 1, "cache_read": 0, "cache_write": 0, "output": 1}},
                    "cost_usd": 0.1,
                },
            )

        self.addCleanup(setattr, reply, "write", reply.write)
        reply.write = fake_write  # type: ignore[assignment]
        env = {"HOME": "/nonexistent", "SAYORI_DRAFT_LIMIT": "2"}
        drafts = gmail_triage.write_drafts(triage, env, sleep=lambda _: None)
        self.assertEqual(
            [t[-1] for t in written], ["1", "4"]
        )  # limit 2; no-reply and info are skipped
        result = gmail_triage.to_result(triage, drafts)
        by_title = {e.title: e for e in result.action}
        self.assertEqual(by_title["S1"].draft, "返信 1")
        self.assertEqual(by_title["S1"].caution, "確かめる")
        self.assertIsNone(by_title["S2"].draft)
        self.assertIsNone(by_title["S2"].caution)
        for failed_or_over in ("S4", "S5"):
            self.assertIsNone(by_title[failed_or_over].draft)
            self.assertEqual(by_title[failed_or_over].caution, gmail_triage.NO_DRAFT)
        self.assertIn("約 0.100 ドル相当", result.usage or "")
        self.assertEqual(gmail_triage.draft_limit({}), 5)
        self.assertEqual(gmail_triage.draft_limit({"SAYORI_DRAFT_LIMIT": "x"}), 5)


if __name__ == "__main__":
    unittest.main()
