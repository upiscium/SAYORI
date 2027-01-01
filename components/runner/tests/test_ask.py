"""頼んだ用件: what really happened is read from the tool calls, not from the model's word."""

import io
import json
import re
import unittest
from datetime import UTC, datetime
from typing import Any
from unittest import mock

from sayori_runner import ask, ask_work
from sayori_runner.ask import CREATE, DELETE, LIST, UPDATE
from sayori_runner.claude_cli import ClaudeError, Session
from sayori_runner.commands import Context
from sayori_runner.config import Config
from sayori_runner.inbox import InboxError
from sayori_runner.ntfy import NtfyError

CONFIG = Config("http://inbox", "http://sayori.example.test", "http://ntfy", "t", "a", "b")
NOW = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)  # Monday 10:00 in Japan
TOOLS = (LIST, CREATE, UPDATE)
MEETING = {
    "id": "ev1",
    "summary": "定例会議",
    "start": {"dateTime": "2026-12-25T10:00:00+09:00"},
    "end": {"dateTime": "2026-12-25T11:00:00+09:00"},
}
INVITED = MEETING | {
    "id": "ev2",
    "attendees": [{"email": "me@x.test", "self": True}, {"email": "a@x.test"}],
}
WEEKLY = MEETING | {"id": "ev3", "recurringEventId": "base"}
ALL_DAY = {
    "id": "ev4",
    "summary": "帰省",
    "start": {"date": "2026-12-29"},
    "end": {"date": "2026-12-30"},
}
DENTIST = {
    "summary": "歯医者",
    "startTime": "2026-12-29T15:00:00",
    "endTime": "2026-12-29T16:00:00",
}


def use(tool: str, call_id: str, given: dict, result: Any, *, is_error: bool = False) -> list[dict]:
    text = result if isinstance(result, str) or result is None else json.dumps(result)
    events: list[dict] = [
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "id": call_id, "name": tool, "input": given}]
            },
        }
    ]
    if result is not None:
        events.append(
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
            }
        )
    return events


def session(*events: dict, answer: dict | None, tools: tuple[str, ...] = TOOLS) -> Session:
    # As the real CLI does with --json-schema: the answer is first a call of its own
    # StructuredOutput tool in the stream, then the `structured_output` of the result.
    carried = use("StructuredOutput", "so", answer or {}, "Structured output provided")
    result = {
        "type": "result",
        "is_error": False,
        "structured_output": answer,
        "total_cost_usd": 0.002,
        "modelUsage": {"m": {"inputTokens": 1, "outputTokens": 5}},
    }
    init = {"type": "system", "subtype": "init", "tools": list(tools)}
    return Session((init, *events, *carried, result))


def listed(*events: dict) -> list[dict]:
    return use(LIST, "l1", {"fullText": "会議"}, {"events": list(events)})


def said(outcome: str, text: str = "しました", **more: Any) -> dict:
    return {"outcome": outcome, "text": text} | more


class RequestedTest(unittest.TestCase):
    def test_a_created_event_is_recorded_from_the_real_call(self) -> None:
        s = session(*use(CREATE, "c1", DENTIST, {"id": "new1"}), answer=said("done", "入れました"))
        got = ask.check_requested(s)
        self.assertEqual((got.outcome, got.text), ("done", "入れました"))
        self.assertEqual(
            got.actions,
            (
                {
                    "kind": "calendar_create",
                    "target": "new1",
                    "summary": "12/29（火）15:00〜16:00『歯医者』を入れた",
                },
            ),
        )

    def test_done_without_a_write_is_a_failure(self) -> None:
        for events in (
            [],
            use(CREATE, "c1", DENTIST, "Error: denied", is_error=True),
            listed(MEETING),
        ):
            with self.subTest(calls=len(events)):
                got = ask.check_requested(session(*events, answer=said("done", "入れました")))
                self.assertEqual(
                    (got.outcome, got.text, got.actions), ("failed", ask.NO_EVIDENCE, ())
                )

    def test_a_change_keeps_the_values_from_before(self) -> None:
        change = {
            "eventId": "ev1",
            "startTime": "2026-12-25T10:30:00",
            "endTime": "2026-12-25T11:30:00",
        }
        s = session(
            *listed(MEETING), *use(UPDATE, "u1", change, {"id": "ev1"}), answer=said("done")
        )
        (action,) = ask.check_requested(s).actions
        self.assertEqual(
            (action["kind"], action["target"], action["summary"]),
            ("calendar_update", "ev1", "『定例会議』を変えた"),
        )
        self.assertEqual(action["before"]["event"] | {"invited": False}, action["before"]["event"])
        self.assertEqual(action["before"]["event"]["startTime"], "2026-12-25T10:00:00")

    def test_writes_in_a_form_that_was_not_asked_for_are_recorded_and_flagged(self) -> None:
        cases = {
            "guests": use(
                CREATE, "c1", DENTIST | {"attendees": [{"email": "a@x.test"}]}, {"id": "n"}
            ),
            "another calendar": use(CREATE, "c1", DENTIST | {"calendarId": "other"}, {"id": "n"}),
            "recurrence": use(
                CREATE, "c1", DENTIST | {"recurrenceData": ["RRULE:FREQ=DAILY"]}, {"id": "n"}
            ),
            "no id": use(CREATE, "c1", DENTIST, "created"),
            "unknown event": use(UPDATE, "u1", {"eventId": "zz", "summary": "x"}, {"id": "zz"}),
            "invited": [
                *listed(INVITED),
                *use(UPDATE, "u1", {"eventId": "ev2", "summary": "x"}, {}),
            ],
            "weekly": [*listed(WEEKLY), *use(UPDATE, "u1", {"eventId": "ev3", "summary": "x"}, {})],
            "too many": [
                e for n in range(3) for e in use(CREATE, f"c{n}", DENTIST, {"id": f"n{n}"})
            ],
            "no result": use(CREATE, "c0", DENTIST, None) + use(CREATE, "c1", DENTIST, {"id": "n"}),
        }
        for name, events in cases.items():
            with self.subTest(name):
                got = ask.check_requested(session(*events, answer=said("done", "入れました")))
                self.assertEqual(got.outcome, "done")  # it happened: keep it undoable
                self.assertTrue(got.actions)
                self.assertIn("カレンダーを確かめてください", got.text)

    def test_a_write_wins_over_what_the_model_says(self) -> None:
        for outcome in ("failed", "needs_answer", "needs_go"):
            with self.subTest(outcome):
                s = session(
                    *use(CREATE, "c1", DENTIST, {"id": "n"}), answer=said(outcome, "できません")
                )
                got = ask.check_requested(s)
                self.assertEqual(got.outcome, "done")
                self.assertEqual(len(got.actions), 1)
                self.assertTrue(got.text.startswith("一部だけ実行された可能性があります。"))

    def test_deleting_waits_for_go_with_the_calendars_own_data(self) -> None:
        plan = [{"kind": "calendar_delete", "event_id": "ev1"}]
        got = ask.check_requested(
            session(*listed(MEETING), answer=said("needs_go", "消します", plan=plan))
        )
        self.assertEqual(got.outcome, "needs_go")
        (action,) = got.actions
        self.assertEqual(action["summary"], "12/25（金）10:00〜11:00『定例会議』を消す")
        self.assertEqual(action["before"]["event"]["summary"], "定例会議")

    def test_a_change_of_an_invited_event_waits_for_go_with_the_new_values(self) -> None:
        plan = [{"kind": "calendar_update", "event_id": "ev2", "startTime": "2026-12-25T13:00:00"}]
        got = ask.check_requested(session(*listed(INVITED), answer=said("needs_go", plan=plan)))
        (action,) = got.actions
        self.assertEqual(action["before"]["change"], {"startTime": "2026-12-25T13:00:00"})
        self.assertTrue(action["before"]["event"]["invited"])

    def test_a_plan_that_cannot_be_checked_fails(self) -> None:
        cases = {
            "event never listed": (
                [],
                [{"kind": "calendar_delete", "event_id": "ev1"}],
                ask.NO_TARGET,
            ),
            "no plan": (listed(MEETING), [], ask.NO_TARGET),
            "missing plan": (listed(MEETING), None, ask.NO_TARGET),
            "change without values": (
                listed(MEETING),
                [{"kind": "calendar_update", "event_id": "ev1"}],
                ask.NO_TARGET,
            ),
            "recurring": (
                listed(WEEKLY),
                [{"kind": "calendar_delete", "event_id": "ev3"}],
                ask.RECURRING,
            ),
            "too many": (
                listed(MEETING),
                [{"kind": "calendar_delete", "event_id": "ev1"}] * 3,
                ask.NO_TARGET,
            ),
        }
        for name, (events, plan, text) in cases.items():
            with self.subTest(name):
                answer = said("needs_go") if plan is None else said("needs_go", plan=plan)
                got = ask.check_requested(session(*events, answer=answer))
                self.assertEqual((got.outcome, got.text, got.actions), ("failed", text, ()))

    def test_questions_and_failures_pass_through_and_nothing_is_not_an_answer(self) -> None:
        got = ask.check_requested(
            session(*listed(MEETING, INVITED), answer=said("needs_answer", "1. … 2. …"))
        )
        self.assertEqual((got.outcome, got.text), ("needs_answer", "1. … 2. …"))
        self.assertEqual(
            ask.check_requested(session(answer=said("failed", "日付が分かりません"))).outcome,
            "failed",
        )
        for answer in (None, {}, said("failed", " "), {"outcome": "other", "text": "x"}):
            got = ask.check_requested(session(answer=answer))
            self.assertEqual((got.outcome, got.text), ("failed", ask.NOT_NOW))

    def test_the_values_from_before_are_those_listed_before_the_change(self) -> None:
        change = {"eventId": "ev1", "startTime": "2026-12-25T10:30:00"}
        after = MEETING | {"start": {"dateTime": "2026-12-25T10:30:00+09:00"}}
        s = session(
            *listed(MEETING),
            *use(UPDATE, "u1", change, {}),
            *use(LIST, "l2", {}, {"events": [after]}),
            answer=said("done"),
        )
        (action,) = ask.check_requested(s).actions
        self.assertEqual(action["before"]["event"]["startTime"], "2026-12-25T10:00:00")

    def test_a_change_of_what_undo_cannot_put_back_is_flagged(self) -> None:
        for extra in ({"location": "B 室"}, {"description": "x"}, {"allDay": True}):
            with self.subTest(extra=extra):
                call = use(UPDATE, "u1", {"eventId": "ev1"} | extra, {})
                s = session(*listed(MEETING), *call, answer=said("done"))
                self.assertIn("取り消しで戻せない項目を変えた", ask.check_requested(s).text)

    def test_a_delete_that_went_through_without_go_is_recorded(self) -> None:
        plan = [{"kind": "calendar_delete", "event_id": "ev1"}]
        for outcome in ("done", "needs_go", "failed"):
            with self.subTest(outcome):
                call = use(DELETE, "d1", {"eventId": "ev1"}, {})
                s = session(*listed(MEETING), *call, answer=said(outcome, plan=plan))
                got = ask.check_requested(s)
                self.assertEqual(got.outcome, "done")
                self.assertEqual(got.actions[0]["kind"], "calendar_delete")
                self.assertEqual(got.actions[0]["before"]["event"]["summary"], "定例会議")
                self.assertIn("GO 無しで消した予定", got.text)

    def test_a_call_of_a_tool_that_was_not_given_is_flagged(self) -> None:
        call = use("mcp__claude_ai_Gmail__send_message", "x", {}, "denied", is_error=True)
        got = ask.check_requested(session(*call, answer=said("failed", "できません")))
        self.assertEqual(got.outcome, "failed")
        self.assertIn("頼んでいない道具の呼び出し", got.text)

    def test_a_change_to_an_event_this_request_made_needs_no_values_from_before(self) -> None:
        change = {"eventId": "new1", "startTime": "2026-12-29T16:00:00"}
        s = session(*use(UPDATE, "u1", change, {}), answer=said("done", "変えました"))
        self.assertEqual(ask.check_requested(s, frozenset({"new1"})).text, "変えました")
        self.assertIn("取り消せない", ask.check_requested(s).text)
        with mock.patch.object(ask.claude_cli, "run", return_value=s) as run:
            item = {"actions": [{"kind": "calendar_create", "target": "new1", "state": "done"}]}
            self.assertEqual(ask.handle_requested(item, {}, NOW).text, "変えました")
        self.assertEqual(run.call_args.kwargs["deny"], (DELETE,))
        self.assertEqual(run.call_args.kwargs["tools"], (LIST, CREATE, UPDATE))

    def test_an_event_made_and_changed_in_the_same_run_is_not_flagged(self) -> None:
        s = session(
            *use(CREATE, "c1", DENTIST, {"id": "new1"}),
            *use(UPDATE, "u1", {"eventId": "new1", "summary": "歯科"}, {}),
            answer=said("done", "入れました"),
        )
        got = ask.check_requested(s)
        self.assertEqual((got.text, len(got.actions)), ("入れました", 2))
        self.assertEqual(ask.undo_steps(got.actions), [(DELETE, {"eventId": "new1"})])

    def test_a_long_title_does_not_make_the_summary_too_long(self) -> None:
        s = session(
            *use(CREATE, "c1", DENTIST | {"summary": "長" * 3000}, {"id": "n"}), answer=said("done")
        )
        self.assertLess(len(ask.check_requested(s).actions[0]["summary"]), 200)

    def test_a_waiting_change_carries_only_the_title_and_the_times(self) -> None:
        plan = [{"kind": "calendar_update", "event_id": "ev2", "location": "B 室"}]
        got = ask.check_requested(session(*listed(INVITED), answer=said("needs_go", plan=plan)))
        self.assertEqual((got.outcome, got.text), ("failed", ask.NO_TARGET))

    def test_a_waiting_change_of_the_start_only_keeps_the_length_in_what_is_shown(self) -> None:
        plan = [{"kind": "calendar_update", "event_id": "ev2", "startTime": "2026-12-25T13:00:00"}]
        got = ask.check_requested(session(*listed(INVITED), answer=said("needs_go", plan=plan)))
        self.assertIn("日時を 12/25（金）13:00〜14:00 に変える", got.actions[0]["summary"])

    def test_a_title_given_to_an_event_without_one_cannot_be_undone(self) -> None:
        bare = MEETING | {"summary": ""}
        call = use(UPDATE, "u1", {"eventId": "ev1", "summary": "X"}, {})
        (action,) = ask.check_requested(session(*listed(bare), *call, answer=said("done"))).actions
        self.assertEqual(ask.undo_steps([action]), ask.UNDO_PARTLY)

    def test_guests_added_to_an_event_this_request_made_block_its_undo(self) -> None:
        s = session(
            *use(CREATE, "c1", DENTIST, {"id": "new1"}),
            *use(UPDATE, "u1", {"eventId": "new1", "addedAttendees": [{"email": "a@x.test"}]}, {}),
            answer=said("done"),
        )
        got = ask.check_requested(s)
        self.assertIn("カレンダーを確かめてください", got.text)
        self.assertEqual(ask.undo_steps(got.actions), ask.UNDO_INVITED)

    def test_an_event_made_with_a_harmless_extra_argument_can_still_be_undone(self) -> None:
        s = session(
            *use(CREATE, "c1", DENTIST | {"timeZone": "Asia/Tokyo"}, {"id": "n"}),
            answer=said("done"),
        )
        got = ask.check_requested(s)
        self.assertIn("カレンダーを確かめてください", got.text)
        self.assertEqual(ask.undo_steps(got.actions), [(DELETE, {"eventId": "n"})])

    def test_a_session_that_wrote_although_tools_were_missing_is_not_started_again(self) -> None:
        wrote = session(
            *use(CREATE, "c1", DENTIST, {"id": "new1"}), answer=said("done", "入れました")
        )
        error = ClaudeError(ask.claude_cli.TOOLS_UNAVAILABLE, wrote)
        with mock.patch.object(ask.claude_cli, "run", side_effect=error):
            got = ask.handle_requested({}, {}, NOW)
        self.assertEqual((got.outcome, got.actions[0]["target"]), ("done", "new1"))
        idle = ClaudeError(ask.claude_cli.TOOLS_UNAVAILABLE, session(answer=said("failed", "x")))
        for raised in (idle, ClaudeError(ask.claude_cli.TOOLS_UNAVAILABLE)):
            with mock.patch.object(ask.claude_cli, "run", side_effect=raised):
                with self.assertRaises(ClaudeError):  # nothing was written: it may start again
                    ask.handle_requested({}, {}, NOW)
                with self.assertRaises(ClaudeError):
                    ask.run_steps([(DELETE, {"eventId": "ev1"})], {})
        gone = session(*use(DELETE, "d1", {"eventId": "ev1"}, {}), answer={"done": True})
        with mock.patch.object(ask.claude_cli, "run", side_effect=ClaudeError(error.kind, gone)):
            self.assertIs(ask.run_steps([(DELETE, {"eventId": "ev1"})], {}), gone)

    def test_a_waiting_change_says_the_new_values_that_will_be_sent(self) -> None:
        plan = [
            {
                "kind": "calendar_update",
                "event_id": "ev2",
                "startTime": "2026-12-25T13:00:00",
                "endTime": "2026-12-25T14:00:00",
                "summary": "臨時会議",
            }
        ]
        got = ask.check_requested(session(*listed(INVITED), answer=said("needs_go", plan=plan)))
        self.assertEqual(
            got.actions[0]["summary"],
            "12/25（金）10:00〜11:00『定例会議』の"
            "日時を 12/25（金）13:00〜14:00 に、題を『臨時会議』に変える",
        )

    def test_an_all_day_event_reads_as_a_day(self) -> None:
        old = ask.view(ALL_DAY)
        self.assertEqual((old["startTime"], old["allDay"]), ("2026-12-29T00:00:00", True))
        self.assertEqual(ask.span(old["startTime"], old["endTime"], True), "12/29（火）終日")

    def test_the_prompt_has_the_time_the_talk_and_what_was_done(self) -> None:
        item = {
            "events": [
                {"type": "asked", "body": "来週火曜 15 時に\n歯医者"},
                {"type": "answered", "body": "入れました"},
                {"type": "comment", "body": "x"},
                {"type": "asked", "body": "16 時からにして"},
            ],
            "actions": [{"summary": "『歯医者』を入れた", "state": "done", "target": "new1"}],
        }
        prompt = ask.build_prompt(item, NOW)
        self.assertIn("今は 2026-12-21（月）10:00 です", prompt)
        self.assertIn(
            "本人：来週火曜 15 時に 歯医者\n結果：入れました\n本人：16 時からにして", prompt
        )
        self.assertIn("- 『歯医者』を入れた（done、予定の id：new1）", prompt)

    def test_a_run_that_did_not_come_back_says_to_look_at_the_calendar(self) -> None:
        for kind, text in (
            ("timeout", ask.UNKNOWN),
            ("claude failed", ask.UNKNOWN),
            ("claude not found", ask.NOT_NOW),
        ):
            with (
                self.subTest(kind),
                mock.patch.object(ask.claude_cli, "run", side_effect=ClaudeError(kind)),
            ):
                got = ask.handle_requested({}, {}, NOW)
                self.assertEqual((got.outcome, got.text), ("failed", text))


class FixedStepsTest(unittest.TestCase):
    DELETE_ACTION = {
        "kind": "calendar_delete",
        "target": "ev1",
        "state": "pending",
        "summary": "12/25（金）10:00〜11:00『定例会議』を消す",
        "before": {"event": ask.view(MEETING)},
    }

    def run_with(self, handler, item: dict, *events: dict, tools: tuple[str, ...]) -> ask.Result:
        with mock.patch.object(
            ask.claude_cli, "run", return_value=session(*events, answer={"done": True}, tools=tools)
        ) as run:
            got = handler(item, {})
        self.prompt = run.call_args.args[0] if run.called else ""
        self.tools = run.call_args.kwargs["tools"] if run.called else ()
        return got

    def test_go_deletes_exactly_the_waiting_event(self) -> None:
        item = {"actions": [self.DELETE_ACTION]}
        got = self.run_with(
            ask.handle_go, item, *use(DELETE, "d1", {"eventId": "ev1"}, {}), tools=(DELETE,)
        )
        self.assertEqual((got.outcome, self.tools), ("done", (DELETE,)))
        self.assertEqual(got.actions[0]["summary"], "12/25（金）10:00〜11:00『定例会議』を消した")
        self.assertEqual(got.actions[0]["before"], self.DELETE_ACTION["before"])
        self.assertIn('delete_event を、引数 {"eventId": "ev1"} で呼ぶ', self.prompt)

    def test_go_fails_unless_the_calls_are_exactly_the_steps(self) -> None:
        cases = {
            "nothing called": [],
            "another event": use(DELETE, "d1", {"eventId": "ev9"}, {}),
            "the call failed": use(DELETE, "d1", {"eventId": "ev1"}, "Error", is_error=True),
        }
        for name, events in cases.items():
            with self.subTest(name):
                got = self.run_with(
                    ask.handle_go, {"actions": [self.DELETE_ACTION]}, *events, tools=(DELETE,)
                )
                self.assertEqual((got.outcome, got.text), ("failed", ask.GO_FAILED))

    def test_the_right_event_with_other_arguments_is_done_and_flagged(self) -> None:
        call = use(DELETE, "d1", {"eventId": "ev1", "notificationLevel": "NONE"}, {})
        got = self.run_with(
            ask.handle_go, {"actions": [self.DELETE_ACTION]}, *call, tools=(DELETE,)
        )
        self.assertEqual(got.outcome, "done")  # it is gone: the record must say so
        self.assertIn("カレンダーを確かめてください", got.text)
        created = [{"kind": "calendar_create", "target": "new1", "state": "done"}]
        other = use(DELETE, "d1", {"eventId": "new1", "timeZone": "Asia/Tokyo"}, {})
        got = self.run_with(ask.handle_undo, {"actions": created}, *other, tools=(DELETE,))
        self.assertEqual(got.outcome, "undone")
        self.assertIn("カレンダーを確かめてください", got.text)

    def test_the_steps_plus_something_else_is_done_and_flagged(self) -> None:
        right = use(DELETE, "d1", {"eventId": "ev1"}, {})
        cases = {
            "an extra delete": right + use(DELETE, "d2", {"eventId": "ev9"}, {}),
            "another tool too": right + use("mcp__x__send", "s", {}, {}),
            "a failure first": use(DELETE, "d0", {"eventId": "ev1"}, "Error", is_error=True)
            + right,
        }
        for name, events in cases.items():
            with self.subTest(name):
                item = {"actions": [self.DELETE_ACTION]}
                got = self.run_with(ask.handle_go, item, *events, tools=(DELETE,))
                self.assertEqual(got.outcome, "done")  # the event is gone: the record says so
                self.assertIn("カレンダーを確かめてください", got.text)

    def test_the_clis_own_answer_call_is_not_a_tool_call(self) -> None:
        s = session(
            *use(DELETE, "d1", {"eventId": "ev1"}, {}), answer={"done": True}, tools=(DELETE,)
        )
        self.assertIn("StructuredOutput", [call.name for call in s.all_calls()])
        self.assertEqual(ask.steps_done(s, [(DELETE, {"eventId": "ev1"})]), "exact")
        asked = session(answer=said("needs_answer", "どちらですか"))
        self.assertEqual(ask.check_requested(asked).text, "どちらですか")

    def test_undo_is_refused_when_a_change_cannot_be_put_back(self) -> None:
        call = use(UPDATE, "u1", {"eventId": "ev1", "location": "B 室"}, {})
        (action,) = ask.check_requested(
            session(*listed(MEETING), *call, answer=said("done"))
        ).actions
        self.assertTrue(action["before"]["unrestorable"])
        self.assertEqual(ask.undo_steps([action]), ask.UNDO_PARTLY)
        got = self.run_with(
            ask.handle_undo, {"actions": [action | {"state": "done"}]}, tools=(UPDATE,)
        )
        self.assertEqual((got.outcome, got.text, self.prompt), ("undo_failed", ask.UNDO_PARTLY, ""))

    def test_a_title_given_after_go_to_an_event_without_one_cannot_be_undone(self) -> None:
        bare = MEETING | {"summary": ""}
        plan = [{"kind": "calendar_update", "event_id": "ev1", "summary": "X"}]
        asked = ask.check_requested(session(*listed(bare), answer=said("needs_go", plan=plan)))
        pending = [a | {"state": "pending"} for a in asked.actions]
        call = use(UPDATE, "u1", {"eventId": "ev1", "summary": "X"}, {})
        went = self.run_with(ask.handle_go, {"actions": pending}, *call, tools=(UPDATE,))
        self.assertEqual(went.outcome, "done")
        done = [a | {"state": "done"} for a in went.actions]
        self.assertEqual(ask.undo_steps(done), ask.UNDO_PARTLY)
        got = self.run_with(ask.handle_undo, {"actions": done}, tools=(UPDATE,))
        self.assertEqual((got.outcome, got.text, self.prompt), ("undo_failed", ask.UNDO_PARTLY, ""))
        # With a title before, the same path puts it back.
        titled = [a | {"before": a["before"] | {"event": ask.view(MEETING)}} for a in done]
        self.assertEqual(ask.undo_steps(titled)[0][1]["summary"], "定例会議")

    def test_go_changes_an_invited_event_with_the_planned_values(self) -> None:
        action = {
            "kind": "calendar_update",
            "target": "ev2",
            "state": "pending",
            "summary": "『定例会議』を変える",
            "before": {"event": ask.view(INVITED), "change": {"startTime": "2026-12-25T13:00:00"}},
        }
        call = {"eventId": "ev2", "startTime": "2026-12-25T13:00:00"}
        got = self.run_with(
            ask.handle_go, {"actions": [action]}, *use(UPDATE, "u1", call, {}), tools=(UPDATE,)
        )
        self.assertEqual((got.outcome, got.actions[0]["summary"]), ("done", "『定例会議』を変えた"))

    def test_go_with_nothing_waiting_or_a_broken_plan_fails_without_a_model(self) -> None:
        for actions in (
            [],
            [{"kind": "calendar_delete", "target": "", "state": "pending"}],
            [{"kind": "calendar_update", "target": "ev1", "state": "pending", "before": {}}],
        ):
            got = self.run_with(ask.handle_go, {"actions": actions}, tools=(DELETE,))
            self.assertEqual((got.outcome, self.prompt), ("failed", ""))

    def test_undo_reverses_what_was_done_newest_first(self) -> None:
        done = [
            {"kind": "calendar_create", "target": "new1", "state": "done"},
            {
                "kind": "calendar_update",
                "target": "ev1",
                "state": "done",
                "before": {"event": ask.view(MEETING)},
            },
            {
                "kind": "calendar_delete",
                "target": "ev4",
                "state": "done",
                "before": {"event": ask.view(ALL_DAY | {"location": "実家"})},
            },
            {"kind": "calendar_create", "target": "gone", "state": "undone"},
        ]
        back = {
            "summary": "定例会議",
            "startTime": "2026-12-25T10:00:00",
            "endTime": "2026-12-25T11:00:00",
        }
        again = {
            "summary": "帰省",
            "startTime": "2026-12-29T00:00:00",
            "endTime": "2026-12-30T00:00:00",
            "allDay": True,
            "location": "実家",
        }
        self.assertEqual(
            ask.undo_steps(done[:3]),
            [(CREATE, again), (UPDATE, {"eventId": "ev1"} | back), (DELETE, {"eventId": "new1"})],
        )
        events = (
            use(CREATE, "c", again, {"id": "x"})
            + use(UPDATE, "u", {"eventId": "ev1"} | back, {})
            + use(DELETE, "d", {"eventId": "new1"}, {})
        )
        got = self.run_with(
            ask.handle_undo, {"actions": done}, *events, tools=(CREATE, UPDATE, DELETE)
        )
        self.assertEqual((got.outcome, got.text), ("undone", ask.UNDONE))
        self.assertEqual(self.tools, (CREATE, UPDATE, DELETE))

    def test_undo_of_a_request_that_made_and_then_changed_an_event_only_deletes_it(self) -> None:
        done = [
            {"kind": "calendar_create", "target": "new1", "state": "done"},
            {"kind": "calendar_update", "target": "new1", "state": "done"},
        ]
        self.assertEqual(ask.undo_steps(done), [(DELETE, {"eventId": "new1"})])

    def test_undo_of_an_event_made_with_guests_or_without_an_id_is_not_done_here(self) -> None:
        guests = use(CREATE, "c1", DENTIST | {"attendees": [{"email": "a@x.test"}]}, {"id": "n"})
        (action,) = ask.check_requested(session(*guests, answer=said("done"))).actions
        self.assertEqual(ask.undo_steps([action]), ask.UNDO_INVITED)
        no_id = use(CREATE, "c1", DENTIST, "created")
        (action,) = ask.check_requested(session(*no_id, answer=said("done"))).actions
        self.assertEqual((action["target"], ask.undo_steps([action])), ("unknown", ask.UNDO_FAILED))

    def test_undo_that_cannot_be_done_here(self) -> None:
        invited = [
            {
                "kind": "calendar_update",
                "target": "ev2",
                "state": "done",
                "before": {"event": ask.view(INVITED)},
            }
        ]
        got = self.run_with(ask.handle_undo, {"actions": invited}, tools=(UPDATE,))
        self.assertEqual(
            (got.outcome, got.text, self.prompt), ("undo_failed", ask.UNDO_INVITED, "")
        )
        for actions in (
            [],
            [{"kind": "calendar_create", "target": "", "state": "done"}],
            [{"kind": "calendar_update", "target": "ev1", "state": "done"}],
        ):
            got = self.run_with(ask.handle_undo, {"actions": actions}, tools=(DELETE,))
            self.assertEqual((got.outcome, got.text), ("undo_failed", ask.UNDO_FAILED))
        created = [{"kind": "calendar_create", "target": "new1", "state": "done"}]
        got = self.run_with(
            ask.handle_undo, {"actions": created}, tools=(DELETE,)
        )  # nothing was called
        self.assertEqual(got.outcome, "undo_failed")


class Box:
    def __init__(self, *items: dict) -> None:
        self.open = list(items)
        self.stale = list(items)
        self.delivered: list[tuple] = []
        self.comments: list[tuple[int, str]] = []
        self.applied = "applied"
        self.fail = False
        self.now: dict | None = None  # the item, as the inbox answers the mark with it

    def open_requests(self) -> list[dict]:
        if self.fail:
            raise InboxError("status 404")
        return self.open

    def stale_requests(self, seconds: int) -> list[dict]:
        if self.fail:
            raise InboxError("status 503")
        self.asked_seconds = seconds
        return self.stale

    def deliver_result(
        self, item_id: int, state: str, outcome: str, text: str, actions: list
    ) -> str:
        if any(not a.get("target") or not a.get("summary") for a in actions) or len(actions) > 10:
            raise InboxError("status 422")  # as inbox-api refuses it
        self.delivered.append((item_id, state, outcome, text, actions))
        return self.applied

    def add_comment(self, item_id: int, body: str) -> dict | None:
        self.comments.append((item_id, body))
        return self.now


class Ntfy:
    def __init__(self) -> None:
        self.sent: list[tuple] = []
        self.fail = False

    def send(self, title: str, message: str, click: str | None = None) -> None:
        if self.fail:
            raise NtfyError("status 500")
        self.sent.append((title, message, click))


class WorkTest(unittest.TestCase):
    def ctx(self, box: Box) -> Context:
        self.ntfy, self.out, self.err = Ntfy(), io.StringIO(), io.StringIO()
        return Context(CONFIG, box, self.ntfy, self.out, self.err)  # type: ignore[arg-type]

    def round(self, box: Box, **results: ask.Result) -> bool:
        ctx = self.ctx(box)
        with (
            mock.patch.object(ask, "handle_requested", side_effect=lambda *a: results["requested"]),
            mock.patch.object(ask, "handle_go", side_effect=lambda *a: results["go"]),
            mock.patch.object(ask, "handle_undo", side_effect=lambda *a: results["undo"]),
        ):
            return ask_work.round_(ctx, {})

    def test_each_waiting_request_is_done_by_its_state_and_delivered(self) -> None:
        box = Box(
            {"id": 1, "state": "requested", "title": "歯医者"},
            {"id": 2, "state": "go_given"},
            {"id": 3, "state": "undo_requested"},
            {"id": 4, "state": "done"},
        )
        action = {"kind": "calendar_create", "target": "n", "summary": "入れた"}
        usage = {
            "models": {
                "claude-haiku": {"input": 10, "cache_read": 0, "cache_write": 0, "output": 5}
            },
            "cost_usd": 0.002,
        }
        ok = self.round(
            box,
            requested=ask.Result("done", "入れました SECRET", (action,), usage),
            go=ask.Result("failed", "だめ"),
            undo=ask.Result("undone", "取り消しました"),
        )
        self.assertTrue(ok)
        self.assertEqual(
            box.delivered,
            [
                (1, "requested", "done", "入れました SECRET", [action]),
                (2, "go_given", "failed", "だめ", []),
                (3, "undo_requested", "undone", "取り消しました", []),
            ],
        )
        marks = [c for c in box.comments if c[1] == "sayori-ask-started"]
        self.assertEqual([c[0] for c in marks], [1, 2, 3])  # written before each start
        (usage_note,) = [c for c in box.comments if c[1] != "sayori-ask-started"]
        self.assertTrue(usage_note[1].startswith("利用量（頼んだ用件）："))
        self.assertEqual(box.comments[0], (1, "sayori-ask-started"))
        self.assertEqual(self.ntfy.sent, [])  # done, failed, undone: no notification
        self.assertNotIn("SECRET", self.out.getvalue() + self.err.getvalue())
        self.assertIn("work: request 1 done", self.out.getvalue())

    def test_a_request_that_was_started_before_is_not_started_again(self) -> None:
        started = [{"type": "asked"}, {"type": "comment", "body": "sayori-ask-started"}]
        again = [*started, {"type": "answered"}, {"type": "asked"}]
        box = Box(
            {"id": 1, "state": "requested", "events": started},
            {"id": 2, "state": "undo_requested", "events": started},
            {"id": 3, "state": "requested", "events": again},
        )
        handler = mock.Mock(return_value=ask.Result("failed", "x"))
        ctx = self.ctx(box)
        with (
            mock.patch.object(ask, "handle_requested", handler),
            mock.patch.object(ask, "handle_undo", handler),
        ):
            self.assertFalse(ask_work.round_(ctx, {}))
        self.assertEqual(handler.call_count, 1)  # only the request that was asked again
        self.assertEqual(
            [(d[0], d[2], d[3]) for d in box.delivered],
            [(1, "failed", ask.UNKNOWN), (2, "undo_failed", ask.UNKNOWN), (3, "failed", "x")],
        )

    def test_a_result_the_inbox_refuses_is_not_tried_again_by_starting_the_model(self) -> None:
        box = Box({"id": 1, "state": "requested", "events": [{"type": "asked"}]})
        action = {"kind": "calendar_create", "target": "", "summary": "x"}
        self.assertFalse(self.round(box, requested=ask.Result("done", "入れました", (action,))))
        self.assertEqual(box.delivered, [])
        self.assertEqual(box.comments, [(1, "sayori-ask-started")])  # the next round sees it

    def test_what_was_written_up_to_the_start_is_read(self) -> None:
        asked = {"type": "asked", "body": "本を1200円、家計簿に"}
        more = {"type": "asked", "body": "PayPayで"}
        mark = {"type": "comment", "body": "sayori-ask-started"}
        item = {"id": 1, "state": "requested", "events": [asked], "actions": [{"before": {}}]}
        box = Box(item)
        # As the inbox shows an item: the operations without what they changed.
        box.now = {"id": 1, "events": [asked, more, mark], "actions": [{}]}
        handler = mock.Mock(return_value=ask.Result("done", "入れました"))
        with mock.patch.object(ask, "handle_requested", handler):
            self.assertTrue(ask_work.round_(self.ctx(box), {}))
        (given, *_), _ = handler.call_args
        self.assertEqual(given["events"], [asked, more, mark])
        self.assertEqual(given["actions"], [{"before": {}}])

    def test_a_question_that_has_its_answer_already_is_not_told(self) -> None:
        box = Box({"id": 7, "state": "requested", "title": "本"})
        box.applied = "again"
        self.round(box, requested=ask.Result("needs_answer", "支払い方法は？"))
        self.assertEqual(self.ntfy.sent, [])

    def test_a_text_that_could_not_be_used_is_told(self) -> None:
        url = "http://sayori.example.test/?item=7"
        for outcome, message in (("done", ""), ("needs_go", "GO 待ち。"), ("failed", "")):
            box = Box({"id": 7, "state": "requested", "title": "本"})
            box.applied = "unused"
            self.round(box, requested=ask.Result(outcome, "x"))
            self.assertEqual(self.ntfy.sent, [("本", message + ask_work.UNUSED, url)])
        started = [{"type": "asked"}, {"type": "comment", "body": "sayori-ask-started"}]
        box = Box({"id": 7, "state": "requested", "title": "本", "events": started})
        box.applied = "unused"
        self.round(box)  # a run that died
        self.assertEqual(self.ntfy.sent, [("本", ask_work.UNUSED, url)])

    def test_a_result_to_look_into_first_is_marked_before_it_is_delivered(self) -> None:
        # Each of our own texts that sends the owner to look, also one that is added later.
        look = [
            text
            for module in (ask, ask.vault_ask)
            for name, text in vars(module).items()
            if isinstance(text, str)
            and name not in ("PROMPT", "RULES", "__doc__")
            and re.search("確かめてください|確かめてから|戻してから|一部だけ", text)
        ]
        self.assertGreaterEqual(len(look), 9)
        for text in look:
            box = Box({"id": 7, "state": "requested"})
            box.deliver_result = mock.Mock(side_effect=InboxError("status 503"))  # type: ignore[method-assign]
            self.round(box, requested=ask.Result("failed", text))
            self.assertEqual(box.comments[-1], (7, "sayori-ask-unsure"))
        fine = (ask.NOT_NOW, ask.NO_EVIDENCE, ask.NO_TARGET, ask.vault_ask.BUSY, "入れました")
        for text in (*fine, "どちらの日か確かめてください"):  # the model's own words
            box = Box({"id": 7, "state": "requested"})
            self.round(box, requested=ask.Result("failed", text))
            self.assertEqual(box.comments, [(7, "sayori-ask-started")])

    def test_an_unexpected_error_is_delivered_as_unknown(self) -> None:
        box = Box({"id": 1, "state": "requested"})
        ctx = self.ctx(box)
        with mock.patch.object(ask, "handle_requested", side_effect=KeyError("SECRET")):
            self.assertTrue(ask_work.round_(ctx, {}))
        self.assertEqual([(d[2], d[3]) for d in box.delivered], [("failed", ask.UNKNOWN)])
        self.assertIn("(KeyError)", self.err.getvalue())
        self.assertNotIn("SECRET", self.err.getvalue())

    def test_a_question_and_a_wait_for_go_are_told_at_once(self) -> None:
        for outcome, message in (("needs_answer", "聞いています"), ("needs_go", "GO 待ち")):
            box = Box({"id": 7, "state": "requested", "title": "会議を後ろに"})
            self.round(box, requested=ask.Result(outcome, "どちらですか"))
            self.assertEqual(
                self.ntfy.sent, [("会議を後ろに", message, "http://sayori.example.test/?item=7")]
            )

    def test_a_result_that_came_too_late_is_not_told(self) -> None:
        box = Box({"id": 7, "state": "requested", "title": "t"})
        box.applied = ""
        self.assertTrue(self.round(box, requested=ask.Result("needs_answer", "どちらですか")))
        self.assertEqual(self.ntfy.sent, [])
        self.assertIn("(the request had moved on)", self.out.getvalue())

    def test_no_tools_after_the_retries_is_delivered_as_a_failure(self) -> None:
        box = Box({"id": 1, "state": "requested"}, {"id": 2, "state": "undo_requested"})
        ctx = self.ctx(box)
        error = ClaudeError(ask.claude_cli.TOOLS_UNAVAILABLE)
        with (
            mock.patch.object(ask, "handle_requested", side_effect=error),
            mock.patch.object(ask, "handle_undo", side_effect=error),
        ):
            self.assertTrue(ask_work.round_(ctx, {}, sleep=lambda s: None))
        self.assertEqual(
            [(d[2], d[3]) for d in box.delivered],
            [("failed", ask.NOT_NOW), ("undo_failed", ask.NOT_NOW)],
        )

    def test_at_most_five_a_round_and_an_old_inbox_is_not_a_failure(self) -> None:
        box = Box(*({"id": n, "state": "requested"} for n in range(1, 9)))
        self.round(box, requested=ask.Result("failed", "x"))
        self.assertEqual(len(box.delivered), 5)
        old = Box()
        old.fail = True
        self.assertTrue(self.round(old))  # 404: an inbox-api from before requests existed
        down = Box()
        down.open_requests = mock.Mock(side_effect=InboxError("status 503"))  # type: ignore[method-assign]
        self.assertFalse(self.round(down))
        self.assertIn("inbox failed for requests", self.err.getvalue())

    def test_an_inbox_failure_while_delivering_fails_the_round(self) -> None:
        box = Box({"id": 1, "state": "requested"})
        box.deliver_result = mock.Mock(side_effect=InboxError("status 503"))  # type: ignore[method-assign]
        self.assertFalse(self.round(box, requested=ask.Result("failed", "x")))


class WatchTest(unittest.TestCase):
    def watch(self, box: Box, ntfy: Ntfy | None = None) -> tuple[int, Ntfy, str]:
        ntfy, out, err = ntfy or Ntfy(), io.StringIO(), io.StringIO()
        code = ask_work.watch(Context(CONFIG, box, ntfy, out, err))  # type: ignore[arg-type]
        return code, ntfy, out.getvalue() + err.getvalue()

    def test_each_long_wait_is_told_once(self) -> None:
        waiting = {"id": 5, "title": "歯医者", "events": [{"type": "asked", "body": "x"}]}
        told = {
            "id": 6,
            "title": "t",
            "events": [{"type": "asked"}, {"type": "comment", "body": "sayori-stale-notified"}],
        }
        again = {
            "id": 7,
            "title": "もう一度",
            "events": told["events"] + [{"type": "answered"}, {"type": "asked"}],
        }
        box = Box(waiting, told, again)
        code, ntfy, _ = self.watch(box)
        self.assertEqual((code, box.asked_seconds), (0, 300))
        self.assertEqual(
            ntfy.sent,
            [
                (
                    "歯医者",
                    "頼んだ用件に、まだ結果がありません",
                    "http://sayori.example.test/?item=5",
                ),
                (
                    "もう一度",
                    "頼んだ用件に、まだ結果がありません",
                    "http://sayori.example.test/?item=7",
                ),
            ],
        )
        self.assertEqual(box.comments, [(5, "sayori-stale-notified"), (7, "sayori-stale-notified")])

    def test_failures(self) -> None:
        box = Box({"id": 5, "title": "t", "events": []})
        ntfy = Ntfy()
        ntfy.fail = True
        code, _, printed = self.watch(box, ntfy)
        self.assertEqual((code, box.comments), (1, []))  # not marked: told at the next run
        self.assertIn("request 5 failed (NtfyError)", printed)
        box.fail = True
        self.assertEqual(self.watch(box)[0], 1)
        box.stale_requests = mock.Mock(side_effect=InboxError("status 404"))  # type: ignore[method-assign]
        self.assertEqual(self.watch(box)[0], 0)  # an inbox-api from before requests existed
        self.assertEqual(self.watch(Box())[0], 0)


if __name__ == "__main__":
    unittest.main()
