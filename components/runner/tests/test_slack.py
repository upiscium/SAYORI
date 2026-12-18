"""Asking 澪 and checking her Slack answer, against a fake of the ntfy server between them."""

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sayori_runner import muse, render, slack, transport
from sayori_runner.cli import default_collectors
from sayori_runner.config import load
from sayori_runner.muse import Muse, MuseError

TOKEN = "muse-token-SECRET-9"
WAY = Muse("http://ntfy.example.test", TOKEN)
SINCE = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)  # 18:30 in Japan
REF = "ref-1234"
POST = {
    "channel": "#seminar",
    "from": "山田",
    "ts": "2026-12-17 22:27 JST",
    "summary": "欠席の連絡",
}


class FakeWay:
    """Plays the ntfy server: records what was sent, answers the polls from `replies`."""

    def __init__(self, replies: list[Any], send_status: int = 200) -> None:
        self.replies = list(replies)  # one per poll: a list of messages, or an exception
        self.send_status = send_status
        self.sent: list[dict[str, Any]] = []
        self.polls: list[str] = []
        self.tokens: set[str] = set()
        self.now = 0.0

    def request(self, method: str, url: str, token: str, payload: Any = None) -> Any:
        self.tokens.add(token)
        if method == "POST":
            self.sent.append({"url": url, "body": payload})
            return transport.Response(self.send_status, b"{}")
        self.polls.append(url)
        reply = self.replies.pop(0) if self.replies else []
        if isinstance(reply, Exception):
            raise reply
        lines = [json.dumps({"event": "message", "message": m}) for m in reply]
        return transport.Response(200, "\n".join(lines).encode())

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def ask(self, **more: Any) -> dict[str, Any]:
        return muse.ask(
            WAY,
            "digest",
            "題",
            "本文 {ref}",
            request=self.request,
            sleep=self.sleep,
            clock=lambda: self.now,
            wall=lambda: 1_800_000_000.0,
            ref=REF,
            **more,
        )


def answer(**fields: Any) -> str:
    return json.dumps({"ref": REF, "ok": True} | fields, ensure_ascii=False)


class AskTest(unittest.TestCase):
    def test_sends_one_request_and_returns_the_answer_with_its_ref(self) -> None:
        other = json.dumps({"ref": "someone-else", "ok": True})
        way = FakeWay([[], [other], [other, answer(info=[POST])]])
        got = way.ask()
        self.assertEqual(got["info"], [POST])
        self.assertEqual(len(way.sent), 1)
        self.assertEqual(way.sent[0]["url"], "http://ntfy.example.test/to-mio")
        body = way.sent[0]["body"]
        self.assertEqual((body["from"], body["via"], body["ref"]), ("sayori", "digest", REF))
        self.assertEqual(body["text"], f"本文 {REF}")
        self.assertEqual(body["sent_at"], "2027-01-15T08:00:00Z")
        self.assertEqual(len(way.polls), 3)
        self.assertEqual(
            way.polls[0], "http://ntfy.example.test/from-mio-sayori/json?poll=1&since=1799999995"
        )
        self.assertEqual(way.tokens, {TOKEN})

    def test_a_fenced_answer_is_read(self) -> None:
        way = FakeWay([[f"```json\n{answer()}\n```"]])
        self.assertEqual(way.ask()["ok"], True)

    def test_a_random_ref_is_made_when_none_is_given(self) -> None:
        way = FakeWay([])
        with self.assertRaises(MuseError):
            muse.ask(
                WAY, "v", "t", "x", request=way.request, sleep=way.sleep, clock=lambda: way.now
            )
        self.assertRegex(way.sent[0]["body"]["ref"], r"^[0-9a-f]{32}$")

    def test_failures(self) -> None:
        cut_off = answer(info=[POST])[:-10]
        cases = {
            "send_failed": (FakeWay([], send_status=403), {}),
            "no_reply": (FakeWay([]), {}),
            "reply_malformed": (FakeWay([[cut_off]]), {}),
        }
        for kind, (way, more) in cases.items():
            with self.subTest(kind), self.assertRaises(MuseError) as caught:
                way.ask(**more)
            self.assertEqual(caught.exception.kind, kind)
        self.assertGreaterEqual(cases["no_reply"][0].now, muse.TIMEOUT_SECONDS)

    def test_an_answer_whose_ref_is_only_inside_the_text_is_refused(self) -> None:
        way = FakeWay([[json.dumps({"ref": "other", "ok": True, "note": REF})]])
        with self.assertRaises(MuseError) as caught:
            way.ask()
        self.assertEqual(caught.exception.kind, "reply_malformed")

    def test_a_poll_that_fails_is_tried_again(self) -> None:
        way = FakeWay([transport.TransportError("connection failed"), [answer()]])
        self.assertEqual(way.ask()["ref"], REF)

    def test_a_request_too_long_for_one_message_is_not_sent(self) -> None:
        way = FakeWay([])
        with self.assertRaises(MuseError) as caught:
            muse.ask(WAY, "v", "t", "あ" * 1300, request=way.request, sleep=way.sleep)
        self.assertEqual(caught.exception.kind, "request_too_long")
        self.assertEqual(way.sent, [])

    def test_from_env_needs_both_the_url_and_the_token(self) -> None:
        self.assertIsNone(muse.from_env({"SAYORI_MUSE_NTFY_URL": "http://n"}))
        self.assertIsNone(muse.from_env({"SAYORI_MUSE_NTFY_TOKEN": "t"}))
        way = muse.from_env({"SAYORI_MUSE_NTFY_URL": "http://n/", "SAYORI_MUSE_NTFY_TOKEN": "t"})
        self.assertEqual(way, Muse("http://n", "t", "to-mio", "from-mio-sayori"))
        self.assertNotIn("t'", repr(way))


class ResultTest(unittest.TestCase):
    def test_entries_notes_and_links(self) -> None:
        link = "https://example.slack.com/archives/C1/p1"
        result = slack.to_result(
            {
                "ok": True,
                "action": [POST | {"url": link}],
                "info": [POST | {"ts": "t2", "url": "https://evil.example/slack.com"}],
                "dropped": 12,
                "omitted": 2,
            }
        )
        self.assertTrue(result.ok)
        (entry,) = result.action
        self.assertEqual(
            (entry.kind, entry.headline, entry.title), ("slack", "#seminar 山田", "欠席の連絡")
        )
        self.assertEqual(entry.url, link)
        self.assertRegex(entry.dedupe_key, r"^slack:[0-9a-f]{24}$")
        self.assertEqual(result.info[0].url, "")
        self.assertNotEqual(result.info[0].dedupe_key, entry.dedupe_key)
        self.assertEqual(
            result.note,
            "Slack：載せなかった投稿 12 件。Slack：ほかに 2 件を、長さの都合で省いています。",
        )
        line = render.entry_line(entry)
        self.assertTrue(line.startswith("- **[Slack]** \\#seminar 山田：欠席の連絡"), line)

    def test_other_links_are_dropped(self) -> None:
        for url in (
            "http://example.slack.com/x",
            "https://user@example.slack.com/x",
            "https://example.slack.com:8443/x",
            "https://notslack.com/x",
            "javascript:alert(1)",
            5,
        ):
            with self.subTest(url=url):
                result = slack.to_result({"ok": True, "info": [POST | {"url": url}]})
                self.assertEqual(result.info[0].url, "")

    def test_long_text_is_cut_and_long_lists_are_counted_as_omitted(self) -> None:
        posts = [POST | {"ts": str(n), "summary": "長" * 500} for n in range(slack.MAX_ENTRIES + 3)]
        result = slack.to_result({"ok": True, "info": posts})
        self.assertEqual(len(result.info), slack.MAX_ENTRIES)
        self.assertEqual(len(result.info[0].title), slack.MAX_SUMMARY)
        self.assertEqual(result.note, "Slack：ほかに 3 件を、長さの都合で省いています。")

    def test_nothing_new(self) -> None:
        self.assertEqual(slack.to_result({"ok": True}), slack.Result(ok=True))

    def test_answers_not_in_the_asked_form_fail_the_source(self) -> None:
        cases = {
            "muse_could_not_read": [{"ok": False}, {"ok": "true"}, {}],
            "reply_invalid": [
                {"ok": True, "info": "none"},
                {"ok": True, "info": ["text"]},
                {"ok": True, "info": [POST | {"summary": ""}]},
                {"ok": True, "info": [POST | {"channel": 5}]},
                {"ok": True, "action": [{"channel": "#a"}]},
                {"ok": True, "dropped": -1},
                {"ok": True, "dropped": True},
                {"ok": True, "omitted": "3"},
            ],
        }
        for error, answers in cases.items():
            for given in answers:
                with self.subTest(given=given):
                    result = slack.to_result(given)
                    self.assertEqual((result.ok, result.error), (False, error))


class CollectorTest(unittest.TestCase):
    def collect(self, way: FakeWay, env: dict[str, str]) -> slack.Result:
        collect = slack.collector(
            WAY, env, way.sleep, request=way.request, clock=lambda: way.now, ref=REF
        )
        return collect(SINCE)

    def test_the_request_names_the_time_the_reply_topic_and_the_owners_criteria(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            own = Path(home) / ".config" / "sayori" / "slack.md"
            own.parent.mkdir(parents=True)
            own.write_text("#lab の連絡は info にする。\n", encoding="utf-8")
            way = FakeWay([[answer(action=[POST], dropped=4)]])
            result = self.collect(way, {"HOME": home})
        self.assertEqual((len(result.action), result.note), (1, "Slack：載せなかった投稿 4 件。"))
        body = way.sent[0]["body"]
        self.assertEqual(body["title"], slack.TITLE)
        self.assertIn("2026-12-17 18:30（日本時間） 以降", body["text"])
        self.assertIn("from-mio-sayori", body["text"])
        self.assertIn(f'"ref": "{REF}"', body["text"])
        self.assertIn("#lab の連絡は info にする。", body["text"])
        self.assertIn("投稿・既読化・その他の変更はしないでください", body["text"])
        size = len(json.dumps(body, ensure_ascii=False).encode())
        self.assertLess(size, muse.MAX_REQUEST_BYTES)

    def test_no_answer_fails_the_source_with_a_fixed_word(self) -> None:
        result = self.collect(FakeWay([]), {})
        self.assertEqual((result.ok, result.error), (False, "no_reply"))

    def test_the_longest_request_still_fits_one_message(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            own = Path(home) / "slack.md"
            own.write_text("基" * 5000, encoding="utf-8")
            text = slack.build_text(SINCE, "from-mio-sayori", own)
        body = {"from": "sayori", "via": "digest", "ref": "f" * 32, "title": slack.TITLE}
        body |= {"text": text, "sent_at": "2026-12-17T09:30:00Z"}
        size = len(json.dumps(body, ensure_ascii=False).encode())
        self.assertLess(size, muse.MAX_REQUEST_BYTES)


class WiringTest(unittest.TestCase):
    ENV = {
        "SAYORI_INBOX_INTERNAL_TOKEN": "a",
        "SAYORI_PUBLIC_URL": "https://s.example.test",
        "SAYORI_NTFY_TOKEN": "b",
        "SAYORI_GITHUB_OWNER": "octo",
    }

    def test_slack_is_collected_only_when_the_way_to_muse_is_set(self) -> None:
        self.assertEqual(
            list(default_collectors(load(self.ENV, digest=True), self.ENV)), ["github", "gmail"]
        )
        env = self.ENV | {"SAYORI_MUSE_NTFY_URL": "http://n", "SAYORI_MUSE_NTFY_TOKEN": "t"}
        self.assertEqual(
            list(default_collectors(load(env, digest=True), env)), ["github", "gmail", "slack"]
        )


if __name__ == "__main__":
    unittest.main()
