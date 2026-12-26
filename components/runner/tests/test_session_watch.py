"""`session-watch`, run through `main`: each wait is told once, and only names leave."""

from datetime import timedelta
from typing import Any

from .test_commands import NOW, PUBLIC_URL, RunnerTestCase

URL = "https://claude.ai/code/session_01Ab"


def ago(**kwargs: int) -> str:
    return (NOW - timedelta(**kwargs)).isoformat()


class SessionWatchTest(RunnerTestCase):
    def wait(self, sid: str, state: str = "question", **more: Any) -> dict[str, Any]:
        session = {
            "host": "one",
            "id": sid,
            "name": f"name-{sid}",
            "folder": "work",
            "state": state,
            "since": ago(minutes=3),
            "url": URL,
            "told": False,
        } | more
        self.inbox.waiting["waiting"].append(session)
        return session

    def host(self, name: str = "one", **more: Any) -> dict[str, Any]:
        host = {
            "host": name,
            "trouble": None,
            "reported_at": ago(minutes=1),
            "unknown_since": ago(minutes=1),
            "open": True,
            "told": False,
        } | more
        self.inbox.waiting["hosts"].append(host)
        return host

    def watch(self, code: int = 0) -> list[tuple[str, str, str]]:
        """What this run sent: (title, text, link)."""
        before = len(self.ntfy.messages)
        self.assertEqual(self.run_main("session-watch")[0], code)
        return [(m["title"], m["message"], m["click"]) for m in self.ntfy.messages[before:]]

    def test_one_wait_is_told_once_and_opens_the_session(self) -> None:
        self.wait("a")
        self.assertEqual(self.watch(), [("name-a（one）", "質問に答えるのを待っています", URL)])
        self.assertEqual(self.watch(), [])
        self.assertNotIn("name-a", self.printed)

    def test_each_kind_has_its_words(self) -> None:
        for state, text in (("permission", "許可を待っています"), ("reply", "返事を待っています")):
            session = self.wait(state, state, url=None)
            sent = [(f"{session['name']}（one）", text, PUBLIC_URL + "/")]
            self.assertEqual(self.watch(), sent)

    def test_a_wait_is_not_told_in_its_first_three_minutes(self) -> None:
        session = self.wait("a", since=ago(minutes=2, seconds=59))
        self.assertEqual(self.watch(), [])
        session["since"] = ago(minutes=3)
        self.assertEqual(len(self.watch()), 1)

    def test_more_than_one_wait_goes_in_one_message(self) -> None:
        self.wait("a")
        self.wait("b", "permission", host="two")
        self.wait("c", told=True)
        text = "name-a（one）：質問に答えるのを待っています\nname-b（two）：許可を待っています"
        self.assertEqual(
            self.watch(), [("返事を待っているセッションが 2 件", text, PUBLIC_URL + "/")]
        )
        self.assertEqual(self.watch(), [])

    def test_many_waits_still_fit_in_one_message(self) -> None:
        for i in range(30):
            self.wait(f"{i}", name="あ" * 60, host="h" * 32)
        ((title, text, _),) = self.watch()
        self.assertEqual(title, "返事を待っているセッションが 30 件")
        self.assertEqual(text.splitlines()[-1], "ほか 20 件")
        self.assertLess(len(text.encode()), 4096)
        self.assertEqual(self.watch(), [])

    def test_a_wait_on_a_host_that_is_not_heard_is_not_told(self) -> None:
        self.wait("a")
        self.host(trouble="silent", unknown_since=ago(minutes=10))
        self.assertEqual(self.watch(), [])

    def test_an_ended_session_is_not_told(self) -> None:
        self.inbox.waiting["ended"].append(self.wait("a", "finished"))
        self.inbox.waiting["waiting"].clear()
        self.assertEqual(self.watch(), [])

    def test_a_silent_host_is_told_once_when_something_was_open(self) -> None:
        host = self.host(unknown_since=ago(minutes=29))
        self.host("two", unknown_since=ago(hours=9), open=False)
        self.host("three", unknown_since=None, trouble="new", open=False)
        self.assertEqual(self.watch(), [])
        host["unknown_since"] = ago(minutes=30)
        self.assertEqual(
            self.watch(), [("one", "30 分以上、セッションの様子が分かりません", PUBLIC_URL + "/")]
        )
        self.assertEqual(self.watch(), [])

    def test_a_message_that_did_not_go_is_sent_with_the_next_run(self) -> None:
        self.wait("a")
        self.ntfy.status = 500
        self.assertEqual(self.watch(1), [])
        self.ntfy.status = 200
        self.assertEqual(len(self.watch()), 1)
        self.assert_no_secrets_printed()

    def test_an_older_or_failing_inbox(self) -> None:
        self.inbox.waiting = None
        self.assertEqual(self.watch(), [])
        self.inbox.fail_status = 503
        self.assertEqual(self.watch(1), [])
        self.assert_no_secrets_printed()
